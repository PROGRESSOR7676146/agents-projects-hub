"""The one preparation entry for a separately installed, pinned supervisor.

Only its reviewed launcher supplies Host. No dynamic imports, CLI-selected
commands, Telegram input, credentials or plan files are accepted from the agent.
"""

from __future__ import annotations

import hashlib
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from hermes_codex_router.hub_config import load_controller_config, read_telegram_token
from hermes_codex_router.nightly_publisher import Publisher, version
from hermes_codex_router.release_dry_run import run_release_dry_run
from hermes_codex_router.telegram import TelegramBotApi
from hermes_codex_router.unix_listener_custody import ProcessIdentity
from scripts import hub_deploy as deploy
from scripts.hub_archive_gate import strict_object
from scripts.hub_attended import InstallAdmission, InstallOffer, MigrationPair, prepare_and_listen
from scripts.hub_deploy import need
from scripts.hub_nightly_select import verified_assets


@dataclass(frozen=True)
class Host:
    """Installation-owned gates. None of these callbacks is a model decision."""

    identify: Callable[[], ProcessIdentity]
    # Pinned ADR 0128 package indexed by candidate revision. Bytes and independent digest.
    pair: Callable[[str], tuple[bytes, str] | None]
    # Local toolchain, revocation, archive, recovery rehearsal and observer readiness.
    review: Callable[[Path, str], bool]
    # Signal the foreground command and handle a supervised withdrawal without a timer.
    published: Callable[[], None]
    withdrawn: Callable[[], bool]
    # Fixed launcher must repeat operational gates under lock before maintenance.
    arm: Callable[[Path, InstallAdmission], None]


def verify_pair(pin, source, candidate, wheel_digest, schema, publisher, ops):
    need(
        pin is not None and hashlib.sha256(pin[0]).hexdigest() == pin[1],
        "missing or changed reviewed migration package",
    )
    assert pin is not None
    data = strict_object(pin[0])
    need(
        type(data["format"]) is int
        and data["format"] == 1
        and data["attended_only"] is True
        and data["base"] == source
        and data["schema_max"] == schema
        and data["synthetic_rehearsal"] is True,
        "wrong migration baseline or rehearsal",
    )
    forward = data["releases"]["candidate"]
    back = data["releases"]["rollback"]
    need(
        all(forward[k] == v for k, v in candidate.items())
        and forward["wheel_sha256"] == wheel_digest,
        "migration candidate differs from publication",
    )
    version(back["tag"])
    provenance = publisher.catalog(back["tag"], back["git_sha"], ops)
    need(
        all(back[k] == v for k, v in provenance.items())
        and back["git_sha"] not in (source, candidate["git_sha"]),
        "migration rollback differs from publication",
    )
    return back


def _baseline(installation, path, run):
    deploy._unfinished(installation, str(path))
    old = deploy.discover_installation(
        installation, run, lambda unit, root: deploy.inspect_unit(unit, root, run)
    )
    window, prior_dir, prior = deploy._accepted_window(installation)
    need(
        deploy._config_head(window, prior_dir, prior)
        == Path(installation["hub_config"]).read_bytes()
        and prior["new_runtime"]["git_sha"] == old["git_sha"],
        "unverified installed baseline",
    )
    status = deploy.window_status(installation)
    need(
        status and status["state"] == "ACCEPTED" and status["id"] == window.name,
        "installed window changed",
    )
    assert status is not None
    # The manifest reader opens database files as immutable. Check the moving
    # live database in a separate WAL-aware, read-only snapshot instead.
    with closing(
        sqlite3.connect(Path(installation["state_db"]).as_uri() + "?mode=ro", uri=True)
    ) as db:
        db.execute("BEGIN")
        schema = db.execute("PRAGMA user_version").fetchone()[0]
        need(
            db.execute("PRAGMA integrity_check").fetchone() == ("ok",),
            "active database integrity check failed",
        )
    manifest = deploy._json_command(
        run,
        [
            deploy._runtime_cli(old),
            "release-manifest",
            "verify",
            status["manifest"],
        ],
    )
    wheel = Path(prior["new_wheel"])
    need(
        manifest["ok"] is True
        and manifest["target_schema_version"] == schema
        and manifest["active_artifact"]["git_sha"] == old["git_sha"]
        and manifest["configuration"]["path"] == installation["hub_config"]
        and manifest["active_artifact"]["path"] == str(wheel)
        and manifest["active_artifact"]["sha256"] == prior["new_wheel_sha256"]
        and deploy._asset_catalog_digest(wheel.parent) == prior["asset_catalogs"]["new"],
        "installed rollback artifact unverified",
    )
    return old, wheel, schema, status["id"]


def stage_latest(installation, path, host, publisher, tag, revision, run):
    with deploy._lock(installation):
        baseline = _baseline(installation, path, run)
    old, previous, schema, _ = baseline
    need(
        version("v" + old["package_version"]) < version(tag)
        and publisher.on_branch(old["git_sha"], revision),
        "latest stable tag is not a forward release",
    )
    ops = Path(installation["ops_dir"])
    published = publisher.catalog(tag, revision, ops)
    info, wheel = verified_assets(installation, published, run)
    back = None
    rollback = previous
    if info["schema_max"] != schema:
        need(info["schema_max"] > schema, "candidate would downgrade state")
        back = verify_pair(
            host.pair(revision),
            old["git_sha"],
            published,
            deploy._wheel_digest(info, wheel),
            info["schema_max"],
            publisher,
            ops,
        )
        target, rollback = verified_assets(installation, back, run)
        need(
            deploy._wheel_digest(target, rollback) == back["wheel_sha256"],
            "rollback wheel differs from pair",
        )
    new = deploy.prepare_stage(
        installation,
        old,
        tag,
        run,
        verified_assets=(wheel.parent, previous.parent),
        rollback_release=back["tag"] if back else None,
        verified_rollback=rollback.parent if back else None,
    )
    report = run_release_dry_run(wheel, rollback, same_schema=back is None)
    need(
        report.active_release.git_sha == revision
        and report.rollback_release.git_sha == (back["git_sha"] if back else old["git_sha"])
        and report.active_release.sha256 == new["new_wheel_sha256"]
        and report.rollback_release.sha256
        == (back["wheel_sha256"] if back else new["old_wheel_sha256"])
        and report.schema_after_rollout == report.schema_after_rollback == info["schema_max"]
        and report.durable_work_preserved
        and report.manifest_verified
        and report.rollback_pointer_restored,
        "temporary rollback rehearsal failed",
    )
    with deploy._lock(installation):
        need(
            _baseline(installation, path, run) == baseline,
            "installed release changed during preparation",
        )
        directory = deploy.create_plan(installation, old, new, run)
    return directory, back


def qualify(installation, path, host, run=deploy.run_command):
    publisher = Publisher(installation["github_repo"], run)
    tag, revision = publisher.latest()
    directory, back = stage_latest(installation, path, host, publisher, tag, revision, run)
    plan = deploy.verify_saved_plan(directory)
    digest = deploy.bind_plan(plan)["sha256"]
    need(
        plan["installation"] == installation and plan["new_runtime"]["git_sha"] == revision,
        "wrong installation or prepared target",
    )
    need(
        host.review(directory, digest) is True,
        "local recovery rehearsal or installation gates refused",
    )
    need(publisher.latest() == (tag, revision), "newest release changed during preparation")
    now = int(time.time())
    offer = InstallOffer(tag, plan["old_runtime"]["git_sha"], revision, digest, now)
    pair = (
        MigrationPair(digest, back["git_sha"], back["wheel_sha256"], back["catalog_sha256"])
        if back
        else None
    )
    return directory, offer, pair


def recheck_latest(installation, offer: InstallOffer) -> None:
    publisher = Publisher(installation["github_repo"], deploy.run_command)
    need(
        publisher.latest() == (offer.tag, offer.target_sha),
        "newest release changed while awaiting the owner",
    )


def prepare(installation_file: Path, host: Host) -> bool:
    """One synchronous call in the independent supervisor. Never call from a worker."""
    installation = deploy.load_installation(installation_file)
    config = load_controller_config(Path(installation["hub_config"]))
    bot = config.hub_bot
    need(
        bot is not None and config.state_path == Path(installation["state_db"]),
        "wrong Hub installation",
    )
    assert bot
    token = read_telegram_token(bot.token_file, "hub")
    need(token.partition(":")[0] == str(bot.telegram_user_id), "wrong configured bot token")
    api = TelegramBotApi(token)

    def check_configuration():
        need(
            load_controller_config(Path(installation["hub_config"])) == config
            and deploy.load_installation(installation_file) == installation,
            "installation configuration changed",
        )

    def bound_qualification():
        result = qualify(installation, installation_file, host)
        check_configuration()
        return result

    def recheck(offer: InstallOffer) -> None:
        recheck_latest(installation, offer)
        check_configuration()

    return prepare_and_listen(
        config,
        api,
        qualify=bound_qualification,
        identify=host.identify,
        arm=host.arm,
        recheck=recheck,
        published=host.published,
        withdrawn=host.withdrawn,
    )

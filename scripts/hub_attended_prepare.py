"""The one preparation entry for a separately installed, pinned supervisor.

Only its reviewed launcher supplies Host. No dynamic imports, CLI-selected
commands, Telegram input, credentials or plan files are accepted from the agent.
"""

from __future__ import annotations

import hashlib
import os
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
class EmbeddedClaude:
    """Host-owned, publisher-verified proposal for one exact release edge."""

    source: str
    target: str
    before_sha256: str
    proposal: Path
    after_sha256: str

    def select(self, installation, path, old, revision):
        before, after = deploy._private_bytes(path), deploy._private_bytes(self.proposal)
        need(
            self.source == old["git_sha"]
            and self.target == revision
            and hashlib.sha256(before).hexdigest() == self.before_sha256
            and hashlib.sha256(after).hexdigest() == self.after_sha256
            and strict_object(before) == installation == deploy.load_installation(path)
            and self.proposal != path,
            "wrong Claude release edge or descriptor",
        )
        candidate = deploy.load_installation(self.proposal)
        need(strict_object(after) == candidate, "Claude proposal changed")
        deploy.check_embedded_change(installation, candidate)
        permissions = strict_object(Path(old["claude_config"]).read_bytes())[
            "claude_file_permissions"
        ]
        need(
            deploy._host_permissions(permissions)
            and old["claude_executable"] == str(Path(old["root"]) / "bin/claude"),
            "expected embedded host Claude",
        )
        deploy.check_embedded_bytes(installation, old)
        deploy.check_embedded_bytes(candidate)
        return candidate, (path, before, after)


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
    # Only a reviewed host may attest reconciled, effect-free refusals. It
    # rechecks the evidence in review and again under the maintenance lock.
    refused_plans: tuple[str, ...] = ()
    embedded_claude: EmbeddedClaude | None = None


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


def _terminal(window, expected):
    journal = window / "journal.jsonl"
    rows = deploy._journal_rows(journal)
    need(
        deploy._private_bytes(journal).endswith(b"\n")
        and rows[-1]["phase"] == expected
        and [r["phase"] for r in rows if r["phase"] in deploy.WINDOW_DONE] == [expected]
        and not deploy._amendments(window),
        "ambiguous worker return",
    )
    return rows


def _returned_release(installation, path, latest):
    """Read an adjacent, spent predecessor only for a forward attended release."""
    ops = Path(installation["ops_dir"])
    windows = sorted(ops.glob("window-*"))
    need(len(windows) >= 2 and windows[-1].name == latest, "worker predecessor missing")
    source, returned = windows[-2:]
    rows = _terminal(returned, "ROLLED_BACK")
    need(any(r["phase"] == "rollback_started" for r in rows), "missing worker rollback")
    history = _terminal(source, "ACCEPTED")
    meta = strict_object(deploy._private_bytes(returned / "metadata.json"))
    old = strict_object(deploy._private_bytes(source / "metadata.json"))
    directory = Path(old["plan_dir"])
    plan = deploy.verify_saved_plan(directory, check_live=False)
    attempted = deploy.verify_saved_plan(Path(meta["plan_dir"]), check_live=False)
    digest = deploy.bind_plan(plan)["sha256"]
    target = deploy.bind_plan(attempted)["sha256"]
    # Only the larger side of the pair points at the smaller plan. The
    # reservation below must still bind the actual direction of travel.
    paired = ("worker_window" not in plan and attempted.get("worker_window") == digest) or (
        "worker_window" not in attempted and plan.get("worker_window") == target
    )
    need(
        paired
        and plan["installation"] == installation
        and digest == old["plan_sha256"]
        and meta["plan_sha256"] == target
        and meta.get("worker_source")
        == dict(
            id=source.name,
            installation=installation,
            plan=digest,
            descriptor=hashlib.sha256(deploy._private_bytes(path)).hexdigest(),
        ),
        "worker return does not bind the installed release",
    )
    manifest = source / deploy.MANIFEST
    sha = hashlib.sha256(deploy._private_bytes(manifest)).hexdigest()
    evidence = ops / "worker-handoffs"
    seed = strict_object(deploy._private_bytes(evidence / (source.name + ".start")))
    need(
        [r["sha256"] for r in history if r["phase"] == "manifest_bound"] == [sha]
        and seed.get("source")
        == dict(
            window=source.name,
            git_sha=plan["new_runtime"]["git_sha"],
            manifest_path=str(manifest),
            manifest_sha256=sha,
        )
        and seed.get("from_plan") == digest
        and seed.get("to_plan") == meta["plan_sha256"]
        and all(deploy._HEX.fullmatch(seed.get(k, "")) for k in ("archive", "receipts")),
        "worker reservation changed",
    )
    need(
        not any(
            os.path.lexists(evidence / (latest + suffix))
            for suffix in (".intent", ".dispatch", ".confirmed")
        ),
        "worker handoff possible",
    )
    for record in (ops / deploy.ARCHIVE_GATE_DIR).glob("dispatch-*.json"):
        sent = strict_object(deploy._private_bytes(record))["observation"]
        need(sent["manifest_path"] != str(returned / deploy.MANIFEST), "worker dispatch recorded")
    deploy._check_accepted_inventory(plan)
    return source, directory, plan, manifest, latest


def install_source(installation, path):
    """Return the installed release and the actual latest fence. Never reaccept a window."""
    deploy._unfinished(installation, str(path))
    need(deploy.load_installation(path) == installation, "installation changed")
    status = deploy.window_status(installation)
    need(status is not None, "missing installation window")
    assert status is not None
    if status["state"] == "ROLLED_BACK" and status["rollback_target"] == "worker_source":
        result = _returned_release(installation, path, status["id"])
    else:
        window, directory, prior = deploy._accepted_window(installation)
        need(status["id"] == window.name and "manifest" in status, "installed window changed")
        result = window, directory, prior, Path(status["manifest"]), status["id"]
    window, directory, prior, _, _ = result
    need(
        deploy._config_head(window, directory, prior)
        == deploy._private_bytes(Path(installation["hub_config"]))
        and deploy.last_window(installation) == {"id": status["id"], "state": status["state"]},
        "installed configuration or window changed",
    )
    return result


def install_identity(installation, path):
    """The host checks this identity against the archive before a forward install."""
    window, _, plan, manifest, _ = install_source(installation, path)
    return dict(
        window=window.name,
        git_sha=plan["new_runtime"]["git_sha"],
        manifest_path=str(manifest),
        manifest_sha256=hashlib.sha256(deploy._private_bytes(manifest)).hexdigest(),
    )


def _baseline(installation, path, run):
    _, _, prior, manifest_path, latest = install_source(installation, path)
    old = deploy.discover_installation(
        installation, run, lambda unit, root: deploy.inspect_unit(unit, root, run)
    )
    need(prior["new_runtime"]["git_sha"] == old["git_sha"], "unverified installed baseline")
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
            str(manifest_path),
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
    return old, wheel, schema, latest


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
    target, descriptor = installation, None
    if host.embedded_claude is not None:
        need(info["schema_max"] == schema, "Claude replacement requires the same schema")
        target, descriptor = host.embedded_claude.select(installation, path, old, revision)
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
        reserve, rollback = verified_assets(installation, back, run)
        need(
            deploy._wheel_digest(reserve, rollback) == back["wheel_sha256"],
            "rollback wheel differs from pair",
        )
    new = deploy.prepare_stage(
        target,
        old,
        tag,
        run,
        verified_assets=(wheel.parent, previous.parent),
        rollback_release=back["tag"] if back else None,
        verified_rollback=rollback.parent if back else None,
    )
    if descriptor:
        deploy.check_embedded_bytes(target, new)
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
        directory = deploy.create_plan(
            target, old, new, run, refused_plans=host.refused_plans, descriptor=descriptor
        )
    return directory, back


def qualify(installation, path, host, run=deploy.run_command):
    publisher = Publisher(installation["github_repo"], run)
    tag, revision = publisher.latest()
    directory, back = stage_latest(installation, path, host, publisher, tag, revision, run)
    plan = deploy.verify_saved_plan(directory)
    digest = deploy.bind_plan(plan)["sha256"]
    need(
        deploy.source_installation(plan) == installation
        and plan["new_runtime"]["git_sha"] == revision,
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

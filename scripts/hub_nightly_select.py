#!/usr/bin/env python3
"""Prepare a dated selection for the external backup runner. Never switch services."""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from hermes_codex_router import nightly_compatibility as compatibility
from hermes_codex_router import nightly_selection as selection
from hermes_codex_router.nightly_publisher import Publisher, version
from hermes_codex_router.release_dry_run import report_dict, run_release_dry_run

spec = importlib.util.spec_from_file_location(
    "hub_deploy_ticket", Path(__file__).with_name("hub_deploy_ticket.py")
)
assert spec is not None and spec.loader is not None
ticket = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ticket)
deploy = ticket.deploy


def verified_assets(installation, provenance, run):
    tag = provenance["tag"]
    scratch = Path(installation["ops_dir"])
    catalog = provenance["catalog_sha256"]
    final = scratch / ("night-assets-" + catalog)
    if not final.exists():
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            path = Path(tmp) / "assets"
            path.mkdir(mode=0o700)
            run(
                [
                    "gh",
                    "release",
                    "download",
                    tag,
                    "--repo",
                    "github.com/" + installation["github_repo"],
                    "--dir",
                    str(path),
                ]
            )
            deploy.need(
                deploy._asset_catalog_digest(path) == catalog,
                "download differs from published catalog",
            )
            deploy.verify_assets(path, tag)
            path.rename(final)
            deploy._sync_dir(scratch)
    deploy.need(
        final.resolve(strict=True) == final and deploy._asset_catalog_digest(final) == catalog,
        "cached catalog changed",
    )
    info, wheel = deploy.verify_assets(final, tag)
    deploy.need(
        info["git_sha"] == provenance["git_sha"], "release wheel differs from publishing commit"
    )
    return info, wheel


def recovery_checkout(repo, revision, scratch, run):
    checkout = scratch / ("recovery-source-" + revision)
    remote = "https://github.com/" + repo + ".git"
    if not checkout.exists():
        with tempfile.TemporaryDirectory(dir=scratch) as temp:
            path = Path(temp) / "repo"
            run(["git", "init", "--quiet", str(path)])
            run(["git", "-C", str(path), "remote", "add", "origin", remote])
            run(["git", "-C", str(path), "fetch", "--depth=1", "--no-tags", "origin", revision])
            run(["git", "-C", str(path), "checkout", "--detach", revision])
            path.rename(checkout)
    deploy.need(
        checkout.resolve(strict=True) == checkout
        and run(["git", "-C", str(checkout), "remote", "get-url", "origin"]).stdout.strip()
        == remote
        and run(["git", "-C", str(checkout), "rev-parse", "HEAD"]).stdout.strip() == revision
        and not run(["git", "-C", str(checkout), "status", "--porcelain", "--ignored"]).stdout,
        "unverified recovery checkout",
    )
    return checkout


def prepare(config, kit, run=deploy.run_command):
    installation = deploy.load_installation(Path(config["installation"]))
    deploy.need(not deploy.store_mode(installation), "Claude store workflow needs attendance")
    ops = Path(installation["ops_dir"])
    with deploy._lock(installation):
        deploy._unfinished(installation, config["installation"])
        old = deploy.discover_installation(
            installation, run, lambda unit, root: deploy.inspect_unit(unit, root, run)
        )
    publisher = Publisher(installation["github_repo"], run)
    tag, revision = publisher.latest()
    previous_tag = "v" + old["package_version"]
    if previous_tag == tag and old["git_sha"] == revision:
        return {"state": "skip", "reason": "already_installed"}
    deploy.need(
        version(previous_tag) < version(tag) and publisher.on_branch(old["git_sha"], revision),
        "not a descendant of installed release",
    )
    provenance = publisher.catalog(tag, revision, ops)
    new_info, wheel = verified_assets(installation, provenance, run)
    status = deploy.window_status(installation)
    deploy.need(
        status and status["state"] == "ACCEPTED" and "manifest" in status,
        "accepted baseline missing",
    )
    manifest = deploy._json_command(
        run,
        [
            deploy._runtime_cli(old),
            "release-manifest",
            "verify",
            status["manifest"],
            "--state",
            installation["state_db"],
        ],
    )
    deploy.need(manifest["ok"] is True, "installed manifest unverified")
    old_wheel = Path(manifest["active_artifact"]["path"])
    prior, verified = deploy.verify_assets(old_wheel.parent, previous_tag)
    deploy.need(
        verified == old_wheel
        and prior["git_sha"] == old["git_sha"]
        and ticket.file_ref(old_wheel)["sha256"] == manifest["active_artifact"]["sha256"],
        "rollback wheel unverified",
    )
    metadata = json.loads(deploy._private_bytes(ops / status["id"] / "metadata.json"))
    installed_plan = deploy.verify_saved_plan(Path(metadata["plan_dir"]), check_live=False)
    deploy.need(
        ticket.digest(installed_plan) == metadata["plan_sha256"]
        and installed_plan["new_runtime"]["git_sha"] == old["git_sha"]
        and installed_plan["asset_catalogs"]["new"]
        == deploy._asset_catalog_digest(old_wheel.parent),
        "installed asset catalog unverified",
    )
    schema = deploy._live_schema(installation)
    compatibility.transition(prior, new_info, schema)
    ticket.check_capsule(
        Path(config["capsules"]), old["git_sha"], old["package_version"], schema, run
    )
    rehearsal = report_dict(run_release_dry_run(wheel, old_wheel, same_schema=True))
    checkout = recovery_checkout(installation["github_repo"], revision, ops, run)
    with deploy._lock(installation):
        deploy._unfinished(installation, config["installation"])
        installed = deploy.discover_installation(
            installation, run, lambda unit, root: deploy.inspect_unit(unit, root, run)
        )
        deploy.need(
            installed == old and deploy.window_status(installation) == status,
            "installed baseline changed during preparation",
        )
        new = deploy.prepare_stage(
            installation, old, tag, run, verified_assets=(wheel.parent, old_wheel.parent)
        )
        evidence = {
            "publisher": provenance,
            "rehearsal": rehearsal,
            "toolchain_sha256": kit,
            "capsules": config["capsules"],
            "recovery_source": str(checkout),
        }
        plan = deploy.create_plan(installation, old, new, run, nightly=True, unattended=evidence)
        saved = deploy.verify_saved_plan(plan)
        ticket.publish_capsule(saved, plan / "capsules", run)
        digest = ticket.digest(saved)
        proof = ticket.project(installation, plan, digest, run)
        deploy.need(
            publisher.latest() == (tag, revision), "newest stable tag changed during preparation"
        )
        return {
            "state": "ready",
            "reason": "qualified",
            "tag": tag,
            "git_sha": revision,
            "plan_dir": str(plan),
            "plan_sha256": digest,
            "ticket_sha256": proof["sha256"],
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args(argv)
    config, _ = ticket.private_json(args.config, 16 * 1024)
    deploy.need(
        set(config)
        == {"installation", "selection", "toolchain_sha256", "timezone", "capsules", "pause_file"},
        "invalid selector config",
    )
    for key in ("installation", "selection", "capsules", "pause_file"):
        path = Path(config[key])
        deploy.need(path.is_absolute() and path.resolve() == path, "noncanonical selector path")
    kit = config["toolchain_sha256"]
    path = Path(config["selection"])
    zone = ZoneInfo(config["timezone"])
    record = selection.for_evening(datetime.now(UTC), zone, kit)
    with selection.lock(path.with_name(path.name + ".prepare.lock")):
        selection.publish(path, record)
        try:
            selection.verify_kit(__file__, "hub_nightly_select.py", kit)
            pause = Path(config["pause_file"])
            decision = (
                {"state": "skip", "reason": "paused"}
                if pause.exists() or pause.is_symlink()
                else prepare(config, kit)
            )
            finish = selection.for_evening(datetime.now(UTC), zone, kit)
            deploy.need(
                finish["night_date"] == record["night_date"], "evening preparation cutoff passed"
            )
        except (
            ValueError,
            RuntimeError,
            OSError,
            subprocess.SubprocessError,
            KeyError,
            TypeError,
        ) as exc:
            selection.publish(path, record | {"reason": "needs_attended_install"})
            # Subprocess exceptions can include paths or arguments. Keep those out of the report.
            detail = (
                str(exc)
                if isinstance(exc, deploy.Refused) or type(exc) is ValueError
                else type(exc).__name__
            )
            print(
                json.dumps(
                    {"state": "skip", "reason": "needs_attended_install", "detail": detail[:240]}
                )
            )
            return 1
        selection.publish(path, record | decision)
        print(
            json.dumps(
                {k: decision[k] for k in ("state", "reason", "tag", "git_sha") if k in decision}
            )
        )
        return 0


if __name__ == "__main__":
    sys.exit(main())

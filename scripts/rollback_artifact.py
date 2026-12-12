#!/usr/bin/env python3
"""Generate or check a rollback-only patch; package two published releases for attended use."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from hermes_codex_router.deployment_manifest import inspect_wheel  # noqa: E402
from hermes_codex_router.nightly_publisher import Publisher  # noqa: E402
from hermes_codex_router.release_dry_run import run_release_dry_run  # noqa: E402
from scripts import rollback_source as source  # noqa: E402
from scripts.hub_deploy import _atomic_file, _sync_dir, _sync_output, run_command  # noqa: E402
from scripts.hub_nightly_select import verified_assets  # noqa: E402
from scripts.rollback_source import require  # noqa: E402


def unique(pairs):
    require(len(dict(pairs)) == len(pairs), "duplicate review field")
    return dict(pairs)


def verify_wheel(plan, revision, release, wheel, active):
    descriptor = inspect_wheel(wheel)
    require(
        descriptor.git_sha == revision
        and descriptor.package_version == release
        and descriptor.schema_max == plan.target
        and descriptor.explicit_artifact_loss_declaration is active,
        "wheel identity, schema or rollback role mismatch",
    )
    with zipfile.ZipFile(wheel) as archive:
        for name in (
            plan.module,
            source.REGISTRY,
            source.COMPAT,
            *source.INVENTORY_DEPS,
            source.INVENTORY,
        ):
            member = name.removeprefix("src/")
            require(
                archive.namelist().count(member) == 1
                and archive.read(member) == source.read(plan.root, revision, name).encode(),
                "wheel differs from pinned source",
            )
    return descriptor.sha256


def package(plan, rollback, repo, output):
    plan.check(rollback)
    require(re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", repo), "invalid publisher")
    candidate = source.version(plan.root, plan.candidate)
    require(
        source.semver(candidate) > source.semver(plan.release),
        "expected a distinct newer install release",
    )
    roles = {"rollback": (rollback, plan.release), "candidate": (plan.candidate, candidate)}
    tags = {
        role: source.check_tag(plan.root, rev, release) for role, (rev, release) in roles.items()
    }
    require(not output.exists() and not output.is_symlink(), "output already exists")
    output = output.absolute()
    publisher = Publisher(repo, run_command)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        scratch = Path(temp).resolve()
        installation = {"github_repo": repo, "ops_dir": str(scratch)}
        evidence = {}
        wheels = {}
        for role, (revision, release) in roles.items():
            provenance = publisher.catalog(tags[role], revision, scratch)
            info, wheel = verified_assets(installation, provenance, run_command)
            active = role == "candidate"
            require(
                info["schema_max"] == plan.target
                and info["explicit_artifact_loss_declaration"] is active,
                "release role mismatch",
            )
            digest = verify_wheel(plan, revision, release, wheel, active)
            wheels[role] = wheel
            evidence[role] = {**provenance, "wheel_sha256": digest, "directory": wheel.parent.name}
        report = run_release_dry_run(wheels["candidate"], wheels["rollback"])
        require(
            report.durable_work_preserved
            and report.rollback_pointer_restored
            and report.manifest_verified
            and report.schema_after_rollout == report.schema_after_rollback == plan.target,
            "pair rehearsal failed",
        )
        review = plan.after[f"tests/rollback_reviews/schema{plan.target}.json"].encode()
        receipt = {
            "format": 1,
            "attended_only": True,
            "base": plan.base,
            "schema_max": plan.target,
            "review_sha256": hashlib.sha256(review).hexdigest(),
            "migration_sha256": hashlib.sha256(plan.after[plan.module].encode()).hexdigest(),
            "releases": evidence,
            "synthetic_rehearsal": True,
        }
        # Publish only complete packages. Reserve the destination exclusively; the receipt is last.
        output.mkdir(mode=0o700)
        for role in roles:
            folder = wheels[role].parent
            for asset in folder.iterdir():
                require(asset.is_file() and not asset.is_symlink(), "unsafe package member")
                _sync_output(asset)
            folder.rename(output / folder.name)
        _sync_dir(output)
        _sync_dir(output.parent)
        _atomic_file(
            output / "pair.json",
            (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode(),
            0o600,
        )
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    for action in ("generate", "check", "package"):
        command = subs.add_parser(action)
        command.add_argument("--review", type=Path, required=True)
        command.add_argument("--candidate", required=True, help="full Git commit SHA")
        if action != "generate":
            command.add_argument("--rollback", required=True, help="full Git commit SHA")
        if action == "package":
            command.add_argument("--repo", required=True, help="trusted GitHub owner/repository")
            command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        review = json.loads(args.review.read_bytes(), object_pairs_hook=unique)
        plan = source.generate(Path.cwd(), args.candidate, review)
        if args.action == "generate":
            sys.stdout.buffer.write(plan.patch().encode())
        elif args.action == "check":
            plan.check(args.rollback)
            print(json.dumps({"exact_tree": args.rollback, "schema_max": plan.target}))
        else:
            print(json.dumps(package(plan, args.rollback, args.repo, args.output)))
    except (
        ValueError,
        RuntimeError,
        KeyError,
        TypeError,
        OSError,
        SyntaxError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
    ) as exc:
        parser.exit(
            1,
            f"Rollback preparation refused: {exc if type(exc) is ValueError else type(exc).__name__}\n",
        )


if __name__ == "__main__":
    main()

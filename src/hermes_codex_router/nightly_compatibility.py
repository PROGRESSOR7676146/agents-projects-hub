"""The reviewed release class shared by the publisher and a qualified kit."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import _build_info
from .nightly_publisher import require, version
from .nightly_selection import HEX

CONTRACT = {
    "format",
    "storage",
    "claude_store",
    "configuration_semantics",
    "credentials",
    "feature_defaults",
    "service_commands",
}
KIT_INFO = "qualified-release-info.json"


def checked_profile(profile):
    require(
        isinstance(profile, dict)
        and set(profile) == CONTRACT | {"source_sha256"}
        and profile["format"] == 1
        and all(type(profile[k]) is int and profile[k] > 0 for k in CONTRACT)
        and isinstance(profile["source_sha256"], str)
        and HEX.fullmatch(profile["source_sha256"]),
        "missing reviewed compatibility contract",
    )
    return {key: profile[key] for key in CONTRACT}


def release_class(release):
    epochs = checked_profile(release.get("nightly_compatibility"))
    locks = [a["sha256"] for a in release["artifacts"] if a["name"] == "requirements-release.lock"]
    require(len(locks) == 1 and HEX.fullmatch(locks[0]), "missing runtime dependency lock")
    unit_digest = release.get("nightly_units_sha256")
    require(
        isinstance(unit_digest, str) and HEX.fullmatch(unit_digest), "missing service inventory"
    )
    require(
        type(release.get("schema_min")) is int
        and type(release.get("schema_max")) is int
        and 0 < release["schema_min"] <= release["schema_max"]
        and type(release.get("explicit_artifact_loss_declaration")) is bool,
        "missing schema contract",
    )
    return (
        epochs,
        release["schema_min"],
        release["schema_max"],
        release["explicit_artifact_loss_declaration"],
        unit_digest,
        locks[0],
    )


def qualified_release():
    """Installed by the one-time kit build; the verified tree pin covers these bytes."""
    file = Path(sys.prefix).parent / "ops" / KIT_INFO
    require(file.is_file() and not file.is_symlink(), "qualified kit release metadata missing")
    info = json.loads(file.read_bytes())
    require(
        _build_info.CLEAN_TREE is True
        and info.get("clean_tree") is True
        and info.get("git_sha") == _build_info.GIT_SHA
        and info.get("package_version") == _build_info.PACKAGE_VERSION,
        "qualified kit metadata differs from its interpreter package",
    )
    return info


def transition(previous, candidate, schema, *, kit=None):
    previous_class = release_class(previous)
    require(
        previous_class == release_class(candidate),
        "incompatible storage, configuration, services or dependencies",
    )
    require(
        previous_class == release_class(qualified_release() if kit is None else kit),
        "transition requires a newly qualified toolchain",
    )
    require(
        type(schema) is int and schema == candidate["schema_max"],
        "schema migration needs attendance",
    )
    require(
        version("v" + previous["package_version"]) < version("v" + candidate["package_version"]),
        "not a forward release",
    )

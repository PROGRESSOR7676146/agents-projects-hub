"""Exact transition evidence for the unattended planner and ticket readback."""

from __future__ import annotations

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


def transition(previous, candidate, schema):
    profiles = [release.get("nightly_compatibility") for release in (previous, candidate)]
    for profile in profiles:
        require(
            isinstance(profile, dict)
            and set(profile) == CONTRACT
            and profile["format"] == 1
            and all(type(n) is int and n > 0 for n in profile.values()),
            "unknown compatibility contract",
        )
    require(profiles[0] == profiles[1], "incompatible storage, configuration or service contract")
    for key in (
        "schema_min",
        "schema_max",
        "explicit_artifact_loss_declaration",
        "nightly_units_sha256",
    ):
        require(
            key in previous and key in candidate and previous[key] == candidate[key],
            "changed release contract: " + key,
        )
    require(
        type(schema) is int and schema == candidate["schema_max"],
        "schema migration needs attendance",
    )
    require(
        isinstance(candidate["nightly_units_sha256"], str)
        and HEX.fullmatch(candidate["nightly_units_sha256"]),
        "missing service inventory",
    )
    require(
        version("v" + previous["package_version"]) < version("v" + candidate["package_version"]),
        "not a forward release",
    )
    # The unattended class also excludes changes to the Python runtime dependencies.
    for release in (previous, candidate):
        locks = [
            a["sha256"] for a in release["artifacts"] if a["name"] == "requirements-release.lock"
        ]
        require(len(locks) == 1 and HEX.fullmatch(locks[0]), "missing runtime lock")
    old = {a["name"]: a["sha256"] for a in previous["artifacts"]}
    new = {a["name"]: a["sha256"] for a in candidate["artifacts"]}
    require(
        old["requirements-release.lock"] == new["requirements-release.lock"],
        "changed runtime dependencies",
    )

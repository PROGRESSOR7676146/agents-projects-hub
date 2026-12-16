"""One connection in the independent, supervised attended installer (ADR 0135).

No CLI: the qualified installation owns the listener, controller pin and fixed
arm routine. Never accept any of those, or a saved admission, as a message.
"""

from __future__ import annotations

import hashlib
import socket
import time
from collections.abc import Callable
from pathlib import Path

from hermes_codex_router.attended_install import InstallAdmission, InstallOffer, receive_install
from hermes_codex_router.hub_config import HubConfig
from hermes_codex_router.unix_listener_custody import ProcessIdentity, process_identity
from scripts import hub_deploy as deploy


def check_plan(directory: Path, offer: InstallOffer, state: Path, config: Path) -> None:
    """Recheck the independently pinned ordinary plan, not just a matching patch number."""
    plan = deploy.verify_saved_plan(directory)
    deploy.need(
        offer.valid(int(time.time())) and deploy.bind_plan(plan)["sha256"] == offer.plan_sha256,
        "expired or different attended plan",
    )
    deploy.need(
        plan["state_schema"] == plan["state_schema_before"]
        and "unattended" not in plan
        and plan["installation"]["state_db"] == str(state)
        and plan["installation"]["hub_config"] == str(config)
        and plan["old_runtime"]["git_sha"] == offer.source_sha
        and plan["new_runtime"]["git_sha"] == offer.target_sha,
        "wrong installation or transition",
    )
    wheel = Path(plan["new_wheel"])
    deploy.need(
        wheel.name == f"agents_projects_hub-{offer.tag[1:]}-py3-none-any.whl",
        "unexpected release tag",
    )
    deploy.need(
        deploy._asset_catalog_digest(wheel.parent) == plan["asset_catalogs"]["new"],
        "asset catalog changed",
    )
    info, verified = deploy.verify_assets(wheel.parent, offer.tag)
    deploy.need(
        verified == wheel
        and info["git_sha"] == offer.target_sha
        and info["schema_max"] == plan["state_schema"]
        and hashlib.sha256(wheel.read_bytes()).hexdigest() == plan["new_wheel_sha256"],
        "unexpected release assets",
    )


def dispatch_prepared(
    connection: socket.socket,
    *,
    config: HubConfig,
    controller: ProcessIdentity,
    directory: Path,
    offer: InstallOffer,
    arm: Callable[[Path, InstallAdmission], None],
) -> bool:
    """Consume a single live owner request. The host handles refusals and unknown outcomes.

    Call from outside the restart set. A True return means *submitted*, not installed.
    A failure after entering arm may have effects: propagate it and never re-arm.
    """
    deploy.need(config.source_path is not None, "missing installed configuration")
    assert config.source_path is not None
    check_plan(directory, offer, config.state_path, config.source_path)
    admission = receive_install(connection, config, controller, offer)
    if admission is None:
        return False
    check_plan(directory, offer, config.state_path, config.source_path)
    deploy.need(
        process_identity(controller.pid) == controller, "Controller changed before submission"
    )
    arm(directory, admission)
    return True

"""One connection in the independent, supervised attended installer (ADR 0135).

No CLI: the qualified installation owns the listener, controller pin and fixed
arm routine. Never accept any of those, or a saved admission, as a message.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hermes_codex_router.attended_install import (
    InstallAdmission,
    endpoint,
    private_directory,
    receive_install,
)
from hermes_codex_router.hub_config import HubConfig
from hermes_codex_router.install_card import InstallOffer as InstallOffer
from hermes_codex_router.install_card import LiveCard
from hermes_codex_router.unix_listener_custody import ProcessIdentity, process_identity
from scripts import hub_deploy as deploy
from scripts.hub_install_request import current_request, publish


@dataclass(frozen=True)
class MigrationPair:
    plan_sha256: str
    rollback_sha: str
    wheel_sha256: str
    catalog_sha256: str


def _transition(plan: dict[str, Any], offer: InstallOffer, pair: MigrationPair | None) -> None:
    before, after = plan["state_schema_before"], plan["state_schema"]
    if before == after:
        deploy.need(
            pair is None and not any(k.startswith("rollback_") for k in plan),
            "unexpected migration rollback",
        )
        return
    deploy.need(
        after > before and pair is not None and pair.plan_sha256 == offer.plan_sha256,
        "missing qualified migration pair",
    )
    assert pair
    rollback = plan["rollback_runtime"]
    wheel = Path(plan["rollback_wheel"])
    info, verified = deploy.verify_assets(wheel.parent, rollback["tag"])
    deploy.need(
        verified == wheel
        and info["git_sha"] == rollback["git_sha"] == pair.rollback_sha
        and pair.rollback_sha not in (offer.source_sha, offer.target_sha)
        and info["schema_max"] == after
        and deploy._asset_catalog_digest(wheel.parent) == pair.catalog_sha256
        and deploy._wheel_digest(info, wheel) == plan["rollback_wheel_sha256"] == pair.wheel_sha256,
        "migration rollback changed",
    )


def check_plan(
    directory: Path,
    offer: InstallOffer,
    state: Path,
    config: Path,
    *,
    pair: MigrationPair | None = None,
) -> None:
    """Recheck installation, release and transition against the prepared offer."""
    plan = deploy.verify_saved_plan(directory)
    deploy.need(
        offer.valid(int(time.time())) and deploy.bind_plan(plan)["sha256"] == offer.plan_sha256,
        "invalid or different attended plan",
    )
    deploy.need(
        "service_inputs" not in plan
        and "unattended" not in plan
        and plan["installation"]["state_db"] == str(state)
        and plan["installation"]["hub_config"] == str(config)
        and plan["old_runtime"]["git_sha"] == offer.source_sha
        and plan["new_runtime"]["git_sha"] == offer.target_sha,
        "wrong installation or transition",
    )
    _transition(plan, offer, pair)
    old = Path(plan["old_wheel"])
    deploy.need(
        deploy._asset_catalog_digest(old.parent) == plan["asset_catalogs"]["old"]
        and hashlib.sha256(old.read_bytes()).hexdigest() == plan["old_wheel_sha256"],
        "installed release or rollback changed",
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
    live: LiveCard,
    pair: MigrationPair | None = None,
    arm: Callable[[Path, InstallAdmission], None],
    recheck: Callable[[InstallOffer], None],
    withdrawn: Callable[[], bool],
) -> bool:
    """Consume a single live owner request. The host handles refusals and unknown outcomes.

    Call from outside the restart set. A True return means *submitted*, not installed.
    A failure after entering arm may have effects: propagate it and never re-arm.
    """
    deploy.need(config.source_path is not None, "missing installed configuration")
    assert config.source_path is not None
    try:
        # The Controller connected for a press. Bound machine work including Linux suspend.
        deadline = time.clock_gettime(time.CLOCK_BOOTTIME) + 90
        offer = live.offer
        check_plan(directory, offer, config.state_path, config.source_path, pair=pair)
        admission = receive_install(connection, config, controller, live)
        if admission is None:
            return False
        deploy.need(not withdrawn(), "installation withdrawn after admission")
        recheck(offer)
        check_plan(directory, offer, config.state_path, config.source_path, pair=pair)
        deploy.need(
            not withdrawn() and live.current() and process_identity(controller.pid) == controller,
            "installation withdrawn or Controller changed before submission",
        )
        deploy.need(time.clock_gettime(time.CLOCK_BOOTTIME) < deadline, "stalled submission")
    except deploy.Refused:
        raise
    except Exception as exc:
        raise deploy.Refused("attended installation check failed before submission") from exc
    # Never classify a launcher exception as a pre-submission refusal.
    arm(directory, admission)
    return True


def prepare_and_listen(
    config: HubConfig,
    api: Any,
    *,
    qualify: Callable[[], tuple[Path, InstallOffer, MigrationPair | None]],
    identify: Callable[[], ProcessIdentity],
    arm: Callable[[Path, InstallAdmission], None],
    recheck: Callable[[InstallOffer], None],
    withdrawn: Callable[[], bool],
    published: Callable[[], None],
) -> bool:
    """Single supervised entry outside the restart set. The host supplies fixed hooks."""
    path = endpoint(config.state_path)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    private_directory(path.parent)
    deploy.need(config.source_path is not None, "missing installed configuration")
    assert config.source_path
    with deploy._lock({"ops_dir": str(path.parent)}, name="prepare.lock"):
        request = current_request(config)
        controller = identify()
        directory, offer, pair = qualify()
        check_plan(directory, offer, config.state_path, config.source_path, pair=pair)
        fence = path.parent / f"plan-{offer.plan_sha256}"
        deploy.need(not os.path.lexists(fence), "plan has already been used")
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
            listener.bind(str(path))
            owned = path.lstat()
            live = None
            try:
                listener.listen(2)
                deploy.need(not withdrawn() and controller == identify(), "preparation invalidated")
                live = publish(config, api, request, offer)
                deploy.need(not withdrawn() and controller == identify(), "publication invalidated")
                published()  # Release the foreground caller. Only this supervisor waits.
                listener.settimeout(1.0)
                while not withdrawn() and live.current() and not os.path.lexists(fence):
                    if process_identity(controller.pid) != controller:
                        return False
                    try:
                        connection, _ = listener.accept()
                    except TimeoutError:
                        continue
                    with connection:
                        if dispatch_prepared(
                            connection,
                            config=config,
                            controller=controller,
                            directory=directory,
                            live=live,
                            pair=pair,
                            arm=arm,
                            recheck=recheck,
                            withdrawn=withdrawn,
                        ):
                            return True
                return False
            finally:
                # Cleanup must preserve both a submission and any uncertain arm error.
                try:
                    if os.path.lexists(path) and os.path.samestat(path.lstat(), owned):
                        path.unlink()
                except OSError:
                    logging.getLogger(__name__).warning("Attended socket cleanup failed")
                if live is not None:
                    try:
                        api.call(
                            "editMessageReplyMarkup",
                            chat_id=live.route.telegram_chat_id,
                            message_id=live.card.message_id,
                            reply_markup=json.dumps({"inline_keyboard": []}),
                        )
                    except Exception:
                        logging.getLogger(__name__).warning("Install button cleanup failed")

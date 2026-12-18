"""One live Controller connection to a separately supervised, prepared installation.

The installer supplies the qualified plan and the *independently verified* current
Controller identity, never from the request. There is no file-import or resume path.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import stat
import struct
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .hub_config import HubConfig, InstallRoute
from .install_card import InstallOffer, LiveCard, resolve_route
from .unix_listener_custody import ProcessIdentity, process_identity


@dataclass(frozen=True)
class InstallAdmission:
    route: InstallRoute
    offer: InstallOffer
    bot_id: int
    update_id: int
    message_id: int
    observed_at: int
    callback_id: str
    request_id: int
    receipt_id: int


def endpoint(state: Path) -> Path:
    return state.with_name(state.name + ".install") / "request.sock"


def private_directory(path: Path) -> None:
    info = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("unsafe install directory")


def _record(directory: Path, name: str, payload: dict[str, Any]) -> None:
    """No replace. An incomplete record burns this attempt too."""
    fd = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(_encode(payload))
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _encode(data: dict[str, Any]) -> bytes:
    return json.dumps(data, separators=(",", ":"), sort_keys=True).encode("ascii")


def send_packet(conn: socket.socket, **data: Any) -> None:
    packet = _encode(data)
    if len(packet) > 2048 or conn.send(packet) != len(packet):
        raise ValueError("install packet not sent")


def read_packet(conn: socket.socket) -> dict[str, Any]:
    packet = conn.recv(2049)
    if not packet or len(packet) > 2048:
        raise ValueError("missing or oversized install packet")
    data = json.loads(packet)
    if not isinstance(data, dict) or packet != _encode(data):
        raise ValueError("invalid install packet")
    return data


def _peer(conn: socket.socket, expected: ProcessIdentity) -> bool:
    pid, uid, _ = struct.unpack(
        "3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    )
    return (
        conn.family == socket.AF_UNIX
        and conn.type == socket.SOCK_SEQPACKET
        and uid == os.getuid()
        and pid == expected.pid
        and process_identity(pid) == expected
    )


def receive_install(
    conn: socket.socket, config: HubConfig, controller: ProcessIdentity, live: LiveCard
) -> InstallAdmission | None:
    """Called on an accepted SOCK_SEQPACKET connection. Close it on return.

    Only a live return value may enter the reviewed installer once. Disk records
    are replay fences and audit evidence, not a work queue. Refusals close the
    channel; the Controller never resubmits on disconnect.
    """
    # Bound the machine exchange only, starting after the Controller connects.
    deadline = time.monotonic() + 30
    route, offer = live.route, live.offer
    bot = config.hub_bot.telegram_user_id if config.hub_bot else None
    try:
        directory = endpoint(config.state_path).parent
        private_directory(directory)
        if (
            route != resolve_route(config, route.telegram_thread_id)
            or live.bot != bot
            or type(bot) is not int
            or bot <= 0
            or conn.getsockname() != str(endpoint(config.state_path))
            or not _peer(conn, controller)
            or not live.current()
        ):
            return None
        conn.settimeout(3)
        nonce = secrets.token_hex(16)
        hello = dict(
            nonce=nonce, offer=asdict(offer), route=asdict(route), bot=bot, card=asdict(live.card)
        )
        send_packet(conn, **hello)
        request = read_packet(conn)
        if (
            set(request) != {"nonce", "update", "message", "observed", "callback", "token"}
            or request["nonce"] != nonce
        ):
            return None
        update, message, observed = (request[k] for k in ("update", "message", "observed"))
        callback = request["callback"]
        if (
            not isinstance(callback, str)
            or not re.fullmatch("[!-~]{1,128}", callback)
            or request["token"] != live.token
            or message != live.card.message_id
        ):
            return None
        if not all(type(n) is int and 0 < n < 2**63 for n in (update, message, observed)):
            return None

        def current() -> bool:
            now = int(time.time())
            return (
                time.monotonic() < deadline
                and live.current()
                and live.card.issued_at <= observed <= now
                and _peer(conn, controller)
            )

        if not current():
            return None
        intent = {**hello, **request, "controller": asdict(controller)}
        _record(directory, f"update-{bot}-{update}", intent)
        _record(directory, f"plan-{offer.plan_sha256}", intent)
        # Two bounded Bot API calls, one for this callback and one for the notice.
        conn.settimeout(20)
        send_packet(conn, reserved=nonce)
        proof = read_packet(conn)
        receipt = proof.get("receipt")
        if (
            set(proof) != {"nonce", "receipt"}
            or proof["nonce"] != nonce
            or type(receipt) is not int
            or not message < receipt < 2**63
            or not current()
        ):
            return None
        admission = InstallAdmission(
            route, offer, bot, update, message, observed, callback, live.card.request_id, receipt
        )
        _record(directory, f"ack-{offer.plan_sha256}", asdict(admission))
        if not current():
            return None
        send_packet(conn, accepted=nonce)
        return admission
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return None

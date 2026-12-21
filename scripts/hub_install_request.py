"""Trusted destination lookup and publication for the independent installer."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass, replace
from typing import Any

from hermes_codex_router.hub_config import HubConfig, InstallRoute
from hermes_codex_router.install_card import (
    InstallCard,
    InstallOffer,
    LiveCard,
    destination,
    original,
    resolve_route,
)
from hermes_codex_router.unix_listener_custody import ProcessIdentity, process_identity
from scripts.hub_deploy import need


@dataclass(frozen=True)
class Request:
    route: InstallRoute
    message_id: int
    job_id: str
    incarnation: str
    worker: ProcessIdentity


def current_request(config: HubConfig) -> Request:
    """One read-only snapshot. Never use the caller's job, environment or chat hints."""
    pin = config.attended_install
    need(pin is not None, "attended installation disabled")
    assert pin
    with closing(
        sqlite3.connect(config.state_path.as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            """
            SELECT j.job_id,j.message_id,t.thread_id,t.project_id,r.pid,r.process_start_marker,
                (EXISTS(SELECT 1 FROM telegram_outbox o WHERE o.chat_id=j.chat_id
                        AND o.telegram_message_id=j.message_id)
                 OR EXISTS(SELECT 1 FROM telegram_outbox_parts p
                           JOIN telegram_outbox o USING(outbox_id)
                           WHERE o.chat_id=j.chat_id AND p.telegram_message_id=j.message_id)
                ) AS sent_by_hub,
                i.ingress_identity='hub' AND j.attempt_count=1 AND j.handoff_id IS NULL
                AND t.chat_id=j.chat_id AND r.instance_id=j.lease_owner AND r.agent_id=j.agent_id
                AND r.activity_state='executing' AND r.error_code IS NULL
                AND julianday(j.lease_expires_at)>julianday('now')
                AND julianday(r.active_lease_expires_at)>julianday('now')
                AND (julianday('now')-julianday(r.heartbeat_at))*86400 BETWEEN 0 AND 60 AS eligible
            FROM provider_jobs j LEFT JOIN topics t USING(topic_id)
            LEFT JOIN provider_job_telegram_ingress i USING(job_id)
            LEFT JOIN runtime_health r ON r.component='provider_worker' AND r.active_job_id=j.job_id
            WHERE j.chat_id=? AND j.status='executing' LIMIT 2
            """,
            (pin.telegram_chat_id,),
        ).fetchall()
    need(len(rows) == 1, "expected exactly one executing request in the configured project group")
    row = rows[0]
    # Session handoff callbacks reuse a bot message ID. Refuse before
    # staging a release or sending a keyboard that cannot verify its parent.
    need(not row["sent_by_hub"], "installation needs an original owner message")
    route = resolve_route(config, row["thread_id"])
    need(
        route is not None and row["project_id"] == pin.project_id,
        "request outside configured topics",
    )
    assert route
    need(
        row["eligible"] == 1 and type(row["message_id"]) is int and row["message_id"] > 0,
        "missing Hub ingress or fresh worker lease",
    )
    return Request(
        route,
        row["message_id"],
        row["job_id"],
        row["process_start_marker"],
        process_identity(row["pid"]),
    )


def publish(config: HubConfig, api: Any, request: Request, offer: InstallOffer) -> LiveCard:
    """The original sender is established by the bot's required reply receipt."""
    route = request.route
    bot = config.hub_bot.telegram_user_id if config.hub_bot else None
    need(type(bot) is int and bot > 0, "missing Hub bot identity")
    assert bot is not None
    need(request == current_request(config), "request changed before publication")
    now = int(time.time())
    need(offer.valid(now), "invalid prepared offer")
    card = InstallCard(request.message_id, 0, now, secrets.token_hex(16))
    live = LiveCard(route, offer, bot, card)
    result = api.call(
        "sendMessage",
        **destination(route),
        text=live.text,
        reply_parameters=json.dumps(
            {"message_id": request.message_id, "allow_sending_without_reply": False}
        ),
        reply_markup=json.dumps(live.markup),
    )
    need(
        original(result, route, bot, bot=True)
        and result.get("text") == live.text
        and result.get("reply_markup") == live.markup,
        "unconfirmed Hub installation card",
    )
    reply = result.get("reply_to_message")
    need(
        original(reply, route, route.owner_user_id, bot=False)
        and reply["message_id"] == request.message_id,
        "unconfirmed original owner request",
    )
    live = replace(live, card=replace(card, message_id=result["message_id"]))
    need(live.current() and request == current_request(config), "invalid card or changed request")
    return live

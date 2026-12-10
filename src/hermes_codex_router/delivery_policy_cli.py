"""Local owner control for the standing topic delivery policy (ADR 0126).

Reads and writes only the local state database; it loads no configuration,
credential, provider or Telegram client. The topic is selected by numeric
chat and thread identity, never by title or path.
"""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import closing
from pathlib import Path

from .state import HubState, StateError

EFFECT = (
    "While enabled, an unknown saved final answer in this topic no longer blocks later "
    "queued work or session controls. The answer stays unknown, is never resent, and no "
    "receipt is invented; stop, holds, writers and capacity checks still apply."
)


def add_parser(commands: argparse._SubParsersAction) -> None:
    command = commands.add_parser(
        "delivery-policy",
        help="show or set the standing continue-past-unknown-final policy of one topic",
    )
    command.add_argument("state", type=Path)
    command.add_argument("--chat-id", type=int, required=True)
    command.add_argument("--thread-id", type=int, required=True)
    choice = command.add_mutually_exclusive_group()
    choice.add_argument("--enable", action="store_true")
    choice.add_argument("--disable", action="store_true")
    command.add_argument("--apply", action="store_true")


def _topic_id(state: HubState, chat_id: int, thread_id: int) -> int:
    row = state._connection.execute(
        "SELECT topic_id FROM topics WHERE chat_id=? AND thread_id=?", (chat_id, thread_id)
    ).fetchone()
    if row is None:
        raise StateError("unknown topic")
    return int(row["topic_id"])


def run(args: argparse.Namespace) -> int:
    wants_change = bool(args.enable or args.disable)
    if args.apply and not wants_change:
        raise StateError("apply requires --enable or --disable")
    if wants_change and not args.apply:
        print("a change requires --apply; nothing was changed", file=sys.stderr)
        return 2
    opener = HubState.open_existing if args.apply else HubState.open_read_only
    with closing(opener(args.state)) as state:
        topic_id = _topic_id(state, args.chat_id, args.thread_id)
        if args.apply:
            policy = state.set_topic_delivery_policy(topic_id, enabled=bool(args.enable))
        else:
            policy = state.topic_delivery_policy(topic_id)
        enabled = policy is not None and policy.enabled
        counts = state._connection.execute(
            "SELECT COUNT(*) FROM telegram_outbox o JOIN provider_jobs j ON j.job_id=o.job_id "
            "WHERE j.topic_id=? AND o.status='unknown' AND o.purpose='provider_result'",
            (topic_id,),
        ).fetchone()[0]
    print(
        json.dumps(
            {
                "topic_id": topic_id,
                "enabled": enabled,
                "set_at": policy.set_at if policy is not None else None,
                "unknown_provider_results_in_topic": int(counts),
                "automatic_resend": False,
                "productive_replay_authorized": False,
                "effect": EFFECT
                if enabled
                else "No standing release; only per-answer owner decisions release an unknown final.",
            },
            indent=2,
        )
    )
    return 0

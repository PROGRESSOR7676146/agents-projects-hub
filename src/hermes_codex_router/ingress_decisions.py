from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Mapping

from .routing import Command, is_emergency_stop, parse_command
from .telegram import TopicMessage

Admission = Literal[
    "accept",
    "reject_material",
    "reject_material_inline",
    "reject_old_address",
    "reject_empty_request",
    "reject_native_goal",
]

NATIVE_GOAL_REFUSAL = (
    "Команда /goal в темах Claude не поддерживается: Hub не может безопасно вести её цикл. "
    "Опишите цель обычным сообщением."
)

CONTROL_COMMANDS = frozenset(
    {
        "menu",
        "pilot",
        "status",
        "accounts",
        "new",
        "terminal",
        "release",
        "local",
        "return",
        "model",
        "agent",
        "connect",
        "delivery",
    }
)


@dataclass(frozen=True, slots=True)
class IngressDecisionContext:
    active_agent_id: str
    usernames: Mapping[str, str]
    hub_username: str | None
    managed_external_agent_ids: frozenset[str]
    queue_enabled_agent_ids: frozenset[str]
    claude_agent_ids: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class PassiveForwardDecision:
    pass


@dataclass(frozen=True, slots=True)
class EmergencyStopDecision:
    admission: Literal["accept"] = "accept"


@dataclass(frozen=True, slots=True)
class ControlCommandDecision:
    command: Command
    admission: Literal["accept", "reject_material"]


@dataclass(frozen=True, slots=True)
class IgnoreDecision:
    reason: Literal["managed_external_only"]


@dataclass(frozen=True, slots=True)
class ProductiveRouteDecision:
    prompt_target_id: str
    prompt_text: str
    admission: Admission
    requires_inline_root: bool
    parsed_command: Command | None = None


IngressDecision = (
    PassiveForwardDecision
    | EmergencyStopDecision
    | ControlCommandDecision
    | IgnoreDecision
    | ProductiveRouteDecision
)


def _remove_mention(text: str, username: str | None) -> str:
    if not username:
        return text.strip()
    return re.sub(
        rf"(?i)^\s*@{re.escape(username.removeprefix('@'))}\b",
        "",
        text,
    ).strip()


def _clean_provider_mention(text: str, target: str, usernames: Mapping[str, str]) -> str:
    return _remove_mention(text, usernames.get(target))


def gateway_foreign_address(text: str, own_username: str | None) -> bool:
    """Gateway has no Hub bot directory. Both pollers use exactly this address rule."""
    return bool(re.match(r"@[a-zA-Z0-9_]+\b", _remove_mention(text, own_username)))


def decide_ingress(message: TopicMessage, context: IngressDecisionContext) -> IngressDecision:
    """Classify one Telegram message without consulting state or external services.

    The decision deliberately contains no authorization, project, topic, material,
    session, or durable-admission behavior.  Those remain owned by the Controller.
    ``admission="accept"`` is only a pure routing disposition; it is never proof
    that durable admission has succeeded.
    """
    if message.is_forwarded:
        return PassiveForwardDecision()
    if is_emergency_stop(message.text):
        return EmergencyStopDecision()

    command = parse_command(message.text)
    has_material = bool(message.attachments or message.unavailable_materials)
    if command is not None and (has_material or command.name in CONTROL_COMMANDS):
        admission: Literal["accept", "reject_material"] = (
            "reject_material" if has_material else "accept"
        )
        return ControlCommandDecision(command=command, admission=admission)

    routing_text = _remove_mention(message.text, context.hub_username)
    # Reply, provider names in prose and a batch saved by an earlier release
    # are never routing authority. A leading old address must not silently
    # send a request intended for another agent to the project recipient.
    prompt_target_id = context.active_agent_id
    if prompt_target_id in context.managed_external_agent_ids:
        if gateway_foreign_address(message.text, context.usernames.get(prompt_target_id)):
            return ProductiveRouteDecision(prompt_target_id, "", "reject_old_address", False)
        return IgnoreDecision(reason="managed_external_only")
    requires_inline_root = prompt_target_id not in context.queue_enabled_agent_ids
    old_address = any(
        agent != prompt_target_id
        and username
        and re.match(rf"@{re.escape(username.removeprefix('@'))}\b", routing_text, re.IGNORECASE)
        for agent, username in context.usernames.items()
    )
    if (
        command is not None
        and command.name == "goal"
        and prompt_target_id in context.claude_agent_ids
    ):
        # Streamed Claude input would run /goal as a native session Stop hook
        # whose continuations the Hub cannot own; refuse before admission.
        route_admission: Admission = "reject_native_goal"
    elif has_material and requires_inline_root:
        route_admission = "reject_material_inline"
    elif old_address:
        route_admission = "reject_old_address"
    elif (
        not _clean_provider_mention(routing_text, prompt_target_id, context.usernames)
        and not has_material
    ):
        route_admission = "reject_empty_request"
    else:
        route_admission = "accept"

    prompt_text = _clean_provider_mention(routing_text, prompt_target_id, context.usernames)
    if not prompt_text and has_material:
        prompt_text = "Review the attached Telegram material."

    return ProductiveRouteDecision(
        prompt_target_id=prompt_target_id,
        prompt_text=prompt_text,
        admission=route_admission,
        requires_inline_root=requires_inline_root,
        parsed_command=command,
    )

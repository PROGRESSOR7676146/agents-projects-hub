"""Local registrations for private provider conversations. No Telegram paths."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .models import Project, ProjectRegistry
from .registry import validate_execution_root

if TYPE_CHECKING:
    from .hub_config import HubConfig

# Telegram IDs have at most 52 significant bits. Keep the full native message
# and thread IDs, and partition *every* chat-scoped ledger, including old ones.
PERSONAL_BASE = 1 << 62


@dataclass(frozen=True, slots=True)
class PersonalChat:
    agent_id: str
    owner_user_id: int
    bot_user_id: int
    root: Path
    device: int
    inode: int

    @property
    def chat_id(self) -> int:
        identity = f"dm:{self.agent_id}:{self.bot_user_id}:{self.owner_user_id}"
        digest = hashlib.sha256(identity.encode()).digest()
        return PERSONAL_BASE | (int.from_bytes(digest[:8], "big") & (PERSONAL_BASE - 1))

    @property
    def project_id(self) -> str:
        identity = f"{self.chat_id}:{self.device}:{self.inode}:{self.root}"
        return "personal-" + hashlib.sha256(identity.encode()).hexdigest()[:32]

    def registry(self, groups: ProjectRegistry, name: str) -> ProjectRegistry:
        if any(
            p.project_id == self.project_id or overlaps(p.root, self.root) for p in groups.projects
        ):
            raise ValueError("personal workspace conflicts with a project")
        project = Project(
            self.project_id, name, name, self.root, directory_identity=(self.device, self.inode)
        )
        # This exact-root allowlist is never available for group onboarding.
        registry = ProjectRegistry(1, (self.root,), (project,))
        validate_execution_root(registry, project)
        return registry


def overlaps(a: Path, b: Path) -> bool:
    return a.is_relative_to(b) or b.is_relative_to(a)


def parse_chats(raw: Any, config: HubConfig) -> tuple[PersonalChat, ...]:
    if not isinstance(raw, list):
        raise ValueError("personal_chats must be an array")
    result: list[PersonalChat] = []
    for row in raw:
        if not isinstance(row, dict) or set(row) != set(PersonalChat.__dataclass_fields__):
            raise ValueError("invalid personal_chats entry")
        agent = next((a for a in config.agents if a.agent_id == row["agent_id"]), None)
        if (
            config.hub_bot is None
            or agent is None
            or agent.managed_externally
            or agent.agent_id not in config.external_worker_agent_ids
            or agent.agent_id == "hub"
            or agent.token_file is None
            or any(
                type(row[k]) is not int or row[k] <= 0
                for k in ("owner_user_id", "bot_user_id", "inode")
            )
            or type(row["device"]) is not int
            or row["device"] < 0
            or row["owner_user_id"] not in config.owner_user_ids
            or row["bot_user_id"] == config.hub_bot.telegram_user_id
            or max(row["owner_user_id"], row["bot_user_id"]) >= 1 << 52
            or not isinstance(row["root"], str)
        ):
            raise ValueError("invalid personal_chats registration")
        path = Path(row["root"])
        if not path.is_absolute() or ".." in path.parts or path in (Path("/"), Path.home()):
            raise ValueError("invalid personal_chats root")
        chat = PersonalChat(**{**row, "root": path})
        for prior in result:
            if (
                chat.agent_id == prior.agent_id
                or chat.bot_user_id == prior.bot_user_id
                or chat.chat_id == prior.chat_id
                or overlaps(chat.root, prior.root)
                or (chat.device, chat.inode) == (prior.device, prior.inode)
            ):
                raise ValueError("duplicate personal_chats binding")
        result.append(chat)
    return tuple(result)


def for_agent(config: HubConfig, agent_id: str | None) -> PersonalChat | None:
    return next((c for c in getattr(config, "personal_chats", ()) if c.agent_id == agent_id), None)


def for_chat(config: HubConfig, chat_id: int) -> PersonalChat | None:
    return next((c for c in getattr(config, "personal_chats", ()) if c.chat_id == chat_id), None)


def verify_bot(chat: PersonalChat | None, token: str) -> None:
    if chat and token.partition(":")[0] != str(chat.bot_user_id):
        raise ValueError("personal chat bot identity mismatch")

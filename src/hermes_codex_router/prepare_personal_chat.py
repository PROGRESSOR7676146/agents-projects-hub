"""Prepare one private Git directory locally without activating a Telegram route."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from dataclasses import asdict
from pathlib import Path

from .hub_config import HubConfig, load_provider_service_config, read_telegram_token
from .personal_chats import PersonalChat, for_agent, overlaps, parse_chats
from .registry import load_registry

_NAMES = {
    "claude": "Claude",
    "codex": "Codex",
    "opencode": "OpenCode",
    "antigravity": "Antigravity",
}


def prepare(config: HubConfig, agent_id: str, owner: int) -> PersonalChat:
    agent = config.require_agent(agent_id)
    if (
        agent.token_file is None
        or agent.runtime not in _NAMES
        or config.hub_bot is None
        or agent_id not in config.external_worker_agent_ids
        or owner not in config.owner_user_ids
        or for_agent(config, agent_id)
    ):
        raise ValueError("personal registration unavailable")
    token = read_telegram_token(agent.token_file, agent_id)
    bot = int(token.partition(":")[0])
    registry = load_registry(config.registry_path)
    parent = Path.home() / "Chats"
    root = parent / _NAMES[agent.runtime]
    if (
        any(overlaps(p.root, root) for p in registry.projects)
        or any(overlaps(p.root, root) or p.bot_user_id == bot for p in config.personal_chats)
        or bot == config.hub_bot.telegram_user_id
    ):
        raise ValueError("personal registration conflicts with an existing binding")
    parent.mkdir(mode=0o700, exist_ok=True)
    if (
        parent.resolve(strict=True) != parent
        or parent.stat().st_uid != os.getuid()
        or parent.stat().st_mode & 0o077
    ):
        raise ValueError("personal parent is not private")
    # Never adopt, reinitialize or remove a pre-existing directory.
    root.mkdir(mode=0o700)
    subprocess.run(
        ["git", "init", "--quiet", "--template=", "--", str(root)],
        check=True,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        timeout=10,
    )
    info = root.stat()
    entry = dict(
        agent_id=agent_id,
        owner_user_id=owner,
        bot_user_id=bot,
        root=str(root),
        device=info.st_dev,
        inode=info.st_ino,
    )
    (chat,) = parse_chats([entry], config)
    chat.registry(registry, agent.display_name)
    return chat


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--owner", type=int, required=True)
    args = parser.parse_args()
    config = load_provider_service_config(args.config, args.agent)
    chat = prepare(config, args.agent, args.owner)
    print(json.dumps(asdict(chat), default=str))


if __name__ == "__main__":
    main()

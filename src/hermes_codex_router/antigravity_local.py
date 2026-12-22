"""Serialize a managed native Antigravity CLI with the model-free /return."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def local_lock(state_path: Path, session_id: str) -> Iterator[int]:
    suffix = hashlib.sha256(session_id.encode()).hexdigest()
    path = state_path.with_name(f".{state_path.name}.agy-{suffix}.lock")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def main() -> int:
    from .hub_config import load_hub_config
    from .local_transfer import _antigravity_route_ids, local_resume_command
    from .registry import load_registry
    from .state import HubState
    from .topic_execution import resolve_topic_execution_root

    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("session")
    args = parser.parse_args()
    config = load_hub_config(args.config)
    with local_lock(config.state_path, args.session) as fd:
        state = HubState.open_existing(
            config.state_path, codex_permission_profile=config.codex_permission_profile
        )
        try:
            session = state.get_session(args.session)
            agent = config.require_agent(session.agent_id)
            if (
                agent.runtime != "antigravity"
                or session.writer_mode != "local"
                or session.status != "active"
                or not session.provider_session_id
            ):
                raise ValueError("local ownership required")
            topic = state.get_topic(session.topic_id)
            root = resolve_topic_execution_root(state, load_registry(config.registry_path), topic)
            cmd = local_resume_command(
                agent.runtime,
                agent.executable,
                session.provider_session_id,
                root,
                model=session.model,
                effort=session.effort,
                route_ids=_antigravity_route_ids(config, agent),
            )
        finally:
            state.close()
        return subprocess.run(
            [*cmd.argv, "--no-server"], cwd=root, pass_fds=(fd,), check=False
        ).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, KeyError):
        sys.exit(
            "Cannot verify local Antigravity ownership. Close competing clients and check /status."
        )

from __future__ import annotations

import io
import json
import os
import socket
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router import artifact_capabilities, cli
from hermes_codex_router.hub_config import (
    HubConfig,
    HubConfigError,
    load_codex_worker_config,
    load_controller_config,
    load_external_worker_config,
    load_hub_config,
)
from hermes_codex_router.supervisor import CodexAppServerSupervisor


class HubConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.base = Path(self.tempdir.name)
        self.token = self.base / "codex-token"
        self.token.write_text("123456:secret-token-value", encoding="utf-8")
        self.token.chmod(0o600)
        self.registry = self.base / "projects.json"
        self.registry.write_text(
            json.dumps({"schema_version": 1, "allowed_roots": [], "projects": []}),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def write_config(self, **overrides: object) -> Path:
        document = {
            "schema_version": 1,
            "owner_user_ids": [123456789],
            "registry_path": str(self.registry),
            "state_path": str(self.base / "state.db"),
            "projects": [{"project_id": "alpha", "telegram_chat_id": -1001234567890}],
            "agents": [
                {
                    "agent_id": "codex",
                    "display_name": "Codex",
                    "telegram_username": "project_codex_bot",
                    "runtime": "codex",
                    "token_file": str(self.token),
                    "terminal_enabled": True,
                },
                {
                    "agent_id": "hermes",
                    "display_name": "Hermes",
                    "telegram_username": "project_hermes_bot",
                    "runtime": "hermes",
                    "managed_externally": True,
                    "terminal_enabled": False,
                },
            ],
        }
        document.update(overrides)
        path = self.base / "hub.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    def test_loads_token_by_file_reference_without_embedding_secret(self) -> None:
        path = self.write_config()
        # A private home keeps the default independent of the real Codex install,
        # whose control socket may be a link that path resolution would follow.
        home = self.base / "home"
        with patch.dict(os.environ, {"HOME": str(home)}):
            config = load_hub_config(path)
        self.assertEqual(config.require_agent("codex").token_file, self.token.resolve())
        self.assertEqual(
            config.codex_socket_path,
            home.resolve() / ".codex/app-server-control/app-server-control.sock",
        )
        self.assertFalse(config.manage_codex_server)
        self.assertEqual(config.terminal.backend, "auto")
        self.assertNotIn("secret-token-value", path.read_text(encoding="utf-8"))

    def test_doctor_compares_resolved_stdio_without_running_it_or_creating_state(self) -> None:
        launcher = self.base / "codex"
        target = self.base / "opaque"
        marker = self.base / "invoked"
        target.write_text('#!/bin/sh\n: > "$HOME/invoked"\n', encoding="utf-8")
        target.chmod(0o700)
        launcher.symlink_to(target)
        config = self.write_config(codex_stdio_executable=str(launcher))
        environment = {"HOME": str(self.base), "PATH": str(self.base)}
        with patch.dict(os.environ, environment):
            for _ in range(2):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(cli.main(["doctor", str(config)]), 1)
                report = json.loads(output.getvalue())
                self.assertFalse(report["ok"])  # Deliberately absent Hub state.
                comparison = report["codex_comparison"]
                self.assertEqual(comparison["terminal"]["status"], "unverified")
                self.assertEqual(comparison["stdio"]["status"], "unverified")
                self.assertEqual(comparison["comparisons"]["terminal_stdio"], "unknown")
                self.assertNotIn(str(self.base), json.dumps(comparison))
            self.assertFalse(marker.exists())
            self.assertFalse((self.base / "state.db").exists())
            target.unlink()
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.main(["doctor", str(config)]), 2)
            self.assertIn("codex_stdio_executable", json.loads(output.getvalue())["error"])

    def test_rejects_boolean_owner_id(self) -> None:
        """A JSON boolean must not normalize into Telegram owner identity 1."""
        with self.assertRaisesRegex(HubConfigError, "owner_user_ids"):
            load_hub_config(self.write_config(owner_user_ids=[True]))

    def test_loaded_shared_socket_link_recovers_after_daemon_replacement(self) -> None:
        previous = self.base / "old.sock"
        current = self.base / "new.sock"
        logical = self.base / "shared.sock"
        previous.touch()
        logical.symlink_to(previous)
        config = load_hub_config(self.write_config(codex_socket_path=str(logical)))
        fallback = self.base / "codex"
        fallback.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fallback.chmod(0o700)
        supervisor = CodexAppServerSupervisor(
            config.codex_socket_path, manage_process=False, stdio_executable=fallback
        )
        supervisor.transport_mode = "stdio-fallback"
        previous.unlink()
        logical.unlink()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as daemon:
            daemon.bind(str(current))
            logical.symlink_to(current)
            with (
                patch("hermes_codex_router.supervisor.UnixWebSocketTransport") as transport,
                patch("hermes_codex_router.supervisor.CodexAppServerClient") as client,
            ):
                self.assertTrue(supervisor.restore_socket_at_idle())
                transport.assert_called_once_with(
                    logical, timeout=2.0, thread_factory=supervisor._socket_activity.thread
                )
                client.return_value.initialize.assert_called_once()
                client.return_value.close.assert_called_once()
        self.assertEqual(config.codex_socket_path, logical)
        self.assertEqual(supervisor.transport_mode, "socket")

    def test_loads_masked_provider_account_hints(self) -> None:
        config = load_hub_config(
            self.write_config(provider_account_hints={"hermes": ["abc", "xyz"]})
        )
        self.assertEqual(config.provider_account_hints, {"hermes": ("abc", "xyz")})

    def test_named_codex_permission_profile_is_private_explicit_configuration(self) -> None:
        self.assertIsNone(load_hub_config(self.write_config()).codex_permission_profile)
        config = load_hub_config(
            self.write_config(
                codex_permission_profile="example-project-policy",
                dispatch_mode="queue",
                queue_runtime="external",
                external_worker_agent_ids=["codex"],
            )
        )
        self.assertEqual(config.codex_permission_profile, "example-project-policy")
        for topology in ({}, {"dispatch_mode": "queue"}):
            with (
                self.subTest(topology=topology),
                self.assertRaisesRegex(HubConfigError, "external Codex queue worker"),
            ):
                load_hub_config(
                    self.write_config(codex_permission_profile="example-project-policy", **topology)
                )
        for value in ("", ":full-access", ":workspace", "../example", True, ["example-policy"]):
            with self.subTest(value=value), self.assertRaises(HubConfigError):
                load_hub_config(self.write_config(codex_permission_profile=value))

    def test_topic_worktrees_require_explicit_external_configuration(self):
        settings = dict(
            dispatch_mode="queue", queue_runtime="external", external_worker_agent_ids=["codex"]
        )
        self.assertEqual(load_hub_config(self.write_config()).topic_worktree_projects, ())
        config = load_hub_config(
            self.write_config(**settings, topic_worktree_projects=["alpha"], max_parallel_roots=8)
        )
        self.assertEqual(
            (config.topic_worktree_projects, config.max_parallel_roots), (("alpha",), 8)
        )
        for invalid in (True, "alpha", ["../bad"], ["alpha", "alpha"], [False]):
            with self.subTest(value=invalid), self.assertRaises(HubConfigError):
                load_hub_config(self.write_config(**settings, topic_worktree_projects=invalid))
        with self.assertRaises(HubConfigError):
            load_hub_config(self.write_config(topic_worktree_projects=["alpha"]))

    def test_full_profile_requires_external_codex_queue(self) -> None:
        full = load_hub_config(
            self.write_config(
                codex_permission_profile="full",
                dispatch_mode="queue",
                queue_runtime="external",
                external_worker_agent_ids=["codex"],
            )
        )
        self.assertEqual(full.codex_permission_profile, "full")
        for topology in (
            {},
            {"dispatch_mode": "queue"},
            {
                "dispatch_mode": "queue",
                "queue_runtime": "external",
                "external_worker_agent_ids": ["hermes"],
            },
        ):
            with self.subTest(topology=topology), self.assertRaises(HubConfigError):
                load_hub_config(self.write_config(codex_permission_profile="full", **topology))

    def test_rejects_unmasked_or_unknown_provider_account_hints(self) -> None:
        for value in (
            {"missing": ["abc"]},
            {"hermes": ["full@example.com"]},
            {"hermes": ["abc", "abc"]},
        ):
            with self.subTest(value=value):
                with self.assertRaisesRegex(HubConfigError, "provider_account_hints"):
                    load_hub_config(self.write_config(provider_account_hints=value))

    def test_acceptance_actor_is_authorized_only_in_its_exact_topic(self) -> None:
        config = load_hub_config(
            self.write_config(
                acceptance_actors=[
                    {
                        "user_id": 987654321,
                        "telegram_chat_id": -1001234567890,
                        "telegram_thread_id": 77,
                    }
                ]
            )
        )

        self.assertTrue(config.is_authorized(123456789, -1001234567890, 12))
        self.assertTrue(config.is_authorized(987654321, -1001234567890, 77))
        self.assertFalse(config.is_authorized(987654321, -1001234567890, 78))
        self.assertFalse(config.is_authorized(987654321, -1009999999999, 77))
        self.assertFalse(config.is_authorized(987654321, 987654321, 1))

    def test_acceptance_actor_requires_unique_positive_exact_scope(self) -> None:
        invalid_values = (
            "not-an-array",
            [{"user_id": 0, "telegram_chat_id": -1001234567890, "telegram_thread_id": 77}],
            [{"user_id": 7, "telegram_chat_id": 0, "telegram_thread_id": 77}],
            [{"user_id": 7, "telegram_chat_id": -1001234567890, "telegram_thread_id": 0}],
            [
                {"user_id": 7, "telegram_chat_id": -1001234567890, "telegram_thread_id": 77},
                {"user_id": 7, "telegram_chat_id": -1001234567890, "telegram_thread_id": 78},
            ],
            [{"user_id": 123456789, "telegram_chat_id": -1001234567890, "telegram_thread_id": 77}],
            [{"user_id": 7, "telegram_chat_id": -1009999999999, "telegram_thread_id": 77}],
        )
        for value in invalid_values:
            with self.subTest(value=value):
                with self.assertRaisesRegex(HubConfigError, "acceptance_actors"):
                    load_hub_config(self.write_config(acceptance_actors=value))

    def test_worker_loader_does_not_open_or_depend_on_telegram_token_file(self) -> None:
        path = self.write_config(dispatch_mode="queue", queue_runtime="external")
        self.token.unlink()
        with self.assertRaisesRegex(HubConfigError, "token_file"):
            load_hub_config(path)
        config = load_codex_worker_config(path)
        self.assertEqual(config.require_agent("codex").token_file, self.token.resolve())

    def test_controller_loader_validates_only_configured_hub_ingress_token(self) -> None:
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o600)
        path = self.write_config(
            hub_bot={
                "telegram_username": "project_hub_bot",
                "token_file": str(hub_token),
            },
            dispatch_mode="queue",
            queue_runtime="external",
            outbox_runtime="external",
        )
        self.token.unlink()

        config = load_controller_config(path)

        self.assertEqual(config.hub_bot.token_file, hub_token.resolve())  # type: ignore[union-attr]
        self.assertEqual(config.require_agent("codex").token_file, self.token.resolve())

    def test_controller_loader_uses_codex_token_for_legacy_ingress_only(self) -> None:
        unrelated = self.base / "opencode-token"
        agents = [
            {
                "agent_id": "codex",
                "display_name": "Codex",
                "telegram_username": "project_codex_bot",
                "runtime": "codex",
                "token_file": str(self.token),
                "terminal_enabled": True,
            },
            {
                "agent_id": "opencode",
                "display_name": "OpenCode",
                "telegram_username": "project_opencode_bot",
                "runtime": "opencode",
                "token_file": str(unrelated),
                "terminal_enabled": False,
            },
        ]

        config = load_controller_config(self.write_config(agents=agents))

        self.assertIsNone(config.hub_bot)
        self.assertEqual(config.require_agent("codex").token_file, self.token.resolve())

    def test_antigravity_bounded_slots_and_turn_budget(self) -> None:
        config = load_hub_config(self.write_config())
        self.assertEqual(config.worker_count_for_agent("antigravity"), 1)
        self.assertEqual(config.antigravity_turn_seconds, 900)
        for key, bad in (
            ("antigravity_worker_count", [0, 17, True, 1.5, "2", 2]),
            ("antigravity_turn_seconds", [0, True, 1.5, 21601]),
        ):
            for value in bad:
                with (
                    self.subTest(key=key, value=value),
                    self.assertRaisesRegex(HubConfigError, key),
                ):
                    load_hub_config(self.write_config(**{key: value}))
        config = load_hub_config(
            self.write_config(
                dispatch_mode="queue",
                queue_runtime="external",
                external_worker_agent_ids=["antigravity"],
                antigravity_worker_count=2,
                antigravity_turn_seconds=3600,
                agents=[
                    dict(
                        agent_id="antigravity",
                        runtime="antigravity",
                        display_name="Antigravity",
                        telegram_username="project_agy_bot",
                        token_file=str(self.token),
                        terminal_enabled=False,
                    )
                ],
            )
        )
        self.assertEqual(config.worker_count_for_agent("antigravity"), 2)
        self.assertEqual(config.antigravity_turn_seconds, 3600)
        self.assertEqual(config.worker_count_for_agent("opencode"), 1)

    def test_external_worker_agent_ids_default_to_codex_and_validate_local_runtimes(self) -> None:
        config = load_hub_config(self.write_config(dispatch_mode="queue", queue_runtime="external"))
        self.assertEqual(config.external_worker_agent_ids, ("codex",))

        agents = [
            {
                "agent_id": "codex",
                "display_name": "Codex",
                "telegram_username": "project_codex_bot",
                "runtime": "codex",
                "token_file": str(self.token),
                "terminal_enabled": True,
            },
            {
                "agent_id": "opencode",
                "display_name": "OpenCode",
                "telegram_username": "project_opencode_bot",
                "runtime": "opencode",
                "token_file": str(self.base / "opencode-token"),
                "terminal_enabled": False,
            },
        ]
        config = load_external_worker_config(
            self.write_config(
                dispatch_mode="queue",
                queue_runtime="external",
                external_worker_agent_ids=["codex", "opencode"],
                agents=agents,
            )
        )
        self.assertEqual(config.external_worker_agent_ids, ("codex", "opencode"))
        with self.assertRaisesRegex(HubConfigError, "local runtime"):
            load_hub_config(
                self.write_config(
                    dispatch_mode="queue",
                    queue_runtime="external",
                    external_worker_agent_ids=["hermes"],
                )
            )

    def test_rejects_shared_locally_managed_agent_token_file(self) -> None:
        duplicate = {
            "agent_id": "opencode",
            "display_name": "OpenCode",
            "telegram_username": "project_opencode_bot",
            "runtime": "opencode",
            "token_file": str(self.token),
            "terminal_enabled": False,
        }
        with self.assertRaisesRegex(HubConfigError, "distinct token_file"):
            load_hub_config(
                self.write_config(
                    agents=[
                        {
                            "agent_id": "codex",
                            "display_name": "Codex",
                            "telegram_username": "project_codex_bot",
                            "runtime": "codex",
                            "token_file": str(self.token),
                            "terminal_enabled": True,
                        },
                        duplicate,
                    ]
                )
            )

    def test_loads_optional_hub_bot_as_a_separate_identity(self) -> None:
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o600)

        config = load_hub_config(
            self.write_config(
                hub_bot={
                    "telegram_username": "project_hub_bot",
                    "token_file": str(hub_token),
                },
                dispatch_mode="queue",
                queue_runtime="external",
                outbox_runtime="external",
            )
        )

        self.assertIsNotNone(config.hub_bot)
        assert config.hub_bot is not None
        self.assertEqual(config.hub_bot.telegram_username, "project_hub_bot")
        self.assertEqual(config.hub_bot.token_file, hub_token.resolve())
        self.assertNotIsInstance(config.hub_bot, type(config.require_agent("codex")))

    def test_hub_delivery_recovery_requires_an_exact_numeric_hub_bot_id(self) -> None:
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o600)
        common = {
            "telegram_username": "project_hub_bot",
            "token_file": str(hub_token),
        }
        without_id = load_hub_config(
            self.write_config(
                hub_bot=common,
                dispatch_mode="queue",
                queue_runtime="external",
                outbox_runtime="external",
            )
        )
        self.assertFalse(without_id.hub_delivery_hold_recovery_enabled)
        configured = load_hub_config(
            self.write_config(
                hub_bot={**common, "telegram_user_id": 700},
                dispatch_mode="queue",
                queue_runtime="external",
                outbox_runtime="external",
            )
        )
        self.assertTrue(configured.hub_delivery_hold_recovery_enabled)
        with patch(
            "hermes_codex_router.artifact_capabilities.REMOTE_DELIVERY_HOLD_RECOVERY", False
        ):
            self.assertFalse(configured.hub_delivery_hold_recovery_enabled)
        assert configured.hub_bot is not None
        self.assertEqual(configured.hub_bot.telegram_user_id, 700)
        for invalid in (True, 0, -1, "700"):
            with (
                self.subTest(invalid=invalid),
                self.assertRaisesRegex(HubConfigError, "hub_bot.telegram_user_id"),
            ):
                load_hub_config(
                    self.write_config(
                        hub_bot={**common, "telegram_user_id": invalid},
                        dispatch_mode="queue",
                        queue_runtime="external",
                        outbox_runtime="external",
                    )
                )

    def test_hub_bot_rejects_coupled_inline_or_embedded_runtime(self) -> None:
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o600)
        with self.assertRaisesRegex(HubConfigError, "external workers and external outbox"):
            load_hub_config(
                self.write_config(
                    hub_bot={
                        "telegram_username": "project_hub_bot",
                        "token_file": str(hub_token),
                    }
                )
            )

    def test_hub_bot_rejects_local_runtime_without_isolated_worker_support(self) -> None:
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o600)
        agents = [
            {
                "agent_id": "codex",
                "display_name": "Codex",
                "telegram_username": "project_codex_bot",
                "runtime": "codex",
                "token_file": str(self.token),
                "terminal_enabled": True,
            },
            {
                "agent_id": "gemini",
                "display_name": "Gemini",
                "telegram_username": "project_gemini_bot",
                "runtime": "gemini",
                "token_file": str(self.base / "unused-gemini-token"),
                "terminal_enabled": False,
            },
        ]
        with self.assertRaisesRegex(HubConfigError, "unisolated local runtime.*gemini"):
            load_controller_config(
                self.write_config(
                    agents=agents,
                    hub_bot={
                        "telegram_username": "project_hub_bot",
                        "token_file": str(hub_token),
                    },
                    dispatch_mode="queue",
                    queue_runtime="external",
                    outbox_runtime="external",
                    external_worker_agent_ids=["codex"],
                )
            )

    def test_project_provisioning_loads_private_user_session_authority(self) -> None:
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o600)
        api_hash = self.base / "telegram-api-hash"
        api_hash.write_text("0" * 32, encoding="utf-8")
        api_hash.chmod(0o600)
        config = load_controller_config(
            self.write_config(
                hub_bot={
                    "telegram_username": "project_hub_bot",
                    "token_file": str(hub_token),
                },
                dispatch_mode="queue",
                queue_runtime="external",
                outbox_runtime="external",
                project_provisioning={
                    "enabled": True,
                    "api_id": 12345,
                    "api_hash_file": str(api_hash),
                    "session_path": str(self.base / "owner.session"),
                    "expected_user_id": 123456789,
                },
            )
        )

        self.assertTrue(config.project_provisioning.enabled)
        self.assertEqual(config.project_provisioning.expected_user_id, 123456789)
        self.assertEqual(config.project_provisioning.api_hash_file, api_hash.resolve())

    def test_project_provisioning_rejects_inline_secret_and_non_owner_identity(self) -> None:
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o600)
        common = {
            "hub_bot": {
                "telegram_username": "project_hub_bot",
                "token_file": str(hub_token),
            },
            "dispatch_mode": "queue",
            "queue_runtime": "external",
            "outbox_runtime": "external",
        }
        with self.assertRaisesRegex(HubConfigError, "api_hash is forbidden"):
            load_hub_config(
                self.write_config(
                    **common,
                    project_provisioning={"enabled": True, "api_hash": "0" * 32},
                )
            )
        api_hash = self.base / "telegram-api-hash"
        api_hash.write_text("0" * 32, encoding="utf-8")
        api_hash.chmod(0o600)
        with self.assertRaisesRegex(HubConfigError, "must be an owner"):
            load_hub_config(
                self.write_config(
                    **common,
                    project_provisioning={
                        "enabled": True,
                        "api_id": 12345,
                        "api_hash_file": str(api_hash),
                        "session_path": str(self.base / "owner.session"),
                        "expected_user_id": 999,
                    },
                )
            )

    def test_agent_mail_routes_load_and_a_mail_off_artifact_ignores_them(self) -> None:
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o600)
        path = self.write_config(
            hub_bot={
                "telegram_username": "project_hub_bot",
                "token_file": str(hub_token),
                "telegram_user_id": 9001,
            },
            dispatch_mode="queue",
            queue_runtime="external",
            outbox_runtime="external",
            agent_mail={
                "routes": [
                    {
                        "alias": "other",
                        "from": {"project_id": "alpha", "chat_id": -1001234567890, "thread_id": 1},
                        "to": {"project_id": "beta", "chat_id": -1009999999999, "thread_id": 7},
                    }
                ]
            },
        )
        with patch.object(artifact_capabilities, "AGENT_MAIL", True):
            (route,) = load_hub_config(path).agent_mail
        self.assertEqual((route.alias, route.target_thread_id), ("other", 7))
        with patch.object(artifact_capabilities, "AGENT_MAIL", False):
            self.assertEqual(load_hub_config(path).agent_mail, ())
        with self.assertRaisesRegex(HubConfigError, "agent_mail requires"):
            load_hub_config(
                self.write_config(agent_mail=json.loads(path.read_text())["agent_mail"])
            )

    def test_controller_does_not_depend_on_provisioner_secret_files(self) -> None:
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o600)
        missing_dir = self.base / "provisioner-only"
        config = load_controller_config(
            self.write_config(
                hub_bot={
                    "telegram_username": "project_hub_bot",
                    "token_file": str(hub_token),
                },
                dispatch_mode="queue",
                queue_runtime="external",
                outbox_runtime="external",
                project_provisioning={
                    "enabled": True,
                    "api_id": 12345,
                    "api_hash_file": str(missing_dir / "api-hash"),
                    "session_path": str(missing_dir / "owner.session"),
                    "expected_user_id": 123456789,
                },
            )
        )
        self.assertTrue(config.project_provisioning.enabled)

    def test_session_handoff_is_default_off_and_needs_the_hub_bot_queue(self) -> None:
        self.assertFalse(load_hub_config(self.write_config()).session_handoff)
        with self.assertRaisesRegex(HubConfigError, "session_handoff must be a boolean"):
            load_hub_config(self.write_config(session_handoff="yes"))
        with self.assertRaisesRegex(HubConfigError, "session_handoff requires the Hub bot"):
            load_hub_config(self.write_config(session_handoff=True))
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o600)
        config = load_hub_config(
            self.write_config(
                hub_bot={
                    "telegram_username": "project_hub_bot",
                    "token_file": str(hub_token),
                    "telegram_user_id": 654321,
                },
                dispatch_mode="queue",
                queue_runtime="external",
                outbox_runtime="external",
                session_handoff=True,
            )
        )
        self.assertTrue(config.session_handoff)

    def test_attended_install_requires_exact_owner_topic_and_hub_bot(self) -> None:
        self.assertIsNone(load_hub_config(self.write_config()).attended_install)
        route = dict(
            project_id="alpha",
            owner_user_id=123456789,
            telegram_chat_id=-1001234567890,
            telegram_thread_id=7,
        )
        token = self.base / "hub-token"
        token.write_text("654321:hub-token-value", encoding="utf-8")
        token.chmod(0o600)
        params = dict(
            dispatch_mode="queue",
            queue_runtime="external",
            outbox_runtime="external",
            hub_bot=dict(
                telegram_username="project_hub_bot", token_file=str(token), telegram_user_id=654321
            ),
        )
        self.assertIsNotNone(
            load_hub_config(self.write_config(attended_install=route, **params)).attended_install
        )
        any_topic = {k: v for k, v in route.items() if k != "telegram_thread_id"}
        selected = load_hub_config(
            self.write_config(attended_install=dict(any_topic, request_topics=True), **params)
        ).attended_install
        assert selected
        self.assertIsNone(selected.telegram_thread_id)
        for invalid in (
            dict(route, request_topics=True),
            dict(any_topic, request_topics=1),
            dict(any_topic, request_topics=False),
            dict(any_topic, telegram_thread_id=None),
        ):
            with self.assertRaisesRegex(HubConfigError, "attended_install"):
                load_hub_config(self.write_config(attended_install=invalid, **params))
        self.registry.write_text(
            json.dumps({"schema_version": 1, "allowed_roots": [str(self.base)], "projects": []})
        )
        for enabled in (False, True):
            config = self.write_config(**params, **({"attended_install": route} if enabled else {}))
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.main(["validate-hub", str(config)]), 0)
            result = json.loads(output.getvalue())
            self.assertIs(result["attended_install_configured"], enabled)
            self.assertNotIn(str(route["telegram_chat_id"]), output.getvalue())
            self.assertNotIn(str(route["owner_user_id"]), output.getvalue())
        with self.assertRaisesRegex(HubConfigError, "attended_install"):
            load_hub_config(self.write_config(attended_install=route))
        for bad in (
            True,
            None,
            {},
            dict(route, project_id="other"),
            dict(route, owner_user_id=77),
            dict(route, telegram_thread_id=1),
            dict(route, telegram_thread_id=True),
            dict(route, telegram_chat_id=-200),
            dict(route, argv=[]),
        ):
            with self.subTest(bad=bad), self.assertRaisesRegex(HubConfigError, "attended_install"):
                load_hub_config(self.write_config(attended_install=bad, **params))

    def test_hub_bot_remains_optional_for_backward_compatible_configs(self) -> None:
        self.assertIsNone(load_hub_config(self.write_config()).hub_bot)

    def test_operational_alert_topic_requires_hub_bot(self) -> None:
        projects = [
            {"project_id": "alpha", "telegram_chat_id": -1001234567890},
            {"project_id": "hub", "telegram_chat_id": -1000000000001},
        ]

        with self.assertRaisesRegex(HubConfigError, "operational_alerts requires hub_bot"):
            load_hub_config(
                self.write_config(
                    projects=projects,
                    operational_alerts={"project_id": "hub", "telegram_thread_id": 77},
                )
            )

    def test_dispatch_mode_defaults_to_inline_and_accepts_queue(self) -> None:
        self.assertEqual(load_hub_config(self.write_config()).dispatch_mode, "inline")
        self.assertEqual(load_hub_config(self.write_config()).queue_runtime, "embedded")
        self.assertEqual(load_hub_config(self.write_config()).outbox_runtime, "controller")
        self.assertEqual(load_hub_config(self.write_config()).max_parallel_roots, 1)
        self.assertEqual(load_hub_config(self.write_config()).codex_worker_count, 1)
        self.assertEqual(load_hub_config(self.write_config()).claude_worker_count, 1)
        self.assertEqual(load_hub_config(self.write_config()).message_batch_quiet_ms, 0)
        self.assertEqual(load_hub_config(self.write_config()).message_batch_max_ms, 8000)
        batched = load_hub_config(
            self.write_config(message_batch_quiet_ms=1500, message_batch_max_ms=9000)
        )
        self.assertEqual(
            (batched.message_batch_quiet_ms, batched.message_batch_max_ms), (1500, 9000)
        )
        self.assertEqual(
            load_hub_config(self.write_config(dispatch_mode="queue")).dispatch_mode,
            "queue",
        )
        self.assertEqual(
            load_hub_config(
                self.write_config(dispatch_mode="queue", queue_runtime="external")
            ).queue_runtime,
            "external",
        )
        with self.assertRaisesRegex(HubConfigError, "dispatch_mode"):
            load_hub_config(self.write_config(dispatch_mode="background"))
        with self.assertRaisesRegex(HubConfigError, "queue_runtime"):
            load_hub_config(self.write_config(queue_runtime="remote"))
        with self.assertRaisesRegex(HubConfigError, "queue_runtime external requires"):
            load_hub_config(self.write_config(queue_runtime="external"))
        parallel = load_hub_config(
            self.write_config(dispatch_mode="queue", queue_runtime="external", max_parallel_roots=3)
        )
        self.assertEqual(parallel.max_parallel_roots, 3)
        self.assertEqual(
            load_hub_config(
                self.write_config(
                    dispatch_mode="queue",
                    queue_runtime="external",
                    max_parallel_roots=3,
                    codex_worker_count=3,
                )
            ).codex_worker_count,
            3,
        )
        for invalid in (0, 17, True, "3"):
            with self.subTest(codex_worker_count=invalid):
                with self.assertRaisesRegex(HubConfigError, "codex_worker_count"):
                    load_hub_config(self.write_config(codex_worker_count=invalid))
        with self.assertRaisesRegex(HubConfigError, "codex_worker_count.*external"):
            load_hub_config(self.write_config(codex_worker_count=3))
        opencode_token = self.base / "opencode-token"
        opencode_token.write_text("123456:another-secret-token", encoding="utf-8")
        opencode_token.chmod(0o600)
        with self.assertRaisesRegex(HubConfigError, "codex_worker_count.*codex"):
            load_hub_config(
                self.write_config(
                    dispatch_mode="queue",
                    queue_runtime="external",
                    external_worker_agent_ids=["opencode"],
                    codex_worker_count=3,
                    agents=[
                        {
                            "agent_id": "codex",
                            "display_name": "Codex",
                            "telegram_username": "project_codex_bot",
                            "runtime": "codex",
                            "token_file": str(self.token),
                            "terminal_enabled": True,
                        },
                        {
                            "agent_id": "opencode",
                            "display_name": "OpenCode",
                            "telegram_username": "project_opencode_bot",
                            "runtime": "opencode",
                            "token_file": str(self.base / "opencode-token"),
                            "terminal_enabled": False,
                        },
                    ],
                )
            )
        with self.assertRaisesRegex(HubConfigError, "codex_worker_count.*manage_codex_server"):
            load_hub_config(
                self.write_config(
                    dispatch_mode="queue",
                    queue_runtime="external",
                    codex_worker_count=3,
                    manage_codex_server=True,
                )
            )
        claude = {
            "agent_id": "claude",
            "display_name": "Claude",
            "telegram_username": "project_claude_bot",
            "runtime": "claude",
            "token_file": str(self.token),
            "terminal_enabled": False,
            "default_model": "sonnet",
        }
        claude_config = self.write_config(
            dispatch_mode="queue",
            queue_runtime="external",
            external_worker_agent_ids=["claude"],
            claude_worker_count=3,
            agents=[claude],
        )
        self.assertEqual(load_hub_config(claude_config).claude_worker_count, 3)
        with self.assertRaisesRegex(HubConfigError, "claude runtime requires.*explicit model"):
            load_hub_config(
                self.write_config(
                    dispatch_mode="queue",
                    queue_runtime="external",
                    external_worker_agent_ids=["claude"],
                    agents=[
                        {key: value for key, value in claude.items() if key != "default_model"}
                    ],
                )
            )
        for invalid in (0, 17, True, "3"):
            with self.subTest(claude_worker_count=invalid):
                with self.assertRaisesRegex(HubConfigError, "claude_worker_count"):
                    load_hub_config(self.write_config(claude_worker_count=invalid))
        with self.assertRaisesRegex(HubConfigError, "claude_worker_count.*external"):
            load_hub_config(self.write_config(claude_worker_count=3))
        with self.assertRaisesRegex(HubConfigError, "claude_worker_count.*claude"):
            load_hub_config(
                self.write_config(
                    dispatch_mode="queue",
                    queue_runtime="external",
                    claude_worker_count=3,
                )
            )
        for invalid in (0, 17, True, "2"):
            with self.subTest(max_parallel_roots=invalid):
                with self.assertRaisesRegex(HubConfigError, "max_parallel_roots"):
                    load_hub_config(self.write_config(max_parallel_roots=invalid))
        with self.assertRaisesRegex(HubConfigError, "requires queue_runtime external"):
            load_hub_config(self.write_config(max_parallel_roots=2))
        self.assertEqual(
            load_hub_config(
                self.write_config(
                    dispatch_mode="queue",
                    queue_runtime="external",
                    outbox_runtime="external",
                )
            ).outbox_runtime,
            "external",
        )
        with self.assertRaisesRegex(HubConfigError, "outbox_runtime"):
            load_hub_config(self.write_config(outbox_runtime="remote"))
        with self.assertRaisesRegex(HubConfigError, "external queue runtime"):
            load_hub_config(self.write_config(outbox_runtime="external"))
        with self.assertRaisesRegex(HubConfigError, "message_batch_quiet_ms"):
            load_hub_config(self.write_config(message_batch_quiet_ms=6000))
        with self.assertRaisesRegex(HubConfigError, "must not exceed"):
            load_hub_config(
                self.write_config(message_batch_quiet_ms=2000, message_batch_max_ms=1000)
            )

    def test_claude_auth_route_is_explicit_and_excludes_the_developer_profile(self) -> None:
        claude: dict[str, object] = {
            "agent_id": "claude",
            "display_name": "Claude",
            "telegram_username": "project_claude_bot",
            "runtime": "claude",
            "token_file": str(self.token),
            "terminal_enabled": False,
            "default_model": "sonnet",
        }

        def load(agent: dict[str, object], **overrides: object) -> HubConfig:
            return load_hub_config(
                self.write_config(
                    dispatch_mode="queue",
                    queue_runtime="external",
                    external_worker_agent_ids=["claude"],
                    agents=[agent],
                    **overrides,
                )
            )

        self.assertEqual(load(claude).agents[0].auth_route, "cpa")
        subscription: dict[str, object] = claude | {"auth_route": "subscription"}
        self.assertEqual(load(subscription).agents[0].auth_route, "subscription")
        for invalid in ("pool", "", None, True):
            with (
                self.subTest(auth_route=invalid),
                self.assertRaisesRegex(HubConfigError, "auth_route"),
            ):
                load(claude | {"auth_route": invalid})
        opencode = {
            "agent_id": "opencode",
            "display_name": "OpenCode",
            "telegram_username": "project_opencode_bot",
            "runtime": "opencode",
            "token_file": str(self.token),
            "terminal_enabled": False,
            "auth_route": "cpa",
        }
        with self.assertRaisesRegex(HubConfigError, "auth_route.*Claude"):
            load_hub_config(self.write_config(agents=[opencode]))
        permissions = {
            "tlive_config": "/home/example/private/tlive.json",
            "tlive_home": "/home/example/private/tlive",
            "provider_home": "/home/example/provider",
            "runtime_roots": ["/usr/bin"],
            "python_executable": "/usr/bin/python3",
            "hook_code_root": "/home/example/runtime",
            "bwrap_executable": "/usr/bin/bwrap",
            "private_paths": ["/home/example/private"],
        }
        for profile in ("editor", "workstation"):
            with self.subTest(profile=profile):
                config = load(
                    subscription, claude_file_permissions=permissions | {"profile": profile}
                )
                assert config.claude_file_permissions is not None
                self.assertEqual(config.claude_file_permissions.profile, profile)
        with self.assertRaisesRegex(HubConfigError, "subscription.*developer"):
            load(subscription, claude_file_permissions=permissions | {"profile": "developer"})
        mapped = subscription | {
            "subscription_token_by_project": {"alpha": "CLAUDE_CODE_OAUTH_TOKEN_SECOND"}
        }
        self.assertEqual(
            load(mapped).agents[0].subscription_token_by_project,
            (("alpha", "CLAUDE_CODE_OAUTH_TOKEN_SECOND"),),
        )
        self.assertEqual(load(subscription).agents[0].subscription_token_by_project, ())
        for agent in (
            claude | {"subscription_token_by_project": {"alpha": "CLAUDE_CODE_OAUTH_TOKEN_SECOND"}},
            subscription | {"subscription_token_by_project": {"alpha": "ANTHROPIC_API_KEY"}},
            subscription | {"subscription_token_by_project": {"alpha": "CLAUDE_CODE_OAUTH_TOKEN"}},
            subscription | {"subscription_token_by_project": ["alpha"]},
            subscription
            | {
                "subscription_token_by_project": {
                    "alpha": "CLAUDE_CODE_OAUTH_TOKEN_SECOND",
                    "beta": "CLAUDE_CODE_OAUTH_TOKEN_SECOND",
                }
            },
        ):
            with (
                self.subTest(agent=agent["subscription_token_by_project"]),
                self.assertRaisesRegex(HubConfigError, "subscription_token_by_project"),
            ):
                load(agent)
        with self.assertRaisesRegex(HubConfigError, "unregistered project"):
            load(
                subscription
                | {"subscription_token_by_project": {"beta": "CLAUDE_CODE_OAUTH_TOKEN_SECOND"}}
            )
        self.assertIsNotNone(
            load(claude, claude_file_permissions=permissions | {"profile": "developer"})
        )

    def test_rejects_inline_hub_bot_token(self) -> None:
        with self.assertRaisesRegex(HubConfigError, "inline token"):
            load_hub_config(
                self.write_config(
                    hub_bot={
                        "telegram_username": "project_hub_bot",
                        "token": "must-not-be-here",
                        "token_file": str(self.token),
                    }
                )
            )

    def test_rejects_hub_bot_username_that_collides_with_a_provider(self) -> None:
        with self.assertRaisesRegex(HubConfigError, "duplicates an agent"):
            load_hub_config(
                self.write_config(
                    hub_bot={
                        "telegram_username": "project_codex_bot",
                        "token_file": str(self.token),
                    }
                )
            )

    def test_rejects_hub_bot_token_file_shared_with_a_provider(self) -> None:
        with self.assertRaisesRegex(HubConfigError, "duplicates an agent token_file"):
            load_hub_config(
                self.write_config(
                    hub_bot={
                        "telegram_username": "project_hub_bot",
                        "token_file": str(self.token),
                    }
                )
            )

    def test_rejects_world_readable_hub_bot_token_file(self) -> None:
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o644)
        with self.assertRaisesRegex(HubConfigError, "token_file for hub_bot must have mode 0600"):
            load_hub_config(
                self.write_config(
                    hub_bot={
                        "telegram_username": "project_hub_bot",
                        "token_file": str(hub_token),
                    }
                )
            )

    def test_direct_messages_require_an_explicit_registered_project(self) -> None:
        config = load_hub_config(self.write_config(direct_message_project_id="alpha"))
        self.assertEqual(config.direct_message_project_id, "alpha")
        with self.assertRaisesRegex(HubConfigError, "direct_message_project_id"):
            load_hub_config(self.write_config(direct_message_project_id="missing"))

    def test_loads_single_operational_alert_topic_from_registered_hub_project(self) -> None:
        hub_token = self.base / "hub-token"
        hub_token.write_text("654321:hub-token-value", encoding="utf-8")
        hub_token.chmod(0o600)
        config = load_hub_config(
            self.write_config(
                projects=[
                    {"project_id": "hub", "telegram_chat_id": -1000000000001},
                    {"project_id": "alpha", "telegram_chat_id": -1001234567890},
                ],
                operational_alerts={"project_id": "hub", "telegram_thread_id": 41},
                hub_bot={
                    "telegram_username": "project_hub_bot",
                    "token_file": str(hub_token),
                },
                dispatch_mode="queue",
                queue_runtime="external",
                outbox_runtime="external",
            )
        )
        self.assertEqual(config.operational_alerts.telegram_chat_id, -1000000000001)
        self.assertEqual(config.operational_alerts.telegram_thread_id, 41)

    def test_rejects_operational_alert_destination_outside_registered_projects(self) -> None:
        with self.assertRaisesRegex(HubConfigError, "operational_alerts.project_id"):
            load_hub_config(
                self.write_config(
                    operational_alerts={"project_id": "missing", "telegram_thread_id": 41}
                )
            )

    def test_rejects_project_chat_as_operational_alert_destination(self) -> None:
        with self.assertRaisesRegex(HubConfigError, "must be hub"):
            load_hub_config(
                self.write_config(
                    operational_alerts={"project_id": "alpha", "telegram_thread_id": 41}
                )
            )

    def test_rejects_non_boolean_manage_codex_server(self) -> None:
        with self.assertRaisesRegex(HubConfigError, "manage_codex_server"):
            load_hub_config(self.write_config(manage_codex_server="no"))

    def test_rejects_retired_multi_auth_keys_before_any_path_access(self) -> None:
        retired = {
            "codex_multi_auth_dir": "/home/example/.codex/multi-auth",
            "codex_multi_auth_executable": "/home/example/.local/bin/codex-multi-auth",
            "codex_account_hints": {"1": "acc"},
        }
        cases = [*retired.items(), *((key, None) for key in retired)]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                # A missing registry proves the key is rejected before any path check.
                path = self.write_config(registry_path="/home/example/missing.json", **{key: value})
                with (
                    patch(
                        "hermes_codex_router.hub_config._absolute_path",
                        side_effect=AssertionError("path accessed before retirement check"),
                    ),
                    self.assertRaisesRegex(
                        HubConfigError, f"{key}: .*multi-auth.*ADR 0047"
                    ) as raised,
                ):
                    load_hub_config(path)
                self.assertNotIn("example", str(raised.exception))

    def test_rejects_codex_account_hints_through_the_generic_key(self) -> None:
        with self.assertRaisesRegex(HubConfigError, "Codex agent.*ADR 0047"):
            load_hub_config(self.write_config(provider_account_hints={"codex": ["abc"]}))

    def test_rejects_group_chat_id_that_is_not_supergroup_shaped(self) -> None:
        with self.assertRaisesRegex(HubConfigError, "telegram_chat_id"):
            load_hub_config(
                self.write_config(projects=[{"project_id": "alpha", "telegram_chat_id": 123}])
            )

    def test_allows_unbound_group_only_during_bootstrap(self) -> None:
        path = self.write_config(projects=[{"project_id": "alpha", "telegram_chat_id": None}])
        with self.assertRaisesRegex(HubConfigError, "unbound"):
            load_hub_config(path)
        config = load_hub_config(path, allow_unbound=True)
        self.assertIsNone(config.projects[0].telegram_chat_id)

    def test_rejects_world_readable_token_file(self) -> None:
        self.token.chmod(0o644)
        with self.assertRaisesRegex(HubConfigError, "0600"):
            load_hub_config(self.write_config())

    def test_rejects_token_surrounded_by_noncredential_text(self) -> None:
        self.token.write_text(
            "bot token 123456:secret-token-value for deployment", encoding="utf-8"
        )
        with self.assertRaisesRegex(HubConfigError, "malformed"):
            load_hub_config(self.write_config())

    def test_rejects_inline_token_field(self) -> None:
        agents = [
            {
                "agent_id": "codex",
                "display_name": "Codex",
                "telegram_username": "project_codex_bot",
                "runtime": "codex",
                "token": "must-not-be-here",
                "token_file": str(self.token),
            }
        ]
        with self.assertRaisesRegex(HubConfigError, "inline token"):
            load_hub_config(self.write_config(agents=agents))

    def test_rejects_managed_external_primary_codex(self) -> None:
        agents = [
            {
                "agent_id": "codex",
                "display_name": "Codex",
                "telegram_username": "project_codex_bot",
                "runtime": "codex",
                "managed_externally": True,
            }
        ]
        with self.assertRaisesRegex(HubConfigError, "codex cannot be managed_externally"):
            load_hub_config(self.write_config(agents=agents))

    def test_rejects_telegram_username_that_cannot_be_a_bot(self) -> None:
        agents = [
            {
                "agent_id": "opencode",
                "display_name": "OpenCode",
                "telegram_username": "opencode",
                "runtime": "opencode",
                "managed_externally": True,
            }
        ]
        with self.assertRaisesRegex(HubConfigError, "must end in bot"):
            load_hub_config(self.write_config(agents=agents))

    def test_loads_safe_agent_service_unit(self) -> None:
        agents = [
            {
                "agent_id": "opencode",
                "display_name": "OpenCode",
                "telegram_username": "project_opencode_bot",
                "runtime": "opencode",
                "managed_externally": True,
                "service_unit": "agents-projects-hub@opencode.service",
            }
        ]
        config = load_hub_config(self.write_config(agents=agents))
        self.assertEqual(
            config.require_agent("opencode").service_unit,
            "agents-projects-hub@opencode.service",
        )

    def test_rejects_unsafe_agent_service_unit(self) -> None:
        agents = [
            {
                "agent_id": "opencode",
                "display_name": "OpenCode",
                "telegram_username": "project_opencode_bot",
                "runtime": "opencode",
                "managed_externally": True,
                "service_unit": "../../opencode.service",
            }
        ]
        with self.assertRaisesRegex(HubConfigError, "service_unit"):
            load_hub_config(self.write_config(agents=agents))

    def test_state_parent_is_not_required_to_exist_during_config_parse(self) -> None:
        missing = self.base / "private" / "state.db"
        config = load_hub_config(self.write_config(state_path=str(missing)))
        self.assertEqual(config.state_path, missing.resolve())

    def test_loads_explicit_terminal_backend(self) -> None:
        config = load_hub_config(
            self.write_config(
                terminal={"backend": "linux", "program": "kitty", "wsl_distro": "Ubuntu"}
            )
        )
        self.assertEqual(config.terminal.backend, "linux")
        self.assertEqual(config.terminal.program, "kitty")

    def test_loads_recovery_plane_without_embedding_credentials(self) -> None:
        hermes_config = self.base / "hermes.yaml"
        tlive_config = self.base / "tlive.json"
        hermes_config.write_text("model: provider-selected\n", encoding="utf-8")
        tlive_config.write_text("{}\n", encoding="utf-8")
        hermes_config.chmod(0o600)
        tlive_config.chmod(0o600)
        config = load_hub_config(
            self.write_config(
                recovery_plane={
                    "enabled": True,
                    "hermes_service": "hermes-gateway.service",
                    "tlive_service": "tlive.service",
                    "hermes_config_path": str(hermes_config),
                    "tlive_config_path": str(tlive_config),
                }
            )
        )
        self.assertTrue(config.recovery_plane.enabled)
        self.assertEqual(config.recovery_plane.hermes_service, "hermes-gateway.service")
        self.assertEqual(config.recovery_plane.tlive_config_path, tlive_config.resolve())
        self.assertEqual(config.recovery_plane.hermes_notify_target, "telegram")

    def test_tlive_off_requires_full_codex_and_no_confined_claude(self) -> None:
        # ADR 0116: the owner may switch tlive off only where nothing asks a human through it.
        hermes_config = self.base / "hermes.yaml"
        hermes_config.write_text("model: provider-selected\n", encoding="utf-8")
        hermes_config.chmod(0o600)
        recovery = {
            "enabled": True,
            "hermes_config_path": str(hermes_config),
            # A dormant path for switching back: never resolved or opened while off.
            "tlive_config_path": str(self.base / "absent" / "tlive.json"),
        }
        queue = {
            "dispatch_mode": "queue",
            "queue_runtime": "external",
            "external_worker_agent_ids": ["codex"],
        }
        self.assertTrue(load_hub_config(self.write_config()).tlive_enabled)
        config = load_hub_config(
            self.write_config(
                recovery_plane=recovery,
                tlive_enabled=False,
                codex_permission_profile="full",
                **queue,
            )
        )
        self.assertFalse(config.tlive_enabled)
        self.assertTrue(config.recovery_plane.enabled)
        self.assertIsNone(config.recovery_plane.tlive_config_path)
        self.assertEqual(config.recovery_plane.hermes_config_path, hermes_config.resolve())
        for profile in (None, "example-project-policy"):
            with (
                self.subTest(profile=profile),
                self.assertRaisesRegex(HubConfigError, "tlive_enabled.*full"),
            ):
                load_hub_config(
                    self.write_config(
                        tlive_enabled=False, codex_permission_profile=profile, **queue
                    )
                )
        for value in (0, "false", None):
            with self.subTest(value=value), self.assertRaisesRegex(HubConfigError, "boolean"):
                load_hub_config(
                    self.write_config(tlive_enabled=value, codex_permission_profile="full", **queue)
                )
        # Switched on, the path must still exist as before.
        with self.assertRaisesRegex(HubConfigError, "tlive_config_path"):
            load_hub_config(self.write_config(recovery_plane=recovery))

    def test_tlive_off_refuses_confined_claude_permission_profiles(self) -> None:
        claude_token = self.base / "claude-token"
        claude_token.write_text("123457:secret-token-value", encoding="utf-8")
        claude_token.chmod(0o600)
        claude = {
            "agent_id": "claude",
            "display_name": "Claude",
            "telegram_username": "project_claude_bot",
            "runtime": "claude",
            "token_file": str(claude_token),
            "terminal_enabled": False,
            "default_model": "sonnet",
        }
        codex = {
            "agent_id": "codex",
            "display_name": "Codex",
            "telegram_username": "project_codex_bot",
            "runtime": "codex",
            "token_file": str(self.token),
            "terminal_enabled": True,
        }
        confined: dict[str, object] = {
            "tlive_config": "/home/example/private/tlive.json",
            "tlive_home": "/home/example/private/tlive",
            "provider_home": "/home/example/provider",
            "runtime_roots": ["/usr/bin"],
            "python_executable": "/usr/bin/python3",
            "hook_code_root": "/home/example/runtime",
            "bwrap_executable": "/usr/bin/bwrap",
            "private_paths": ["/home/example/private"],
        }

        def load(permissions: dict[str, object]) -> HubConfig:
            return load_hub_config(
                self.write_config(
                    dispatch_mode="queue",
                    queue_runtime="external",
                    external_worker_agent_ids=["codex", "claude"],
                    agents=[codex, claude],
                    codex_permission_profile="full",
                    tlive_enabled=False,
                    claude_file_permissions=permissions,
                )
            )

        # Confined profiles take human permission receipts through tlive.
        for profile in ("editor", "developer", "workstation"):
            with (
                self.subTest(profile=profile),
                self.assertRaisesRegex(HubConfigError, "tlive_enabled.*confined"),
            ):
                load(confined | {"profile": profile})
        host = load({"profile": "host", "provider_home": "/home/example/provider"})
        self.assertFalse(host.tlive_enabled)

    def test_rejects_unsafe_recovery_service_unit(self) -> None:
        with self.assertRaisesRegex(HubConfigError, "hermes_service"):
            load_hub_config(
                self.write_config(
                    recovery_plane={
                        "enabled": True,
                        "hermes_service": "../../escape.service",
                    }
                )
            )

    def test_loads_private_runtime_home_for_isolated_provider_account(self) -> None:
        runtime_home = self.base / "gemini-account-a"
        runtime_home.mkdir(mode=0o700)
        agent = {
            "agent_id": "gemini-a",
            "display_name": "Gemini A",
            "telegram_username": "project_gemini_a_bot",
            "runtime": "gemini",
            "managed_externally": True,
            "runtime_home": str(runtime_home),
        }
        config = load_hub_config(self.write_config(agents=[agent]))
        self.assertEqual(config.require_agent("gemini-a").runtime_home, runtime_home.resolve())

    def test_rejects_world_readable_runtime_home(self) -> None:
        runtime_home = self.base / "gemini-account-a"
        runtime_home.mkdir(mode=0o755)
        runtime_home.chmod(0o755)
        agent = {
            "agent_id": "gemini-a",
            "display_name": "Gemini A",
            "telegram_username": "project_gemini_a_bot",
            "runtime": "gemini",
            "managed_externally": True,
            "runtime_home": str(runtime_home),
        }
        with self.assertRaisesRegex(HubConfigError, "runtime_home.*0700"):
            load_hub_config(self.write_config(agents=[agent]))

    def test_catalog_route_environment_only_for_route_checked_runtimes(self) -> None:
        route = self.base / "route.environment"
        codex = {
            "agent_id": "codex",
            "display_name": "Codex",
            "telegram_username": "project_codex_bot",
            "runtime": "codex",
            "token_file": str(self.token),
            "terminal_enabled": True,
            "catalog_route_environment": str(route),
        }
        config = load_hub_config(self.write_config(agents=[codex]))
        # The file is read on each check; a missing one only means "route unknown".
        self.assertEqual(config.require_agent("codex").catalog_route_environment, route)
        hermes = {
            "agent_id": "hermes",
            "display_name": "Hermes",
            "telegram_username": "project_hermes_bot",
            "runtime": "hermes",
            "managed_externally": True,
            "terminal_enabled": False,
            "catalog_route_environment": str(route),
        }
        with self.assertRaisesRegex(HubConfigError, "catalog_route_environment"):
            load_hub_config(self.write_config(agents=[codex, hermes]))
        with self.assertRaisesRegex(HubConfigError, "absolute"):
            load_hub_config(
                self.write_config(agents=[dict(codex, catalog_route_environment="route.env")])
            )


if __name__ == "__main__":
    unittest.main()

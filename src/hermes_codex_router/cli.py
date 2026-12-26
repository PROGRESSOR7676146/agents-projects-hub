from __future__ import annotations

import argparse
import asyncio
import json
import os
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Sequence

from . import (
    artifact_capabilities,
    artifact_loss_cli,
    delivery_control_cli,
    delivery_hold_cli,
    delivery_policy_cli,
    installed_backup_cli,
    project_admin,
    registry_recovery,
)
from .acceptance_actor import (
    AcceptanceActorError,
    load_acceptance_actor_config,
    login_acceptance_actor,
    run_acceptance_checks,
)
from .command_menu import configure_public_commands
from .deployment_manifest import (
    create_deployment_manifest,
    verify_deployment_manifest,
)
from .diagnostic_log import configure_process_logging, survived
from .diagnostics import run_doctor
from .external_runtime import take_claude_subscription_tokens
from .external_service import ExternalAgentService
from .external_worker import ExternalQueueWorker
from .hub_config import (
    HubConfigError,
    load_controller_config,
    load_external_worker_config,
    load_hub_config,
    load_outbox_sender_config,
    load_project_provisioner_config,
    load_provider_service_config,
)
from .indeterminate_audit import (
    classify_indeterminate_jobs,
    write_private_indeterminate_report,
)
from .installed_backup import backup_installation
from .lifecycle import stop_on_signals
from .migrations import backup_database, migrate_database
from .monitoring import run_monitor_once
from .outbox_sender import TelegramOutboxSender
from .outcome_cli import add_outcome_parser, outcome_command
from .pilot import run_codex_pilot
from .project_admin import add_project, registry_lock, set_project_enabled
from .project_onboarding import ProjectOnboardingStore
from .project_provisioner import (
    ProjectProvisioner,
    ProjectProvisioningError,
    login_project_provisioner,
)
from .registry import RegistryError, load_registry, validate_execution_root
from .release_dry_run import report_dict, run_release_dry_run
from .release_identity import CURRENT_RELEASE
from .runtime_health import project_runtime_health
from .service import ProjectHubService
from .state import HubState, StateError
from .worker_control_cli import add_worker_parsers, worker_control_command
from .worker_control_socket import worker_control_session
from .worker_identity import worker_instance_id
from .worker_process_lock import worker_process_lock
from .worktrees import WorktreeError, cleanup_worktree, create_worktree


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agents-projects-hub")
    commands = parser.add_subparsers(dest="command", required=True)
    add_outcome_parser(commands)

    session = commands.add_parser("session", help="explicit local provider-session binding")
    session_commands = session.add_subparsers(dest="session_command", required=True)
    attach = session_commands.add_parser(
        "attach-codex", help="preview or attach an exact saved Codex thread"
    )
    attach.add_argument("config", type=Path)
    attach.add_argument("--project", required=True)
    attach.add_argument("--chat-id", required=True, type=int)
    attach.add_argument("--thread-id", required=True, type=int)
    attach.add_argument("--codex-thread-id", required=True)
    attach.add_argument("--model")
    attach.add_argument("--effort")
    attach.add_argument("--replace-session")
    attach.add_argument("--apply", action="store_true")
    attach.add_argument("--confirm-cli-closed", action="store_true")
    attach.add_argument("--json", action="store_true")
    reconcile_local = session_commands.add_parser(
        "reconcile-existing-local",
        help="preview or claim an exact already opened Codex session without launching CLI",
    )
    reconcile_local.add_argument("config", type=Path)
    reconcile_local.add_argument("--session-id", required=True)
    reconcile_local.add_argument("--provider-thread-id", required=True)
    reconcile_local.add_argument("--old-job-id", required=True)
    reconcile_local.add_argument("--generation", required=True, type=int)
    reconcile_local.add_argument("--root", required=True, type=Path)
    reconcile_local.add_argument("--apply", action="store_true")
    reconcile_local.add_argument("--confirm-cli-closed", action="store_true")
    reconcile_local.add_argument("--confirm-remote-idle", action="store_true")
    connect = session_commands.add_parser(
        "connect", help="choose a saved Codex session and issue a Telegram code"
    )
    connect.add_argument("config", nargs="?", type=Path)
    connect.add_argument("--owner-user-id", type=int)
    connect.add_argument("--project")
    connect.add_argument("--codex-thread-id")
    connect.add_argument("--json", action="store_true")

    validate = commands.add_parser("validate", help="validate a local project registry")
    validate.add_argument("registry", type=Path)
    validate.add_argument("--allow-missing", action="store_true")

    validate_hub = commands.add_parser("validate-hub", help="validate Project Hub config")
    validate_hub.add_argument("config", type=Path)
    validate_hub.add_argument("--allow-unbound", action="store_true")

    pilot = commands.add_parser("pilot", help="run one bound Codex/Telegram pilot turn")
    pilot.add_argument("config", type=Path)
    pilot.add_argument("--project", required=True)
    pilot.add_argument("--chat-id", required=True, type=int)
    pilot.add_argument("--thread-id", required=True, type=int)
    pilot.add_argument("--topic-title", required=True)

    serve = commands.add_parser("serve", help="run the managed Codex Telegram bot")
    serve.add_argument("config", type=Path)
    serve.add_argument("--agent", default="codex")

    controller = commands.add_parser("controller", help="run central Hub group ingress")
    controller.add_argument("config", type=Path)

    add_worker_parsers(commands)

    sender = commands.add_parser("sender", help="deliver external-worker Telegram outbox")
    sender.add_argument("config", type=Path)
    sender.add_argument("--poll-seconds", type=float, default=0.2)

    doctor = commands.add_parser("doctor", help="run local deployment diagnostics")
    doctor.add_argument("config", type=Path)

    status = commands.add_parser("status", help="print persisted topic/session status")
    status.add_argument("config", type=Path)

    indeterminate_audit = commands.add_parser(
        "indeterminate-audit",
        help="classify uncertain provider jobs without replaying them",
    )
    indeterminate_audit.add_argument("config", type=Path)
    indeterminate_audit.add_argument("--output", type=Path)

    indeterminate_resolve = commands.add_parser(
        "indeterminate-resolve",
        help="record an immutable operator resolution for one uncertain job",
    )
    indeterminate_resolve.add_argument("config", type=Path)
    indeterminate_resolve.add_argument("job_id")
    indeterminate_resolve.add_argument(
        "--resolution",
        required=True,
        choices=("acknowledged", "superseded", "externally_completed"),
    )

    commands.add_parser("release-info", help="print embedded package release identity")

    release_manifest = commands.add_parser(
        "release-manifest", help="create or verify an immutable deployment manifest"
    )
    manifest_commands = release_manifest.add_subparsers(dest="manifest_command", required=True)
    installed_backup_cli.add_manifest_parsers(manifest_commands)
    manifest_create = manifest_commands.add_parser("create")
    manifest_create.add_argument("manifest", type=Path)
    manifest_create.add_argument("--active-artifact", required=True, type=Path)
    manifest_create.add_argument("--rollback-artifact", required=True, type=Path)
    manifest_create.add_argument("--config", required=True, type=Path)
    manifest_create.add_argument("--backup", required=True, type=Path)
    manifest_verify = manifest_commands.add_parser("verify")
    manifest_verify.add_argument("manifest", type=Path)
    manifest_verify.add_argument("--state", type=Path)

    release_dry_run = commands.add_parser(
        "release-dry-run", help="exercise rollout and rollback on generated temporary state"
    )
    release_dry_run.add_argument("--active-artifact", required=True, type=Path)
    release_dry_run.add_argument("--rollback-artifact", required=True, type=Path)

    migrate = commands.add_parser("migrate", help="migrate a state database safely")
    migrate.add_argument("state", type=Path)
    migrate.add_argument("--no-backup", action="store_true")
    delivery_hold_cli.add_parser(commands)
    delivery_control_cli.add_parser(commands)
    delivery_policy_cli.add_parser(commands)
    artifact_loss_cli.add_parser(commands)

    backup = commands.add_parser("backup", help="create an SQLite-consistent state backup")
    backup.add_argument("state", type=Path)
    backup.add_argument("destination", nargs="?", type=Path)
    backup.add_argument("--installed-manifest", type=Path)

    monitor = commands.add_parser("monitor", help="evaluate operational alerts once")
    monitor.add_argument("config", type=Path)
    monitor.add_argument("--notify", action="store_true")
    monitor.add_argument("--repair", action="store_true")
    monitor.add_argument("--cooldown-seconds", type=int, default=3600)

    telegram_commands = commands.add_parser(
        "telegram-commands", help="check or synchronize the public Telegram command menu"
    )
    telegram_commands.add_argument("config", type=Path)
    telegram_commands.add_argument("--sync", action="store_true")

    e2e_validate = commands.add_parser(
        "e2e-validate", help="validate a private Telegram acceptance-actor config"
    )
    e2e_validate.add_argument("config", type=Path)
    e2e_login = commands.add_parser(
        "e2e-login", help="authorize the dedicated Telegram acceptance user"
    )
    e2e_login.add_argument("config", type=Path)
    e2e_run = commands.add_parser(
        "e2e-run", help="run bounded checks from the dedicated Telegram acceptance user"
    )
    e2e_run.add_argument("config", type=Path)

    project_provision_login = commands.add_parser(
        "project-provision-login",
        help="authorize the owner Telegram session used for project-group creation",
    )
    project_provision_login.add_argument("config", type=Path)
    project_provisioner = commands.add_parser(
        "project-provisioner",
        help="run the durable project and Telegram-group provisioning worker",
    )
    project_provisioner.add_argument("config", type=Path)
    project_provisioner.add_argument("--once", action="store_true")
    project_provisioner.add_argument("--poll-seconds", type=float, default=2.0)
    project_provision_reconcile = commands.add_parser(
        "project-provision-reconcile",
        help="resume one inspected unknown provisioning workflow",
    )
    project_provision_reconcile.add_argument("config", type=Path)
    project_provision_reconcile.add_argument("workflow_id")
    project_provision_reconcile.add_argument("--chat-id", required=True, type=int)
    project_provision_reconcile.add_argument("--access-hash", required=True, type=int)
    project_provision_reconcile.add_argument("--confirm", required=True)
    project_provision_resume = commands.add_parser(
        "project-provision-resume",
        help="resume one blocked provisioning workflow after local correction",
    )
    project_provision_resume.add_argument("config", type=Path)
    project_provision_resume.add_argument("workflow_id")
    project_provision_resume.add_argument("--confirm", required=True)
    project_command_retry = commands.add_parser(
        "project-command-retry",
        help="reset one exhausted project command-scope task after local correction",
    )
    project_command_retry.add_argument("config", type=Path)
    project_command_retry.add_argument("--chat-id", required=True, type=int)
    project_command_retry.add_argument("--bot-identity", required=True)
    project_command_retry.add_argument("--confirm", required=True)

    project_admin.add_project_parser(commands)
    registry_recovery.add_parser(commands)

    _add_lane_commands(commands)
    return parser


def _add_lane_commands(commands: argparse._SubParsersAction) -> None:
    lane = commands.add_parser("lane", help="manage worktree-backed parallel lanes")
    lane_commands = lane.add_subparsers(dest="lane_command", required=True)
    lane_list = lane_commands.add_parser("list")
    lane_list.add_argument("config", type=Path)
    isolate = lane_commands.add_parser(
        "isolate", help="preview or rotate an idle topic into a new worktree"
    )
    isolate.add_argument("config", type=Path)
    isolate.add_argument("--chat-id", required=True, type=int)
    isolate.add_argument("--thread-id", required=True, type=int)
    isolate.add_argument("--confirm-archive", metavar="ACTIVE_SESSION_ID")
    isolate.add_argument("--summary-stdin", action="store_true")
    lane_create = lane_commands.add_parser("create")
    lane_create.add_argument("config", type=Path)
    lane_create.add_argument("--project", required=True)
    lane_create.add_argument("--lane", required=True)
    lane_create.add_argument("--branch")
    lane_archive = lane_commands.add_parser("archive")
    lane_archive.add_argument("config", type=Path)
    lane_archive.add_argument("--lane", required=True)
    lane_bind = lane_commands.add_parser("bind")
    lane_bind.add_argument("config", type=Path)
    lane_bind.add_argument("--lane", required=True)
    lane_bind.add_argument("--chat-id", required=True, type=int)
    lane_bind.add_argument("--thread-id", required=True, type=int)
    lane_bind.add_argument("--confirm", required=True)
    lane_cleanup = lane_commands.add_parser("cleanup")
    lane_cleanup.add_argument("config", type=Path)
    lane_cleanup.add_argument("--lane", required=True)
    lane_cleanup.add_argument("--confirm", required=True)


def _print(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _project_command(args: argparse.Namespace) -> int:
    if args.project_command == "list":
        registry = load_registry(args.registry)
        _print(
            {
                "ok": True,
                "projects": [
                    {
                        "project_id": item.project_id,
                        "display_name": item.display_name,
                        "root": str(item.root),
                        "enabled": item.enabled,
                    }
                    for item in registry.projects
                ],
            }
        )
        return 0
    if args.project_command == "add":
        add_project(
            args.registry,
            project_id=args.id,
            display_name=args.name,
            topic_name=args.topic,
            root=args.root,
        )
        _print({"ok": True, "project_id": args.id})
        return 0
    enabled = args.project_command == "enable"
    set_project_enabled(args.registry, args.project_id, enabled)
    _print({"ok": True, "project_id": args.project_id, "enabled": enabled})
    return 0


def _lane_command(args: argparse.Namespace) -> int:
    config = load_hub_config(args.config)
    state = HubState.open(
        config.state_path, codex_permission_profile=config.codex_permission_profile
    )
    try:
        if args.lane_command == "list":
            _print({"ok": True, "lanes": state.list_lanes()})
            return 0
        if args.lane_command == "isolate":
            from .topic_workspaces import isolate_topic

            topic = state.find_topic(args.chat_id, args.thread_id)
            if (
                not topic
                or topic.thread_id <= 1
                or topic.chat_id >= 0
                or topic.project_id not in config.topic_worktree_projects
            ):
                raise WorktreeError("expected a registered secondary topic with worktrees enabled")
            active = state.active_session(topic.topic_id)
            if not active or state.active_lane_for_topic(topic.topic_id):
                raise WorktreeError("expected an active session without a worktree")
            if args.confirm_archive is None:
                _print(
                    {
                        "ok": True,
                        "preview": "archive active and satellite sessions, keep history, start fresh in a separate worktree",
                        "active_session_id": active.session_id,
                        "topic": topic.title,
                    }
                )
                return 0
            import sys

            summary = sys.stdin.read(2001) if args.summary_stdin else None
            if summary is not None and len(summary) > 2000:
                raise WorktreeError("rotation summary exceeds 2000 characters")
            isolate_topic(
                config, state, topic, expected_session_id=args.confirm_archive, summary=summary
            )
            _print({"ok": True, "lane": state.active_lane_for_topic(topic.topic_id)})
            return 0
        if args.lane_command == "archive":
            lane = state.get_lane(args.lane)
            if lane["topic_id"] is None:
                state.archive_lane(args.lane)
            else:
                with registry_lock(config.registry_path):
                    registry = load_registry(config.registry_path)
                    try:
                        project = registry.require_project(str(lane["project_id"]))
                    except KeyError:
                        raise WorktreeError("lane project is unknown or disabled") from None
                    root = validate_execution_root(registry, project)
                    state.archive_lane(args.lane, project_id=project.project_id, project_root=root)
            _print({"ok": True, "lane_id": args.lane, "status": "archived"})
            return 0
        if args.lane_command == "bind":
            expected = f"{args.chat_id}:{args.thread_id}"
            if args.confirm != expected:
                raise WorktreeError(f"binding confirmation must equal {expected}")
            topic = state.find_topic(args.chat_id, args.thread_id)
            if topic is None:
                raise WorktreeError("Telegram topic must be observed before lane binding")
            lane = state.bind_lane(args.lane, topic.topic_id)
            _print(
                {
                    "ok": True,
                    "lane_id": args.lane,
                    "chat_id": args.chat_id,
                    "thread_id": args.thread_id,
                    "topic_id": lane["topic_id"],
                }
            )
            return 0
        if args.lane_command == "cleanup":
            if args.confirm != args.lane:
                raise WorktreeError("cleanup confirmation must exactly equal the lane id")
            lane = state.get_lane(args.lane)
            if lane["status"] != "archived":
                raise WorktreeError("archive the lane before cleanup")
            if lane["cleaned_at"] is not None:
                raise WorktreeError("lane worktree was already cleaned")
            registry = load_registry(config.registry_path)
            project = registry.require_project(str(lane["project_id"]))
            state.require_lane_cleanup(args.lane)
            cleanup_worktree(
                project,
                args.lane,
                recorded_path=Path(str(lane["worktree_path"])),
            )
            state.mark_lane_cleaned(args.lane)
            _print(
                {
                    "ok": True,
                    "lane_id": args.lane,
                    "status": "cleaned",
                    "branch_retained": lane["branch_name"],
                }
            )
            return 0
        registry = load_registry(config.registry_path)
        project = registry.require_project(args.project)
        path, branch = create_worktree(project, args.lane, branch_name=args.branch)
        state.register_lane(
            lane_id=args.lane,
            project_id=project.project_id,
            worktree_path=path,
            branch_name=branch,
        )
        _print(
            {
                "ok": True,
                "lane_id": args.lane,
                "project_id": project.project_id,
                "path": str(path),
                "branch": branch,
            }
        )
        return 0
    finally:
        state.close()


def _session_command(args: argparse.Namespace) -> int:
    if args.session_command == "reconcile-existing-local":
        from .existing_local_reconciliation import reconcile_existing_local

        try:
            result = reconcile_existing_local(
                load_external_worker_config(args.config),
                session_id=args.session_id,
                provider_thread_id=args.provider_thread_id,
                old_job_id=args.old_job_id,
                expected_generation=args.generation,
                expected_root=args.root,
                apply=args.apply,
                confirm_cli_closed=args.confirm_cli_closed,
                confirm_remote_idle=args.confirm_remote_idle,
            )
        except Exception as exc:
            _print(
                {
                    "format_version": 1,
                    "ok": False,
                    "reason_code": (
                        str(exc)[:180] if isinstance(exc, StateError) else type(exc).__name__
                    ),
                }
            )
            return 2
        _print({"format_version": 1, "ok": True, **asdict(result)})
        return 0
    if args.session_command == "connect":
        from .session_connect_cli import ConnectCliError, prepare_connect_code

        if args.config is None:
            _print(
                {
                    "format_version": 1,
                    "ok": False,
                    "reason_code": "configuration_required",
                }
            )
            return 2
        try:
            config = load_external_worker_config(args.config)
            result = prepare_connect_code(
                config,
                owner_user_id=args.owner_user_id,
                project_id=args.project,
                codex_thread_id=args.codex_thread_id,
                interactive=not args.json,
            )
        except ConnectCliError as exc:
            _print({"format_version": 1, "ok": False, "reason_code": exc.reason})
            return exc.exit_code
        except (ValueError, KeyError, OSError):
            _print(
                {
                    "format_version": 1,
                    "ok": False,
                    "reason_code": "configuration_invalid",
                }
            )
            return 2
        _print(result)
        return 0
    from .codex_session_adoption import AdoptionError, attach_codex_session

    try:
        config = load_external_worker_config(args.config)
        result = attach_codex_session(
            config,
            project_id=args.project,
            chat_id=args.chat_id,
            thread_id=args.thread_id,
            codex_thread_id=args.codex_thread_id,
            model=args.model,
            effort=args.effort,
            replace_session=args.replace_session,
            apply=args.apply,
            confirm_cli_closed=args.confirm_cli_closed,
        )
    except AdoptionError as exc:
        _print({"format_version": 1, "ok": False, "reason_code": exc.reason})
        return exc.exit_code
    except (ValueError, KeyError, OSError):
        _print({"format_version": 1, "ok": False, "reason_code": "configuration_invalid"})
        return 2
    _print(result)
    return 0


def _validate_hub_command(args: argparse.Namespace) -> int:
    config = load_hub_config(args.config, allow_unbound=args.allow_unbound)
    from .hub_config import read_telegram_token
    from .personal_chats import verify_bot

    registry = load_registry(config.registry_path)
    for route in config.personal_chats:
        agent = config.require_agent(route.agent_id)
        assert agent.token_file is not None
        verify_bot(route, read_telegram_token(agent.token_file, agent.agent_id))
        route.registry(registry, agent.display_name)
    _print(
        {
            "ok": True,
            "attended_install_configured": config.attended_install is not None,
            "projects": [project.project_id for project in config.projects],
            "agents": [agent.agent_id for agent in config.agents],
        }
    )
    return 0


def _serve_command(args: argparse.Namespace) -> int:
    config = load_provider_service_config(args.config, args.agent)
    from .personal_chats import for_agent

    service = (
        ProjectHubService(
            config,
            ingress_identity=args.agent,
            direct_messages_only=config.hub_bot is not None,
        )
        if args.agent == "codex" or for_agent(config, args.agent) is not None
        else ExternalAgentService(config, args.agent, direct_messages_only=True)
    )
    with stop_on_signals(service, cleanup=service.close):
        service.run_forever()
    return 0


def _controller_command(args: argparse.Namespace) -> int:
    config = load_controller_config(args.config)
    service = ProjectHubService(
        config,
        ingress_identity="hub" if config.hub_bot is not None else "codex",
    )
    with stop_on_signals(service, cleanup=service.close):
        service.run_forever()
    return 0


def _worker_command(args: argparse.Namespace) -> int:
    # Before anything else runs, so no helper ever inherits a Claude account
    # token; only the Claude adapter receives them (ADR 0082).
    tokens = take_claude_subscription_tokens(os.environ)
    config = load_external_worker_config(args.config)
    slot_count = config.worker_count_for_agent(args.agent)
    if not 1 <= args.slot <= slot_count:
        raise HubConfigError("worker slot is not configured for this agent")
    worker_id = worker_instance_id(args.agent, args.slot)
    with worker_process_lock(config.state_path, worker_id):
        worker = ExternalQueueWorker(
            config, args.agent, worker_slot=args.slot, claude_subscription_tokens=tokens
        )

        def close_worker() -> None:
            try:
                worker.close()
            except Exception as error:
                survived("external_worker.shutdown", error)
                raise RuntimeError("worker cleanup is unconfirmed") from None

        with stop_on_signals(worker, cleanup=close_worker):
            with worker_control_session(
                args.drain_control_socket, worker_id=worker_id, worker=worker
            ):
                worker.run_forever(poll_seconds=args.poll_seconds)
        _print({**worker.shutdown_receipt(), "release": asdict(CURRENT_RELEASE)})
    return 0


def _sender_command(args: argparse.Namespace) -> int:
    sender = TelegramOutboxSender(load_outbox_sender_config(args.config))
    with stop_on_signals(sender, cleanup=sender.close):
        sender.run_forever(poll_seconds=args.poll_seconds)
    return 0


def _pilot_command(args: argparse.Namespace) -> int:
    result = run_codex_pilot(
        load_hub_config(args.config),
        project_id=args.project,
        chat_id=args.chat_id,
        thread_id=args.thread_id,
        topic_title=args.topic_title,
    )
    _print(
        {
            "ok": True,
            "local_session_id": result.local_session_id,
            "provider_session_id": result.provider_session_id,
            "telegram_message_id": result.telegram_message_id,
            "terminal_name": result.terminal_name,
        }
    )
    return 0


def _doctor_command(args: argparse.Namespace) -> int:
    result = run_doctor(load_hub_config(args.config), include_codex_comparison=True)
    _print(result)
    return 0 if result["ok"] else 1


def _status_command(args: argparse.Namespace) -> int:
    config = load_hub_config(args.config)
    state = HubState.open_read_only(config.state_path)
    try:
        result = {"ok": True, **state.status_snapshot()}
        result["runtime_health"] = project_runtime_health(state, config)
        _print(result)
    finally:
        state.close()
    return 0


def _indeterminate_audit_command(args: argparse.Namespace) -> int:
    config = load_external_worker_config(args.config)
    report = classify_indeterminate_jobs(config.state_path)
    if args.output is not None:
        write_private_indeterminate_report(args.output, report)
    _print(
        {
            "ok": True,
            "total": report["total"],
            "evidence": report["evidence"],
            "notice_status": report["notice_status"],
            "resolution_status": report["resolution_status"],
            "resolutions": report["resolutions"],
            "productive_replay_authorized": False,
            "report_written": args.output is not None,
        }
    )
    return 0


def _indeterminate_resolve_command(args: argparse.Namespace) -> int:
    config = load_external_worker_config(args.config)
    state = HubState.open(
        config.state_path, codex_permission_profile=config.codex_permission_profile
    )
    try:
        created = state.resolve_indeterminate_job(args.job_id, args.resolution)
    finally:
        state.close()
    _print(
        {
            "ok": True,
            "job_id": args.job_id,
            "resolution": args.resolution,
            "created": created,
            "productive_replay_authorized": False,
        }
    )
    return 0


def _release_info_command(args: argparse.Namespace) -> int:
    _print(
        {
            "ok": CURRENT_RELEASE.verified,
            **asdict(CURRENT_RELEASE),
            "remote_delivery_hold_recovery": artifact_capabilities.REMOTE_DELIVERY_HOLD_RECOVERY,
            "remote_uncertain_decision": artifact_capabilities.REMOTE_UNCERTAIN_DECISION,
            "receipt_bound_artifact_cleanup": artifact_capabilities.RECEIPT_BOUND_ARTIFACT_CLEANUP,
            "explicit_artifact_loss_declaration": artifact_capabilities.EXPLICIT_ARTIFACT_LOSS_DECLARATION,
            "agent_mail": artifact_capabilities.AGENT_MAIL,
            "paired_handoff": artifact_capabilities.PAIRED_HANDOFF_MODE,
        }
    )
    return 0 if CURRENT_RELEASE.verified else 1


def _release_manifest_command(args: argparse.Namespace) -> int:
    if args.manifest_command in {"installed", "inspect-backup", "backup-inputs"}:
        _print({"ok": True, **installed_backup_cli.inspect_command(args)})
        return 0
    if args.manifest_command == "create":
        manifest = create_deployment_manifest(
            args.manifest,
            active_artifact=args.active_artifact,
            rollback_artifact=args.rollback_artifact,
            configuration=args.config,
            state_backup=args.backup,
        )
    else:
        manifest = verify_deployment_manifest(args.manifest, state_path=args.state)
    _print({"ok": True, **asdict(manifest)})
    return 0


def _release_dry_run_command(args: argparse.Namespace) -> int:
    _print(report_dict(run_release_dry_run(args.active_artifact, args.rollback_artifact)))
    return 0


def _migrate_command(args: argparse.Namespace) -> int:
    result = migrate_database(args.state, create_backup=not args.no_backup)
    _print(
        {
            "ok": True,
            "previous_version": result.previous_version,
            "current_version": result.current_version,
            "backup_path": str(result.backup_path) if result.backup_path else None,
        }
    )
    return 0


def _backup_command(args: argparse.Namespace) -> int:
    if args.installed_manifest is not None:
        if args.destination is None:
            raise ValueError("installed backup requires an exclusive destination directory")
        _print(
            {
                "ok": True,
                **backup_installation(
                    args.installed_manifest, args.destination, state_path=args.state
                ),
            }
        )
        return 0
    destination = backup_database(args.state, args.destination)
    _print({"ok": True, "backup_path": str(destination)})
    return 0


def _monitor_command(args: argparse.Namespace) -> int:
    if args.cooldown_seconds < 0:
        raise ValueError("cooldown-seconds cannot be negative")
    result = run_monitor_once(
        load_hub_config(args.config),
        notify=args.notify,
        repair=args.repair,
        cooldown_seconds=args.cooldown_seconds,
    )
    _print(result)
    return 0


def _telegram_commands_command(args: argparse.Namespace) -> int:
    result = configure_public_commands(load_hub_config(args.config), sync=args.sync)
    _print(result)
    return 0 if result["ok"] else 1


def _e2e_validate_command(args: argparse.Namespace) -> int:
    config = load_acceptance_actor_config(args.config)
    _print({"ok": True, "checks": list(config.checks)})
    return 0


def _e2e_login_command(args: argparse.Namespace) -> int:
    result = asyncio.run(
        login_acceptance_actor(load_acceptance_actor_config(args.config, require_identity=False))
    )
    _print(result)
    return 0


def _e2e_run_command(args: argparse.Namespace) -> int:
    result = asyncio.run(run_acceptance_checks(load_acceptance_actor_config(args.config)))
    _print(result)
    return 0 if result["ok"] else 1


def _project_provision_login_command(args: argparse.Namespace) -> int:
    result = asyncio.run(
        login_project_provisioner(
            load_project_provisioner_config(args.config, require_identity=False)
        )
    )
    _print(result)
    return 0


def _project_provisioner_command(args: argparse.Namespace) -> int:
    worker = ProjectProvisioner(load_project_provisioner_config(args.config))
    if args.once:
        try:
            _print({"ok": True, "processed": worker.run_cycle()})
        finally:
            worker.close()
    else:
        with stop_on_signals(worker, cleanup=worker.close):
            worker.run_forever(poll_seconds=args.poll_seconds)
    return 0


def _project_provision_reconcile_command(args: argparse.Namespace) -> int:
    config = load_project_provisioner_config(args.config)
    state = HubState.open(
        config.state_path, codex_permission_profile=config.codex_permission_profile
    )
    try:
        workflow = ProjectOnboardingStore(state).reconcile_unknown(
            args.workflow_id,
            telegram_chat_id=args.chat_id,
            telegram_access_hash=args.access_hash,
            required_owner_user_ids=config.owner_user_ids,
            confirm=args.confirm,
        )
    finally:
        state.close()
    _print({"ok": True, "workflow_id": workflow.workflow_id, "stage": workflow.stage})
    return 0


def _project_provision_resume_command(args: argparse.Namespace) -> int:
    config = load_project_provisioner_config(args.config)
    state = HubState.open(
        config.state_path, codex_permission_profile=config.codex_permission_profile
    )
    try:
        workflow = ProjectOnboardingStore(state).resume_blocked(
            args.workflow_id,
            required_owner_user_ids=config.owner_user_ids,
            confirm=args.confirm,
        )
    finally:
        state.close()
    _print({"ok": True, "workflow_id": workflow.workflow_id, "stage": workflow.stage})
    return 0


def _project_command_retry_command(args: argparse.Namespace) -> int:
    config = load_hub_config(args.config)
    expected = f"{args.chat_id}:{args.bot_identity}"
    if args.confirm != expected:
        raise StateError("project_command_scope_confirmation_invalid")
    identities = set(config.external_worker_agent_ids)
    if config.hub_bot is not None:
        identities.add("hub")
    if args.bot_identity not in identities:
        raise StateError("project_command_scope_identity_invalid")
    state = HubState.open(
        config.state_path, codex_permission_profile=config.codex_permission_profile
    )
    try:
        ProjectOnboardingStore(state).reset_failed_command_scope(args.chat_id, args.bot_identity)
    finally:
        state.close()
    _print(
        {
            "ok": True,
            "chat_id": args.chat_id,
            "bot_identity": args.bot_identity,
            "status": "pending",
        }
    )
    return 0


def _validate_command(args: argparse.Namespace) -> int:
    registry = load_registry(args.registry, require_exists=not args.allow_missing)
    _print(
        {
            "ok": True,
            "schema_version": registry.schema_version,
            "projects": [project.project_id for project in registry.projects],
        }
    )
    return 0


_COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "session": _session_command,
    "validate-hub": _validate_hub_command,
    "serve": _serve_command,
    "controller": _controller_command,
    "worker": _worker_command,
    "worker-control": worker_control_command,
    "sender": _sender_command,
    "pilot": _pilot_command,
    "doctor": _doctor_command,
    "status": _status_command,
    "outcome-journal": outcome_command,
    "indeterminate-audit": _indeterminate_audit_command,
    "indeterminate-resolve": _indeterminate_resolve_command,
    "release-info": _release_info_command,
    "release-manifest": _release_manifest_command,
    "release-dry-run": _release_dry_run_command,
    "migrate": _migrate_command,
    "delivery-hold": delivery_hold_cli.run,
    "delivery-control": delivery_control_cli.run,
    "delivery-policy": delivery_policy_cli.run,
    "artifact-loss": artifact_loss_cli.run,
    "backup": _backup_command,
    "monitor": _monitor_command,
    "telegram-commands": _telegram_commands_command,
    "e2e-validate": _e2e_validate_command,
    "e2e-login": _e2e_login_command,
    "e2e-run": _e2e_run_command,
    "project-provision-login": _project_provision_login_command,
    "project-provisioner": _project_provisioner_command,
    "project-provision-reconcile": _project_provision_reconcile_command,
    "project-provision-resume": _project_provision_resume_command,
    "project-command-retry": _project_command_retry_command,
    "project": _project_command,
    "registry-recover": registry_recovery.run,
    "lane": _lane_command,
    "validate": _validate_command,
}


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    # Survived failures go to stderr (journald under systemd); stdout stays JSON.
    configure_process_logging()
    try:
        return _COMMANDS[args.command](args)
    except KeyboardInterrupt:
        return 130
    except (
        AcceptanceActorError,
        ProjectProvisioningError,
        HubConfigError,
        RegistryError,
        StateError,
        WorktreeError,
        RuntimeError,
        ValueError,
        OSError,
    ) as exc:
        _print({"ok": False, "error": str(exc)})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

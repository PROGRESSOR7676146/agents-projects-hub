from __future__ import annotations

import fcntl
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from .database_backup import backup_database as backup_database
from .migration_sql import _execute_migration_script
from .schema_agent_letters import AGENT_LETTER_SCHEMA as MIGRATION_61
from .schema_artifact_losses import ARTIFACT_LOSS_SCHEMA as MIGRATION_59
from .schema_artifact_retirements import (
    ARTIFACT_RETIREMENT_SCHEMA as MIGRATION_58,
)
from .schema_artifact_retirements import (
    backfill_artifact_retirements,
    has_complete_artifact_retirement_schema,
)
from .schema_claude_activity import CLAUDE_ACTIVITY_SCHEMA as MIGRATION_42
from .schema_claude_corrections import CLAUDE_CORRECTIONS_SCHEMA as MIGRATION_55
from .schema_claude_corrections import SERIAL_CLAUDE_CORRECTIONS_SCHEMA as MIGRATION_68
from .schema_claude_material_notice import CLAUDE_MATERIAL_NOTICE_SCHEMA as MIGRATION_53
from .schema_claude_material_notice import ensure_claude_material_notice_column
from .schema_claude_permissions import CLAUDE_PERMISSIONS_SCHEMA as MIGRATION_38
from .schema_codex_permissions import (
    CODEX_PERMISSIONS_SCHEMA as MIGRATION_39,
)
from .schema_codex_permissions import (
    ensure_codex_permission_columns,
)
from .schema_codex_turn_controls import CODEX_TURN_CONTROLS_SCHEMA as MIGRATION_48
from .schema_compatibility import TARGET_SCHEMA_VERSION
from .schema_delivery_certainty import DELIVERY_CERTAINTY_SCHEMA as MIGRATION_43
from .schema_delivery_control import DELIVERY_CONTROL_SCHEMA as MIGRATION_46
from .schema_delivery_control_activation import DELIVERY_CONTROL_ACTIVATION_SCHEMA as MIGRATION_47
from .schema_delivery_hold_telegram import DELIVERY_HOLD_TELEGRAM_SCHEMA as MIGRATION_56
from .schema_delivery_holds import DELIVERY_HOLD_SCHEMA as MIGRATION_44
from .schema_delivery_receipts import DELIVERY_RECEIPTS_SCHEMA as MIGRATION_54
from .schema_ingress_assessments import INGRESS_ASSESSMENT_SCHEMA as MIGRATION_51
from .schema_ingress_control import INGRESS_CONTROL_SCHEMA as MIGRATION_52
from .schema_outcome_assessments import OUTCOME_ASSESSMENT_SCHEMA as MIGRATION_45
from .schema_preacceptance_approvals import PREACCEPTANCE_APPROVAL_SCHEMA as MIGRATION_40
from .schema_preexecution_retry import PREEXECUTION_RETRY_SCHEMA as MIGRATION_41
from .schema_private_turn_widgets import PRIVATE_WIDGET_SCHEMA as MIGRATION_62
from .schema_recovery_cards import RECOVERY_CARDS_SCHEMA as MIGRATION_67
from .schema_task_activity import TASK_ACTIVITY_SCHEMA as MIGRATION_37
from .schema_task_lifecycle import MIGRATION_36
from .schema_telegram_ingress import TELEGRAM_INGRESS_SCHEMA as MIGRATION_49
from .schema_telegram_turn_provenance import TELEGRAM_TURN_PROVENANCE_SCHEMA as MIGRATION_50
from .schema_topic_delivery_policies import TOPIC_DELIVERY_POLICY_SCHEMA as MIGRATION_63
from .schema_topic_panels import TOPIC_PANEL_SCHEMA as MIGRATION_60
from .schema_topic_recovery import TOPIC_RECOVERY_SCHEMA as MIGRATION_64
from .schema_topic_rescue import TOPIC_RESCUE_SCHEMA as MIGRATION_65
from .schema_uncertain_decisions import UNCERTAIN_DECISION_SCHEMA as MIGRATION_57

LATEST_SCHEMA_VERSION = TARGET_SCHEMA_VERSION


MIGRATION_1 = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS topics (
    topic_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    active_agent_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(chat_id, thread_id)
);
CREATE TABLE IF NOT EXISTS agent_sessions (
    session_id TEXT PRIMARY KEY,
    topic_id INTEGER NOT NULL REFERENCES topics(topic_id),
    agent_id TEXT NOT NULL,
    generation INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active', 'satellite', 'archived')),
    model TEXT NOT NULL,
    effort TEXT NOT NULL,
    provider_session_id TEXT,
    terminal_name TEXT,
    writer_mode TEXT NOT NULL DEFAULT 'telegram'
        CHECK(writer_mode IN ('telegram', 'terminal')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(topic_id, agent_id, generation)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_session_per_topic
ON agent_sessions(topic_id) WHERE status = 'active';
CREATE UNIQUE INDEX IF NOT EXISTS one_satellite_session_per_agent
ON agent_sessions(topic_id, agent_id) WHERE status = 'satellite';
CREATE TABLE IF NOT EXISTS observed_messages (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    observer_agent_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY(chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS bot_offsets (
    agent_id TEXT PRIMARY KEY,
    next_update_id INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS observed_callbacks (
    callback_id TEXT PRIMARY KEY,
    observer_agent_id TEXT NOT NULL,
    observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pending_handoffs (
    handoff_id TEXT PRIMARY KEY,
    topic_id INTEGER NOT NULL REFERENCES topics(topic_id),
    target_agent_id TEXT NOT NULL,
    source_agent_id TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(topic_id, target_agent_id)
);
CREATE TABLE IF NOT EXISTS external_turn_excerpts (
    turn_id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER NOT NULL REFERENCES topics(topic_id),
    agent_id TEXT NOT NULL,
    provider_session_id TEXT,
    model TEXT,
    provider TEXT,
    user_excerpt TEXT NOT NULL,
    response_excerpt TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


MIGRATION_2 = """
CREATE TABLE IF NOT EXISTS runtime_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    component TEXT NOT NULL,
    level TEXT NOT NULL CHECK(level IN ('info', 'warning', 'error')),
    code TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runtime_events_created_at
ON runtime_events(created_at DESC);
CREATE TABLE IF NOT EXISTS worktree_lanes (
    lane_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    topic_id INTEGER REFERENCES topics(topic_id),
    worktree_path TEXT NOT NULL UNIQUE,
    branch_name TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK(status IN ('active', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


MIGRATION_3 = """
CREATE TABLE IF NOT EXISTS turn_dispatches (
    dispatch_id TEXT PRIMARY KEY,
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    topic_id INTEGER NOT NULL REFERENCES topics(topic_id),
    agent_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('queued', 'running', 'completed', 'failed')),
    error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(chat_id, message_id)
);
CREATE INDEX IF NOT EXISTS turn_dispatches_status
ON turn_dispatches(status, updated_at);
"""


MIGRATION_4 = """
CREATE TABLE IF NOT EXISTS alert_deliveries (
    alert_key TEXT PRIMARY KEY,
    last_sent_at TEXT NOT NULL
);
"""


MIGRATION_5 = """
ALTER TABLE worktree_lanes ADD COLUMN cleaned_at TEXT;
"""


MIGRATION_6 = """
CREATE TABLE IF NOT EXISTS visible_context_cursors (
    topic_id INTEGER NOT NULL REFERENCES topics(topic_id),
    observer_agent_id TEXT NOT NULL,
    last_turn_id INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY(topic_id, observer_agent_id)
);
"""


MIGRATION_7 = """
DROP INDEX IF EXISTS one_active_session_per_topic;
DROP INDEX IF EXISTS one_satellite_session_per_agent;
ALTER TABLE agent_sessions RENAME TO agent_sessions_before_local_writer;
CREATE TABLE agent_sessions (
    session_id TEXT PRIMARY KEY,
    topic_id INTEGER NOT NULL REFERENCES topics(topic_id),
    agent_id TEXT NOT NULL,
    generation INTEGER NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('active', 'satellite', 'archived')),
    model TEXT NOT NULL,
    effort TEXT NOT NULL,
    provider_session_id TEXT,
    terminal_name TEXT,
    writer_mode TEXT NOT NULL DEFAULT 'telegram'
        CHECK(writer_mode IN ('telegram', 'local', 'terminal')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(topic_id, agent_id, generation)
);
INSERT INTO agent_sessions (
    session_id, topic_id, agent_id, generation, status, model, effort,
    provider_session_id, terminal_name, writer_mode, created_at, updated_at
)
SELECT
    session_id, topic_id, agent_id, generation, status, model, effort,
    provider_session_id, terminal_name, writer_mode, created_at, updated_at
FROM agent_sessions_before_local_writer;
DROP TABLE agent_sessions_before_local_writer;
CREATE UNIQUE INDEX one_active_session_per_topic
ON agent_sessions(topic_id) WHERE status = 'active';
CREATE UNIQUE INDEX one_satellite_session_per_agent
ON agent_sessions(topic_id, agent_id) WHERE status = 'satellite';
"""


MIGRATION_8 = """
ALTER TABLE agent_sessions ADD COLUMN context_remaining_percent REAL;
"""


MIGRATION_9 = """
CREATE TABLE IF NOT EXISTS runtime_checkpoints (
    checkpoint_key TEXT PRIMARY KEY,
    integer_value INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
"""


MIGRATION_10 = """
CREATE TABLE IF NOT EXISTS topic_queue_counters (
    topic_id INTEGER PRIMARY KEY REFERENCES topics(topic_id),
    next_sequence INTEGER NOT NULL CHECK(next_sequence > 0),
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_jobs (
    job_id TEXT PRIMARY KEY CHECK(length(job_id) BETWEEN 1 AND 128),
    idempotency_key TEXT NOT NULL UNIQUE
        CHECK(length(idempotency_key) BETWEEN 1 AND 256),
    chat_id INTEGER NOT NULL CHECK(chat_id != 0),
    message_id INTEGER NOT NULL CHECK(message_id > 0),
    topic_id INTEGER NOT NULL REFERENCES topics(topic_id),
    topic_sequence INTEGER NOT NULL CHECK(topic_sequence > 0),
    agent_id TEXT NOT NULL CHECK(length(agent_id) BETWEEN 1 AND 64),
    session_id TEXT NOT NULL REFERENCES agent_sessions(session_id),
    session_generation INTEGER NOT NULL CHECK(session_generation > 0),
    provider_session_id TEXT CHECK(length(provider_session_id) <= 256),
    model TEXT NOT NULL CHECK(length(model) BETWEEN 1 AND 200),
    effort TEXT NOT NULL CHECK(length(effort) BETWEEN 1 AND 64),
    payload_version INTEGER NOT NULL DEFAULT 1 CHECK(payload_version = 1),
    payload_text TEXT NOT NULL CHECK(length(payload_text) BETWEEN 1 AND 20000),
    context_watermark INTEGER CHECK(context_watermark IS NULL OR context_watermark >= 0),
    handoff_id TEXT CHECK(length(handoff_id) <= 128),
    status TEXT NOT NULL CHECK(status IN (
        'queued', 'leased', 'executing', 'retry_wait', 'result_ready',
        'completed', 'failed', 'cancelled', 'indeterminate'
    )),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count BETWEEN 0 AND 20),
    max_attempts INTEGER NOT NULL DEFAULT 5 CHECK(max_attempts BETWEEN 1 AND 20),
    next_attempt_at TEXT,
    lease_owner TEXT CHECK(length(lease_owner) <= 128),
    lease_token TEXT CHECK(length(lease_token) <= 128),
    lease_expires_at TEXT,
    provider_started_at TEXT,
    error_class TEXT CHECK(length(error_class) <= 64),
    error_code TEXT CHECK(length(error_code) <= 128),
    error_detail TEXT CHECK(length(error_detail) <= 1000),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(chat_id, message_id),
    UNIQUE(topic_id, topic_sequence),
    CHECK(
        (status IN ('leased', 'executing') AND lease_owner IS NOT NULL
            AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)
        OR
        (status NOT IN ('leased', 'executing') AND lease_owner IS NULL
            AND lease_token IS NULL AND lease_expires_at IS NULL)
    )
);
CREATE INDEX IF NOT EXISTS provider_jobs_agent_ready
ON provider_jobs(agent_id, status, next_attempt_at, created_at);
CREATE INDEX IF NOT EXISTS provider_jobs_topic_fifo
ON provider_jobs(topic_id, topic_sequence, status);
CREATE INDEX IF NOT EXISTS provider_jobs_stale_lease
ON provider_jobs(status, lease_expires_at);
CREATE TABLE IF NOT EXISTS provider_job_results (
    result_id TEXT PRIMARY KEY CHECK(length(result_id) BETWEEN 1 AND 128),
    job_id TEXT NOT NULL UNIQUE REFERENCES provider_jobs(job_id),
    visible_response TEXT NOT NULL CHECK(length(visible_response) BETWEEN 1 AND 12000),
    provider_session_id TEXT CHECK(length(provider_session_id) <= 256),
    actual_model TEXT CHECK(length(actual_model) <= 200),
    safe_metadata_json TEXT CHECK(length(safe_metadata_json) <= 4000),
    context_watermark INTEGER CHECK(context_watermark IS NULL OR context_watermark >= 0),
    handoff_id TEXT CHECK(length(handoff_id) <= 128),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_outbox (
    outbox_id TEXT PRIMARY KEY CHECK(length(outbox_id) BETWEEN 1 AND 128),
    job_id TEXT NOT NULL UNIQUE REFERENCES provider_jobs(job_id),
    sender_agent_id TEXT NOT NULL CHECK(length(sender_agent_id) BETWEEN 1 AND 64),
    chat_id INTEGER NOT NULL CHECK(chat_id != 0),
    thread_id INTEGER NOT NULL CHECK(thread_id > 0),
    telegram_html TEXT NOT NULL CHECK(length(telegram_html) BETWEEN 1 AND 12000),
    status TEXT NOT NULL CHECK(status IN ('pending', 'sending', 'delivered', 'failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count BETWEEN 0 AND 20),
    available_at TEXT NOT NULL,
    lease_owner TEXT CHECK(length(lease_owner) <= 128),
    lease_token TEXT CHECK(length(lease_token) <= 128),
    lease_expires_at TEXT,
    telegram_message_id INTEGER CHECK(telegram_message_id IS NULL OR telegram_message_id > 0),
    error_code TEXT CHECK(length(error_code) <= 128),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    delivered_at TEXT,
    CHECK(
        (status = 'sending' AND lease_owner IS NOT NULL
            AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)
        OR
        (status != 'sending' AND lease_owner IS NULL
            AND lease_token IS NULL AND lease_expires_at IS NULL)
    )
);
CREATE INDEX IF NOT EXISTS telegram_outbox_sender_ready
ON telegram_outbox(sender_agent_id, status, available_at, created_at);
CREATE INDEX IF NOT EXISTS telegram_outbox_stale_lease
ON telegram_outbox(status, lease_expires_at);
"""


MIGRATION_11 = """
CREATE INDEX IF NOT EXISTS external_turn_excerpts_topic_turn
ON external_turn_excerpts(topic_id, turn_id);
CREATE TRIGGER IF NOT EXISTS provider_jobs_context_watermark_topic
BEFORE INSERT ON provider_jobs
WHEN NEW.context_watermark IS NOT NULL
 AND NOT EXISTS (
     SELECT 1 FROM external_turn_excerpts
     WHERE turn_id = NEW.context_watermark AND topic_id = NEW.topic_id
 )
BEGIN
    SELECT RAISE(ABORT, 'provider job context watermark is not a visible turn for topic');
END;
CREATE TRIGGER IF NOT EXISTS provider_jobs_context_watermark_topic_update
BEFORE UPDATE OF context_watermark ON provider_jobs
WHEN NEW.context_watermark IS NOT NULL
 AND NOT EXISTS (
     SELECT 1 FROM external_turn_excerpts
     WHERE turn_id = NEW.context_watermark AND topic_id = NEW.topic_id
 )
BEGIN
    SELECT RAISE(ABORT, 'provider job context watermark is not a visible turn for topic');
END;
UPDATE provider_jobs
SET context_watermark = NULL
WHERE context_watermark IS NOT NULL
  AND NOT EXISTS (
      SELECT 1 FROM external_turn_excerpts
      WHERE turn_id = provider_jobs.context_watermark
        AND topic_id = provider_jobs.topic_id
        AND created_at <= provider_jobs.created_at
  );
"""


MIGRATION_12 = """
CREATE TABLE IF NOT EXISTS runtime_health (
    component TEXT NOT NULL CHECK(component IN (
        'controller', 'sender', 'provider_worker'
    )),
    instance_id TEXT NOT NULL CHECK(length(instance_id) BETWEEN 1 AND 128),
    runtime TEXT CHECK(runtime IS NULL OR length(runtime) BETWEEN 1 AND 64),
    agent_id TEXT CHECK(agent_id IS NULL OR length(agent_id) BETWEEN 1 AND 64),
    pid INTEGER NOT NULL CHECK(pid > 0),
    process_start_marker TEXT NOT NULL
        CHECK(length(process_start_marker) BETWEEN 1 AND 128),
    started_at TEXT NOT NULL CHECK(length(started_at) BETWEEN 1 AND 64),
    heartbeat_at TEXT NOT NULL CHECK(length(heartbeat_at) BETWEEN 1 AND 64),
    success_at TEXT CHECK(success_at IS NULL OR length(success_at) BETWEEN 1 AND 64),
    error_code TEXT CHECK(error_code IS NULL OR length(error_code) BETWEEN 1 AND 128),
    activity_state TEXT NOT NULL DEFAULT 'idle' CHECK(activity_state IN (
        'idle', 'leased', 'executing', 'sending', 'unknown'
    )),
    active_job_id TEXT CHECK(active_job_id IS NULL OR length(active_job_id) BETWEEN 1 AND 128),
    active_lease_expires_at TEXT CHECK(
        active_lease_expires_at IS NULL OR length(active_lease_expires_at) BETWEEN 1 AND 64
    ),
    provider_state TEXT NOT NULL DEFAULT 'unknown' CHECK(provider_state IN (
        'unknown', 'ready', 'limited', 'exhausted', 'unavailable'
    )),
    quota_remaining_percent REAL CHECK(
        quota_remaining_percent IS NULL
        OR (quota_remaining_percent >= 0 AND quota_remaining_percent <= 100)
    ),
    quota_reset_at TEXT CHECK(quota_reset_at IS NULL OR length(quota_reset_at) BETWEEN 1 AND 64),
    updated_at TEXT NOT NULL CHECK(length(updated_at) BETWEEN 1 AND 64),
    PRIMARY KEY(component, instance_id),
    CHECK(active_job_id IS NOT NULL OR activity_state IN ('idle', 'unknown')),
    CHECK(active_job_id IS NOT NULL OR active_lease_expires_at IS NULL),
    CHECK(runtime IS NOT NULL OR provider_state = 'unknown'),
    CHECK(runtime IS NOT NULL OR quota_remaining_percent IS NULL),
    CHECK(runtime IS NOT NULL OR quota_reset_at IS NULL)
);
CREATE INDEX IF NOT EXISTS runtime_health_heartbeat
ON runtime_health(heartbeat_at);
CREATE INDEX IF NOT EXISTS runtime_health_agent
ON runtime_health(agent_id, heartbeat_at);
"""


MIGRATION_13 = """
CREATE TABLE IF NOT EXISTS provider_job_inputs (
    job_id TEXT NOT NULL REFERENCES provider_jobs(job_id),
    chat_id INTEGER NOT NULL CHECK(chat_id != 0),
    message_id INTEGER NOT NULL CHECK(message_id > 0),
    part_index INTEGER NOT NULL CHECK(part_index > 0),
    input_text TEXT NOT NULL CHECK(length(input_text) BETWEEN 1 AND 20000),
    received_at TEXT NOT NULL,
    PRIMARY KEY(chat_id, message_id),
    UNIQUE(job_id, part_index)
);
INSERT OR IGNORE INTO provider_job_inputs (
    job_id, chat_id, message_id, part_index, input_text, received_at
)
SELECT job_id, chat_id, message_id, 1, payload_text, created_at
FROM provider_jobs;
CREATE INDEX IF NOT EXISTS provider_job_inputs_job
ON provider_job_inputs(job_id, part_index);
CREATE TABLE IF NOT EXISTS provider_stop_requests (
    request_id TEXT PRIMARY KEY CHECK(length(request_id) BETWEEN 1 AND 128),
    topic_id INTEGER NOT NULL REFERENCES topics(topic_id),
    chat_id INTEGER NOT NULL CHECK(chat_id != 0),
    message_id INTEGER NOT NULL CHECK(message_id > 0),
    target_agent_id TEXT NOT NULL CHECK(length(target_agent_id) BETWEEN 1 AND 64),
    status TEXT NOT NULL CHECK(status IN ('pending', 'completed')),
    cancelled_queued_count INTEGER NOT NULL DEFAULT 0 CHECK(cancelled_queued_count >= 0),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    UNIQUE(chat_id, message_id)
);
CREATE INDEX IF NOT EXISTS provider_stop_requests_pending
ON provider_stop_requests(topic_id, target_agent_id, status, created_at);
CREATE TABLE IF NOT EXISTS provider_job_absorptions (
    child_job_id TEXT PRIMARY KEY REFERENCES provider_jobs(job_id),
    parent_job_id TEXT NOT NULL REFERENCES provider_jobs(job_id),
    provider_turn_id TEXT NOT NULL CHECK(length(provider_turn_id) BETWEEN 1 AND 256),
    created_at TEXT NOT NULL,
    CHECK(child_job_id != parent_job_id)
);
CREATE INDEX IF NOT EXISTS provider_job_absorptions_parent
ON provider_job_absorptions(parent_job_id, created_at);
"""


# Version 13 reached one live deployment after provider_job_inputs was added but
# before the stop/absorption tables were appended to MIGRATION_13.  Migration 14
# intentionally repeats the idempotent CREATE statements so upgraded databases
# converge with clean installations.
MIGRATION_14 = """
CREATE TABLE IF NOT EXISTS provider_stop_requests (
    request_id TEXT PRIMARY KEY CHECK(length(request_id) BETWEEN 1 AND 128),
    topic_id INTEGER NOT NULL REFERENCES topics(topic_id),
    chat_id INTEGER NOT NULL CHECK(chat_id != 0),
    message_id INTEGER NOT NULL CHECK(message_id > 0),
    target_agent_id TEXT NOT NULL CHECK(length(target_agent_id) BETWEEN 1 AND 64),
    status TEXT NOT NULL CHECK(status IN ('pending', 'completed')),
    cancelled_queued_count INTEGER NOT NULL DEFAULT 0 CHECK(cancelled_queued_count >= 0),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    UNIQUE(chat_id, message_id)
);
CREATE INDEX IF NOT EXISTS provider_stop_requests_pending
ON provider_stop_requests(topic_id, target_agent_id, status, created_at);
CREATE TABLE IF NOT EXISTS provider_job_absorptions (
    child_job_id TEXT PRIMARY KEY REFERENCES provider_jobs(job_id),
    parent_job_id TEXT NOT NULL REFERENCES provider_jobs(job_id),
    provider_turn_id TEXT NOT NULL CHECK(length(provider_turn_id) BETWEEN 1 AND 256),
    created_at TEXT NOT NULL,
    CHECK(child_job_id != parent_job_id)
);
CREATE INDEX IF NOT EXISTS provider_job_absorptions_parent
ON provider_job_absorptions(parent_job_id, created_at);
"""


MIGRATION_15 = """
ALTER TABLE provider_job_results RENAME TO provider_job_results_v14;
CREATE TABLE provider_job_results (
    result_id TEXT PRIMARY KEY CHECK(length(result_id) BETWEEN 1 AND 128),
    job_id TEXT NOT NULL UNIQUE REFERENCES provider_jobs(job_id),
    visible_response TEXT NOT NULL CHECK(length(visible_response) BETWEEN 1 AND 200000),
    provider_session_id TEXT CHECK(length(provider_session_id) <= 256),
    actual_model TEXT CHECK(length(actual_model) <= 200),
    safe_metadata_json TEXT CHECK(length(safe_metadata_json) <= 4000),
    context_watermark INTEGER CHECK(context_watermark IS NULL OR context_watermark >= 0),
    handoff_id TEXT CHECK(length(handoff_id) <= 128),
    created_at TEXT NOT NULL
);
INSERT INTO provider_job_results SELECT * FROM provider_job_results_v14;
DROP TABLE provider_job_results_v14;
ALTER TABLE telegram_outbox RENAME TO telegram_outbox_v14;
CREATE TABLE telegram_outbox (
    outbox_id TEXT PRIMARY KEY CHECK(length(outbox_id) BETWEEN 1 AND 128),
    job_id TEXT NOT NULL UNIQUE REFERENCES provider_jobs(job_id),
    sender_agent_id TEXT NOT NULL CHECK(length(sender_agent_id) BETWEEN 1 AND 64),
    chat_id INTEGER NOT NULL CHECK(chat_id != 0),
    thread_id INTEGER NOT NULL CHECK(thread_id > 0),
    telegram_html TEXT NOT NULL CHECK(length(telegram_html) BETWEEN 1 AND 200000),
    status TEXT NOT NULL CHECK(status IN ('pending', 'sending', 'delivered', 'failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count BETWEEN 0 AND 20),
    available_at TEXT NOT NULL,
    lease_owner TEXT CHECK(length(lease_owner) <= 128),
    lease_token TEXT CHECK(length(lease_token) <= 128),
    lease_expires_at TEXT,
    telegram_message_id INTEGER CHECK(telegram_message_id IS NULL OR telegram_message_id > 0),
    error_code TEXT CHECK(length(error_code) <= 128),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    delivered_at TEXT,
    CHECK(
        (status = 'sending' AND lease_owner IS NOT NULL
            AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)
        OR
        (status != 'sending' AND lease_owner IS NULL
            AND lease_token IS NULL AND lease_expires_at IS NULL)
    )
);
INSERT INTO telegram_outbox SELECT * FROM telegram_outbox_v14;
DROP TABLE telegram_outbox_v14;
CREATE INDEX telegram_outbox_sender_ready
ON telegram_outbox(sender_agent_id, status, available_at, created_at);
CREATE INDEX telegram_outbox_stale_lease
ON telegram_outbox(status, lease_expires_at);
CREATE TABLE IF NOT EXISTS telegram_outbox_parts (
    outbox_id TEXT NOT NULL REFERENCES telegram_outbox(outbox_id) ON DELETE CASCADE,
    part_index INTEGER NOT NULL CHECK(part_index > 0),
    telegram_html TEXT NOT NULL CHECK(length(telegram_html) BETWEEN 1 AND 4090),
    telegram_message_id INTEGER CHECK(telegram_message_id IS NULL OR telegram_message_id > 0),
    delivered_at TEXT,
    PRIMARY KEY(outbox_id, part_index)
);
INSERT OR IGNORE INTO telegram_outbox_parts (outbox_id, part_index, telegram_html)
SELECT outbox_id, 1, telegram_html FROM telegram_outbox;
"""


MIGRATION_16 = """
ALTER TABLE telegram_outbox_parts ADD COLUMN part_type TEXT NOT NULL DEFAULT 'text';
ALTER TABLE telegram_outbox_parts ADD COLUMN file_path TEXT;
ALTER TABLE telegram_outbox_parts ADD COLUMN file_name TEXT;
"""


MIGRATION_17 = """
ALTER TABLE telegram_outbox_parts ADD COLUMN file_size INTEGER;
ALTER TABLE telegram_outbox_parts ADD COLUMN file_sha256 TEXT;
CREATE TRIGGER telegram_outbox_parts_artifact_insert
BEFORE INSERT ON telegram_outbox_parts
WHEN NOT COALESCE((
    (NEW.part_type = 'text' AND NEW.file_path IS NULL AND NEW.file_name IS NULL
        AND NEW.file_size IS NULL AND NEW.file_sha256 IS NULL)
    OR
    (NEW.part_type = 'document' AND length(NEW.file_path) BETWEEN 1 AND 4096
        AND length(NEW.file_name) BETWEEN 1 AND 255
        AND NEW.file_size BETWEEN 1 AND 52428800
        AND length(NEW.file_sha256) = 64)
), 0)
BEGIN
    SELECT RAISE(ABORT, 'invalid telegram outbox part');
END;
CREATE TRIGGER telegram_outbox_parts_artifact_update
BEFORE UPDATE OF part_type, file_path, file_name, file_size, file_sha256
ON telegram_outbox_parts
WHEN NOT COALESCE((
    (NEW.part_type = 'text' AND NEW.file_path IS NULL AND NEW.file_name IS NULL
        AND NEW.file_size IS NULL AND NEW.file_sha256 IS NULL)
    OR
    (NEW.part_type = 'document' AND length(NEW.file_path) BETWEEN 1 AND 4096
        AND length(NEW.file_name) BETWEEN 1 AND 255
        AND NEW.file_size BETWEEN 1 AND 52428800
        AND length(NEW.file_sha256) = 64)
), 0)
BEGIN
    SELECT RAISE(ABORT, 'invalid telegram outbox part');
END;
"""


MIGRATION_18 = """
DELETE FROM pending_handoffs;
CREATE TRIGGER IF NOT EXISTS pending_handoffs_disabled_insert
BEFORE INSERT ON pending_handoffs
BEGIN
    SELECT RAISE(ABORT, 'automatic handoff is disabled');
END;
CREATE TRIGGER IF NOT EXISTS pending_handoffs_disabled_update
BEFORE UPDATE ON pending_handoffs
BEGIN
    SELECT RAISE(ABORT, 'automatic handoff is disabled');
END;
"""


MIGRATION_19 = """
DROP INDEX IF EXISTS runtime_health_heartbeat;
DROP INDEX IF EXISTS runtime_health_agent;
ALTER TABLE runtime_health RENAME TO runtime_health_v18;
CREATE TABLE runtime_health (
    component TEXT NOT NULL CHECK(component IN (
        'controller', 'sender', 'monitor', 'provider_worker'
    )),
    instance_id TEXT NOT NULL CHECK(length(instance_id) BETWEEN 1 AND 128),
    runtime TEXT CHECK(runtime IS NULL OR length(runtime) BETWEEN 1 AND 64),
    agent_id TEXT CHECK(agent_id IS NULL OR length(agent_id) BETWEEN 1 AND 64),
    pid INTEGER NOT NULL CHECK(pid > 0),
    process_start_marker TEXT NOT NULL
        CHECK(length(process_start_marker) BETWEEN 1 AND 128),
    started_at TEXT NOT NULL CHECK(length(started_at) BETWEEN 1 AND 64),
    heartbeat_at TEXT NOT NULL CHECK(length(heartbeat_at) BETWEEN 1 AND 64),
    success_at TEXT CHECK(success_at IS NULL OR length(success_at) BETWEEN 1 AND 64),
    error_code TEXT CHECK(error_code IS NULL OR length(error_code) BETWEEN 1 AND 128),
    activity_state TEXT NOT NULL DEFAULT 'idle' CHECK(activity_state IN (
        'idle', 'leased', 'executing', 'sending', 'unknown'
    )),
    active_job_id TEXT CHECK(active_job_id IS NULL OR length(active_job_id) BETWEEN 1 AND 128),
    active_lease_expires_at TEXT CHECK(
        active_lease_expires_at IS NULL OR length(active_lease_expires_at) BETWEEN 1 AND 64
    ),
    provider_state TEXT NOT NULL DEFAULT 'unknown' CHECK(provider_state IN (
        'unknown', 'ready', 'limited', 'exhausted', 'unavailable'
    )),
    quota_remaining_percent REAL CHECK(
        quota_remaining_percent IS NULL
        OR (quota_remaining_percent >= 0 AND quota_remaining_percent <= 100)
    ),
    quota_reset_at TEXT CHECK(quota_reset_at IS NULL OR length(quota_reset_at) BETWEEN 1 AND 64),
    release_version TEXT CHECK(release_version IS NULL OR length(release_version) BETWEEN 1 AND 64),
    release_git_sha TEXT CHECK(
        release_git_sha IS NULL OR length(release_git_sha) BETWEEN 40 AND 64
    ),
    release_built_at TEXT CHECK(
        release_built_at IS NULL OR length(release_built_at) BETWEEN 1 AND 64
    ),
    release_clean INTEGER NOT NULL DEFAULT 0 CHECK(release_clean IN (0, 1)),
    updated_at TEXT NOT NULL CHECK(length(updated_at) BETWEEN 1 AND 64),
    PRIMARY KEY(component, instance_id),
    CHECK(active_job_id IS NOT NULL OR activity_state IN ('idle', 'unknown')),
    CHECK(active_job_id IS NOT NULL OR active_lease_expires_at IS NULL),
    CHECK(runtime IS NOT NULL OR provider_state = 'unknown'),
    CHECK(runtime IS NOT NULL OR quota_remaining_percent IS NULL),
    CHECK(runtime IS NOT NULL OR quota_reset_at IS NULL),
    CHECK(release_clean = 0 OR (
        release_version IS NOT NULL AND release_git_sha IS NOT NULL
        AND release_built_at IS NOT NULL
    ))
);
INSERT INTO runtime_health (
    component, instance_id, runtime, agent_id, pid, process_start_marker,
    started_at, heartbeat_at, success_at, error_code, activity_state,
    active_job_id, active_lease_expires_at, provider_state,
    quota_remaining_percent, quota_reset_at, updated_at
)
SELECT component, instance_id, runtime, agent_id, pid, process_start_marker,
       started_at, heartbeat_at, success_at, error_code, activity_state,
       active_job_id, active_lease_expires_at, provider_state,
       quota_remaining_percent, quota_reset_at, updated_at
FROM runtime_health_v18;
DROP TABLE runtime_health_v18;
CREATE INDEX runtime_health_heartbeat ON runtime_health(heartbeat_at);
CREATE INDEX runtime_health_agent ON runtime_health(agent_id, heartbeat_at);
"""


MIGRATION_20 = """
ALTER TABLE runtime_health ADD COLUMN transport_operation TEXT
    CHECK(transport_operation IS NULL OR length(transport_operation) BETWEEN 1 AND 32);
ALTER TABLE runtime_health ADD COLUMN transport_failure_class TEXT
    CHECK(transport_failure_class IS NULL OR length(transport_failure_class) BETWEEN 1 AND 64);
ALTER TABLE runtime_health ADD COLUMN transport_status_code INTEGER
    CHECK(transport_status_code IS NULL OR transport_status_code BETWEEN 100 AND 599);
ALTER TABLE runtime_health ADD COLUMN transport_retry_after INTEGER
    CHECK(transport_retry_after IS NULL OR transport_retry_after BETWEEN 0 AND 86400);
ALTER TABLE runtime_health ADD COLUMN transport_consecutive_failures INTEGER NOT NULL DEFAULT 0
    CHECK(transport_consecutive_failures BETWEEN 0 AND 1000000);
ALTER TABLE runtime_health ADD COLUMN transport_success_at TEXT
    CHECK(transport_success_at IS NULL OR length(transport_success_at) BETWEEN 1 AND 64);
"""


MIGRATION_21 = """
CREATE TABLE IF NOT EXISTS runtime_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    component TEXT NOT NULL,
    level TEXT NOT NULL CHECK(level IN ('info', 'warning', 'error')),
    code TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);
DROP INDEX IF EXISTS runtime_events_created_at;
CREATE INDEX IF NOT EXISTS runtime_events_retention
ON runtime_events(created_at DESC, event_id DESC);
DELETE FROM runtime_events
WHERE julianday(created_at) < julianday('now', '-30 days');
DELETE FROM runtime_events
WHERE event_id NOT IN (
    SELECT event_id FROM runtime_events
    ORDER BY created_at DESC, event_id DESC LIMIT 10000
);
"""


MIGRATION_22 = """
CREATE TABLE IF NOT EXISTS provider_execution_checkpoints (
    job_id TEXT PRIMARY KEY REFERENCES provider_jobs(job_id),
    provider_thread_id TEXT NOT NULL CHECK(length(provider_thread_id) BETWEEN 1 AND 256),
    project_root TEXT NOT NULL CHECK(length(project_root) BETWEEN 1 AND 4096),
    provider_turn_id TEXT CHECK(length(provider_turn_id) BETWEEN 1 AND 256),
    completed_text TEXT CHECK(length(completed_text) <= 200000),
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_visible_items (
    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES provider_execution_checkpoints(job_id),
    item_id TEXT NOT NULL CHECK(length(item_id) BETWEEN 1 AND 256),
    phase TEXT NOT NULL CHECK(phase IN ('commentary', 'final_answer', 'unknown')),
    visible_text TEXT NOT NULL CHECK(length(visible_text) BETWEEN 1 AND 200000),
    created_at TEXT NOT NULL,
    UNIQUE(job_id, item_id)
);
CREATE INDEX IF NOT EXISTS provider_visible_items_job
ON provider_visible_items(job_id, sequence);
"""


MIGRATION_23 = """
CREATE TABLE IF NOT EXISTS provider_job_resolutions (
    job_id TEXT PRIMARY KEY REFERENCES provider_jobs(job_id),
    resolution TEXT NOT NULL
        CHECK(resolution IN ('acknowledged', 'superseded', 'externally_completed')),
    resolved_at TEXT NOT NULL
);
"""


MIGRATION_24 = """
CREATE TABLE IF NOT EXISTS provider_progress_deliveries (
    progress_id TEXT PRIMARY KEY,
    item_sequence INTEGER NOT NULL UNIQUE REFERENCES provider_visible_items(sequence),
    job_id TEXT NOT NULL REFERENCES provider_jobs(job_id),
    sender_agent_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL,
    telegram_html TEXT NOT NULL CHECK(length(telegram_html) BETWEEN 1 AND 4096),
    status TEXT NOT NULL CHECK(status IN ('pending', 'sending', 'delivered', 'superseded', 'failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count BETWEEN 0 AND 20),
    available_at TEXT NOT NULL,
    lease_owner TEXT,
    lease_token TEXT,
    lease_expires_at TEXT,
    telegram_message_id INTEGER,
    error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    delivered_at TEXT
);
CREATE INDEX IF NOT EXISTS provider_progress_delivery_ready
ON provider_progress_deliveries(sender_agent_id, status, available_at, created_at);
CREATE INDEX IF NOT EXISTS provider_progress_delivery_job
ON provider_progress_deliveries(job_id, created_at);
"""


MIGRATION_25 = """
CREATE TABLE codex_session_origins (
    session_id TEXT PRIMARY KEY REFERENCES agent_sessions(session_id),
    provider_thread_id TEXT NOT NULL UNIQUE CHECK(length(provider_thread_id) BETWEEN 1 AND 128),
    project_id TEXT NOT NULL CHECK(length(project_id) BETWEEN 1 AND 48),
    canonical_root TEXT NOT NULL CHECK(length(canonical_root) BETWEEN 1 AND 4096),
    model_provider TEXT NOT NULL CHECK(model_provider = 'openai'),
    created_at TEXT NOT NULL,
    replaces_session_id TEXT REFERENCES agent_sessions(session_id),
    activation_message_id INTEGER CHECK(activation_message_id > 0),
    context_floor_turn_id INTEGER NOT NULL DEFAULT 0 CHECK(context_floor_turn_id >= 0)
);
ALTER TABLE external_turn_excerpts ADD COLUMN source_message_id INTEGER
    CHECK(source_message_id > 0);
CREATE TRIGGER codex_origin_identity_immutable
BEFORE UPDATE OF session_id, provider_thread_id, project_id, canonical_root,
    model_provider, created_at, replaces_session_id ON codex_session_origins
BEGIN SELECT RAISE(ABORT, 'Codex origin identity is immutable'); END;
CREATE TRIGGER codex_origin_reservation_retained
BEFORE DELETE ON codex_session_origins
BEGIN SELECT RAISE(ABORT, 'Codex origin reservation must be retained'); END;
CREATE TRIGGER codex_origin_activation_immutable
BEFORE UPDATE OF activation_message_id, context_floor_turn_id ON codex_session_origins
WHEN OLD.activation_message_id IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'Codex first activation is immutable'); END;
CREATE TRIGGER codex_origin_binding_guard
BEFORE UPDATE OF provider_session_id ON agent_sessions
WHEN EXISTS (SELECT 1 FROM codex_session_origins o WHERE o.session_id = OLD.session_id
             AND o.provider_thread_id IS NOT NEW.provider_session_id)
BEGIN SELECT RAISE(ABORT, 'Codex origin requires the exact provider thread'); END;
"""


MIGRATION_26 = """
CREATE TABLE session_connect_workflows (
    workflow_id TEXT PRIMARY KEY CHECK(length(workflow_id) BETWEEN 8 AND 32),
    owner_user_id INTEGER NOT NULL CHECK(owner_user_id > 0),
    entrypoint TEXT NOT NULL CHECK(entrypoint IN ('topic','direct','code')),
    project_id TEXT CHECK(project_id IS NULL OR length(project_id) BETWEEN 1 AND 48),
    canonical_root TEXT CHECK(canonical_root IS NULL OR length(canonical_root) BETWEEN 1 AND 4096),
    source_thread_id TEXT CHECK(length(source_thread_id) BETWEEN 1 AND 128),
    source_label TEXT CHECK(length(source_label) BETWEEN 1 AND 160),
    source_updated_at INTEGER,
    destination_chat_id INTEGER,
    destination_thread_id INTEGER CHECK(destination_thread_id IS NULL OR destination_thread_id > 0),
    expected_session_id TEXT REFERENCES agent_sessions(session_id),
    replaces_session_id TEXT REFERENCES agent_sessions(session_id),
    model TEXT NOT NULL CHECK(length(model) BETWEEN 1 AND 200),
    effort TEXT NOT NULL CHECK(length(effort) BETWEEN 1 AND 64),
    stage TEXT NOT NULL CHECK(stage IN (
        'choosing_project','discovering','choosing_source','choosing_destination',
        'awaiting_topic_title','creating_topic','topic_create_unknown','confirming',
        'activation_requested','marker_ready','marker_unknown','completed',
        'cancelled','expired','failed'
    )),
    code_id TEXT REFERENCES session_connect_codes(code_id),
    lease_owner TEXT,
    lease_token TEXT,
    lease_expires_at TEXT,
    result_session_id TEXT REFERENCES agent_sessions(session_id),
    error_code TEXT CHECK(error_code IS NULL OR length(error_code) <= 128),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX session_connect_worker_ready
ON session_connect_workflows(stage, expires_at, created_at);
CREATE INDEX session_connect_owner_active
ON session_connect_workflows(owner_user_id, stage, updated_at);

CREATE TABLE session_connect_candidates (
    candidate_id TEXT PRIMARY KEY CHECK(length(candidate_id) BETWEEN 8 AND 32),
    workflow_id TEXT NOT NULL REFERENCES session_connect_workflows(workflow_id) ON DELETE CASCADE,
    provider_thread_id TEXT NOT NULL CHECK(length(provider_thread_id) BETWEEN 1 AND 128),
    safe_label TEXT NOT NULL CHECK(length(safe_label) BETWEEN 1 AND 160),
    updated_at_epoch INTEGER NOT NULL CHECK(updated_at_epoch >= 0),
    created_at TEXT NOT NULL,
    UNIQUE(workflow_id, provider_thread_id)
);

CREATE TABLE session_connect_options (
    option_id TEXT PRIMARY KEY CHECK(length(option_id) BETWEEN 8 AND 32),
    workflow_id TEXT NOT NULL REFERENCES session_connect_workflows(workflow_id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('project','destination')),
    project_id TEXT NOT NULL CHECK(length(project_id) BETWEEN 1 AND 48),
    canonical_root TEXT NOT NULL CHECK(length(canonical_root) BETWEEN 1 AND 4096),
    destination_chat_id INTEGER,
    destination_thread_id INTEGER CHECK(destination_thread_id IS NULL OR destination_thread_id > 0),
    safe_label TEXT NOT NULL CHECK(length(safe_label) BETWEEN 1 AND 160),
    created_at TEXT NOT NULL
);
CREATE INDEX session_connect_options_workflow
ON session_connect_options(workflow_id, kind, created_at);

CREATE TABLE session_connect_outbox (
    outbox_id TEXT PRIMARY KEY CHECK(length(outbox_id) BETWEEN 8 AND 32),
    workflow_id TEXT NOT NULL REFERENCES session_connect_workflows(workflow_id),
    kind TEXT NOT NULL CHECK(kind IN ('source_menu','activation_marker','result','notice')),
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL CHECK(thread_id > 0),
    telegram_html TEXT NOT NULL CHECK(length(telegram_html) BETWEEN 1 AND 4096),
    reply_markup_json TEXT,
    status TEXT NOT NULL CHECK(status IN ('prepared','leased','delivered','unknown','failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count BETWEEN 0 AND 20),
    available_at TEXT NOT NULL,
    lease_owner TEXT,
    lease_token TEXT,
    lease_expires_at TEXT,
    telegram_message_id INTEGER,
    error_code TEXT CHECK(error_code IS NULL OR length(error_code) <= 128),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    delivered_at TEXT
);
CREATE INDEX session_connect_outbox_ready
ON session_connect_outbox(status, available_at, created_at);

CREATE TABLE session_connect_codes (
    code_id TEXT PRIMARY KEY CHECK(length(code_id) BETWEEN 8 AND 32),
    code_digest TEXT NOT NULL UNIQUE CHECK(length(code_digest) = 64),
    owner_user_id INTEGER NOT NULL CHECK(owner_user_id > 0),
    project_id TEXT NOT NULL CHECK(length(project_id) BETWEEN 1 AND 48),
    canonical_root TEXT NOT NULL CHECK(length(canonical_root) BETWEEN 1 AND 4096),
    provider_thread_id TEXT NOT NULL CHECK(length(provider_thread_id) BETWEEN 1 AND 128),
    safe_label TEXT NOT NULL CHECK(length(safe_label) BETWEEN 1 AND 160),
    source_updated_at INTEGER NOT NULL CHECK(source_updated_at >= 0),
    model TEXT NOT NULL CHECK(length(model) BETWEEN 1 AND 200),
    effort TEXT NOT NULL CHECK(length(effort) BETWEEN 1 AND 64),
    claimed_workflow_id TEXT UNIQUE,
    result_session_id TEXT REFERENCES agent_sessions(session_id),
    expires_at TEXT NOT NULL,
    consumed_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE session_connect_code_attempts (
    owner_user_id INTEGER PRIMARY KEY CHECK(owner_user_id > 0),
    window_started_at TEXT NOT NULL,
    failure_count INTEGER NOT NULL CHECK(failure_count BETWEEN 0 AND 20)
);
"""


MIGRATION_27 = """
DROP INDEX IF EXISTS runtime_health_heartbeat;
DROP INDEX IF EXISTS runtime_health_agent;
ALTER TABLE runtime_health RENAME TO runtime_health_v26;
CREATE TABLE runtime_health (
    component TEXT NOT NULL CHECK(component IN (
        'controller', 'sender', 'monitor', 'provider_worker', 'project_provisioner'
    )),
    instance_id TEXT NOT NULL CHECK(length(instance_id) BETWEEN 1 AND 128),
    runtime TEXT CHECK(runtime IS NULL OR length(runtime) BETWEEN 1 AND 64),
    agent_id TEXT CHECK(agent_id IS NULL OR length(agent_id) BETWEEN 1 AND 64),
    pid INTEGER NOT NULL CHECK(pid > 0),
    process_start_marker TEXT NOT NULL
        CHECK(length(process_start_marker) BETWEEN 1 AND 128),
    started_at TEXT NOT NULL CHECK(length(started_at) BETWEEN 1 AND 64),
    heartbeat_at TEXT NOT NULL CHECK(length(heartbeat_at) BETWEEN 1 AND 64),
    success_at TEXT CHECK(success_at IS NULL OR length(success_at) BETWEEN 1 AND 64),
    error_code TEXT CHECK(error_code IS NULL OR length(error_code) BETWEEN 1 AND 128),
    activity_state TEXT NOT NULL DEFAULT 'idle' CHECK(activity_state IN (
        'idle', 'leased', 'executing', 'sending', 'unknown'
    )),
    active_job_id TEXT CHECK(active_job_id IS NULL OR length(active_job_id) BETWEEN 1 AND 128),
    active_lease_expires_at TEXT CHECK(
        active_lease_expires_at IS NULL OR length(active_lease_expires_at) BETWEEN 1 AND 64
    ),
    provider_state TEXT NOT NULL DEFAULT 'unknown' CHECK(provider_state IN (
        'unknown', 'ready', 'limited', 'exhausted', 'unavailable'
    )),
    quota_remaining_percent REAL CHECK(
        quota_remaining_percent IS NULL
        OR (quota_remaining_percent >= 0 AND quota_remaining_percent <= 100)
    ),
    quota_reset_at TEXT CHECK(quota_reset_at IS NULL OR length(quota_reset_at) BETWEEN 1 AND 64),
    release_version TEXT CHECK(release_version IS NULL OR length(release_version) BETWEEN 1 AND 64),
    release_git_sha TEXT CHECK(
        release_git_sha IS NULL OR length(release_git_sha) BETWEEN 40 AND 64
    ),
    release_built_at TEXT CHECK(
        release_built_at IS NULL OR length(release_built_at) BETWEEN 1 AND 64
    ),
    release_clean INTEGER NOT NULL DEFAULT 0 CHECK(release_clean IN (0, 1)),
    updated_at TEXT NOT NULL CHECK(length(updated_at) BETWEEN 1 AND 64),
    transport_operation TEXT
        CHECK(transport_operation IS NULL OR length(transport_operation) BETWEEN 1 AND 32),
    transport_failure_class TEXT
        CHECK(transport_failure_class IS NULL OR length(transport_failure_class) BETWEEN 1 AND 64),
    transport_status_code INTEGER
        CHECK(transport_status_code IS NULL OR transport_status_code BETWEEN 100 AND 599),
    transport_retry_after INTEGER
        CHECK(transport_retry_after IS NULL OR transport_retry_after BETWEEN 0 AND 86400),
    transport_consecutive_failures INTEGER NOT NULL DEFAULT 0
        CHECK(transport_consecutive_failures BETWEEN 0 AND 1000000),
    transport_success_at TEXT
        CHECK(transport_success_at IS NULL OR length(transport_success_at) BETWEEN 1 AND 64),
    PRIMARY KEY(component, instance_id),
    CHECK(active_job_id IS NOT NULL OR activity_state IN ('idle', 'unknown')),
    CHECK(active_job_id IS NOT NULL OR active_lease_expires_at IS NULL),
    CHECK(runtime IS NOT NULL OR provider_state = 'unknown'),
    CHECK(runtime IS NOT NULL OR quota_remaining_percent IS NULL),
    CHECK(runtime IS NOT NULL OR quota_reset_at IS NULL),
    CHECK(release_clean = 0 OR (
        release_version IS NOT NULL AND release_git_sha IS NOT NULL
        AND release_built_at IS NOT NULL
    ))
);
INSERT INTO runtime_health (
    component, instance_id, runtime, agent_id, pid, process_start_marker,
    started_at, heartbeat_at, success_at, error_code, activity_state,
    active_job_id, active_lease_expires_at, provider_state,
    quota_remaining_percent, quota_reset_at, release_version, release_git_sha,
    release_built_at, release_clean, updated_at, transport_operation,
    transport_failure_class, transport_status_code, transport_retry_after,
    transport_consecutive_failures, transport_success_at
)
SELECT component, instance_id, runtime, agent_id, pid, process_start_marker,
       started_at, heartbeat_at, success_at, error_code, activity_state,
       active_job_id, active_lease_expires_at, provider_state,
       quota_remaining_percent, quota_reset_at, release_version, release_git_sha,
       release_built_at, release_clean, updated_at, transport_operation,
       transport_failure_class, transport_status_code, transport_retry_after,
       transport_consecutive_failures, transport_success_at
FROM runtime_health_v26;
DROP TABLE runtime_health_v26;
CREATE INDEX runtime_health_heartbeat ON runtime_health(heartbeat_at);
CREATE INDEX runtime_health_agent ON runtime_health(agent_id, heartbeat_at);

CREATE TABLE project_onboarding_workflows (
    workflow_id TEXT PRIMARY KEY CHECK(length(workflow_id) BETWEEN 8 AND 32),
    owner_user_id INTEGER NOT NULL CHECK(owner_user_id > 0),
    display_name TEXT CHECK(display_name IS NULL OR length(display_name) BETWEEN 1 AND 128),
    project_id TEXT CHECK(project_id IS NULL OR length(project_id) BETWEEN 1 AND 48),
    base_root TEXT CHECK(base_root IS NULL OR length(base_root) BETWEEN 1 AND 4096),
    canonical_root TEXT CHECK(canonical_root IS NULL OR length(canonical_root) BETWEEN 1 AND 4096),
    stage TEXT NOT NULL CHECK(stage IN (
        'awaiting_name','choosing_root','awaiting_folder','confirming','queued',
        'preparing_root','creating_group','group_unknown','configuring_group',
        'configuration_unknown','committing_binding','completed','cancelled',
        'expired','failed'
    )),
    telegram_chat_id INTEGER,
    telegram_access_hash INTEGER,
    lease_owner TEXT,
    lease_token TEXT,
    lease_expires_at TEXT,
    error_code TEXT CHECK(error_code IS NULL OR length(error_code) <= 128),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX project_onboarding_worker_ready
ON project_onboarding_workflows(stage, expires_at, created_at);
CREATE INDEX project_onboarding_owner_active
ON project_onboarding_workflows(owner_user_id, stage, updated_at);

CREATE TABLE project_onboarding_options (
    option_id TEXT PRIMARY KEY CHECK(length(option_id) BETWEEN 8 AND 32),
    workflow_id TEXT NOT NULL REFERENCES project_onboarding_workflows(workflow_id)
        ON DELETE CASCADE,
    base_root TEXT NOT NULL CHECK(length(base_root) BETWEEN 1 AND 4096),
    safe_label TEXT NOT NULL CHECK(length(safe_label) BETWEEN 1 AND 160),
    created_at TEXT NOT NULL,
    UNIQUE(workflow_id, base_root)
);

CREATE TABLE project_group_bindings (
    project_id TEXT PRIMARY KEY CHECK(length(project_id) BETWEEN 1 AND 48),
    telegram_chat_id INTEGER NOT NULL UNIQUE,
    canonical_root TEXT NOT NULL CHECK(length(canonical_root) BETWEEN 1 AND 4096),
    workflow_id TEXT NOT NULL UNIQUE REFERENCES project_onboarding_workflows(workflow_id),
    created_at TEXT NOT NULL
);

CREATE TABLE project_onboarding_outbox (
    outbox_id TEXT PRIMARY KEY CHECK(length(outbox_id) BETWEEN 8 AND 32),
    workflow_id TEXT NOT NULL REFERENCES project_onboarding_workflows(workflow_id),
    chat_id INTEGER NOT NULL CHECK(chat_id > 0),
    telegram_html TEXT NOT NULL CHECK(length(telegram_html) BETWEEN 1 AND 4096),
    status TEXT NOT NULL CHECK(status IN ('prepared','leased','delivered','unknown','failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count BETWEEN 0 AND 20),
    available_at TEXT NOT NULL,
    lease_owner TEXT,
    lease_token TEXT,
    lease_expires_at TEXT,
    telegram_message_id INTEGER,
    error_code TEXT CHECK(error_code IS NULL OR length(error_code) <= 128),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    delivered_at TEXT
);
CREATE INDEX project_onboarding_outbox_ready
ON project_onboarding_outbox(status, available_at, created_at);
"""


MIGRATION_28 = """
ALTER TABLE project_onboarding_workflows
ADD COLUMN required_owner_ids_json TEXT NOT NULL DEFAULT '[]'
    CHECK(length(required_owner_ids_json) BETWEEN 2 AND 4096 AND json_valid(required_owner_ids_json));
ALTER TABLE project_onboarding_workflows
ADD COLUMN resume_stage TEXT
    CHECK(resume_stage IS NULL OR resume_stage IN ('preparing_root','configuring_group'));

CREATE TABLE project_command_scopes (
    telegram_chat_id INTEGER NOT NULL
        REFERENCES project_group_bindings(telegram_chat_id) ON DELETE CASCADE,
    bot_identity TEXT NOT NULL CHECK(length(bot_identity) BETWEEN 1 AND 64),
    phase TEXT NOT NULL CHECK(phase IN ('set','verify')),
    status TEXT NOT NULL CHECK(status IN ('pending','leased','ready','failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count BETWEEN 0 AND 20),
    total_attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(total_attempt_count BETWEEN 0 AND 40),
    available_at TEXT NOT NULL,
    lease_owner TEXT,
    lease_token TEXT,
    lease_expires_at TEXT,
    error_code TEXT CHECK(error_code IS NULL OR length(error_code) <= 128),
    updated_at TEXT NOT NULL,
    ready_at TEXT,
    PRIMARY KEY(telegram_chat_id, bot_identity)
);
CREATE INDEX project_command_scopes_ready
ON project_command_scopes(status, available_at, bot_identity, telegram_chat_id);

CREATE TABLE project_command_cooldowns (
    bot_identity TEXT PRIMARY KEY CHECK(length(bot_identity) BETWEEN 1 AND 64),
    available_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX project_onboarding_reserved_project
ON project_onboarding_workflows(project_id)
WHERE project_id IS NOT NULL
  AND stage NOT IN ('completed','cancelled','expired')
  AND (stage<>'failed' OR resume_stage IS NOT NULL);
CREATE UNIQUE INDEX project_onboarding_reserved_root
ON project_onboarding_workflows(canonical_root)
WHERE canonical_root IS NOT NULL
  AND stage NOT IN ('completed','cancelled','expired')
  AND (stage<>'failed' OR resume_stage IS NOT NULL);

"""


MIGRATION_29 = """
CREATE TABLE project_edit_workflows (
    workflow_id TEXT PRIMARY KEY CHECK(length(workflow_id) BETWEEN 8 AND 32),
    owner_user_id INTEGER NOT NULL CHECK(owner_user_id > 0),
    project_id TEXT CHECK(project_id IS NULL OR length(project_id) BETWEEN 1 AND 48),
    old_display_name TEXT CHECK(old_display_name IS NULL OR length(old_display_name) >= 1),
    new_display_name TEXT CHECK(
        new_display_name IS NULL OR length(new_display_name) BETWEEN 1 AND 128
    ),
    old_root TEXT CHECK(old_root IS NULL OR length(old_root) BETWEEN 1 AND 4096),
    old_binding_root TEXT CHECK(
        old_binding_root IS NULL OR length(old_binding_root) BETWEEN 1 AND 4096
    ),
    new_root TEXT CHECK(new_root IS NULL OR length(new_root) BETWEEN 1 AND 4096),
    operation TEXT CHECK(operation IS NULL OR operation IN ('rename','relocate')),
    root_mode TEXT CHECK(root_mode IS NULL OR root_mode IN ('existing','initialize','create')),
    stage TEXT NOT NULL CHECK(stage IN (
        'choosing_project','choosing_operation','awaiting_name','choosing_root',
        'confirming','applying','completed','cancelled','expired','failed'
    )),
    error_code TEXT CHECK(error_code IS NULL OR length(error_code) <= 128),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);
CREATE INDEX project_edit_owner_active
ON project_edit_workflows(owner_user_id, stage, updated_at);
CREATE INDEX project_edit_recovery
ON project_edit_workflows(stage, updated_at);

CREATE TABLE project_edit_project_options (
    option_id TEXT PRIMARY KEY CHECK(length(option_id) BETWEEN 8 AND 32),
    workflow_id TEXT NOT NULL REFERENCES project_edit_workflows(workflow_id)
        ON DELETE CASCADE,
    project_id TEXT NOT NULL CHECK(length(project_id) BETWEEN 1 AND 48),
    safe_label TEXT NOT NULL CHECK(length(safe_label) BETWEEN 1 AND 160),
    created_at TEXT NOT NULL,
    UNIQUE(workflow_id, project_id)
);

CREATE TABLE project_edit_root_options (
    option_id TEXT PRIMARY KEY CHECK(length(option_id) BETWEEN 8 AND 32),
    workflow_id TEXT NOT NULL REFERENCES project_edit_workflows(workflow_id)
        ON DELETE CASCADE,
    canonical_root TEXT NOT NULL CHECK(length(canonical_root) BETWEEN 1 AND 4096),
    root_mode TEXT NOT NULL CHECK(root_mode IN ('existing','initialize','create')),
    safe_label TEXT NOT NULL CHECK(length(safe_label) BETWEEN 1 AND 160),
    created_at TEXT NOT NULL,
    UNIQUE(workflow_id, canonical_root)
);
"""


MIGRATION_30 = (
    """
DROP TRIGGER codex_origin_identity_immutable;
DROP TRIGGER codex_origin_reservation_retained;
DROP TRIGGER codex_origin_activation_immutable;
DROP TRIGGER codex_origin_binding_guard;
"""
    + MIGRATION_25.split("ALTER TABLE external_turn_excerpts", 1)[0]
    .replace("CREATE TABLE codex_session_origins", "CREATE TABLE codex_session_origins_v30")
    .replace("CHECK(model_provider = 'openai')", "CHECK(length(model_provider) BETWEEN 1 AND 64)")
    + """
INSERT INTO codex_session_origins_v30 SELECT * FROM codex_session_origins;
DROP TABLE codex_session_origins;
ALTER TABLE codex_session_origins_v30 RENAME TO codex_session_origins;
"""
    + "CREATE TRIGGER codex_origin_identity_immutable"
    + MIGRATION_25.split("CREATE TRIGGER codex_origin_identity_immutable", 1)[1]
    + """
ALTER TABLE session_connect_workflows ADD COLUMN source_model_provider TEXT
    NOT NULL DEFAULT 'openai' CHECK(length(source_model_provider) BETWEEN 1 AND 64);
"""
)


MIGRATION_31 = """
UPDATE topics
SET execution_scope = 'project:' || project_id
WHERE execution_scope IS NULL OR execution_scope = '';
CREATE INDEX IF NOT EXISTS topics_execution_scope
ON topics(execution_scope, topic_id);
"""


MIGRATION_32 = """
CREATE TABLE IF NOT EXISTS worktree_lanes (
    lane_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    topic_id INTEGER REFERENCES topics(topic_id),
    worktree_path TEXT NOT NULL UNIQUE,
    branch_name TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL CHECK(status IN ('active', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cleaned_at TEXT
);
CREATE TABLE IF NOT EXISTS execution_scheduler_grants (
    agent_id TEXT PRIMARY KEY,
    last_grant_sequence INTEGER NOT NULL CHECK(last_grant_sequence >= 0),
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_scheduler_workers (
    agent_id TEXT PRIMARY KEY,
    declared_capacity INTEGER NOT NULL CHECK(declared_capacity BETWEEN 1 AND 16),
    observed_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS worktree_lanes_one_active_topic
ON worktree_lanes(topic_id)
WHERE status = 'active' AND topic_id IS NOT NULL;
"""


MIGRATION_33 = """
CREATE TABLE IF NOT EXISTS incoming_materials (
    material_id TEXT PRIMARY KEY CHECK(length(material_id) BETWEEN 1 AND 128),
    job_id TEXT REFERENCES provider_jobs(job_id),
    topic_id INTEGER NOT NULL REFERENCES topics(topic_id),
    project_id TEXT NOT NULL CHECK(length(project_id) BETWEEN 1 AND 128),
    execution_scope TEXT NOT NULL CHECK(length(execution_scope) BETWEEN 1 AND 4096),
    agent_id TEXT CHECK(agent_id IS NULL OR length(agent_id) BETWEEN 1 AND 64),
    session_id TEXT REFERENCES agent_sessions(session_id),
    session_generation INTEGER CHECK(
        session_generation IS NULL OR session_generation > 0
    ),
    chat_id INTEGER NOT NULL CHECK(chat_id != 0),
    message_id INTEGER NOT NULL CHECK(message_id > 0),
    attachment_index INTEGER NOT NULL CHECK(attachment_index > 0),
    media_group_id TEXT CHECK(length(media_group_id) <= 256),
    origin TEXT NOT NULL CHECK(origin IN ('topic', 'direct', 'forward')),
    kind TEXT NOT NULL CHECK(length(kind) BETWEEN 1 AND 32),
    content_kind TEXT CHECK(content_kind IN ('text', 'image')),
    file_unique_id TEXT CHECK(length(file_unique_id) <= 512),
    display_name TEXT NOT NULL CHECK(length(display_name) BETWEEN 1 AND 128),
    mime_type TEXT CHECK(length(mime_type) <= 256),
    declared_size INTEGER CHECK(declared_size IS NULL OR declared_size >= 0),
    storage_path TEXT CHECK(length(storage_path) <= 4096),
    byte_size INTEGER CHECK(byte_size IS NULL OR byte_size >= 0),
    sha256 TEXT CHECK(sha256 IS NULL OR length(sha256) = 64),
    status TEXT NOT NULL CHECK(status IN ('stored', 'unavailable', 'consumed')),
    unavailable_code TEXT CHECK(length(unavailable_code) <= 64),
    unavailable_detail TEXT CHECK(length(unavailable_detail) <= 500),
    created_at TEXT NOT NULL,
    consumed_at TEXT,
    UNIQUE(chat_id, message_id, attachment_index),
    CHECK(
        (agent_id IS NULL AND session_id IS NULL AND session_generation IS NULL)
        OR
        (agent_id IS NOT NULL AND session_id IS NOT NULL AND session_generation IS NOT NULL)
    ),
    CHECK(
        (status IN ('stored', 'consumed') AND content_kind IS NOT NULL
            AND storage_path IS NOT NULL AND byte_size IS NOT NULL AND sha256 IS NOT NULL
            AND unavailable_code IS NULL AND unavailable_detail IS NULL)
        OR
        (status = 'unavailable' AND content_kind IS NULL AND storage_path IS NULL
            AND byte_size IS NULL AND sha256 IS NULL AND unavailable_code IS NOT NULL
            AND unavailable_detail IS NOT NULL)
    ),
    CHECK((status = 'consumed') = (consumed_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS incoming_materials_job
ON incoming_materials(job_id, attachment_index, message_id);
CREATE INDEX IF NOT EXISTS incoming_materials_session
ON incoming_materials(session_id, session_generation, status);
"""


# Reuse the frozen v33 column order and indexes. Only the content CHECK is widened.
MIGRATION_66 = (
    "ALTER TABLE incoming_materials RENAME TO incoming_materials_v65;\n"
    "DROP INDEX incoming_materials_job;\nDROP INDEX incoming_materials_session;\n"
    + MIGRATION_33.replace(
        "content_kind IN ('text', 'image')", "content_kind IN ('text', 'image', 'document')"
    )
    + "INSERT INTO incoming_materials SELECT * FROM incoming_materials_v65;\n"
    "DROP TABLE incoming_materials_v65;\n"
)


MIGRATION_34 = """
CREATE TABLE IF NOT EXISTS provider_turn_terminal_evidence (
    job_id TEXT PRIMARY KEY REFERENCES provider_jobs(job_id),
    terminal_status TEXT NOT NULL CHECK(terminal_status IN ('failed', 'interrupted')),
    provider_thread_id TEXT NOT NULL,
    provider_turn_id TEXT NOT NULL,
    project_root TEXT NOT NULL,
    observed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_job_holds (
    job_id TEXT PRIMARY KEY REFERENCES provider_jobs(job_id),
    cause_job_id TEXT NOT NULL REFERENCES provider_jobs(job_id),
    held_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_job_continuations (
    source_job_id TEXT PRIMARY KEY REFERENCES provider_jobs(job_id),
    continuation_job_id TEXT NOT NULL UNIQUE REFERENCES provider_jobs(job_id),
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_turn_observations (
    job_id TEXT PRIMARY KEY REFERENCES provider_jobs(job_id),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count BETWEEN 0 AND 3),
    next_check_at TEXT NOT NULL,
    last_status TEXT CHECK(last_status IN ('active', 'unknown')),
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS provider_recovery_notices (
    job_id TEXT PRIMARY KEY REFERENCES provider_jobs(job_id),
    outbox_id TEXT NOT NULL,
    telegram_html TEXT NOT NULL,
    delivery_status TEXT NOT NULL,
    telegram_message_id INTEGER,
    saved_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS provider_turn_observations_due
ON provider_turn_observations(next_check_at, attempt_count);
"""


MIGRATION_35 = """
CREATE TABLE IF NOT EXISTS hub_blocker_outbox (
    outbox_id TEXT PRIMARY KEY,
    event_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('rejected', 'held', 'released')),
    chat_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL,
    reply_to_message_id INTEGER,
    telegram_html TEXT NOT NULL,
    reply_markup_json TEXT,
    blocker_topic_id INTEGER REFERENCES topics(topic_id),
    blocker_session_id TEXT,
    blocker_generation INTEGER,
    blocker_kind TEXT CHECK(blocker_kind IN ('local', 'terminal', 'uncertain')),
    blocker_job_id TEXT REFERENCES provider_jobs(job_id),
    job_id TEXT REFERENCES provider_jobs(job_id),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending', 'sending', 'delivered', 'failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0,
    available_at TEXT NOT NULL,
    lease_owner TEXT,
    lease_token TEXT,
    lease_expires_at TEXT,
    telegram_message_id INTEGER,
    error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    delivered_at TEXT
);
CREATE INDEX IF NOT EXISTS hub_blocker_outbox_due
ON hub_blocker_outbox(status, available_at, created_at);
"""


@dataclass(frozen=True, slots=True)
class MigrationResult:
    previous_version: int
    current_version: int
    backup_path: Path | None


def _ensure_legacy_columns(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(agent_sessions)")}
    if columns and "writer_mode" not in columns:
        connection.execute(
            "ALTER TABLE agent_sessions ADD COLUMN writer_mode TEXT NOT NULL DEFAULT 'telegram'"
        )


def _ensure_execution_scope_column(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(topics)")}
    if columns and "execution_scope" not in columns:
        connection.execute("ALTER TABLE topics ADD COLUMN execution_scope TEXT")


def _ensure_input_group_key_column(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(provider_jobs)")}
    if columns and "input_group_key" not in columns:
        connection.execute(
            """ALTER TABLE provider_jobs ADD COLUMN input_group_key TEXT CHECK(
                   input_group_key IS NULL OR length(input_group_key) BETWEEN 1 AND 256
               )"""
        )


def _ensure_hold_decision_columns(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(provider_job_holds)")}
    if "hold_reason" not in columns:
        connection.execute(
            """ALTER TABLE provider_job_holds ADD COLUMN hold_reason TEXT NOT NULL
               DEFAULT 'uncertainty' CHECK(hold_reason IN ('uncertainty','local','terminal'))"""
        )
    if "decision" not in columns:
        connection.execute(
            """ALTER TABLE provider_job_holds ADD COLUMN decision TEXT NOT NULL
               DEFAULT 'pending' CHECK(decision IN ('pending','confirmed','cancelled'))"""
        )
    if "decided_at" not in columns:
        connection.execute("ALTER TABLE provider_job_holds ADD COLUMN decided_at TEXT")


def migrate_connection(connection: sqlite3.Connection) -> tuple[int, int]:
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    previous = int(connection.execute("PRAGMA user_version").fetchone()[0])
    if previous > LATEST_SCHEMA_VERSION:
        raise RuntimeError(
            f"database schema {previous} is newer than supported {LATEST_SCHEMA_VERSION}"
        )
    migrations = (
        MIGRATION_1,
        MIGRATION_2,
        MIGRATION_3,
        MIGRATION_4,
        MIGRATION_5,
        MIGRATION_6,
        MIGRATION_7,
        MIGRATION_8,
        MIGRATION_9,
        MIGRATION_10,
        MIGRATION_11,
        MIGRATION_12,
        MIGRATION_13,
        MIGRATION_14,
        MIGRATION_15,
        MIGRATION_16,
        MIGRATION_17,
        MIGRATION_18,
        MIGRATION_19,
        MIGRATION_20,
        MIGRATION_21,
        MIGRATION_22,
        MIGRATION_23,
        MIGRATION_24,
        MIGRATION_25,
        MIGRATION_26,
        MIGRATION_27,
        MIGRATION_28,
        MIGRATION_29,
        MIGRATION_30,
        MIGRATION_31,
        MIGRATION_32,
        MIGRATION_33,
        MIGRATION_34,
        MIGRATION_35,
        MIGRATION_36,
        MIGRATION_37,
        MIGRATION_38,
        MIGRATION_39,
        MIGRATION_40,
        MIGRATION_41,
        MIGRATION_42,
        MIGRATION_43,
        MIGRATION_44,
        MIGRATION_45,
        MIGRATION_46,
        MIGRATION_47,
        MIGRATION_48,
        MIGRATION_49,
        MIGRATION_50,
        MIGRATION_51,
        MIGRATION_52,
        MIGRATION_53,
        MIGRATION_54,
        MIGRATION_55,
        MIGRATION_56,
        MIGRATION_57,
        MIGRATION_58,
        MIGRATION_59,
        MIGRATION_60,
        MIGRATION_61,
        MIGRATION_62,
        MIGRATION_63,
        MIGRATION_64,
        MIGRATION_65,
        MIGRATION_66,
        MIGRATION_67,
        MIGRATION_68,
    )
    if previous < LATEST_SCHEMA_VERSION:
        try:
            connection.execute("BEGIN IMMEDIATE")
            for version, script in enumerate(migrations[:LATEST_SCHEMA_VERSION], start=1):
                if previous >= version:
                    continue
                if version == 31:
                    _ensure_execution_scope_column(connection)
                if version == 33:
                    _ensure_input_group_key_column(connection)
                if version == 35:
                    _ensure_hold_decision_columns(connection)
                if version == 39:
                    ensure_codex_permission_columns(connection)
                if version == 53:
                    ensure_claude_material_notice_column(connection)
                if (
                    version == 47
                    and connection.execute(
                        "SELECT 1 FROM telegram_delivery_control_dispositions LIMIT 1"
                    ).fetchone()
                    is not None
                ):
                    raise RuntimeError("schema46 control ledger must be empty before activation")
                _execute_migration_script(connection, script)
                if version == 58:
                    backfill_artifact_retirements(connection)
                if version == 59 and not has_complete_artifact_retirement_schema(connection):
                    raise RuntimeError("schema58 artifact retirement evidence is unavailable")
                if version == 1:
                    _ensure_legacy_columns(connection)
                connection.execute(f"PRAGMA user_version = {version}")
            check = connection.execute("PRAGMA integrity_check").fetchone()
            if check is None or check[0] != "ok":
                raise RuntimeError("SQLite integrity check failed during migration")
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise RuntimeError("SQLite foreign key check failed during migration")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
    current = int(connection.execute("PRAGMA user_version").fetchone()[0])
    return previous, current


@contextmanager
def _migration_lock(path: Path) -> Iterator[None]:
    lock_path = path.with_name(f".{path.name}.migration.lock")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        os.chmod(lock_path, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def migrate_database(path: Path, *, create_backup: bool = True) -> MigrationResult:
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with _migration_lock(path):
        existed = path.exists() and path.stat().st_size > 0
        backup_path: Path | None = None
        connection: sqlite3.Connection | None = sqlite3.connect(path)
        try:
            previous = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if existed and previous < LATEST_SCHEMA_VERSION and create_backup:
                connection.close()
                connection = None
                backup_path = backup_database(path)
                connection = sqlite3.connect(path)
            _, current = migrate_connection(connection)
            check = connection.execute("PRAGMA integrity_check").fetchone()
            if check is None or check[0] != "ok":
                raise RuntimeError("SQLite integrity check failed after migration")
        except Exception:
            if connection is not None:
                try:
                    connection.rollback()
                except sqlite3.Error:
                    pass
            raise
        finally:
            if connection is not None:
                try:
                    connection.close()
                except sqlite3.Error:
                    pass
    os.chmod(path, 0o600)
    return MigrationResult(previous, current, backup_path)

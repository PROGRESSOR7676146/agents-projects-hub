"""Held request notices (35) and decision card edit scheduling (69)."""

import sqlite3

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


def ensure_hold_decision_columns(connection: sqlite3.Connection) -> None:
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


# Validate the marker again in Python. Match only the final part, even on upgrade.
_PROMPTS = """
SELECT 'prompt', o.job_id, o.chat_id, o.thread_id, p.telegram_message_id
FROM telegram_outbox_parts p JOIN telegram_outbox o USING(outbox_id)
WHERE o.purpose='execution_notice' AND p.receipt_validation_version=1
  AND p.telegram_message_id>0 AND p.part_type='text'
  AND p.telegram_html LIKE '[[hub-uncertain:v1:%]]'
  AND p.part_index=(SELECT MAX(last.part_index) FROM telegram_outbox_parts last
                     WHERE last.outbox_id=p.outbox_id)
"""
_HELD = """
SELECT 'held', job_id, chat_id, thread_id, telegram_message_id
FROM hub_blocker_outbox
WHERE kind='held' AND event_key='held:'||job_id AND status='delivered'
  AND telegram_message_id>0
"""
_INSERT = """INSERT OR IGNORE INTO decision_card_edits
(kind,job_id,chat_id,thread_id,message_id) """

DECISION_CARD_SCHEMA = f"""
CREATE TABLE decision_card_edits (
    kind TEXT NOT NULL CHECK(kind IN ('prompt','held')),
    job_id TEXT NOT NULL REFERENCES provider_jobs(job_id),
    chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
    shown TEXT, refusal TEXT CHECK(refusal IN ('busy','binding','tail','control')),
    due TEXT DEFAULT '', lease TEXT, until_at TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(kind,job_id), UNIQUE(chat_id,message_id)
);
CREATE INDEX decision_card_due ON decision_card_edits(due) WHERE due IS NOT NULL;
{_INSERT}{_PROMPTS};
{_INSERT}{_HELD};
CREATE TRIGGER decision_card_prompt AFTER UPDATE OF telegram_message_id,receipt_validation_version
ON telegram_outbox_parts WHEN NEW.telegram_message_id>0 AND NEW.receipt_validation_version=1
  AND NEW.telegram_html LIKE '[[hub-uncertain:v1:%]]'
BEGIN
    {_INSERT}{_PROMPTS} AND p.outbox_id=NEW.outbox_id AND p.part_index=NEW.part_index;
END;
CREATE TRIGGER decision_card_hold AFTER UPDATE OF status,telegram_message_id
ON hub_blocker_outbox WHEN NEW.kind='held' AND NEW.status='delivered'
BEGIN
    {_INSERT}{_HELD} AND outbox_id=NEW.outbox_id;
END;
"""

"""Schema 64. Recovery is separate from the single final outbox and its receipts."""

TOPIC_RECOVERY_SCHEMA = """
CREATE TABLE telegram_topic_recoveries (
    source TEXT PRIMARY KEY REFERENCES telegram_send_attempts(attempt_id),
    outbox_id TEXT NOT NULL REFERENCES telegram_outbox(outbox_id),
    job_id TEXT NOT NULL REFERENCES provider_jobs(job_id),
    result_id TEXT NOT NULL,
    project_id TEXT NOT NULL, scope TEXT NOT NULL,
    topic_id INTEGER NOT NULL, session_id TEXT NOT NULL, generation INTEGER NOT NULL,
    agent TEXT NOT NULL, chat_id INTEGER NOT NULL CHECK(chat_id<0),
    thread_id INTEGER NOT NULL CHECK(thread_id>0),
    notice_id TEXT NOT NULL REFERENCES task_lifecycle_notices(notice_id),
    message_id INTEGER CHECK(message_id>0),
    bot INTEGER NOT NULL CHECK(bot>0), owners TEXT NOT NULL,
    token TEXT UNIQUE NOT NULL, expires TEXT NOT NULL,
    snapshot TEXT NOT NULL CHECK(length(snapshot)=64),
    first_part INTEGER NOT NULL CHECK(first_part>0), last_part INTEGER NOT NULL,
    next_part INTEGER NOT NULL, due TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN
      ('offer','ready','unknown','failed','complete','obsolete','original','confirmed')),
    actor INTEGER, authorized_at TEXT,
    dirty INTEGER NOT NULL DEFAULT 1, edit_due TEXT NOT NULL, edits INTEGER NOT NULL DEFAULT 0,
    CHECK(first_part<=next_part AND next_part<=last_part+1),
    CHECK((state='complete')=(next_part=last_part+1)),
    CHECK((actor IS NULL)=(authorized_at IS NULL))
);
CREATE INDEX telegram_topic_recovery_due ON telegram_topic_recoveries(state,due);
CREATE INDEX telegram_topic_recovery_target ON telegram_topic_recoveries(outbox_id);
CREATE TABLE telegram_recovery_attempts (
    id TEXT PRIMARY KEY, source TEXT NOT NULL REFERENCES telegram_topic_recoveries(source),
    part INTEGER NOT NULL, sender TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('copy','tail','expired')),
    payload_hash TEXT NOT NULL CHECK(length(payload_hash)=64),
    started_at TEXT NOT NULL
);
CREATE INDEX telegram_recovery_parts ON telegram_recovery_attempts(source,part);
CREATE UNIQUE INDEX telegram_recovery_copy ON telegram_recovery_attempts(source) WHERE kind='copy';
CREATE TABLE telegram_recovery_outcomes (
    id TEXT PRIMARY KEY REFERENCES telegram_recovery_attempts(id),
    outcome TEXT NOT NULL CHECK(outcome IN ('delivered','rejected','unsent')),
    message_id INTEGER CHECK(typeof(message_id)='integer' AND message_id>0 OR message_id IS NULL),
    recorded_at TEXT NOT NULL,
    CHECK((outcome='delivered')=(message_id IS NOT NULL))
);
CREATE TRIGGER telegram_recovery_identity BEFORE UPDATE OF
    source,outbox_id,job_id,result_id,project_id,scope,topic_id,session_id,generation,agent,
    chat_id,thread_id,bot,owners,snapshot,first_part,last_part
ON telegram_topic_recoveries BEGIN SELECT RAISE(ABORT,'immutable recovery binding'); END;
-- Before any binding or consent, an unconfirmed repair warning can give
-- way to a receipted legacy warning from rollback. Never move a bound control.
CREATE TRIGGER telegram_recovery_bind BEFORE UPDATE OF notice_id,message_id ON telegram_topic_recoveries
WHEN OLD.message_id IS NOT NULL OR NEW.message_id IS NULL
OR (NEW.notice_id!=OLD.notice_id AND (
    OLD.state!='offer' OR NEW.state!='offer' OR OLD.actor IS NOT NULL OR NEW.actor IS NOT NULL
    OR NEW.token=OLD.token OR EXISTS (SELECT 1 FROM telegram_recovery_attempts WHERE source=OLD.source)
    OR NOT EXISTS (SELECT 1 FROM task_lifecycle_notices initial
        WHERE initial.notice_id=OLD.notice_id AND initial.job_id=OLD.job_id
        AND initial.event_key='delivery-repair:'||OLD.outbox_id
        AND initial.status IN ('unknown','superseded') AND initial.telegram_message_id IS NULL)
))
OR NOT EXISTS (
    SELECT 1 FROM task_lifecycle_notices n WHERE n.notice_id=NEW.notice_id
    AND n.event_key IN ('delivery-wait:'||OLD.outbox_id,'delivery-gap:'||OLD.outbox_id,
                        'delivery-repair:'||OLD.outbox_id)
    AND n.status='delivered' AND n.kind='delivery_wait' AND n.job_id=OLD.job_id
    AND n.chat_id=OLD.chat_id AND n.thread_id=OLD.thread_id AND n.telegram_message_id=NEW.message_id)
BEGIN SELECT RAISE(ABORT,'invalid recovery warning receipt'); END;
CREATE TRIGGER telegram_recovery_consent BEFORE UPDATE OF actor,authorized_at
ON telegram_topic_recoveries WHEN OLD.actor IS NOT NULL
BEGIN SELECT RAISE(ABORT,'immutable recovery decision'); END;
CREATE TRIGGER telegram_recovery_keep BEFORE DELETE ON telegram_topic_recoveries
BEGIN SELECT RAISE(ABORT,'retained recovery'); END;
""" + "".join(
    f"""
CREATE TRIGGER {table}_update BEFORE UPDATE ON {table}
BEGIN SELECT RAISE(ABORT,'immutable recovery evidence'); END;
CREATE TRIGGER {table}_delete BEFORE DELETE ON {table}
BEGIN SELECT RAISE(ABORT,'immutable recovery evidence'); END;
CREATE TRIGGER {table}_replace BEFORE INSERT ON {table}
WHEN EXISTS (SELECT 1 FROM {table} WHERE id=NEW.id)
BEGIN SELECT RAISE(ABORT,'immutable recovery evidence'); END;
"""
    for table in ("telegram_recovery_attempts", "telegram_recovery_outcomes")
)

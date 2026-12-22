"""Schema 65. No historical input is attributed to an owner by migration."""

TOPIC_RESCUE_SCHEMA = """
CREATE TABLE IF NOT EXISTS telegram_request_owners (
    job_id TEXT PRIMARY KEY REFERENCES provider_jobs(job_id),
    owner INTEGER NOT NULL CHECK(owner>0),
    bot INTEGER NOT NULL CHECK(bot>0)
);
CREATE TABLE IF NOT EXISTS telegram_private_rescues (
    outbox_id TEXT PRIMARY KEY REFERENCES telegram_outbox(outbox_id),
    job_id TEXT NOT NULL UNIQUE REFERENCES telegram_request_owners(job_id),
    token TEXT NOT NULL UNIQUE,
    snapshot TEXT NOT NULL CHECK(length(snapshot)=64),
    created TEXT NOT NULL,
    expires TEXT NOT NULL,
    started TEXT,
    message_id INTEGER CHECK(message_id>0),
    CHECK(message_id IS NULL OR started IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS telegram_private_rescue_due
ON telegram_private_rescues(created) WHERE started IS NULL;
"""

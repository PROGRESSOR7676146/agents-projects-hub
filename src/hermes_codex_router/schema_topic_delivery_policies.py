"""Schema 63: owner-set standing delivery policy per topic (ADR 0126).

Additive only. No row means the policy is off. The tables hold a setting and its
change log; they never record, replace or imply a delivery receipt.
"""

TOPIC_DELIVERY_POLICY_SCHEMA = """
CREATE TABLE IF NOT EXISTS topic_delivery_policies (
    topic_id INTEGER PRIMARY KEY REFERENCES topics(topic_id),
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    mode TEXT NOT NULL CHECK(mode='continue_past_unknown_final'),
    authority TEXT NOT NULL CHECK(authority='local_owner_cli'),
    set_at TEXT NOT NULL CHECK(length(set_at) BETWEEN 1 AND 64)
);
CREATE TABLE IF NOT EXISTS topic_delivery_policy_changes (
    change_id INTEGER PRIMARY KEY AUTOINCREMENT,
    topic_id INTEGER NOT NULL REFERENCES topics(topic_id),
    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    authority TEXT NOT NULL CHECK(authority='local_owner_cli'),
    changed_at TEXT NOT NULL CHECK(length(changed_at) BETWEEN 1 AND 64)
);
CREATE TRIGGER IF NOT EXISTS topic_delivery_policy_changes_immutable_update
BEFORE UPDATE ON topic_delivery_policy_changes
BEGIN SELECT RAISE(ABORT, 'topic delivery policy changes are immutable'); END;
CREATE TRIGGER IF NOT EXISTS topic_delivery_policy_changes_immutable_delete
BEFORE DELETE ON topic_delivery_policy_changes
BEGIN SELECT RAISE(ABORT, 'topic delivery policy changes are immutable'); END;
"""

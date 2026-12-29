"""Schema 67. One offer per warning, at most one decision per disputed send."""

RECOVERY_CARDS_SCHEMA = """
CREATE TABLE telegram_recovery_cards (
    source TEXT NOT NULL REFERENCES telegram_topic_recoveries(source),
    notice_id TEXT NOT NULL REFERENCES task_lifecycle_notices(notice_id),
    epoch TEXT NOT NULL, token TEXT UNIQUE NOT NULL,
    decision TEXT CHECK(decision IN ('continue','resend')),
    message_id INTEGER CHECK(message_id>0),
    dirty INTEGER NOT NULL DEFAULT 0, edits INTEGER NOT NULL DEFAULT 0, edit_due TEXT NOT NULL,
    PRIMARY KEY(source,notice_id),
    CHECK((decision IS NULL)=(message_id IS NULL))
);
CREATE UNIQUE INDEX telegram_recovery_one_decision ON telegram_recovery_cards(source)
    WHERE decision IS NOT NULL;
CREATE INDEX telegram_recovery_card_notice ON telegram_recovery_cards(notice_id,source);
CREATE INDEX telegram_recovery_card_edits ON telegram_recovery_cards(dirty,edit_due);
CREATE TRIGGER telegram_recovery_card_identity BEFORE UPDATE OF source,notice_id
ON telegram_recovery_cards BEGIN SELECT RAISE(ABORT,'immutable recovery card'); END;
CREATE TRIGGER telegram_recovery_card_decision BEFORE UPDATE OF decision,message_id,token,epoch
ON telegram_recovery_cards WHEN OLD.decision IS NOT NULL
BEGIN SELECT RAISE(ABORT,'immutable recovery decision'); END;
CREATE TRIGGER telegram_recovery_card_keep BEFORE DELETE ON telegram_recovery_cards
BEGIN SELECT RAISE(ABORT,'retained recovery card'); END;
CREATE TRIGGER telegram_recovery_card_replace BEFORE INSERT ON telegram_recovery_cards
WHEN EXISTS(SELECT 1 FROM telegram_recovery_cards WHERE token=NEW.token OR
    (source=NEW.source AND (notice_id=NEW.notice_id OR NEW.decision IS NOT NULL)))
BEGIN SELECT RAISE(ABORT,'retained recovery card'); END;
CREATE TRIGGER telegram_recovery_reminders AFTER UPDATE OF state,token ON telegram_topic_recoveries
WHEN OLD.state!=NEW.state OR OLD.token!=NEW.token
BEGIN
    UPDATE telegram_recovery_cards SET dirty=1,edits=0,edit_due=''
    WHERE source=NEW.source AND notice_id!=NEW.notice_id;
END;
"""

"""Schema 62: owner-selected private widget and exact outgoing UI attempts."""

PRIVATE_WIDGET_SCHEMA = """
CREATE TABLE IF NOT EXISTS private_turn_widgets (
    owner_id INTEGER PRIMARY KEY CHECK(owner_id>0),
    bot_id INTEGER NOT NULL CHECK(bot_id>0),
    project_id TEXT NOT NULL CHECK(length(project_id)>0),
    chat_id INTEGER NOT NULL CHECK(chat_id<0),
    generation INTEGER NOT NULL DEFAULT 1,
    message_id INTEGER CHECK(message_id>0),
    pinned INTEGER NOT NULL DEFAULT 0 CHECK(pinned IN (0,1)),
    confirmed_data TEXT CHECK(length(CAST(confirmed_data AS BLOB))<=1024),
    caption_digest TEXT,
    stopped_reason TEXT,
    due_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS private_widget_operations (
    token TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES private_turn_widgets(owner_id),
    bot_id INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    project_id TEXT NOT NULL,
    chat_id INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('create','edit','caption','pin')),
    target INTEGER,
    digest TEXT NOT NULL,
    started_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('sending','confirmed','unknown','rejected')),
    receipt INTEGER CHECK(receipt>0),
    reason TEXT,
    finished_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS private_widget_sending ON private_widget_operations(owner_id)
    WHERE state='sending';
CREATE INDEX IF NOT EXISTS private_widget_history ON private_widget_operations(owner_id,started_at);
"""

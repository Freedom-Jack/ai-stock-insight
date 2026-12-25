CREATE TABLE news_checks (
    event_id TEXT NOT NULL, version INTEGER NOT NULL,
    checked_at TEXT NOT NULL, model TEXT NOT NULL,
    prior_lane TEXT NOT NULL, prior_reason TEXT NOT NULL,
    outcome TEXT NOT NULL, topic TEXT NOT NULL, score REAL NOT NULL,
    PRIMARY KEY(event_id,version),
    FOREIGN KEY(event_id,version) REFERENCES event_versions(event_id,version)
);
CREATE INDEX news_check_window ON news_checks(checked_at,outcome);
CREATE INDEX pending_news ON event_versions(received_at) WHERE kind='news' AND task_id IS NULL;
CREATE TABLE news_engine (
    id INTEGER PRIMARY KEY CHECK(id=1), model TEXT NOT NULL, state TEXT NOT NULL, updated_at TEXT NOT NULL
);

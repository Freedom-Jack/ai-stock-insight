CREATE TABLE feed_state (
    source_id TEXT PRIMARY KEY,
    active INTEGER NOT NULL DEFAULT 1,
    next_due TEXT NOT NULL,
    coverage TEXT NOT NULL DEFAULT 'pending',
    last_attempt TEXT, last_success TEXT, gap_at TEXT, detail TEXT,
    etag TEXT, last_modified TEXT, failures INTEGER NOT NULL DEFAULT 0,
    lease TEXT, lease_until TEXT
);
CREATE TABLE feed_checks (
    id INTEGER PRIMARY KEY, source_id TEXT NOT NULL REFERENCES feed_state,
    attempted_at TEXT NOT NULL, finished_at TEXT NOT NULL,
    result TEXT NOT NULL, observed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX feed_checks_recent ON feed_checks(source_id, finished_at);
CREATE TABLE event_versions (
    event_id TEXT NOT NULL, version INTEGER NOT NULL,
    source_id TEXT NOT NULL, external_id TEXT NOT NULL, digest TEXT NOT NULL,
    published_at TEXT, occurred_at TEXT, received_at TEXT NOT NULL,
    title TEXT NOT NULL, summary TEXT NOT NULL, url TEXT NOT NULL, kind TEXT NOT NULL,
    qualification TEXT NOT NULL CHECK(qualification IN ('baseline','candidate','qualified')),
    alert_id TEXT UNIQUE, report TEXT, sequence INTEGER, updated_at TEXT,
    case_id TEXT REFERENCES research_cases(id),
    PRIMARY KEY(event_id,version)
);
CREATE INDEX events_history ON event_versions(received_at);
CREATE TABLE event_evidence (
    event_id TEXT NOT NULL, version INTEGER NOT NULL, passage_id TEXT NOT NULL REFERENCES passages(id),
    witness_source TEXT NOT NULL, witness_id TEXT NOT NULL, witness_digest TEXT NOT NULL,
    PRIMARY KEY(event_id,version,passage_id),
    FOREIGN KEY(event_id,version) REFERENCES event_versions(event_id,version)
);
CREATE INDEX event_witness ON event_evidence(witness_source,witness_id,version);

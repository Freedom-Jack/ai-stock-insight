ALTER TABLE outbox RENAME TO old_outbox;
ALTER TABLE deliveries RENAME TO old_deliveries;
ALTER TABLE delivery_receipts RENAME TO old_receipts;
CREATE TABLE outbox (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1))
);
CREATE TABLE deliveries (
    event_id TEXT NOT NULL REFERENCES outbox(id), subscription_id TEXT NOT NULL REFERENCES subscriptions(id),
    state TEXT NOT NULL CHECK(state IN ('pending','sending','accepted','failed','retired')),
    attempts INTEGER NOT NULL DEFAULT 0, next_at TEXT NOT NULL, accepted_at TEXT,
    PRIMARY KEY(event_id,subscription_id)
);
CREATE TABLE delivery_receipts (
    event_id TEXT NOT NULL REFERENCES outbox(id), surface TEXT NOT NULL,
    outcome TEXT NOT NULL, reference TEXT NOT NULL, observed_at TEXT NOT NULL,
    PRIMARY KEY(event_id,surface)
);
INSERT INTO outbox SELECT * FROM old_outbox;
INSERT INTO deliveries SELECT * FROM old_deliveries;
INSERT INTO delivery_receipts SELECT * FROM old_receipts;
DROP TABLE old_deliveries;
DROP TABLE old_receipts;
DROP TABLE old_outbox;
CREATE INDEX deliveries_due ON deliveries(state,next_at);

ALTER TABLE feed_state ADD COLUMN watermark TEXT;
ALTER TABLE feed_state ADD COLUMN cursor TEXT;
ALTER TABLE feed_state ADD COLUMN provider_delay INTEGER NOT NULL DEFAULT 0;
UPDATE feed_state SET watermark=last_success;
CREATE TABLE feed_gaps (
    source_id TEXT NOT NULL, start_at TEXT NOT NULL, end_at TEXT NOT NULL, detail TEXT NOT NULL,
    PRIMARY KEY(source_id,start_at)
);
CREATE TABLE latest_trades (symbol TEXT PRIMARY KEY,price REAL NOT NULL,traded_at TEXT NOT NULL,received_at TEXT NOT NULL);

CREATE TABLE agent_tasks (
    id TEXT PRIMARY KEY, scope TEXT NOT NULL, lane TEXT NOT NULL, kind TEXT NOT NULL, context TEXT NOT NULL,
    created_at TEXT NOT NULL, ready_at TEXT NOT NULL, deadline TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'ready',
    attempts INTEGER NOT NULL DEFAULT 0, lease TEXT, lease_until TEXT, result_hash TEXT
);
CREATE INDEX agent_ready ON agent_tasks(scope,state,deadline,ready_at);
CREATE TABLE agent_claims (scope TEXT NOT NULL,lane TEXT NOT NULL,claimed_at TEXT NOT NULL);
CREATE INDEX claim_window ON agent_claims(claimed_at);

ALTER TABLE event_versions ADD COLUMN lane TEXT;
ALTER TABLE event_versions ADD COLUMN structured_facts TEXT;
ALTER TABLE event_versions ADD COLUMN source_symbols TEXT;
ALTER TABLE event_versions ADD COLUMN recovery TEXT;
ALTER TABLE event_versions ADD COLUMN task_id TEXT REFERENCES agent_tasks;
ALTER TABLE event_versions ADD COLUMN tier INTEGER;
UPDATE event_versions SET tier=1 WHERE qualification='qualified';
CREATE INDEX event_queue ON event_versions(lane,task_id,received_at) WHERE lane IS NOT NULL;
CREATE INDEX event_source_receipt ON event_versions(source_id,received_at DESC,published_at DESC);
CREATE TABLE analysis_reports (
    id TEXT PRIMARY KEY,kind TEXT NOT NULL,tier INTEGER NOT NULL,body TEXT NOT NULL,
    created_at TEXT NOT NULL,due_at TEXT,recovery TEXT,delivered TEXT
);
CREATE INDEX reports_due ON analysis_reports(delivered,due_at);
CREATE TABLE recoveries (id TEXT PRIMARY KEY,created_at TEXT NOT NULL,last_activity TEXT NOT NULL,closed_at TEXT);
CREATE TABLE focus_profile (id INTEGER PRIMARY KEY CHECK(id=1),body TEXT NOT NULL);
CREATE TABLE notes (id INTEGER PRIMARY KEY,symbol TEXT,text TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE portfolio_graphs (snapshot_ref TEXT PRIMARY KEY,task_id TEXT NOT NULL REFERENCES agent_tasks,body TEXT);

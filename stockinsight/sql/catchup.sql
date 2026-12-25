-- Retain the original expired task as the time-of-event record. A late read never resets its clock.
CREATE TABLE late_reviews (
    event_id TEXT NOT NULL, version INTEGER NOT NULL,
    task_id TEXT NOT NULL REFERENCES agent_tasks(id), recovery TEXT NOT NULL REFERENCES recoveries(id),
    PRIMARY KEY(event_id,version),
    FOREIGN KEY(event_id,version) REFERENCES event_versions(event_id,version)
);
CREATE INDEX late_by_recovery ON late_reviews(recovery,task_id);
CREATE INDEX late_by_task ON late_reviews(task_id);
CREATE INDEX review_candidates ON event_versions(received_at DESC) WHERE lane IN ('batch','fast');
CREATE INDEX issuer_events ON event_versions(source_id, published_at DESC) WHERE kind='filing';
CREATE TABLE issuer_accounts (
    issuer_cik TEXT NOT NULL, accession TEXT NOT NULL, checked_at TEXT NOT NULL,
    status TEXT NOT NULL, attempts INTEGER NOT NULL, retry_at TEXT,
    document_id TEXT REFERENCES documents(id), summary TEXT NOT NULL,
    PRIMARY KEY(issuer_cik,accession)
);

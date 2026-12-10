CREATE TABLE review_rules (
    origin_job TEXT PRIMARY KEY REFERENCES research_jobs(id),
    kind TEXT NOT NULL CHECK(kind IN ('periodic_filing','deadline')),
    issuer_cik TEXT,
    method_version TEXT NOT NULL, invalidation TEXT NOT NULL,
    created_at TEXT NOT NULL, due_at TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('active','stopped','expired')),
    stopped_at TEXT, stop_reason TEXT
);
CREATE INDEX active_reviews_due ON review_rules(due_at) WHERE state='active';
CREATE INDEX active_filing_reviews ON review_rules(issuer_cik) WHERE state='active' AND kind='periodic_filing';
CREATE TABLE review_runs (
    job_id TEXT PRIMARY KEY REFERENCES research_jobs(id),
    origin_job TEXT NOT NULL REFERENCES review_rules(origin_job),
    prior_job TEXT NOT NULL REFERENCES research_jobs(id),
    trigger_key TEXT NOT NULL, opened_at TEXT NOT NULL,
    event_id TEXT, event_version INTEGER,
    evidence_job TEXT UNIQUE REFERENCES research_jobs(id),
    outcome TEXT CHECK(outcome IN ('useful','false_alarm','inconclusive','invalidated')),
    calibration TEXT, calibrated_at TEXT,
    UNIQUE(origin_job,trigger_key),
    FOREIGN KEY(event_id,event_version) REFERENCES event_versions(event_id,version)
);

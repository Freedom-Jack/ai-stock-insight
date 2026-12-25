-- Only explicitly enrolled, accepted public study editions can accumulate prospective samples.
CREATE TABLE study_targets (
    origin_job TEXT NOT NULL REFERENCES review_rules(origin_job),
    issuer_cik TEXT NOT NULL, ticker TEXT NOT NULL, calculator TEXT NOT NULL,
    PRIMARY KEY(origin_job,issuer_cik)
);
CREATE INDEX targets_by_issuer ON study_targets(issuer_cik);
CREATE TABLE study_samples (
    origin_job TEXT NOT NULL, issuer_cik TEXT NOT NULL,
    accession TEXT NOT NULL, form TEXT NOT NULL, day TEXT NOT NULL,
    published_at TEXT NOT NULL, received_at TEXT NOT NULL,
    passage_id TEXT NOT NULL REFERENCES passages(id),
    PRIMARY KEY(origin_job,issuer_cik,accession),
    FOREIGN KEY(origin_job,issuer_cik) REFERENCES study_targets(origin_job,issuer_cik)
);
CREATE TABLE study_measurements (
    task_id TEXT PRIMARY KEY REFERENCES agent_tasks(id), origin_job TEXT NOT NULL,
    issuer_cik TEXT NOT NULL, expected_day TEXT NOT NULL, role TEXT NOT NULL,
    passage_id TEXT REFERENCES passages(id), gap TEXT,
    UNIQUE(origin_job,issuer_cik,expected_day,role),
    FOREIGN KEY(origin_job,issuer_cik) REFERENCES study_targets(origin_job,issuer_cik)
);
CREATE TABLE study_sessions (day TEXT PRIMARY KEY,opens TEXT NOT NULL,closes TEXT NOT NULL);
CREATE TABLE study_previews (
    origin_job TEXT NOT NULL, issuer_cik TEXT NOT NULL, expected_day TEXT NOT NULL,
    opens TEXT NOT NULL, deadline TEXT NOT NULL,
    PRIMARY KEY(origin_job,issuer_cik,expected_day),
    FOREIGN KEY(origin_job,issuer_cik) REFERENCES study_targets(origin_job,issuer_cik)
);
CREATE TABLE study_activity (
    issuer_cik TEXT PRIMARY KEY, checked_at TEXT NOT NULL, issue TEXT
);
CREATE TABLE study_marks (
    origin_job TEXT NOT NULL, issuer_cik TEXT NOT NULL, accession TEXT NOT NULL,
    stage TEXT NOT NULL, measured_at TEXT NOT NULL, outcome TEXT NOT NULL,
    PRIMARY KEY(origin_job,issuer_cik,accession,stage),
    FOREIGN KEY(origin_job,issuer_cik,accession) REFERENCES study_samples(origin_job,issuer_cik,accession)
);
CREATE TABLE last_worker_poll (id INTEGER PRIMARY KEY CHECK(id=1), task_id TEXT, polled_at TEXT NOT NULL);
CREATE TABLE market_checks (
    checked_at TEXT PRIMARY KEY, version_hash TEXT, message TEXT NOT NULL
);

-- A person's investment premise stays distinct from an assistant's cited findings.
CREATE TABLE watch_intents (
    instrument_id TEXT NOT NULL REFERENCES instruments(id),
    revision INTEGER NOT NULL, issuer_cik TEXT, created_at TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY(instrument_id,revision)
);
CREATE INDEX research_subject ON research_cases(issuer_cik,instrument_id);
CREATE INDEX latest_judgment ON research_jobs(case_id,accepted_at DESC) WHERE state='accepted';
CREATE INDEX new_disclosures ON event_versions(source_id,received_at DESC) WHERE kind='filing';
CREATE TABLE reassessments (
    prior_job TEXT NOT NULL REFERENCES research_jobs(id),
    report_id TEXT NOT NULL REFERENCES analysis_reports(id),
    change TEXT NOT NULL CHECK(change IN ('supports','challenges','no_change','uncertain')),
    reason TEXT NOT NULL,
    PRIMARY KEY(prior_job,report_id)
);

-- A real event reviewed during setup is a valid record, not an unattended delivery trial.
CREATE TABLE assisted_tasks (
    task_id TEXT PRIMARY KEY REFERENCES agent_tasks(id),
    marked_at TEXT NOT NULL
);

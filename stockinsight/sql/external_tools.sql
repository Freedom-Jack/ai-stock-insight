CREATE TABLE external_cooldowns (
    provider TEXT PRIMARY KEY,
    next_at TEXT NOT NULL
);
CREATE TABLE research_acquisitions (
    job_id TEXT NOT NULL REFERENCES research_jobs(id),
    document_id TEXT NOT NULL REFERENCES documents(id),
    tool TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    PRIMARY KEY (job_id, document_id, tool)
);

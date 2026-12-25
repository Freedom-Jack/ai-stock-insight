CREATE TABLE study_calculations (
    id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES research_jobs(id),
    input_digest TEXT NOT NULL, created_at TEXT NOT NULL, inputs TEXT NOT NULL, result TEXT NOT NULL,
    UNIQUE(job_id,input_digest)
);
-- Check the manual copy against its filing, without backdating local receipt to SEC acceptance.
CREATE TABLE filing_copies (
    document_id TEXT PRIMARY KEY REFERENCES documents(id),
    event_id TEXT NOT NULL, version INTEGER NOT NULL,
    FOREIGN KEY(event_id,version) REFERENCES event_versions(event_id,version)
);

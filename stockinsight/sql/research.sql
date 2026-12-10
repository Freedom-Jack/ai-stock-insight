CREATE TABLE documents (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    instrument_id TEXT REFERENCES instruments(id),
    issuer_cik TEXT,
    origin TEXT NOT NULL,
    source_url TEXT NOT NULL,
    title TEXT NOT NULL,
    version_hash TEXT NOT NULL,
    representation_hash TEXT NOT NULL,
    published_at TEXT,
    received_at TEXT NOT NULL,
    retention TEXT NOT NULL CHECK(retention IN ('full','excerpt'))
);
CREATE UNIQUE INDEX document_version ON documents(
    COALESCE(instrument_id,''),origin,source_url,version_hash,representation_hash
);
CREATE TABLE passages (
    id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(id),
    locator TEXT NOT NULL,
    text TEXT NOT NULL,
    available_at TEXT NOT NULL,
    financial TEXT,
    UNIQUE(document_id, locator)
);
CREATE TABLE research_cases (
    id TEXT PRIMARY KEY,
    instrument_id TEXT REFERENCES instruments(id),
    issuer_cik TEXT,
    question TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE research_jobs (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL REFERENCES research_cases(id),
    ordinal INTEGER NOT NULL,
    request_key TEXT NOT NULL UNIQUE,
    question TEXT NOT NULL,
    cutoff TEXT NOT NULL,
    frozen_seq INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','running','accepted','gap')),
    owner TEXT,
    lease_until TEXT,
    created_at TEXT NOT NULL,
    accepted_at TEXT,
    result TEXT,
    selection_hash TEXT,
    UNIQUE(case_id,ordinal)
);
CREATE TABLE job_passages (
    job_id TEXT NOT NULL REFERENCES research_jobs(id),
    passage_id TEXT NOT NULL REFERENCES passages(id),
    assigned INTEGER NOT NULL DEFAULT 0,
    was_read INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(job_id,passage_id)
);
CREATE TABLE financial_calculations (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES research_jobs(id),
    current_ref TEXT NOT NULL REFERENCES passages(id),
    baseline_ref TEXT NOT NULL REFERENCES passages(id),
    result TEXT NOT NULL,
    UNIQUE(job_id,current_ref,baseline_ref)
);

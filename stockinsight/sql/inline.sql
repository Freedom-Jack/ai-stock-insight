-- Separate reads preserve what was actually available from the aggregate at each cutoff.
CREATE TABLE filing_extracts (
    issuer_cik TEXT NOT NULL, accession TEXT NOT NULL, checked_at TEXT NOT NULL,
    published_at TEXT NOT NULL, attempts INTEGER NOT NULL, retry_at TEXT,
    document_id TEXT REFERENCES documents(id), detail TEXT, summary TEXT,
    PRIMARY KEY (issuer_cik,accession)
);
CREATE TABLE filing_securities (
    issuer_cik TEXT NOT NULL, accession TEXT NOT NULL, ticker TEXT NOT NULL, venue TEXT NOT NULL,
    security_type TEXT NOT NULL CHECK(security_type IN ('STK','ADR')), passage_ids TEXT NOT NULL,
    PRIMARY KEY(issuer_cik,accession,ticker,venue),
    FOREIGN KEY(issuer_cik,accession) REFERENCES filing_extracts(issuer_cik,accession)
);

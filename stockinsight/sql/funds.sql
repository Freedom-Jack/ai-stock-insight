-- A series can have many share classes. The registrant CIK alone never selects a portfolio.
CREATE TABLE fund_bindings (
    instrument_id TEXT PRIMARY KEY REFERENCES instruments(id),
    binding TEXT, ticker TEXT NOT NULL, venue TEXT NOT NULL,
    cik TEXT, series TEXT, share_class TEXT, sec_venue TEXT,
    directory_ref TEXT REFERENCES passages(id), registered_at TEXT NOT NULL, verified_at TEXT NOT NULL,
    problem TEXT
);
CREATE TABLE fund_filings (
    instrument_id TEXT NOT NULL REFERENCES instruments(id), binding TEXT NOT NULL,
    accession TEXT NOT NULL, form TEXT NOT NULL, indexed_at TEXT NOT NULL, received_at TEXT NOT NULL,
    period TEXT, source_url TEXT NOT NULL, index_ref TEXT NOT NULL REFERENCES passages(id),
    document_id TEXT REFERENCES documents(id), summary TEXT NOT NULL,
    PRIMARY KEY(instrument_id,binding,accession)
);
CREATE INDEX latest_fund_reports ON fund_filings(instrument_id,binding,period DESC,indexed_at DESC);
CREATE TABLE fund_equities (
    document_id TEXT NOT NULL REFERENCES documents(id),
    isin TEXT NOT NULL, weight INTEGER NOT NULL CHECK(weight>=0),
    PRIMARY KEY(document_id,isin)
);
CREATE INDEX securities_by_isin ON fund_equities(isin,document_id);

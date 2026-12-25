-- An observed corporate-action notice and its later pricing check have separate dates.
CREATE TABLE share_splits (
    instrument_id TEXT NOT NULL REFERENCES instruments(id),
    binding TEXT NOT NULL, issuer_cik TEXT NOT NULL, accession TEXT NOT NULL,
    effective_day TEXT NOT NULL, new_units INTEGER NOT NULL, old_units INTEGER NOT NULL,
    registered_at TEXT NOT NULL, expected_at TEXT NOT NULL,
    terms_ref TEXT NOT NULL REFERENCES passages(id), date_ref TEXT NOT NULL REFERENCES passages(id),
    withdrawn_at TEXT, withdrawal_reason TEXT,
    PRIMARY KEY(instrument_id,binding,accession)
);
CREATE UNIQUE INDEX active_share_split ON share_splits(instrument_id,binding,effective_day)
    WHERE withdrawn_at IS NULL;
CREATE INDEX splits_on_day ON share_splits(effective_day,registered_at);

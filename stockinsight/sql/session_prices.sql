-- Each comparison is from one retrieval, anchored to the exact listing at receipt.
CREATE TABLE session_prices (
    instrument_id TEXT NOT NULL REFERENCES instruments(id),
    trading_day TEXT NOT NULL, received_at TEXT NOT NULL, binding TEXT NOT NULL,
    data TEXT NOT NULL, PRIMARY KEY(instrument_id,trading_day)
);
CREATE INDEX prices_by_session ON session_prices(trading_day DESC);

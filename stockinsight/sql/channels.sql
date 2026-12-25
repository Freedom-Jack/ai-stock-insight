-- A supplemental read can fill a missing close. The older received version remains visible to past cutoffs.
ALTER TABLE session_prices RENAME TO previous_prices;
CREATE TABLE session_prices (
    instrument_id TEXT NOT NULL REFERENCES instruments(id), trading_day TEXT NOT NULL, received_at TEXT NOT NULL,
    binding TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(instrument_id,trading_day,received_at)
);
INSERT INTO session_prices SELECT * FROM previous_prices;
DROP TABLE previous_prices;
CREATE INDEX prices_by_session ON session_prices(trading_day DESC);
CREATE UNIQUE INDEX one_close ON session_prices(instrument_id,trading_day,binding,json_extract(data,'$.status'));
-- Re-evaluate the contract revenue concept in a retained filing, without fetching it again.
UPDATE filing_extracts SET retry_at=checked_at WHERE document_id IS NOT NULL
    AND json_extract(summary,'$.metrics.revenue') IS NULL
    AND issuer_cik IN (SELECT issuer_cik FROM issuer_accounts WHERE status='gap');

-- The connector is optional. The server never creates or extends a subscription on its own.
CREATE TABLE channel_windows (
    started_at TEXT PRIMARY KEY, last_at TEXT NOT NULL,
    phase TEXT NOT NULL CHECK(phase IN ('ready','connecting','uncertain','offline','stopped'))
);
CREATE TABLE subscription_changes (
    event_name TEXT NOT NULL, at TEXT NOT NULL, operation TEXT NOT NULL, expires TEXT NOT NULL
);
CREATE INDEX recent_subscription_changes ON subscription_changes(event_name,at DESC);

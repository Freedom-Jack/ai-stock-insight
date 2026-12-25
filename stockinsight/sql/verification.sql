-- Official FOMC page is a full calendar snapshot. Keep historic evidence and retire moved dates.
CREATE TABLE policy_meetings (
    ending TEXT PRIMARY KEY, starting TEXT NOT NULL, strategy INTEGER NOT NULL,
    first_seen TEXT NOT NULL, checked_at TEXT NOT NULL, active INTEGER NOT NULL, statement TEXT
);
-- Recheck ambiguous revenue against the already retained, same-filing statement once.
UPDATE issuer_accounts SET retry_at=checked_at
WHERE status='partial' AND document_id IS NOT NULL AND json_extract(summary,'$.metrics.revenue') IS NULL;

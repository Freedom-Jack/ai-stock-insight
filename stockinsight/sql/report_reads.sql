-- Existing get_alert returned at most 25 member summaries. Never infer that later pages were read.
ALTER TABLE outbox ADD COLUMN fully_fetched_at TEXT;
CREATE TABLE report_reads (
    event_id TEXT NOT NULL REFERENCES outbox(id), position INTEGER NOT NULL CHECK(position>=0),
    fetched_at TEXT NOT NULL, PRIMARY KEY(event_id,position)
);
UPDATE outbox SET fully_fetched_at=first_fetched_at
    WHERE name='alert.qualified' AND first_fetched_at IS NOT NULL
    AND NOT EXISTS (SELECT 1 FROM analysis_reports a WHERE a.id=outbox.id
                    AND json_array_length(a.body,'$.report_ids')>25);
INSERT INTO report_reads
    SELECT o.id,CAST(item.key AS INTEGER),o.first_fetched_at
    FROM outbox o JOIN analysis_reports a ON a.id=o.id JOIN json_each(a.body,'$.report_ids') item
    WHERE o.name='alert.qualified' AND o.first_fetched_at IS NOT NULL AND o.fully_fetched_at IS NULL
      AND item.key<25;
CREATE INDEX recent_main_reports ON outbox(created_at) WHERE name='alert.qualified' AND active=1;

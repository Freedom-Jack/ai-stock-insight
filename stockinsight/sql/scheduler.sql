-- These are local loop checks, never external service, data or delivery acknowledgements.
CREATE TABLE scheduler_lanes (
    lane TEXT PRIMARY KEY, started_at TEXT NOT NULL, last_ok TEXT
);

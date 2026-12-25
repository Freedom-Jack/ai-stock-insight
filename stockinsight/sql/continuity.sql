CREATE TABLE bls_probes (at TEXT PRIMARY KEY);
CREATE TABLE service_windows (
    started_at TEXT PRIMARY KEY, last_seen_at TEXT NOT NULL
);
-- Older workspaces have persisted check times, but no process uptime history.
WITH ordered AS (
    SELECT finished_at AS at, lag(finished_at) OVER (ORDER BY finished_at) AS prev FROM feed_checks
), periods AS (
    SELECT at,sum(prev IS NULL OR unixepoch(at)-unixepoch(prev)>300) OVER (ORDER BY at) AS n FROM ordered
)
INSERT INTO service_windows SELECT min(at),max(at) FROM periods GROUP BY n;
CREATE TABLE recovery_windows (
    recovery TEXT NOT NULL REFERENCES recoveries(id), source_id TEXT NOT NULL,
    start_at TEXT NOT NULL, end_at TEXT NOT NULL, limitation TEXT,
    PRIMARY KEY(recovery,source_id)
);
CREATE INDEX recovery_queue ON event_versions(recovery) WHERE recovery IS NOT NULL;
CREATE INDEX edition_by_reference ON event_versions(source_id,external_id,version);
CREATE INDEX task_editions ON event_versions(task_id) WHERE task_id IS NOT NULL;
CREATE INDEX pending_analysis ON agent_tasks(scope,lane,state,deadline);
CREATE INDEX checks_idle ON feed_checks(finished_at) WHERE result='ok' AND observed=0;
ALTER TABLE feed_state ADD COLUMN filing_hash TEXT;
CREATE TABLE monitor_trial (id INTEGER PRIMARY KEY CHECK(id=1), started_at TEXT NOT NULL);
CREATE TABLE attention_feedback (
    report_id TEXT PRIMARY KEY REFERENCES analysis_reports(id),
    outcome TEXT NOT NULL CHECK(outcome IN ('useful','noise','duplicate','missed')),
    recorded_at TEXT NOT NULL
);

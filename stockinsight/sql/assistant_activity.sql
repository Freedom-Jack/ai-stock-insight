-- Successful public MCP calls, including empty polls. Never store tokens or request contents.
CREATE TABLE assistant_activity (
    operation TEXT PRIMARY KEY,
    last_at TEXT NOT NULL,
    last_nonempty_at TEXT
);
ALTER TABLE outbox ADD COLUMN first_fetched_at TEXT;
ALTER TABLE agent_tasks ADD COLUMN expired_at TEXT;
CREATE INDEX main_inbox ON outbox(name, active);
CREATE INDEX task_expiry ON agent_tasks(deadline) WHERE state IN ('ready','leased');
CREATE INDEX analysis_recent ON analysis_reports(created_at) WHERE kind='analysis';

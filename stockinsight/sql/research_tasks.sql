ALTER TABLE research_jobs ADD COLUMN preflight TEXT;
ALTER TABLE agent_tasks ADD COLUMN first_claimed_at TEXT;
ALTER TABLE event_versions ADD COLUMN admission_reason TEXT;
ALTER TABLE event_versions ADD COLUMN publication_date TEXT;
ALTER TABLE analysis_reports ADD COLUMN delivery_event_id TEXT;
UPDATE analysis_reports SET delivery_event_id=CASE WHEN delivered=created_at THEN id ELSE delivered END
WHERE delivered IS NOT NULL;
UPDATE analysis_reports SET delivered=(SELECT created_at FROM outbox WHERE id=delivery_event_id)
WHERE delivery_event_id IS NOT NULL;
-- Unstarted public triage can be regrouped under the new budget. Keep claimed work and all results intact.
UPDATE event_versions SET task_id=NULL WHERE task_id IN
    (SELECT id FROM agent_tasks WHERE scope='public' AND kind='triage' AND lane='batch' AND state='ready' AND attempts=0);
DELETE FROM agent_tasks WHERE scope='public' AND kind='triage' AND lane='batch' AND state='ready' AND attempts=0;
-- Research IDs are also public task IDs. Preserve finished editions and requeue unfinished leases.
INSERT INTO agent_tasks(id,scope,lane,kind,context,created_at,ready_at,deadline,state,lease)
SELECT j.id,'public','research','research',json_object('job_id',j.id,'case_id',j.case_id,
    'question',j.question,'cutoff',j.cutoff),j.created_at,j.created_at,strftime('%Y-%m-%dT%H:%M:%f000Z','now','+7 days'),
    CASE WHEN j.state IN ('accepted','gap') THEN 'done' ELSE 'ready' END,
    CASE WHEN j.state IN ('accepted','gap') THEN j.owner END FROM research_jobs j;
UPDATE job_passages SET was_read=0 WHERE job_id IN (SELECT id FROM research_jobs WHERE state='running');
DELETE FROM financial_calculations WHERE job_id IN (SELECT id FROM research_jobs WHERE state='running');
UPDATE research_jobs SET state='pending',owner=NULL,lease_until=NULL WHERE state='running';
-- Project live task status for existing case readers. Rotate read/calculation receipts with every claim.
CREATE TRIGGER research_claimed AFTER UPDATE OF attempts ON agent_tasks
WHEN NEW.kind='research' AND NEW.state='leased' BEGIN
    UPDATE research_jobs SET state='running' WHERE id=NEW.id;
    UPDATE job_passages SET was_read=0 WHERE job_id=NEW.id;
    DELETE FROM financial_calculations WHERE job_id=NEW.id;
END;
CREATE TRIGGER research_released AFTER UPDATE OF state ON agent_tasks
WHEN NEW.kind='research' AND NEW.state='ready' BEGIN
    UPDATE research_jobs SET state='pending' WHERE id=NEW.id;
END;
CREATE INDEX batch_pressure ON agent_tasks(scope,lane,state);
CREATE INDEX edition_copy ON event_versions(title,received_at) WHERE kind='news';

"""Hand browser follow-ups on active assistant cases to the existing research worker."""

from . import assistant, question_mcp, questions


def tick(db):
    rows = db.execute("""
        SELECT r.id,r.prompt,j.case_id FROM question_requests r
        JOIN question_case_editions e ON e.edition=r.edition JOIN assistant_jobs j ON j.id=e.job_id
        JOIN question_editions saved ON saved.edition=r.edition
        LEFT JOIN question_case_requests linked ON linked.request_id=r.id
        WHERE r.kind='ask' AND r.state='waiting' AND linked.job_id IS NULL
        AND saved.question NOT IN (SELECT question FROM question_retired_cases)
        AND NOT EXISTS (SELECT 1 FROM assistant_jobs running WHERE running.case_id=j.case_id
                        AND running.state IN ('pending','running'))
        ORDER BY r.created,r.id""").fetchall()
    for row in rows:
        try:
            assistant.follow_up(db, row["case_id"], row["prompt"], row["id"], reading_request=row["id"])
        except ValueError:
            # A case can have one investigation in flight. Other cases can still advance.
            continue
        return True
    return False


def context(db, job_id):
    row = db.execute(
        """SELECT e.question,r.edition,r.section FROM question_case_requests x
        JOIN question_requests r ON r.id=x.request_id JOIN question_editions e USING(edition)
        WHERE x.job_id=?""",
        (job_id,),
    ).fetchone()
    return dict(row) if row else None


def finish(db, job_id, edition, answer):
    row = db.execute("SELECT request_id FROM question_case_requests WHERE job_id=?", (job_id,)).fetchone()
    if not row:
        return False
    request = db.execute("SELECT state FROM question_requests WHERE id=?", (row[0],)).fetchone()
    if request["state"] == "waiting":
        questions.resolve(db, row[0], answer, edition)
        question_mcp.notify_answer(db, row[0])
    return True

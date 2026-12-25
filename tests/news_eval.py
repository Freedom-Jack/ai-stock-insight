"""Offline news eval. The caller provides a Worker. No model client, scoring keys or live desk here."""
from contextlib import closing
from copy import deepcopy
import json
import os
from unittest.mock import patch

from stockinsight import agent_tasks, assistant_mcp, db, monitor_feeds, monitor_stream, routing


def evaluate(article, review_at, worker, log):
    """Run one already-admitted public article. Never pass grades or the first verdict to review.

    worker(context, retry) receives the exact public context and, on one validation retry,
    that same Worker's rejected answer and server error. Run each trial in its own process.
    The replay clock advances at phase boundaries, not during inference. Collect the
    first inbox through its digest before starting the separate review trial.
    """
    stamp = db.instant(article["received_at"])
    item = {k:article[k] for k in ("external_id","title","url","text","published_at")}
    source = monitor_feeds.Source(article["source"],item["url"],"news",300)
    review_at = db.instant(review_at)
    if not db.instant(item["published_at"]) <= stamp < review_at:
        raise ValueError("Check publication, receipt and review order.")
    routing.PublicExcerpt.valid_link(item["url"])

    def rpc(name, role="main", **args):
        response = assistant_mcp.rpc(conn,"tools/call",dict(name=name,arguments=args),role=role)
        content = response["content"][0]["text"]
        if response["isError"]:
            raise ValueError(content)
        return json.loads(content)

    def process(phase, after):
        nonlocal stamp
        job = rpc("claim_task","worker")
        lease = {k:job[k] for k in ("task_id","lease")}
        context = rpc("task_context","worker",**lease)
        if phase=="first" and review_at < context["next_digest_at"]:
            raise ValueError("Choose a review time at or after the first digest.")
        log(dict(phase=phase,context=context))
        retry = None
        for attempt in range(2):
            answer = worker(deepcopy(context),retry)
            log(dict(phase=phase,raw=answer))
            try:
                rpc("submit_task","worker",**lease,result=json.loads(answer))
                break
            except ValueError as exc:
                log(dict(phase=phase,error=str(exc)))
                if attempt:
                    raise
                retry = dict(raw=answer,error=str(exc))
        stamp = context["next_digest_at"]
        routing.maintain(conn,stamp)
        inbox = rpc("list_reports",after=after)
        deliveries = [rpc("get_alert",alert_id=r["alert_id"],view="brief") for r in inbox["items"]]
        return deliveries,inbox["next_cursor"]

    with closing(db.connect(":memory:")) as conn, patch.object(agent_tasks,"now",side_effect=lambda:stamp), \
            patch.object(assistant_mcp,"now",side_effect=lambda:stamp), \
            patch.dict(os.environ,STOCKINSIGHT_WEB_ORIGIN="",STOCKINSIGHT_BATCH_CLAIMS_PER_HOUR="12",
                       STOCKINSIGHT_DIGEST_INTERVAL_MINUTES="15"):
        with db.write(conn):
            monitor_stream.record(conn,source,item,json.dumps(item).encode(),stamp,[])
        stamp = agent_tasks.shift(stamp,300)
        routing.maintain(conn,stamp)
        sent,cursor = process("first","0")
        edition, = rpc("find_news_reports",url=item["url"])["items"]
        original = edition["report_id"]
        before = rpc("get_alert",alert_id=original)
        log(dict(phase="first",report=before,deliveries=sent))
        stamp = review_at
        request = rpc("request_news_review",report_id=original,request_key="one-review")
        sent,_ = process("review",cursor)
        latest = rpc("get_alert",alert_id=request["report_id"])
        if before != rpc("get_alert",alert_id=original) or latest["review_of"] != original:
            raise AssertionError("Evidence or report lineage changed.")
        log(dict(phase="review",report=latest,deliveries=sent))


def outcome(events, phase):
    """Measure what reaches Main, including empty copies, rather than trusting proposed tiers."""
    records = [e for e in events if e.get("phase")==phase and "deliveries" in e]
    if len(records)!=1:
        return "failed"
    sent = records[0]["deliveries"]
    if not sent:
        return "silent"
    if len(sent)!=1:
        return "multiple"
    envelope, = sent
    rows = envelope.get("items",[envelope])
    if len(rows)!=1 or not rows[0].get("notification"):
        return "incomplete"
    return "digest" if envelope["kind"]=="digest" else "interrupt"

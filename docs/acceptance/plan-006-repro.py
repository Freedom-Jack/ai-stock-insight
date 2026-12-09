"""Compare the private desk's displayed UTC budget and actual dispatches at three activation times.

Run using the project's Python. This creates a private synthetic desk with one
daily research allowance. No provider, external channel or account is used.
"""
import json
import os
import re
import sys
import tempfile
from contextlib import ExitStack,closing
from html import unescape
from pathlib import Path
from unittest.mock import patch

ROOT=next(p for p in Path(__file__).resolve().parents if (p/"stockinsight"/"db.py").is_file())
sys.path.insert(0,os.environ.get("VERIFY_CODE_ROOT",str(ROOT)))
from fastapi.testclient import TestClient
from stockinsight import db,events,evidence,goals,proactive,universe,web

def first_reading():
    """Independently compare a deadline card, its cited passage and the original saved by the host."""
    stamp=db.instant("2025-07-09T15:10:00Z")
    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        path=Path(directory)/"test.sqlite3"
        conn=stack.enter_context(closing(db.connect(path,fixture=True)))
        origin=db.now
        for name,module in list(sys.modules.items()):
            if name.startswith("stockinsight") and getattr(module,"now",None) is origin:
                stack.enter_context(patch.object(module,"now",lambda:stamp))
        universe.import_snapshot(conn,b"ticker,listing_exchange,security_type,currency\nNVDA,NASDAQ,STK,USD",complete=True)
        item=universe.active_instruments(conn)[0]["id"]
        goals.save(conn,{"key":"deadline","scope":"listing:"+item,"objective":"Before the checkpoint, explain which earnings provision changed and show the original.",
            "timezone":"America/Los_Angeles","clock":"09:17","cadence":"daily","intent":"report_by","daily_limit":"3"})
        stamp=db.instant("2025-07-09T15:59:00Z")
        excerpt="The obsolete inventory provision is $12 million. Earlier guidance expected $2 million."
        staged=evidence._stage(conn,"selected_cells_and_hash",excerpt.encode())
        with db.write(conn) as seq:
            doc=evidence._save(conn,seq,item,"historical_filing","https://issuer-fixture.invalid/provisions","Controlled issuer disclosure",staged,
                [("Financial statement, note 8",excerpt,stamp,None)],stamp,published=stamp,precision="instant",retention="selected_cells_and_hash",fixture=True)
        passage=conn.execute("select id from evidence_passages where document_id=?",(doc,)).fetchone()[0]
        events.append_event(conn,item,kind="earnings_release",state="occurred",source_ref=passage,occurred_at=stamp,precision="instant")
        proactive.tick(conn)
        stamp=db.instant("2025-07-09T16:00:00Z")
        with TestClient(web.application(path,9355,"test",csrf="v"),base_url="http://127.0.0.1:9355") as page:
            page.auth=("research","test")
            card=re.search(r'<section id="read-first".*?</article>',page.get("/today").text,re.S)[0]
            link=unescape(re.search(r'<a href="([^"]+)">Inspect cited evidence</a>',card)[1])
            cited=page.get(link)
            text=" ".join(unescape(re.sub(r"<[^>]+>"," ",card)).split())
            change=lambda value:"obsolete inventory" in value.lower() or "$12 million" in value
            return {"headline_and_card":text,"card_identifies_underlying_change":change(text),"cited_passage_http":cited.status_code,
                "original_found_in_cited_page":excerpt in unescape(cited.text),"cited_path":link}

def run(first_time):
    stamp=db.instant("2025-07-09T23:40:00Z")
    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        path=Path(directory)/"test.sqlite3"
        conn=stack.enter_context(closing(db.connect(path,fixture=True)))
        origin=db.now
        for name,module in list(sys.modules.items()):
            if name.startswith("stockinsight") and getattr(module,"now",None) is origin:
                stack.enter_context(patch.object(module,"now",lambda:stamp))
        universe.import_snapshot(conn,b"ticker,listing_exchange,security_type,currency\nNVDA,NASDAQ,STK,USD",complete=True)
        item=universe.active_instruments(conn)[0]
        source=evidence.seed_fixture(conn,item["id"])[0]["id"]
        goal=goals.save(conn,{"key":"one_per_day","scope":"listing:"+item["id"],"objective":"Investigate reported earnings.",
            "timezone":"America/Los_Angeles","clock":"22:30","cadence":"daily","intent":"report_by","daily_limit":"1"})
        page=TestClient(web.application(path,9355,"test",csrf="v"),base_url="http://127.0.0.1:9355")
        page.auth=("research","test");stack.callback(page.close)
        def append():
            return events.append_event(conn,item["id"],kind="earnings_release",state="occurred",occurred_at=stamp,precision="instant",source_ref=source)
        stamp=db.instant(first_time)
        append();proactive.tick(conn)
        stamp=db.instant("2025-07-10T00:00:06Z")
        append()
        for plan in goals.active(conn):proactive._discover(conn,plan,stamp)
        view=page.get("/today")
        match=re.search(r"(\d+) of (\d+) event investigations used",view.text)
        proactive.tick(conn)
        actual=conn.execute("select count(*) from goal_runtime_usage").fetchone()[0]
        deferred=conn.execute("select count(*) from goal_dispatch where plan_id=? and state='ready' and detail='Daily research budget reached'",(goal,)).fetchone()[0]
        return {"first_investigation_utc":first_time,"displayed":int(match[1]) if match else None,"actual":actual,"next_deferred":deferred}

if __name__=="__main__":
    if "--reading" in sys.argv:
        r=first_reading()
        print(json.dumps(r,indent=2))
        sys.exit(int(not (r["card_identifies_underlying_change"] and r["original_found_in_cited_page"])))
    runs=[run(t) for t in ("2025-07-10T00:00:00Z","2025-07-10T00:00:00.500000Z","2025-07-10T00:00:01Z")]
    print(json.dumps(runs,indent=2))
    sys.exit(int(any(r["displayed"]!=1 or r["actual"]!=1 or r["next_deferred"]!=1 for r in runs)))

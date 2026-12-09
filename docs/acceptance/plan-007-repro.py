"""Reproduce the Plan 007 acceptance cases using disposable local workspaces.

The default checks the Windows failure path for a missing retained original.
Use --inventory to compare accepted snapshot counts with the backup receipt.
Use --financial to compare the content of two deadline cards with their sources.
Use --financial-gap to check an unanswered causal question with a period-qualified amount.
Use --financial-adjacent to check a forecast, booked amount and reason in consecutive sentences.
Each case exits zero when the stated expected behavior holds.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack,closing
from html import unescape
from pathlib import Path
from unittest.mock import patch

ROOT=next(p for p in Path(__file__).resolve().parents if (p/"stockinsight"/"backup.py").is_file())
CODE=Path(os.environ.get("VERIFY_CODE_ROOT",str(ROOT))).resolve()
sys.path.insert(0,str(CODE))
from stockinsight import backup,db,evidence,universe

def inventory_count(parent):
    from fastapi.testclient import TestClient
    from stockinsight import web
    path=parent/"source"/"research.sqlite3";path.parent.mkdir()
    header=b"ticker,listing_exchange,security_type,currency\n"
    members=[]
    with closing(db.connect(path)) as conn:
        for sym in ("AMD","NVDA","INTC"):
            members.append(sym.encode()+b",NASDAQ,STK,USD")
            universe.import_snapshot(conn,header+b"\n".join(members),source_id="example",complete=True)
        universe.import_snapshot(conn,header+b"AMD,NASDAQ,STK,USD",source_id="example",complete=False)
        counts=dict(conn.execute("select state,count(*) from watchlist_snapshots group by state"))
    origin="http://127.0.0.1:9355"
    with closing(TestClient(web.application(path,9355,"test",csrf="v"),base_url=origin,headers={"Origin":origin})) as client:
        client.auth=("research","test")
        posted=client.post("/actions/backup-create",data={"csrf":"v","destination":str(parent/"backup")},follow_redirects=False)
        assert posted.status_code==303,posted.text[:250]
        receipt=json.loads((path.parent/"last-recovery.json").read_bytes())
        shown=receipt["counts"]["Accepted list versions"]
        return {"accepted_in_source":counts.get("complete",0),"unaccepted_in_source":counts.get("candidate",0),
                "accepted_in_backup_receipt":shown,"expected_display":shown==counts.get("complete",0)}

def financial_card(parent,objective,excerpt):
    from fastapi.testclient import TestClient
    from stockinsight import events,goals,proactive,web
    path=parent/"research.sqlite3";stamp=db.instant("2025-07-09T15:10:00Z")
    with ExitStack() as stack:
        conn=stack.enter_context(closing(db.connect(path,fixture=True)))
        original=db.now
        for name,module in list(sys.modules.items()):
            if name.startswith("stockinsight") and getattr(module,"now",None) is original:
                stack.enter_context(patch.object(module,"now",lambda:stamp))
        universe.import_snapshot(conn,b"ticker,listing_exchange,security_type,currency\nAMD,NASDAQ,STK,USD",complete=True)
        item=universe.active_instruments(conn)[0]["id"]
        goals.save(conn,{"key":"first","scope":"listing:"+item,"objective":objective,"timezone":"America/Los_Angeles","clock":"09:17","cadence":"daily","intent":"report_by","daily_limit":"3"})
        stamp=db.instant("2025-07-09T15:59:00Z")
        staged=evidence._stage(conn,"selected_cells_and_hash",excerpt.encode())
        with db.write(conn) as seq:
            doc=evidence._save(conn,seq,item,"historical_filing","https://issuer-fixture.invalid/quarterly-notes","Issuer financial statement",staged,
                [("Financial statement, note 8",excerpt,stamp,None)],stamp,published=stamp,precision="instant",retention="selected_cells_and_hash",fixture=True)
        pid=conn.execute("select id from evidence_passages where document_id=?",(doc,)).fetchone()[0]
        events.append_event(conn,item,kind="earnings_release",state="occurred",source_ref=pid,occurred_at=stamp,precision="instant")
        proactive.tick(conn);stamp=db.instant("2025-07-09T16:00:00Z")
        client=stack.enter_context(closing(TestClient(web.application(path,9355,"test",csrf="v"),base_url="http://127.0.0.1:9355")))
        client.auth=("research","test")
        raw=re.search(r'<section id="read-first".*?</article>',client.get("/today").text,re.S)[0]
        link=unescape(re.search(r'<a href="([^"]+)">Inspect cited evidence</a>',raw)[1])
        cited=client.get(link)
        return {"first_card":" ".join(unescape(re.sub(r"<[^>]+>"," ",raw)).split()),"original_in_reader":excerpt in unescape(cited.text)}

def finance(parent):
    for s in ("workers","returns"):(parent/s).mkdir()
    w=financial_card(parent/"workers","Before 09:17 Pacific show how the workers compensation provision moved from forecast to actual, with the issuer source.",
        "Contract revenue increased to $83 million. The workers compensation provision was booked at $2.6 million. The original forecast for that provision was $3.4 million. A separate equipment warranty was $13 million.")
    r=financial_card(parent/"returns","Before 09:17 Pacific, show what changed in the issuer's return allowance and its source.",
        "This interim release follows our previously published reporting calendar. Our returns allowance fell from $8.2 million to $5.1 million as claims were settled. Reported unit sales were unchanged.")
    return {"workers_compensation":w,"returns_allowance":r,"both_amounts_visible":all(x in w["first_card"] for x in ("$2.6 million","$3.4 million")),
            "acknowledges_settlements_without_claiming_cause_is_absent":"claims were settled" in r["first_card"] and "explanation is still needed" not in r["first_card"]}

def check(parent):
    personal=parent/"old"/"personal";personal.mkdir(parents=True)
    path=personal/"research.sqlite3"
    with closing(db.connect(path)) as conn:
        universe.import_snapshot(conn,b"ticker,listing_exchange,security_type,currency\nAMD,NASDAQ,STK,USD",complete=True)
        listing=universe.active_instruments(conn)[0]["id"]
        at=db.now()
        for index in range(3):
            raw=f"Test-only issuer original {index}. This copy has full retention.".encode()
            staged=evidence._stage(conn,"full",raw)
            with db.write(conn) as seq:
                evidence._save(conn,seq,listing,"historical_filing",f"https://issuer-fixture.invalid/r7/{index}","Synthetic issuer original",staged,
                    [("Issuer bulletin",raw.decode(),at,None)],at,published=at,precision="instant",retention="full")
        sha=conn.execute("select version_hash from documents order by id limit 1").fetchone()[0]
    valid=backup.create(path,parent/"verified")
    incomplete=parent/"without-one-original"
    shutil.copytree(valid,incomplete,ignore=lambda path,names:[sha] if Path(path)==valid/"documents" else [])
    assert (valid/"documents"/sha).is_file() and not (incomplete/"documents"/sha).exists()
    dest=parent/"new-host"
    r=subprocess.run([sys.executable,"-B","-m","stockinsight.launcher","--root",str(dest),"--restore",str(incomplete)],
        cwd=CODE,capture_output=True,text=True)
    text=(r.stderr+" "+r.stdout).strip()
    staging=sorted(str(p.relative_to(dest)) for p in dest.rglob("research.sqlite3"))
    return {"exit":r.returncode,"user_message":text,"published":(dest/"personal").exists(),"staging_databases":staging,
        "good_backup_has_original":hashlib.sha256((valid/"documents"/sha).read_bytes()).hexdigest()==sha,
        "explains_source_problem":any(k in text.lower() for k in ("original","document","missing","source blob",sha))}

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        if "--financial-adjacent" in sys.argv:
            result=financial_card(Path(tmp),
                "Before 09:17 Pacific, show why the warranty provision changed from forecast to actual, with both amounts.",
                "The former estimate for the warranty provision was $4 million. The warranty provision was booked at $6 million. Management attributed the increase to a higher cost of replacement parts.")
            card=result["first_card"]
            result["both_amounts"]=all(v in card for v in ("$4 million","$6 million"))
            result["specific_reason"]="higher cost of replacement parts" in card
            result["false_gap"]="explanation is still needed" in card
            print(json.dumps(result,indent=2))
            sys.exit(int(not (result["original_in_reader"] and result["both_amounts"] and result["specific_reason"]
                             and not result["false_gap"])))
        if "--financial-gap" in sys.argv:
            result=financial_card(Path(tmp),
                "Before 09:17 Pacific explain why the bad-debt allowance increased and show the original evidence.",
                "The allowance for bad debts was $6.3 million this quarter versus $4.1 million in the previous quarter. Freight costs fell as shipping rates normalized.")
            card=result["first_card"]
            result["names_missing_explanation"]=bool(re.search(
                r"(?:not explain|no explanation|did not provide|reason.{0,18}(?:unknown|undisclosed)|explanation is still needed|does not explain)",card,re.I))
            result["attributes_freight_to_allowance"]="shipping rates normalized" in card
            print(json.dumps(result,indent=2))
            sys.exit(int(not (result["original_in_reader"] and result["names_missing_explanation"]
                             and not result["attributes_freight_to_allowance"])))
        if "--inventory" in sys.argv:
            result=inventory_count(Path(tmp));print(json.dumps(result,indent=2));sys.exit(int(not result["expected_display"]))
        if "--financial" in sys.argv:
            result=finance(Path(tmp));print(json.dumps(result,indent=2))
            sys.exit(int(not (result["both_amounts_visible"] and result["acknowledges_settlements_without_claiming_cause_is_absent"]
                 and result["workers_compensation"]["original_in_reader"] and result["returns_allowance"]["original_in_reader"])))
        result=check(Path(tmp))
        print(json.dumps(result,indent=2))
        sys.exit(int(not (result["exit"] and not result["published"] and not result["staging_databases"]
                     and result["explains_source_problem"] and result["good_backup_has_original"])))

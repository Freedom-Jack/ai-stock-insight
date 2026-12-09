"""Reproduce the same-day quarterly watch and the attributed CMA announcement locally.

All HTTP replies in this exercise are controlled. No external account is accessed.
Run from the repository using its normal Python environment.
"""
import argparse
import json
import os
import runpy
import sys
import tempfile
from contextlib import ExitStack, closing
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch

ROOT=next(p for p in Path(__file__).resolve().parents if (p/"stockinsight"/"db.py").is_file())
sys.path.insert(0,os.environ.get("VERIFY_CODE_ROOT",str(ROOT)))
from stockinsight import cma_announcements, db, evidence, merger_sources, providers, sec_directory, selection, selection_reviews, universe

ACCEPTED="2025-02-03T17:00:00Z"
ACC="0001900402-25-000403"
CIK="0001900402"
REVENUE="RevenueFromContractWithCustomerExcludingAssessedTax"
OPERATING="OperatingIncomeLoss"

def same_day(adopted):
    stamp=db.instant("2025-01-15T12:00:00Z")
    def fetch(host,path,**kwargs):
        issued=stamp>=db.instant(ACCEPTED)
        if path==sec_directory.PATH:
            response={"fields":["cik","name","ticker","exchange"],"data":[[int(CIK),"Cedar Equipment Test, Inc.","CEDR","Nasdaq"]]}
        elif path=="/submissions/CIK"+CIK+".json":
            index={"accessionNumber":ACC,"form":"10-Q","filingDate":ACCEPTED[:10],"acceptanceDateTime":ACCEPTED,
                   "primaryDocument":"cedr-20241231.htm","items":""}
            response={"cik":CIK,"filings":{"recent":{k:[v] if issued else [] for k,v in index.items()}}}
        else:
            tag=path.rsplit("/",1)[-1].removesuffix(".json")
            assert tag in (REVENUE,OPERATING),path
            rows=[]
            for start,end,rev,op,filed,acc in [
                ("2023-07-01","2023-09-30",200,-4,"2024-11-05","0001900402-24-000357"),
                ("2024-07-01","2024-09-30",210,10,"2024-11-05","0001900402-24-000357"),
                ("2024-10-01","2024-12-31",240,18,ACCEPTED[:10],ACC)]:
                if acc!=ACC or issued:
                    rows.append({"start":start,"end":end,"val":(rev if tag==REVENUE else op)*1000000,"accn":acc,
                                 "filed":filed,"form":"10-Q","fy":int(filed[:4]),"fp":"Q3"})
            response={"cik":int(CIK),"entityName":"Cedar Equipment Test, Inc.","taxonomy":"us-gaap","tag":tag,"units":{"USD":rows}}
        return json.dumps(response).encode()
    with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
        conn=stack.enter_context(closing(db.connect(Path(folder)/"desk.sqlite3")))
        original_clock=db.now
        for name,mod in list(sys.modules.items()):
            if name.startswith("stockinsight") and getattr(mod,"now",None) is original_clock:
                stack.enter_context(patch.object(mod,"now",lambda:stamp))
        stack.enter_context(patch.object(providers,"sec_contact",return_value="isolated@example.invalid"))
        stack.enter_context(patch.object(providers,"_fetch",side_effect=fetch))
        universe.import_snapshot(conn,b"ticker,listing_exchange,security_type,currency\nCEDR,NASDAQ,STK,USD\n",source_id="peer",complete=True)
        sec_directory.tick(conn)
        item=universe.active_instruments(conn)[0]
        for route in ("sec","sec_operating","sec_index"):
            stamp=db.instant((datetime.fromisoformat(stamp)+timedelta(seconds=2)).isoformat())
            receipt=evidence.capture_public(conn,item,route)
            assert receipt["status"]=="ok",receipt
        edition=selection.freeze(conn,"peer","2024-09-30")
        stamp=db.instant(adopted)
        selection_reviews.adopt(conn,{"selection":edition,"listing":item["id"],"threshold":"7.5","key":"fixed_clock"})
        stamp=db.instant("2025-02-04T12:00:00Z")
        for route in ("sec_index","sec","sec_operating"):
            stamp=db.instant((datetime.fromisoformat(stamp)+timedelta(seconds=2)).isoformat())
            receipt=evidence.capture_public(conn,item,route)
            assert receipt["status"]=="ok",receipt
        selection_reviews.tick(conn)
        exact=conn.execute("select published from disclosure_versions where external_id=?",(ACC,)).fetchone()[0]
        due=len(selection_reviews.list_reviews(conn,due=True))
        return {"adopted":adopted,"accepted":exact,"expected_due":int(db.instant(adopted)<exact),"actual_due":due}

def quoted():
    records=runpy.run_path(str(ROOT/"docs"/"acceptance"/"plan-004-repro.py"))
    case,news=records["originals"](None)
    news.update(title="Satellite inquiry update and a submission from the parties",
                description="The CMA invites the public to comment on the new merger.")
    news["details"]["body"]=("<p>Viasat said in its statement: ‘The CMA has cleared the Viasat and Inmarsat deal.’</p>"
        "<p>The CMA records this submission. It has yet to make its final decision and is seeking views.</p>"
        f'<p><a href="https://www.gov.uk{case["base_path"]}">Viasat / Inmarsat</a></p>')
    listing={"ticker":"VSAT","company_name":"VIASAT INC","cik":"0000797721"}
    received=db.instant("2023-05-12T12:00:00Z")
    rows=merger_sources.cma_rows(json.dumps(case).encode(),case["base_path"],listing,received)
    meta=next(m for loc,*_ in rows if (m:=json.loads(loc))["stage"]=="uk_clearance")
    result,detail=cma_announcements.verify(json.dumps(news).encode(),news["base_path"],listing,meta,received)
    return {"expected_dated_clearance":None,"actual_dated_clearance":result[0]["published"] if result else None,"detail":detail}

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only",choices=("financial","regulator"),default=None)
    args=parser.parse_args()
    reports={}
    if args.only!="regulator":
        reports["same_day"]=[same_day(when) for when in ("2025-02-02T16:00:00Z","2025-02-03T16:30:00Z",ACCEPTED,"2025-02-03T17:30:00Z")]
    if args.only!="financial":reports["quote"]=quoted()
    print(json.dumps(reports,indent=2))
    sys.exit(int(any(v["actual_due"]!=v["expected_due"] for v in reports.get("same_day",[])) or bool(reports.get("quote",{}).get("actual_dated_clearance"))))

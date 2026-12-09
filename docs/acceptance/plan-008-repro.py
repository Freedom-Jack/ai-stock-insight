"""Exercise the annual-filing reader on four independent linguistic and accounting cases.

Run with no arguments for all four. Use a case name for a single check.
Pass host-two to test saving both candidates and reading their separate citations.
"""
import json
import os
from pathlib import Path
import sys
from html import escape

ROOT=next(parent for parent in Path(__file__).resolve().parents if (parent/"stockinsight"/"db.py").is_file())
sys.path.insert(0,str(Path(os.environ.get("VERIFY_CODE_ROOT",str(ROOT))).resolve()))
from stockinsight import customer_filings

ISSUER="0001997101"
K="0001997103"
N="0001997102"
directory=[{"cik":K,"name":"Kestrel Panel Systems Ltd."},{"cik":N,"name":"Northbridge Circuit Works, Inc."}]
def body(text,annual=True):
    raw=('<html><body><ix:nonnumeric name="dei:EntityCentralIndexKey">'+ISSUER+
         '</ix:nonnumeric><ix:nonnumeric name="dei:DocumentType">'+('10-K' if annual else '8-K')+
         '</ix:nonnumeric><p>'+escape(text)+'</p></body></html>').encode()
    return customer_filings.read(raw,ISSUER,annual=annual,exhibit=not annual)

def run(case):
    if case=="host-two":
        return persisted_pair()
    passages={
        "exclusion":"This incentive measure includes sales of emerging product lines, excluding products sold to our largest customer. Its product revenue is limited to eligible programs.",
        "followup":"The company posted quarterly revenue of $14.3 billion, up 4 percent year over year.",
        "two":"Kestrel Panel Systems Ltd. and Northbridge Circuit Works, Inc. were our two largest customers. Kestrel Panel Systems Ltd. represented 19% of our consolidated net sales in fiscal 2024. Northbridge Circuit Works, Inc. represented 13% in the same year.",
        "correction":"This amendment corrects our prior major customer note. Kestrel Panel Systems Ltd. accounted for 24% of our fiscal 2024 consolidated net sales, compared with the 19% originally reported."}
    excerpt=passages[case]
    if case=="followup":
        found=customer_filings.follow_passage(body(excerpt,annual=False))
        valid=bool(found and "$14.3 billion" in found[1] and "quarterly revenue" in found[1].lower())
    else:
        rows=customer_filings.customers(body(excerpt),ISSUER,directory,"2024-12-31")
        found=[{"name":r["name"],"cik":r["cik"],"rates":r["rates"],"quote":r["quote"]} for r in rows]
        actual={r["cik"]:r["rates"].get("2024") for r in found}
        valid={"exclusion":not found,"two":actual=={K:"19",N:"13"},"correction":actual=={K:"24"}}[case]
    return {"case":case,"source":excerpt,"observed":found,"pass":valid}

def persisted_pair():
    from contextlib import ExitStack, closing
    import sqlite3
    import tempfile
    from unittest.mock import patch
    from stockinsight import customer_research, db, evidence, providers, sec_directory, universe
    from tests.test_customer_research import archive, filing
    from tests.test_insight_watchlist_selection import submissions
    text=("Kestrel Panel Systems Ltd. and Northbridge Circuit Works, Inc. were our two largest customers. "
          "Kestrel Panel Systems Ltd. represented 19% of our consolidated net sales in fiscal 2024. "
          "Northbridge Circuit Works, Inc. represented 13% in the same year.")
    meta=("10-K","2025-04-10","0001997101-25-000012","vgge.htm","2025-04-10T14:00:00Z","")
    stamp=db.instant("2025-04-10T14:01:00Z")
    packet={archive(ISSUER,meta):filing(ISSUER,"<p>"+escape(text)+"</p>"),
            "/submissions/CIK"+ISSUER+".json":submissions(ISSUER,[meta]),
            sec_directory.PATH:json.dumps({"fields":["cik","name","ticker","exchange"],"data":[
                [int(ISSUER),"Vale Gauge Equipment plc","VGGE","Nasdaq"],[int(K),directory[0]["name"],"KSPN","Nasdaq"],
                [int(N),directory[1]["name"],"NBDG","Nasdaq"]]}).encode()}
    with tempfile.TemporaryDirectory() as scratch, ExitStack() as stack:
        conn=stack.enter_context(closing(db.connect(Path(scratch)/"research.sqlite3")))
        stack.enter_context(patch.object(providers,"_fetch",lambda host,path,**kw:packet[path]))
        stack.enter_context(patch.object(providers,"sec_contact",return_value="test@example.invalid"))
        for module in (sec_directory,evidence):
            stack.enter_context(patch.object(module,"now",lambda:stamp))
        universe.import_snapshot(conn,b"ticker,listing_exchange,security_type,currency\nVGGE,NASDAQ,STK,USD",complete=True)
        sec_directory.tick(conn)
        listing=universe.active_instruments(conn)[0]
        customer_research.start(conn,{"key":"pair","scope":"source:personal","since":"2025-04-01"},at=stamp)
        stamp=db.instant("2025-04-10T14:01:03Z")
        index=evidence.capture_public(conn,listing,"sec_index")
        assert index["status"]=="ok",index
        stamp=db.instant("2025-04-10T14:01:06Z")
        error=None
        try:
            customer_research.tick(conn,at=stamp)
        except sqlite3.Error as exc:
            error=str(exc)
        view=customer_research.dashboard(conn)
        cards={item["info"]["cik"]:{"rate":item["info"]["rates"].get("2024"),"cited_edition":bool(item["edition"] and item["passage"])}
               for item in view["leads"]}
        return {"case":"host-two","counts":view["counts"],"cards":cards,"storage_error":error,
                "pass":not error and cards=={K:{"rate":"19","cited_edition":True},N:{"rate":"13","cited_edition":True}}}

if __name__=="__main__":
    cases=sys.argv[1:] or ["exclusion","followup","two","correction"]
    result=[run(c) for c in cases]
    print(json.dumps(result,indent=2))
    sys.exit(int(not all(r["pass"] for r in result)))

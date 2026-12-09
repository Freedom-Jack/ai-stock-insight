"""Reproduce an earlier earnings document outage, then restore the same URL.

Run with the project's Python. Pass --exhibit PATH for an archived exhibit or a
complete issuer EFX export. With no argument a compact reconstructed statement
is used. The clock and source transport are simulated in a temporary private
retrospective workspace. Use --issuer HD for the direct Home Depot announcement.
For HD, --directory optionally accepts the full archived issuer directory.
Neither mode makes network calls.
"""
import argparse
from contextlib import ExitStack, closing
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = next(p for p in Path(__file__).resolve().parents if (p / "stockinsight/db.py").is_file())
sys.path.insert(0, os.environ.get("VERIFY_CODE_ROOT", str(ROOT)))
from fastapi.testclient import TestClient
from stockinsight import db, evidence, forecast_review, forecast_sources, monitor, providers, sec_directory, universe, web

CIK = "0000320193"
EARLY = "0000320193-25-000055"
QUARTERLY = "0000320193-25-000057"
PREFIX = "/Archives/edgar/data/320193/000032019325000055/"
EXHIBIT = "a8-kex991q2202503292025.htm"
OPERATING = "OperatingIncomeLoss"
REVENUE = "RevenueFromContractWithCustomerExcludingAssessedTax"
EARLY_AT = db.instant("2025-05-01T20:30:21Z")
LATER_AT = db.instant("2025-05-02T10:00:46Z")
HD_RELEASE = "/news-releases/2024/11-12-2024-110156861"
SAMPLE = b"""<html><body><table>
<tr><th colspan="3">Condensed Consolidated Statements of Operations (in millions)</th></tr>
<tr><th></th><th>Three Months Ended</th><th>Six Months Ended</th></tr>
<tr><th></th><th>March 29, 2025</th><th>March 29, 2025</th></tr>
<tr><td>Total net sales (1)</td><td>95,359</td><td>219,659</td></tr>
<tr><td>Operating income</td><td>29,589</td><td>72,421</td></tr></table></body></html>"""
HD_SAMPLE = SAMPLE.replace(b"March 29, 2025",b"October 27, 2024").replace(b"95,359",b"40,217").replace(b"29,589",b"5,418").replace(b"Six Months Ended",b"Nine Months Ended")
HD_DIR = ('<html><body><a href="'+HD_RELEASE+'">The Home Depot Announces Third Quarter Fiscal 2024 Results</a></body></html>').encode()

def directory(early):
    filings = [(QUARTERLY, "10-Q", "2025-05-02", LATER_AT, "2025-03-29", "aapl-20250329.htm", "")]
    if early:
        filings.append((EARLY, "8-K", "2025-05-01", EARLY_AT, "2025-05-01", "aapl-20250501.htm", "2.02,9.01"))
    fields = ("accessionNumber","form","filingDate","acceptanceDateTime","reportDate","primaryDocument","items")
    recent = dict(zip(fields,map(list,zip(*filings))))
    return {"cik":CIK, "sic":"3571", "filings":{"recent":recent,"files":[]}}

def concept(tag, include_target):
    # Prior actuals are sufficient to make the later call pairable if eligibility is wrong.
    observations = [
        ("2023-10-01","2023-12-30",119575,40373,"2024-02-02","0000320193-24-000006"),
        ("2023-12-31","2024-03-30",90753,27900,"2024-05-03","0000320193-24-000069"),
        ("2024-03-31","2024-06-29",85777,25352,"2024-08-02","0000320193-24-000081"),
        ("2024-09-29","2024-12-28",124300,42832,"2025-01-31","0000320193-25-000008")]
    if include_target:
        observations.append(("2024-12-29","2025-03-29",95359,29589,"2025-05-02",QUARTERLY))
    rows=[dict(start=s,end=e,val=(sales if tag==REVENUE else profit)*1_000_000,filed=day,accn=acc,form="10-Q") for s,e,sales,profit,day,acc in observations]
    return dict(cik=int(CIK),entityName="Apple Inc.",taxonomy="us-gaap",tag=tag,units={"USD":rows})

def run(raw,issuer="AAPL",issuer_directory=None):
    hd=issuer=="HD"
    cik="0000354950" if hd else CIK
    end="2024-10-27" if hd else "2025-03-29"
    target_day="2024-11-19" if hd else "2025-05-02"
    doc_url=HD_RELEASE if hd else PREFIX+EXHIBIT
    stamp = db.instant("2024-11-01T16:00:00Z" if hd else "2025-04-29T16:00:00Z")
    know_early = restored = False
    def fetch(host,path,**kwargs):
        if path == sec_directory.PATH:
            value={"fields":["cik","name","ticker","exchange"],"data":[[int(cik),"Home Depot, Inc." if hd else "Apple Inc.",issuer,"NYSE" if hd else "Nasdaq"]]}
        elif path=="/submissions/CIK"+cik+".json":
            if hd:
                later={"form":["10-Q"],"accessionNumber":["0000354950-24-000240"],"filingDate":["2024-11-19"],
                    "acceptanceDateTime":["2024-11-18T23:28:53Z"],"reportDate":[end],"primaryDocument":["hd-20241027.htm"],"items":[""]}
                value={"cik":cik,"sic":"5211","filings":{"recent":later,"files":[]}}
            else:value=directory(know_early)
        elif path.startswith("/api/xbrl/companyconcept/CIK"+cik+"/"):
            tag=path.rsplit("/",1)[-1].removesuffix(".json")
            if tag not in (REVENUE,OPERATING):
                raise providers.SourceError("unsupported","Outside the offline observation.")
            include_target=stamp[:10]>=target_day
            value=concept(tag,include_target)
            if hd:
                history=[("2023-05-01","2023-07-30",42916,6589,"2023-08-22","0000354950-23-000185"),
                    ("2023-07-31","2023-10-29",37710,5406,"2023-11-21","0000354950-23-000240"),
                    ("2024-01-29","2024-04-28",36418,5079,"2024-05-21","0000354950-24-000152"),
                    ("2024-04-29","2024-07-28",43175,6534,"2024-08-20","0000354950-24-000201")]
                if include_target:history.append(("2024-07-29",end,40217,5418,target_day,"0000354950-24-000240"))
                value.update(cik=int(cik),entityName="Home Depot, Inc.",units={"USD":[dict(start=s,end=e,val=(rev if tag==REVENUE else income)*1_000_000,filed=date,accn=acc,form="10-Q") for s,e,rev,income,date,acc in history]})
        elif hd and path=="/news-releases/2024" and know_early:
            return issuer_directory or HD_DIR
        elif path == PREFIX+"aapl-20250501.htm":
            return ('<html><body><ix:nonnumeric name="dei:EntityCentralIndexKey">'+CIK+'</ix:nonnumeric><p>Item 2.02. Apple reported results for the fiscal quarter ended March 29, 2025.</p><a href="'+EXHIBIT+'">Exhibit 99.1 Earnings Release</a></body></html>').encode()
        elif path == doc_url:
            if not restored:
                raise OSError("Located earnings exhibit temporarily unavailable")
            return raw
        else:
            raise providers.SourceError("unsupported","Outside the offline observation.")
        return json.dumps(value).encode()
    def advance():
        nonlocal stamp
        stamp=db.instant((datetime.fromisoformat(stamp)+timedelta(seconds=3)).isoformat())
    class Stop:
        def __init__(self,n):self.left=n
        def is_set(self):return self.left<=0
        def wait(self,seconds):self.left-=1;advance()
    with TemporaryDirectory() as folder, ExitStack() as st:
        path=Path(folder)/"research.sqlite3";conn=st.enter_context(closing(db.connect(path)))
        clock=db.now
        for name,mod in list(sys.modules.items()):
            if name.startswith("stockinsight") and getattr(mod,"now",None) is clock:
                st.enter_context(patch.object(mod,"now",lambda:stamp))
        st.enter_context(patch.object(providers,"sec_contact",return_value="verify@example.invalid"))
        st.enter_context(patch.object(providers,"_fetch",side_effect=fetch))
        base="http://127.0.0.1:9355"
        http=st.enter_context(TestClient(web.application(path,9355,"test",csrf="v"),base_url=base,headers={"Origin":base}))
        http.auth=("research","test")
        def form(action,**fields):
            response=http.post("/actions/"+action,data={"csrf":"v",**fields},follow_redirects=False)
            assert response.status_code in (302,303), (action,response.status_code,response.text[:350])
            return response.headers["Location"]
        line="HD,NYSE" if hd else "AAPL,NASDAQ"
        universe.import_snapshot(conn,("ticker,listing_exchange,security_type,currency\n"+line+",STK,USD\n").encode(),source_id="repro",complete=True)
        sec_directory.tick(conn);advance()
        listing=universe.active_instruments(conn)[0]
        def capture(*routes):
            for route in routes:
                value=evidence.capture_public(conn,listing,route);assert value["status"]=="ok",(route,value)
                advance()
        capture("sec","sec_operating")
        edition=form("selection",source="repro",quarter="2024-07-28" if hd else "2024-12-28",cutoff=stamp).rsplit("/",1)[-1]
        form("forecast-enroll",key="fixed_observation",selection=edition,scope="all",start="2024-07-29" if hd else "2024-12-29",end=end,
             threshold="13.5" if hd else "31.03",deadline="2024-11-25T21:00:00Z" if hd else "2025-05-01T23:59:00Z",mode="retrospective",author="verification")
        event=conn.execute("SELECT id FROM forecast_events").fetchone()[0]
        stamp=db.instant("2024-11-15T17:00:00Z" if hd else "2025-05-01T22:30:00Z")
        form("forecast-note",key="after_public",event=event,kind="forecast",probability="0.8" if hd else "0.3",reason="Sole after-release call.",next_evidence="Original earnings statement.")
        def summary():
            r=forecast_review.result(conn,event)
            return dict(state=r["state"],public=r["first"]["public"] if r["first"] else None,paired=r["paired"],eligibility=r["notes"][0].get("eligibility"),
                        outcome=r["outcome"],loss=str(r["personal_loss"]) if r["personal_loss"] is not None else None,
                        release_jobs=[dict(j) for j in conn.execute("SELECT state,detail FROM forecast_source_jobs WHERE event=? AND url LIKE ?",(event,"%"+doc_url))])
        stamp=db.instant("2024-11-21T17:00:00Z" if hd else "2025-05-02T16:00:00Z");capture("sec","sec_operating","sec_index");monitor.run_foreground(path,Stop(12));longer=summary()
        know_early=True;stamp=db.instant("2024-11-22T19:00:00Z" if hd else "2025-05-03T14:00:00Z");capture("sec_index");monitor.run_foreground(path,Stop(28));outage=summary()
        restored=True;stamp=db.instant("2024-11-23T19:00:00Z" if hd else "2025-05-04T14:00:00Z")
        for cycle in range(6):
            monitor.run_foreground(path,Stop(32))
            pending=conn.execute("SELECT state,due FROM forecast_source_jobs WHERE event=? AND url LIKE ?",(event,"%"+doc_url)).fetchone()
            if pending and pending["state"]=="done":
                break
            if pending:
                next_try=max(datetime.fromisoformat(stamp),datetime.fromisoformat(pending["due"]))
                stamp=db.instant((next_try+timedelta(seconds=3)).isoformat())
        final=summary()
        return dict(issuer=issuer,ten_q_first=longer,known_release_unavailable=outage,release_restored=final,
                    passed=bool(outage["release_jobs"] and not outage["paired"] and outage["loss"] is None and final["public"]==("2024-11-12" if hd else EARLY_AT)
                                and final["outcome"]==0 and final["eligibility"]=="late" and not final["paired"]))

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument("--exhibit",type=Path)
    parser.add_argument("--issuer",choices=("AAPL","HD"),default="AAPL");parser.add_argument("--directory",type=Path)
    args=parser.parse_args()
    raw=args.exhibit.read_bytes() if args.exhibit else HD_SAMPLE if args.issuer=="HD" else SAMPLE
    if b"<EFX_EXHIBIT_99>" in raw:
        lo=raw.index(b"<EFX_EXHIBIT_99>");hi=raw.index(b"</EFX_EXHIBIT_99>",lo)+len(b"</EFX_EXHIBIT_99>")
        raw=b"<html><body>"+raw[lo:hi]+b"</body></html>"
    result=run(raw,args.issuer,args.directory.read_bytes() if args.directory else None)
    print(json.dumps(dict(input="provided complete exhibit" if args.exhibit else "compact reconstructed statement",exhibit_sha256=sha256(raw).hexdigest(),**result),indent=2))
    sys.exit(0 if result["passed"] else 1)

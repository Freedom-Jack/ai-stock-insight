"""Replay official source bytes from a local URL-path mirror into a new research desk.

The source mirror contains files/company_tickers_exchange.json, submissions/CIK....json,
and Archives/edgar/data/... for the issuers, primary filings and cited exhibits. No
candidate, counterparty symbol, passage locator or extracted financial data is an input.
"""
import argparse
import json
import sys
from contextlib import ExitStack, closing
from datetime import datetime,timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from stockinsight import customer_research, db, evidence, goals, providers, sec_directory, universe


def replay(mirror, destination, ticker, exchange, cutoff, since, follow=None):
    mirror=mirror.resolve(strict=True)
    destination.mkdir(parents=True,exist_ok=False)
    clock=db.instant(cutoff)
    def advance(seconds=2):
        nonlocal clock
        clock=db.instant((datetime.fromisoformat(clock)+timedelta(seconds=seconds)).isoformat())
    def read(host,path,**kwargs):
        if host not in ("data.sec.gov","www.sec.gov"):
            raise ValueError("Unexpected provider in the local replay.")
        file=(mirror/path.lstrip("/")).resolve()
        if not file.is_relative_to(mirror) or not file.is_file():
            raise providers.SourceError("unavailable","Complete source is missing from the local mirror.")
        return file.read_bytes()
    with closing(db.connect(destination/"research.sqlite3")) as conn, ExitStack() as transport:
        with db.write(conn):
            conn.execute("INSERT INTO question_settings VALUES('customer_archive_replay',?)",(db.now(),))
        for module in (db,evidence,customer_research,sec_directory,goals,universe):
            transport.enter_context(patch.object(module,"now",side_effect=lambda:clock))
        transport.enter_context(patch.object(providers,"_fetch",side_effect=read))
        transport.enter_context(patch.object(providers,"sec_contact",return_value="offline@example.invalid"))
        transport.enter_context(patch.object(customer_research.time,"sleep"))
        universe.import_snapshot(conn,f"ticker,listing_exchange,security_type,currency\n{ticker},{exchange},STK,USD".encode(),source_id="starting-company",complete=True)
        customer_research.start(conn,{"key":"major-customers","scope":"source:starting-company","since":since},at=clock)
        sec_directory.tick(conn)
        advance()
        issuer=universe.active_instruments(conn)[0]
        index=evidence.capture_public(conn,issuer,"sec_index")
        if index["status"]!="ok":
            raise ValueError(index["message"])
        advance()
        while customer_research.tick(conn,at=clock):
            advance()
        found=customer_research.dashboard(conn)
        if follow:
            when=db.instant(follow)
            if when<clock:
                raise ValueError("Use a follow-up time after the issuer discovery.")
            clock=when
            for lead in found["leads"]:
                if lead["info"]["cik"]:
                    customer_research.action(conn,"customer-follow",{"lead":lead["id"],"version":lead["latest"]},at=clock)
            while customer_research.tick(conn,at=clock):
                advance()
        view=customer_research.dashboard(conn)
        return {"scope":[r["ticker"] for r in universe.active_instruments(conn)],"counts":view["counts"],
                "leads":[{"id":r["id"],"name":r["info"]["name"],"kind":r["info"]["kind"],"rates":r["info"]["rates"],
                    "published":r["published"],"received":r["received"],"ready":r["made_at"],
                    "followups":[{"state":f["state"],"published":f["published"],"received":f["received"],
                    "text":f["text"]} for f in r["followers"]]} for r in view["leads"]],
                "tasks":[{"accession":t["accession"],"state":t["state"],"detail":t["detail"]} for t in view["tasks"]]}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mirror",type=Path)
    parser.add_argument("workspace",type=Path)
    parser.add_argument("--issuer",required=True)
    parser.add_argument("--exchange",required=True,choices=["NYSE","NASDAQ"])
    parser.add_argument("--at",required=True)
    parser.add_argument("--since",required=True)
    parser.add_argument("--follow-at",help="Request one independent disclosure per discovered and resolved customer")
    args=parser.parse_args()
    print(json.dumps(replay(args.mirror,args.workspace,args.issuer,args.exchange,args.at,args.since,args.follow_at),indent=2))

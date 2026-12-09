"""Open a new ordinary desk with four sourced quarterly rows from two home-improvement retailers."""

import argparse
import json
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from stockinsight import db, evidence, selection, universe


def replay(folder):
    reports=json.loads(Path(__file__).with_name("retail-filings.json").read_text(encoding="utf-8"))
    folder.mkdir(parents=True,exist_ok=False)
    raw="ticker,listing_exchange,security_type,currency\n"+"\n".join(f"{r['ticker']},{r['exchange']},STK,USD" for r in reports)
    with closing(db.connect(folder/"research.sqlite3")) as conn:
        universe.import_snapshot(conn,raw.encode(),source_id="home-improvement",complete=True)
        members={r["ticker"]:r["id"] for r in universe.active_instruments(conn)}
        for report in reports:
            listing=members[report["ticker"]]
            stamp=db.now()
            rows=[]
            for start,end,sales,income in report["quarters"]:
                for metric,label,value in (("revenue","Net sales",sales),("operating_income","Operating income",income)):
                    fact=evidence.revenue("CIK"+report["cik"],"Three months ended "+end,start,end,value,report["unit"])
                    fact.update(metric=metric,accession=report["accession"],filed=report["filed"],scope="consolidated",sic=report["sic"])
                    rows.append((f"{report['statement']} / {label} / three months ended {end}",value+" "+report["unit"],stamp,fact))
            projection=json.dumps(report,sort_keys=True).encode()
            staged=evidence._stage(conn,"selected_cells_and_hash",projection)
            with db.write(conn) as seq:
                company=db.uid("company")
                conn.execute("INSERT INTO companies VALUES(?,?,?,?,?)",(company,report["name"],report["cik"],report["filing"],seq))
                conn.execute("UPDATE instruments SET company_id=?,resolution_status='resolved',updated_at=?,commit_seq=? WHERE id=?",(company,stamp,seq,listing))
                evidence._save(conn,seq,listing,"historical_filing",report["filing"],report["ticker"]+" Form 10-Q",staged,rows,
                               stamp,published=report["filed"],precision="filing day",retention="selected_cells_and_hash")
        item=selection.freeze(conn,"home-improvement","2024-04-30")
        result=selection.read(conn,item)
        print("/selection/"+item)
        for row in result["rows"]:
            print(row["label"],row["growth"],row["margin"]["current"]["percent"],row["margin"]["prior"]["percent"],row["margin"]["change"])
        return result


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path,help="New directory for the local research workspace")
    replay(parser.parse_args().directory)

"""Check official sources in a temporary ordinary desk and open their original links in the local reader."""

import json
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from stockinsight import db, evidence, mergers, universe, web


def main():
    records = json.loads(Path(__file__).with_name("public-records.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/"desk.sqlite"
        with closing(db.connect(path)) as conn:
            universe.import_snapshot(conn,b"ticker,listing_exchange,security_type,currency\nAMD,NASDAQ,STK,USD",complete=True)
            item = universe.active_instruments(conn)[0]
            for route in ("cma_news","issuer_news","cma_cases","amd_ir"):
                result = evidence.capture_public(conn,item,route)
                print(route,result["status"],result["message"])
                if route in ("cma_cases","amd_ir") and result["status"]!="ok":
                    raise RuntimeError("The publisher check did not complete.")
            deal = next(t for t in mergers.topics(conn,item["id"]) if t["party_key"]=="xilinx")
            with closing(TestClient(web.application(path,8765,"local",csrf="demo"),base_url="http://127.0.0.1:8765")) as client:
                client.auth=("research","local")
                client.headers["Origin"]="http://127.0.0.1:8765"
                for condition in ("uk_clearance","completion"):
                    result=client.post("/actions/merger-watch",data={"csrf":"demo","listing":item["id"],"topic":deal["id"],"condition":condition})
                    result.raise_for_status()
                company = client.get("/companies/"+item["id"])
                company.raise_for_status()
                deal = next(t for t in mergers.topics(conn,item["id"]) if t["party_key"]=="xilinx")
                latest=deal["latest"]
                question=client.get(f"/questions/{latest['question']}/{latest['edition']}")
                question.raise_for_status()
                originals = [records["cma"]["original"], records["cma"]["decision_pdf"]]+[i["original"] for i in records["issuer"]]
                for url in originals:
                    if url not in company.text or url not in question.text:
                        raise RuntimeError("Missing original in the company or question page: "+url)
                    print("Company and question both link to",url)
                if any(w["notice"] for w in deal["watches"]):
                    raise RuntimeError("A historical disclosure produced a notice.")
                for f in deal["facts"]:
                    print(f["published"],f["stage"],"first held",f["received_at"])
                print("Historical watches",len(deal["watches"]),"queued notices",0)


if __name__=="__main__":
    main()

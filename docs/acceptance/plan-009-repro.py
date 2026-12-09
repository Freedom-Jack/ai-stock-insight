"""Independent checks for share class conflicts and a zero-to-positive change of scenario loss.

Run either case by name, or use no arguments for both. All amounts and returns are synthetic.
"""
from contextlib import ExitStack, closing
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
import json
import os
import sys
import tempfile

ROOT=next(p for p in Path(__file__).resolve().parents if (p/"stockinsight"/"db.py").is_file())
sys.path.insert(0,os.environ.get("VERIFY_CODE_ROOT",str(ROOT)))
from fastapi.testclient import TestClient
from stockinsight import db,portfolio,portfolio_funding,web

def conflicting_class():
    target={"name":"Berkshire Hathaway Inc.","role":"Disclosed customer","cik":"0001067983","ticker":None,"exchange":None}
    packet={"as_of":"2025-06-10T21:00:00Z","positions":{"CASH":6000},"series":{"BRK.A":{},"BRK.B":{}},
            "sources":{"BRK.B":{"cik":"0001067983","provider_symbol":"BRK-A","share_class":"Class A","exchange_mic":"XNYS","identity_at":"2025-02-25"}}}
    try:
        accepted=portfolio_funding.identity(packet,target,"BRK.B")
    except ValueError as e:
        return {"case":"share-class","pass":True,"detail":str(e)}
    return {"case":"share-class","pass":False,"accepted_identity":accepted}

class Text(HTMLParser):
    def __init__(self,source):
        super().__init__(convert_charrefs=True);self.parts=[];self.feed(source)
    def handle_data(self,x):
        if x.strip():self.parts.append(" ".join(x.split()))

def zero():
    dates=["2025-06-02","2025-06-03","2025-06-04","2025-06-05","2025-06-06","2025-06-09","2025-06-10"]
    pct={"SWKS":[-12,4,1,2,-8,0],"BRK.B":[2,-2,2,1,-2,-4],"SPY":[-8,1,2,3,-6,1],"QQQ":[2,-7,1,2,1,-9]}
    series={}
    for s,values in pct.items():
        price=Decimal(100);series[s]={dates[0]:float(price)}
        for day,x in zip(dates[1:],values):
            price*=1+Decimal(x)/100
            series[s][day]=float(price)
    packet={"version":1,"kind":"hypothetical_watchlist_model","position_source":"Synthetic R9 check",
            "as_of":"2025-06-10T21:00:00Z","currency":"USD","return_basis":"synthetic closes","calendar":dates,
            "series":series,"positions":{"CASH":12000,"SWKS":8000}}
    origin="http://127.0.0.1:9369"
    with tempfile.TemporaryDirectory() as scratch, ExitStack() as st:
        path=Path(scratch)/"research.sqlite3";conn=st.enter_context(closing(db.connect(path)))
        page=st.enter_context(closing(TestClient(web.application(path,9369,"test",csrf="v"),base_url=origin)))
        page.auth=("research","test");page.headers["Origin"]=origin
        assert page.post("/portfolio/import",data={"csrf":"v","packet":json.dumps(packet)},follow_redirects=False).status_code==303
        ref=portfolio.digest(packet)
        def compare(data):
            r=page.post("/portfolio/funding/compare",data={"csrf":"v","snapshot_ref":ref,**data},follow_redirects=False)
            assert r.status_code==303,r.text[:200]
            return r.headers["location"],Text(page.get(r.headers["location"]).text).parts
        url,first=compare(dict(unit="amount",buy="BRK.B",sell="SWKS",amount="3000",benchmark="SPY",window="6",count="2"))
        after,new=compare(dict(previous=url.rsplit("/",1)[-1],benchmark="QQQ"))
        i=next((i for i,v in enumerate(new) if "Direction reversed" in v),None)
        reversals=new[i+1] if i is not None else ""
        cash=next((s for s in new if s.startswith("Buy BRK.B with cash") and "previous change" in s),"")
        wrong="Buy BRK.B with cash" in reversals
        negative_zero=any("−$0.00" in s or "-$0.00" in s for s in first)
        return {"case":"zero","expected_cash_deltas_usd":[0,90],"reported_comparison":cash,
                "labeled_reversals":reversals,"displays_negative_zero":negative_zero,
                "pass":not wrong and not negative_zero and "+$90.00" in cash and "Sell SWKS" in reversals}

if __name__=="__main__":
    choices={"share-class":conflicting_class,"zero":zero}
    observations=[choices[name]() for name in (sys.argv[1:] or list(choices))]
    print(json.dumps(observations,indent=2));sys.exit(int(not all(x["pass"] for x in observations)))

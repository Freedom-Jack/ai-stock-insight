"""One bounded public archive for due paper observations. No symbol leaves the workspace."""
import json
from importlib import import_module
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

from . import agent_tasks as tasks, event_studies as earnings, evidence, observations
from .db import instant, now, write


RELEASE = "https://api.github.com/repos/Johnbrick123/sp500-data/releases/tags/data"
MAX_BYTES = 320_000_000


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if url.scheme!="https" or url.netloc not in ("github.com","release-assets.githubusercontent.com",
                                                       "objects.githubusercontent.com"):
            raise ValueError("Unexpected release redirect.")
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def _open(url):
    return build_opener(ReleaseRedirect).open(Request(url,headers={"User-Agent":"StockInsight-Research/1.0"}),timeout=15)


def metadata():
    with _open(RELEASE) as f:
        packet = json.loads(f.read(2_000_001))
    for item in packet["assets"]:
        if item.get("browser_download_url")!=earnings.MARKET:
            continue
        digest = (item.get("digest") or "").removeprefix("sha256:")
        if (not re.fullmatch("[0-9a-f]{64}",digest) or type(item.get("size")) is not int
                or not 0<item["size"]<=MAX_BYTES):
            raise ValueError("Invalid published digest or size.")
        return digest,item["size"],instant(item["updated_at"])
    raise ValueError("No supported public release.")


def _pending(conn,stamp):
    matches = []
    for row in conn.execute("""SELECT s.*,t.ticker FROM study_samples s JOIN study_targets t USING(origin_job,issuer_cik)
              JOIN review_rules r ON r.origin_job=t.origin_job WHERE s.form='8-K' AND r.state='active'
              AND r.due_at>? AND NOT EXISTS (SELECT 1 FROM study_marks m
                   WHERE (m.origin_job,m.issuer_cik,m.accession)=(s.origin_job,s.issuer_cik,s.accession)
                   AND m.stage='outcome')""",(stamp,)):
        design = observations.decision(conn,row,stamp)
        state = design["state"]
        if state in ("reaction_due","exit_due"):
            days = design["days"][:2] if state=="reaction_due" else design["days"]
            if stamp>=tasks.shift(design["closes"][days[-1]],3*3600):
                matches.append((dict(row),design,days))
    return matches


def settle(conn,path,digest,released,candidates,stamp=None):
    symbols = {r["ticker"] for r,_,_ in candidates}|{"SPY"}
    wanted = {day for _,_,days in candidates for day in days}
    all_prices = earnings._bars(path,digest,symbols,wanted)
    stamp = stamp or now()
    count = 0
    with write(conn):
        for row,old,days in candidates:
            key = (row["origin_job"],row["issuer_cik"],row["accession"])
            if not conn.execute("SELECT 1 FROM review_rules WHERE origin_job=? AND state='active' AND due_at>?",
                                (key[0],stamp)).fetchone():
                continue
            design = observations.decision(conn,row,stamp)
            if (design["state"]!=old["state"] or design["state"] not in ("reaction_due","exit_due")
                    or not design["closes"][days[-1]]<=released<=stamp):
                continue
            symbol = row["ticker"]
            prices = {t:{day:all_prices[t][day] for day in days if day in all_prices[t]} for t in (symbol,"SPY")}
            if design["state"]=="reaction_due":
                if any(len(p)!=2 for p in prices.values()):
                    continue
                before,after = (evidence._number(prices[symbol][day]["close"]) for day in days)
                stage,data = "entry",dict(status="recorded" if after<before else "not_down",
                                           early=design["early"],estimate=design["estimate"],actual=design["actual"])
            else:
                stage = "outcome"
                if any(len(p)!=len(days) for p in prices.values()):
                    continue  # Remain open until the frozen seven-day cutoff, including if no new file appears.
                elif any(prices[t][d]["close"]!=bar["close"] for t,p in design["entry_marks"].items() for d,bar in p.items()):
                    data = dict(status="revised_reaction")
                else:
                    paired = dict(row,date=row["day"],estimate=design["estimate"],actual=design["actual"],
                                  accepted_at=row["published_at"])
                    data = earnings._observation(paired,days,design["closes"],prices,stamp)
                    data.pop("_exact",None)
            data.update(market_url=earnings.MARKET,market_sha256=digest,release_at=released,prices=prices)
            conn.execute("INSERT INTO study_marks VALUES(?,?,?,?,?,?)",(*key,stage,stamp,tasks.encoded(data)))
            count += 1
    return count


def _save(conn,at,msg,digest=None):
    with write(conn):
        conn.execute("INSERT OR REPLACE INTO market_checks VALUES(?,?,?)",(at,digest,msg))


def check(conn,stop):
    stamp = now()
    if conn.execute("SELECT 1 FROM market_checks WHERE checked_at>? LIMIT 1",(tasks.shift(stamp,-3600),)).fetchone():
        return
    pending = _pending(conn,stamp)
    if not pending:
        return
    # Check the optional reader before fetching or reserving a release digest.
    try:
        import_module("pyarrow.parquet")
    except (ImportError, OSError):
        _save(conn,stamp,"无法读取 Parquet，请检查 history 依赖。")
        return
    _save(conn,stamp,"等待符合日期的公开行情版本")
    digest = None
    try:
        version,size,released = metadata()
        due = [(r,plan,days) for r,plan,days in pending if plan["closes"][days[-1]]<=released<=stamp]
        if not due or conn.execute("""SELECT 1 FROM market_checks WHERE version_hash=?
                         OR (version_hash IS NOT NULL AND checked_at>?) LIMIT 1""",
                         (version,tasks.shift(stamp,-12*3600))).fetchone():
            return
        digest = version
        _save(conn,stamp,"正在检查行情快照",digest)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/"prices.parquet"
            with _open(earnings.MARKET) as response,path.open("xb") as out:
                while out.tell()<=size:
                    if stop.is_set():
                        raise OSError("Service stopping.")
                    chunk = response.read(512*1024)
                    if not chunk:
                        break
                    out.write(chunk)
                if out.tell()!=size:
                    raise ValueError("Market snapshot size mismatch.")
            count = settle(conn,path,digest,released,due)
            _save(conn,stamp,f"已记录 {count} 组观察，缺数保留待核",digest)
    except Exception as exc:
        _save(conn,stamp,"行情不可用 · "+type(exc).__name__,digest)

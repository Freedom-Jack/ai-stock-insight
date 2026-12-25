"""Deterministic price comparisons, local association and ordinary review only."""
from contextlib import closing
from datetime import date
from decimal import Decimal
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch

from stockinsight import db, judgments, monitor_stream, routing, session_prices as prices, universe
from stockinsight.agent_tasks import shift


FRI = db.instant("2026-12-11T12:05:00Z")
SAT = db.instant("2026-12-12T12:05:00Z")


def packet(stamp):
    days,close_at,due = prices.window(stamp)
    files,values = {},{}
    for kind,symbol in [("Stock","QUIET"),("ETF","SPY")]:
        series = []
        for i,d in enumerate(days):
            entries = {"A"+str(j):(Decimal(10),j) for j in range(200)}
            entries[symbol] = (Decimal(12 if kind=="Stock" and i else 10),200)
            entries["MATCH"] = (Decimal(12),201)
            series.append(entries)
            files[kind,d] = (entries,prices.evidence.SourceBody((str(d)+kind).encode()),stamp)
        values[kind] = dict(prices._comparisons(series,Decimal(0)))
    return dict(days=days,close_at=close_at,due=due,values=values,files=files,received_at=stamp)


class ClosingPrices(unittest.TestCase):
    def setUp(self):
        self.c = self.enterContext(closing(db.connect(":memory:")))
        universe.import_snapshot(self.c,b"ticker,listing_exchange,security_type,currency\n"
                 b"QUIET,NASDAQ,STK,USD\nMATCH,ARCA,ETF,USD\nLAG,ARCA,ETF,USD\nNOID,,,",complete=True)
        self.rows = {r["ticker"]:r for r in universe.active_instruments(self.c)}
        self.assertFalse(prices.eligible(self.rows["NOID"]))
        self.assertFalse(prices.eligible(dict(self.rows["MATCH"],resolution_status="issuer_matched")))
        self.assertFalse(prices.eligible(dict(self.rows["QUIET"],identity_conflict=True)))

    def test_adjacent_sessions_and_market_time(self):
        days,close,due = prices.window(SAT)
        self.assertEqual([str(d) for d in days],["2026-12-10","2026-12-11"])
        self.assertEqual(close,db.instant("2026-12-11T21:00:00Z"))
        self.assertEqual(due,db.instant("2026-12-15T10:15:00Z"))
        self.assertEqual(prices.window(shift(due,-1))[0],days)
        self.assertEqual(str(prices.window(due)[0][-1]),"2026-12-14")
        # Day after Thanksgiving, early close and Thursday exchange holiday.
        days,close,due = prices.window(db.instant("2026-11-28T20:00:00Z"))
        self.assertEqual(str(days[0]),"2026-11-25")
        self.assertEqual(close,db.instant("2026-11-27T18:00:00Z"))

    def test_adapter_no_initial_alert_duplicate_or_unproven_prices(self):
        def poll(stamp):
            with patch("stockinsight.watch_sources.sources",return_value=[
                     (prices.KEY,86400,lambda c:packet(stamp),prices.save)]), \
                 patch.object(monitor_stream,"_sources",return_value=({},list(self.rows.values()))):
                self.assertEqual(monitor_stream.tick(self.c,at=stamp),prices.KEY)
        poll(FRI)
        self.assertEqual(self.c.execute("SELECT count(*) FROM event_versions").fetchone()[0],0)
        poll(SAT)
        with db.write(self.c):
            self.assertEqual(prices.save(self.c,packet(SAT)),(0,1))
        health = {prices.KEY:dict(coverage="partial",overdue=False,watermark=shift(SAT,-60000))}
        info = prices.read(self.c,self.rows["QUIET"],SAT,health)
        self.assertEqual((info["change_pct"],info["rank"],info["unusual"]),("20.0000",1,True))
        self.assertEqual(prices.read(self.c,self.rows["LAG"],SAT,health)["status"],"missing")
        self.assertEqual(prices.read(self.c,dict(self.rows["QUIET"],cik="0000000111"),SAT,health)["status"],"waiting")
        self.assertEqual(prices.read(self.c,self.rows["QUIET"],shift(FRI,-10),health)["status"],"waiting")
        health[prices.KEY]["overdue"]=True
        self.assertEqual(prices.read(self.c,self.rows["MATCH"],SAT,health)["status"],"stale")
        row, = self.c.execute("SELECT * FROM event_versions")
        self.assertEqual(row["lane"],"batch")
        self.assertIsNone(row["published_at"])
        self.assertIsNone(row["structured_facts"])
        context = routing._triage_context(self.c,[row],SAT,None)
        item, = context["items"]
        self.assertEqual(len(item["passages"]),5)
        result = dict(members=[item["member"]],tier=1,category="daily_move",headline="Check prices",
             transmission="Uncertain",affected=["QUIET"],bullish="Unknown",bearish="Unknown",
             uncertainty="No catalyst",next_check="Filings",passage_ids=[p["id"] for p in item["passages"]])
        with db.write(self.c):
            routing.apply(self.c,{},context,dict(findings=[result]),SAT)
        self.assertEqual(self.c.execute("SELECT tier FROM analysis_reports").fetchone()[0],2)

    def test_offline_split_records_rendering_and_never_downloads_the_document(self):
        from stockinsight import monitor_feeds, splits, watch_sources
        stamp = shift(FRI,-86400)
        cik,acc = "0000012345","0000012345-26-000078"
        url = "https://www.sec.gov/Archives/edgar/data/12345/"+acc.replace("-","")+"/event.htm"
        unit = "2-for-1 share split"
        effective = "Shares trade on December 11, 2026"
        copy = f"{url}\r\nSEC Form 8-K\n{cik}\nQUIET: {unit}\n{effective}".encode()
        args = (self.c,"QUIET",acc,"2026-12-11",2,1,unit,effective)
        with db.write(self.c):
            watch_sources._apply_directory(self.c,[("QUIET","NASDAQ","STK","Quiet")],"nasdaq")
            watch_sources._apply_directory(self.c,[("NASDAQ","QUIET",cik,"Quiet")],"sec")
            monitor_stream.record(self.c,monitor_feeds.source_for_issuer(cik),dict(title="8-K · Quiet",form="8-K",
                external_id=acc,url=url,published_at=shift(stamp,-60),text="Item 8.01"),
                b"index",stamp,[],baseline=True)
        with patch.object(splits,"now",return_value=stamp),patch.object(watch_sources,"get_bytes") as fetch:
            for bad in (copy.replace(b"event.htm",b"other.htm"),copy.replace(b"8-K",b"10-K"),
                        copy.replace(cik.encode(),b""),copy.replace(b"2-for-1",b"3-for-1"),b""):
                with self.assertRaises(ValueError):
                    splits.register(*args,rendering=bad)
            saved = splits.register(*args,rendering=copy)
            self.assertEqual(saved,splits.register(*args,rendering=copy))
            self.assertEqual(splits.checks(self.c,FRI)[0]["origin"],"split_rendering")
            fetch.assert_not_called()

    def test_split_check_verifies_prior_close_before_allowing_an_anomaly(self):
        from stockinsight import monitor_feeds, splits, watch_sources
        stamp = shift(FRI,-86400)
        cik,acc = "0000012345","0000012345-26-000078"
        unit = "2-for-1 share split"
        effective = "Shares trade on December 11, 2026"
        filing = f"<div>QUIET: {unit}</div><p>{effective}.</p>".encode()
        url = "https://www.sec.gov/Archives/edgar/data/12345/"+acc.replace("-","")+"/event.htm"
        with db.write(self.c):
            watch_sources._apply_directory(self.c,[("QUIET","NASDAQ","STK","Quiet")],"nasdaq")
            watch_sources._apply_directory(self.c,[("NASDAQ","QUIET",cik,"Quiet")],"sec")
            monitor_stream.record(self.c,monitor_feeds.source_for_issuer(cik),dict(title="8-K · Quiet",form="8-K",
                external_id=acc,url=url,published_at=shift(stamp,-60),text="Item 8.01"),
                b"index",stamp,[],baseline=True)
        with patch.object(splits,"now",return_value=stamp),patch.object(watch_sources,"get_bytes",return_value=filing):
            for bad in ((1,2,unit,effective),(2,1,unit,"Shares trade on December 10, 2026")):
                with self.assertRaises(ValueError):
                    splits.register(self.c,"QUIET",acc,"2026-12-11",*bad)
            ok = ("QUIET",acc,"2026-12-11",2,1,unit,effective)
            saved = splits.register(self.c,*ok)
            self.assertEqual(splits.register(self.c,*ok),saved)
        self.assertFalse(splits.checks(self.c,shift(stamp,-1)))
        self.assertEqual(splits.checks(self.c,FRI)[0]["state"],"planned")
        with db.write(self.c):
            prices.save(self.c,packet(FRI))
            # The new pair repeats a pre-split quote without applying the split.
            prices.save(self.c,packet(SAT))
        self.assertEqual(splits.checks(self.c,SAT)[0]["state"],"unverified")
        self.assertFalse(self.c.execute("SELECT 1 FROM event_versions WHERE kind='daily_move'").fetchone())
        self.assertIsNone(self.c.execute("""SELECT json_extract(data,'$.change_pct') FROM session_prices
                            WHERE json_extract(data,'$.status')='adjustment_check'""").fetchone()[0])
        item = packet(shift(SAT,120))
        before,day = item["days"]
        series = [item["files"]["Stock",d][0] for d in (before,day)]
        series[0]["QUIET"],series[1]["QUIET"] = (Decimal(6),200),(Decimal("6.02"),200)
        item["values"]["Stock"] = dict(prices._comparisons(series,Decimal(0)))
        with db.write(self.c):
            prices.save(self.c,item)
        self.assertEqual(splits.checks(self.c,SAT)[0]["state"],"unverified")
        updated, = splits.checks(self.c,shift(SAT,121))
        self.assertEqual((updated["state"],updated["expected"],updated["before"]),("consistent","6.000000","12"))
        with patch.object(splits,"now",return_value=shift(SAT,300)):
            splits.withdraw(self.c,acc,"A new filing superseded these terms.")
        self.assertFalse(splits.checks(self.c,shift(SAT,301)))
        self.assertEqual(len(splits.checks(self.c,SAT)),1)

    def test_new_binding_and_late_file_never_change_the_early_cutoff(self):
        prior = packet(SAT)
        day = str(prior["days"][-1])
        later = shift(SAT,301)
        with db.write(self.c):
            prices.save(self.c,prior)
            self.c.execute("""INSERT INTO feed_state(source_id,next_due,coverage,watermark,last_success)
                   VALUES(?,?,'partial',?,?)""",(prices.KEY,prior["due"],prior["close_at"],SAT))
            self.c.execute("UPDATE watchlist_snapshots SET accepted_at=?",(shift(SAT,20),))
            active = list(self.rows.values())
            prices.check_additions(self.c,later,active)
            self.assertEqual(self.c.execute("SELECT next_due FROM feed_state").fetchone()[0],prior["due"])
            extra = self.rows["QUIET"] | dict(ticker="NEW")
            prices.check_additions(self.c,later,active+[extra])
            self.assertEqual(self.c.execute("SELECT next_due FROM feed_state").fetchone()[0],later)
            new = packet(later)
            for d in new["days"]:
                new["files"]["ETF",d][0]["LAG"] = (Decimal(12),209)
            new["values"]["ETF"]["LAG"]=new["values"]["ETF"]["MATCH"]
            self.assertEqual(prices.save(self.c,new),(0,0))
            self.assertEqual(prices.save(self.c,prior),(0,0))
        health={prices.KEY:dict(coverage="ok",watermark=day,overdue=False)}
        self.assertEqual(prices.read(self.c,self.rows["LAG"],SAT,health)["status"],"missing")
        self.assertEqual(prices.read(self.c,self.rows["LAG"],later,health)["status"],"ready")
        self.assertEqual(prices.read(self.c,self.rows["MATCH"],later,health)["received_at"],SAT)

    def test_sample_recovery_recognizes_only_an_unchanged_close_and_preserves_the_cutoff(self):
        first = packet(SAT)
        sym = self.rows["MATCH"]
        old = first["values"]["ETF"]["MATCH"]
        old.update(limited=True,rank=None)
        health={prices.KEY:dict(coverage="partial",watermark=first["close_at"],overdue=False)}
        with db.write(self.c):
            prices.save(self.c,first)
            changed = packet(shift(SAT,120))
            changed["values"]["ETF"]["MATCH"]["previous_close"]="11"
            prices.save(self.c,changed)
            self.assertTrue(prices.read(self.c,sym,shift(SAT,121),health)["limited"])
            second = shift(SAT,6000)
            prices.save(self.c,packet(second))
            prices.save(self.c,packet(shift(second,60)))
        self.assertTrue(prices.read(self.c,sym,SAT,health)["limited"])
        current = prices.read(self.c,sym,second,health)
        self.assertFalse(current["limited"])
        self.assertIsNotNone(current["rank"])
        self.assertEqual(current["received_at"],second)
        self.assertEqual(self.c.execute("SELECT count(*) FROM session_prices WHERE instrument_id=?",
                                         (sym["id"],)).fetchone()[0],2)

    def test_partial_market_recheck_budget_survives_restart(self):
        stamp = SAT
        for interval in (5400,14400,32400,None):
            p = packet(stamp)
            with patch("stockinsight.watch_sources.sources",return_value=[
                     (prices.KEY,86400,lambda c:p,prices.save)]), \
                 patch.object(monitor_stream,"_sources",return_value=({},list(self.rows.values()))):
                self.assertEqual(monitor_stream.tick(self.c,at=stamp),prices.KEY)
            with db.write(self.c):
                prices.recheck(self.c,shift(stamp,1))
            due = self.c.execute("SELECT next_due FROM feed_state WHERE source_id=?",(prices.KEY,)).fetchone()[0]
            self.assertEqual(due,shift(stamp,interval) if interval else p["due"])
            stamp = due

    def test_sparse_and_tied_samples_do_not_qualify(self):
        a = {str(i):(Decimal(10),i) for i in range(270)}
        b = {str(i):(Decimal(20),i) for i in range(210)}
        info = dict(prices._comparisons([a,b],Decimal(0)))["0"]
        self.assertEqual((info["limited"],info["rank"],info["unusual"]),(True,None,False))
        tied = dict(prices._comparisons([b,b],Decimal(-10)))["0"]
        self.assertEqual((tied["rank"],tied["unusual"]),(210,False))

    def test_no_arbitrary_redirect_or_symbol_in_request(self):
        for url in ["https://example.org/foo","http://"+prices._BUCKET+"/foo","https://"+prices._BUCKET+"/foo"]:
            with patch.object(prices,"HTTPSConnection") as connect:
                api = connect.return_value
                api.getresponse.return_value = Mock(status=302,getheader=lambda *a:url)
                with self.assertRaises(ValueError):
                    prices._download("Stock",date(2026,12,10))
                self.assertEqual(connect.call_count,1)
                self.assertEqual(api.request.call_args.args[1],"/api/data/download/stock_daily/2026-12-10.parquet")

    @unittest.skipUnless(prices.find_spec("pyarrow"),"optional market history support")
    def test_parquet_identity_and_duplicate_guard(self):
        import pyarrow as pa
        import pyarrow.parquet as pq

        d = date(2026,12,11)
        symbols = [str(i) for i in range(205)]+["0"]
        a = [d]*len(symbols)
        rows = [dict(zip(prices._COLUMNS,[day,s,"Stock",10.0,11.0,9.0,10.0,200])) for day,s in zip(a,symbols)]
        rows[1]["volume"]=0
        rows[2]["close"]=float("nan")
        out = BytesIO()
        pq.write_table(pa.Table.from_pylist(rows),out)
        raw = out.getvalue()
        parsed = prices._parse(raw,"Stock",d)
        self.assertEqual(len(parsed),202)
        self.assertFalse(set(parsed) & {"0","1","2"})
        for data,kind,day in ((raw,"ETF",d),(raw,"Stock",date(2026,12,12)),(raw[:-5],"Stock",d)):
            with self.assertRaises(ValueError):
                prices._parse(data,kind,day)

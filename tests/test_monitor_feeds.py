import json
from dataclasses import replace
from datetime import UTC, datetime
import time
import unittest
from unittest.mock import patch

from stockinsight import monitor_feeds as feeds, monitor_observations, providers


STAMP = "2026-12-05T03:00:00.000000Z"


def rss(items="", ttl=""):
    return f"<rss><channel><title>Publisher</title>{ttl}{items}</channel></rss>".encode()


class MonitoringFeeds(unittest.TestCase):
    def test_anthropic_newsroom_links_date_and_summary_to_same_official_article(self):
        source = feeds.SOURCES["anthropic_news"]
        listing = b'''<li data-listing-row="id"><a href="/news/appointment"><h3>Board appointment</h3></a>
            <a href="/news/appointment"><p>Director appointed in December.</p></a>
            <a href="/news/announcements">Announcements</a><time>Dec 4, 2026</time>
            <div><a href="/news/appointment"><h3>Board appointment</h3></a></div></li>
            <li data-listing-row="other"><a href="https://example.org/news/other"><h3>Other</h3></a></li>'''
        items, _ = feeds.parse(source, listing, STAMP)
        self.assertEqual(len(items), 1)
        self.assertEqual((items[0]["title"], items[0]["published_at"], items[0]["summary"], items[0]["url"]),
                         ("Board appointment", "2026-12-04", "Director appointed in December.",
                          "https://www.anthropic.com/news/appointment"))
        with self.assertRaisesRegex(ValueError, "No dated"):
            feeds.parse(source, b"<p>Page unavailable</p>", STAMP)

    def test_employment_requires_matching_period_and_preserves_revision_units(self):
        def series(identity, values):
            data = [{"year": "2026", "period": period, "value": value} for period, value in values]
            return json.dumps({"status": "REQUEST_SUCCEEDED", "Results": {"series": [{"seriesID": identity, "data": data}]}})

        payroll = series(monitor_observations.PAYROLL, [("M11", "159209"), ("M10", "159215"), ("M09", "-")])
        unemployment = series(monitor_observations.UNEMPLOYMENT, [("M11", "4.0"), ("M10", "4.1")])
        item = monitor_observations.employment(payroll, unemployment, STAMP)
        self.assertEqual((item["period"], item["payroll_change"], item["unemployment_rate"]), ("2026-11", -6000, "4.0"))
        with self.assertRaisesRegex(ValueError, "months do not yet agree"):
            monitor_observations.employment(payroll, unemployment.replace("M11", "M09"), STAMP)

    def test_nasdaq_chart_uses_labeled_eastern_regular_session_and_first_crossing(self):
        def point(hour, minute, price, *, day=4):
            wall = datetime(2026, 12, day, hour, minute, tzinfo=UTC)
            return {"x": int(wall.timestamp() * 1000), "y": price,
                    "z": {"dateTime": wall.strftime("%I:%M %p ET"), "value": str(price)}}

        data = {"symbol": "NVDA", "exchange": "NASDAQ-GS", "previousClose": "$150.00",
                "timeAsOf": "Dec 4, 2026 9:33 AM ET",
                "chart": [point(21, 0, 125, day=3), point(0, 0, 127), point(9, 28, 130),
                          point(9, 30, 140), point(9, 31, 139), point(9, 33, 160)]}
        with patch.dict("os.environ", {"STOCKINSIGHT_MARKET_GAP_PCT": "5"}):
            items, _ = feeds.parse(feeds.SOURCES["nasdaq_nvda_chart"], json.dumps({"data": data}), "2026-12-04T14:33:30Z")
        self.assertEqual([(item["event_at"], item["price"]) for item in items],
                         [("2026-12-04T14:30:00.000000Z", "140")])
        data["chart"].append(point(15, 0, 147, day=3))
        with self.assertRaisesRegex(ValueError, "trading-date label"):
            feeds.parse(feeds.SOURCES["nasdaq_nvda_chart"], json.dumps({"data": data}), "2026-12-04T14:33:30Z")

    def test_bls_stable_identity_updates_long_summary_and_safe_links(self):
        source = feeds.SOURCES["bls_latest"]
        def read(summary):
            data = rss(f"<item><title>Latest indicators</title><link>javascript:alert(1)</link>"
                       f"<description>{summary}</description><pubDate>04 Dec 2026 08:30</pubDate></item>")
            return feeds.parse(source, data, STAMP)[0][0]
        before, after = (read("x" * 2800 + tail) for tail in (" one", " two"))
        self.assertEqual(before["external_id"], after["external_id"])
        self.assertNotEqual(before["publisher_text_hash"], after["publisher_text_hash"])
        self.assertIsNone(after["published_at"])
        self.assertFalse(after["article_permalink"])
        self.assertEqual(after["url"], source.url)
        self.assertIn("invalid_link", after["quality"])

    def test_nasdaq_halt_and_resumption_use_exchange_times(self):
        def read(extra):
            fields = {"IssueSymbol": "TEST", "HaltDate": "12/04/2026", "HaltTime": "10:11:44.140",
                      "ReasonCode": "T1", **extra}
            xml = "".join(f"<n:{key}>{val}</n:{key}>" for key, val in fields.items())
            body = rss(f"<item xmlns:n='http://www.nasdaqtrader.com/'><title>TEST</title>"
                       f"<pubDate>Fri, 04 Dec 2026 05:00:00 GMT</pubDate>{xml}</item>")
            return feeds.parse(feeds.SOURCES["nasdaq_halts"], body, STAMP)[0][0]
        halt, resumed = read({}), read({"ResumptionDate": "12/04/2026", "ResumptionTradeTime": "11:30:00"})
        self.assertEqual(halt["external_id"], resumed["external_id"])
        self.assertEqual(halt["event_at"], "2026-12-04T15:11:44.140000Z")
        self.assertEqual(resumed["trade_at"], "2026-12-04T16:30:00.000000Z")
        self.assertEqual((halt["status"], resumed["status"]), ("halted", "resumed"))
        self.assertNotEqual(halt["published_at"], halt["event_at"])

    def test_calendar_fold_revision_cancellation_and_dst(self):
        def event(seq, start="", status="CONFIRMED"):
            text = f"BEGIN:VEVENT\nUID:bea-stable\nSUMMARY:GDP\\, first\n estimate\nSEQUENCE:{seq}\nSTATUS:{status}\n"
            return text + (f"DTSTART;TZID=America/New_York:{start}\n" if start else "") + "END:VEVENT\n"
        def parse(*items):
            body = ("BEGIN:VCALENDAR\n" + "".join(items) + "END:VCALENDAR\n").encode()
            return feeds.parse(feeds.SOURCES["bea_calendar"], body, STAMP)[0][0]
        nov = parse(event(1, "20261104T083000"), event(0, "20261028T083000"))
        oct = parse(event(0, "20261028T083000"))
        cancelled = parse(event(2, status="CANCELLED"))
        self.assertEqual((nov["event_at"][11:16], oct["event_at"][11:16]), ("13:30", "12:30"))
        self.assertEqual((nov["external_id"], nov["sequence"]), (cancelled["external_id"], 1))
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertIsNone(cancelled["event_at"])
        with self.assertRaises(ValueError):
            parse(event(0, "20261101T013000"))
        with self.assertRaises(ValueError):
            parse(event(0, "20261104T083000").replace("END:VEVENT", ""))

    def test_transport_validators_304_empty_and_html_failure(self):
        source = replace(feeds.SOURCES["cnbc"], interval_seconds=9999)
        with patch.object(providers, "_fetch_response", return_value=(304, {}, b"")) as origin:
            state = feeds.fetch(source, {"etag": '"old"', "cursor": "1"})
            self.assertEqual((state["status"], state["etag"], state["items"]), (304, '"old"', []))
            self.assertEqual(origin.call_args.kwargs["headers"], {"If-None-Match": '"old"'})
            with self.assertRaises(ValueError):
                feeds.fetch(source, {})
        with patch.object(providers, "_fetch_response", return_value=(200, {}, rss(ttl="<ttl>60</ttl>"))):
            result = feeds.fetch(source, {"etag": '"old"'})
            self.assertEqual((result["items"], result["ttl_seconds"], result["etag"]), ([], 3600, None))
        for raw in (b"<html>login</html>", b"<rss><channel>", b"<!DOCTYPE x><rss/>"):
            with self.assertRaises(ValueError):
                feeds.parse(source, raw, STAMP)

    def test_nvda_publisher_summary_schedules_call_only_with_consistent_clocks(self):
        title = "NVIDIA Sets Conference Call for Third-Quarter Financial Results"
        summary = "NVIDIA will host a conference call on Tuesday, November 17, at 2 p.m. PT (5 p.m. ET)."
        def read(text):
            data = rss(f"<item><title>{title}</title><link>https://nvidianews.nvidia.com/news/example</link>"
                       f"<description>{text}</description><pubDate>Wed, 28 Oct 2026 12:00:00 GMT</pubDate></item>")
            data = data.replace(b">Publisher<", b">Press Release - NVIDIA Newsroom<")
            return feeds.parse(feeds.SOURCES["issuer_news"], data, STAMP)[0][0]
        call = read(summary)
        self.assertEqual((call["kind"], call["event_at"]), ("calendar", "2026-11-17T22:00:00.000000Z"))
        self.assertEqual(read(summary.replace("5 p.m.", "6 p.m."))["kind"], "issuer")
        self.assertEqual(read(summary.replace("Tuesday", "Saturday"))["kind"], "issuer")

    def test_sec_full_recent_index_uses_accession_and_semantic_filing_flags(self):
        count = 1005
        columns = {"form": ["8-K"] * count, "filingDate": ["2026-12-04"] * count,
                   "accessionNumber": [f"0001045810-26-{i:06}" for i in range(count)],
                   "primaryDocument": ["release.htm"] * count, "items": ["2.02"] * count}
        source = feeds.source_for_issuer("0001045810", "NVDA")
        def parse():
            return feeds.parse(source, json.dumps({"cik": 1045810, "filings": {"recent": columns}}).encode(), STAMP)[0]
        records = parse()
        self.assertEqual((len(records), records[0]["filing_items"], records[-1]["precision"]), (1005, "2.02", "day"))
        columns["form"][-1] = "20-F"
        columns["primaryDocument"][-1] = columns["accessionNumber"][-1] + ".paper"
        self.assertEqual(len(parse()), 1004)
        columns["form"].append("8-K/A")
        with self.assertRaises(ValueError):
            parse()

    def test_hn_ranked_stories_skip_removed_no_link_and_comments_no_arbitrary_fetch(self):
        ids = [21, 22, 23, 24, 25]
        docs = {21: {"type": "story", "title": "Technology development", "url": "https://example.org/a", "time": 10},
                22: {"type": "story", "dead": True}, 23: {"type": "comment"}, 24: {"type": "story"},
                25: {"type": "story", "url": "http://127.0.0.1/private"}}
        def get(host, path, **_):
            self.assertEqual(host, "hacker-news.firebaseio.com")
            if path == "/v0/topstories.json":
                return 200, {}, json.dumps(ids).encode()
            ident = int(path.removeprefix("/v0/item/").removesuffix(".json"))
            return 200, {}, json.dumps(dict(id=ident, **docs[ident])).encode()
        with patch.object(providers, "_fetch_response", side_effect=get) as read:
            first = feeds.fetch(feeds.SOURCES["hacker_news"], {})
            self.assertEqual([r["external_id"] for r in first["items"]], ["21"])
            read.reset_mock()
            again = feeds.fetch(feeds.SOURCES["hacker_news"], first)
            self.assertEqual(again["items"], first["items"])
            self.assertEqual(read.call_count, 3)
            read.reset_mock()
            with self.assertRaises(providers.SourceError):
                feeds._hn(feeds.SOURCES["hacker_news"], json.dumps(ids), None, time.monotonic() - 1)
            read.assert_not_called()

    def test_shared_public_reads_honor_validators_and_only_cache_matching_request(self):
        source = feeds.SOURCES["fed_calendar"]
        from urllib.parse import urlsplit
        parsed = urlsplit(source.url)
        providers._PUBLIC_CACHE.clear()
        with patch.object(providers, "_fetch_origin", side_effect=[
                (200, {"ETag": '"v1"'}, b"one"), (304, {}, b""), (200, {}, b"two")]) as origin:
            self.assertEqual(providers._fetch(parsed.hostname, parsed.path), b"one")
            self.assertTrue(providers._fetch_response(parsed.hostname, parsed.path)[1]["StockInsight-Cached"])
            code, _, _ = providers._fetch_response(parsed.hostname, parsed.path,
                                                   headers={"If-None-Match": '"v1"'}, conditional=True)
            self.assertEqual(code, 304)
            self.assertEqual(providers._fetch(parsed.hostname, parsed.path, limit=64), b"two")
            self.assertEqual(origin.call_count, 3)
        providers._PUBLIC_CACHE.clear()


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from stockinsight import bls_observe as probe


def endpoint(state, start, end, *, status=200):
    return {"http_status": status, "state": state, "started_at": f"2026-12-11T13:30:{start:02}Z",
            "received_at": f"2026-12-11T13:30:{end:02}Z"}


def save_sample(folder, label, page, api, *, release="cpi", period="2026-11"):
    path = folder / f"{release}-2026-11-{label}"
    path.mkdir()
    (path / "sample.json").write_text(json.dumps({"release": release, "period": period, "page": page,
                                                 "api": api}), encoding="utf-8")


def series_response(series):
    return json.dumps({"status": "REQUEST_SUCCEEDED", "Results": {"series": [
        {"seriesID": key, "data": [{"year": "2026", "period": period, "value": value}
                                   for period, value in rows]} for key, rows in series.items()
    ]}}).encode()


class BLSObservation(unittest.TestCase):
    def test_release_requires_report_heading_not_upcoming_schedule(self):
        raw = b"""<pre>USDL-26-0001
            CONSUMER PRICE INDEX - NOVEMBER 2026
            The index rose 1.2 percent. The release for December 2026 is scheduled for January.</pre>"""
        for target, expected in [("2026-11", "visible"), ("2026-12", "previous"), ("2026-10", "superseded")]:
            self.assertEqual(probe.release_snapshot(raw, "Consumer Price Index", target)["state"], expected)
        with self.assertRaises(ValueError):
            probe.release_snapshot(b"<html>Access denied</html>", "Consumer Price Index", "2026-11")

    def test_partial_unknown_and_complete_period(self):
        payroll, unemployment = probe.RELEASES["empsit"][1]
        for value, expected in [([], "previous"), ([("M11", "-")], "unknown"), ([("M11", "4.0")], "visible")]:
            raw = series_response({payroll: [("M11", "12345")], unemployment: [("M10", "4.2"), *value]})
            result = probe.api_snapshot(raw, (payroll, unemployment), "2026-11")
            self.assertEqual(result["series"][unemployment]["state"], expected)
            self.assertEqual(result["state"], "visible" if expected == "visible" else "mixed")
        with self.assertRaises(ValueError):
            probe.api_snapshot(series_response({payroll: []}), (payroll, unemployment), "2026-11")
        for invalid in (b"[]", series_response({payroll: [("M11","1"), ("M11","2")]})):
            with self.assertRaises(ValueError):
                probe.api_snapshot(invalid, (payroll,), "2026-11")

    def test_repeated_observations_preserve_success_and_access_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for value in ("336.040", "336.041"):
                raw = series_response({"CUUR0000SA0": [("M11", value)]})

                def request(url, params, headers, *, json_body):
                    if url != probe.API:
                        raise probe.market_feeds.SourceError(403)
                    self.assertEqual(json_body["seriesid"], ["CUUR0000SA0"])
                    return raw

                with patch.object(probe.market_feeds, "request", side_effect=request) as get:
                    path, result = probe.observe("cpi", "2026-11", Path(tmp))
                self.assertEqual(get.call_count, 2)
                self.assertEqual(result["page"]["state"], "unknown")
                self.assertEqual(result["page"]["http_status"], 403)
                self.assertLessEqual(result["api"]["started_at"], result["api"]["received_at"])
                self.assertEqual((path.parent / "series.json").read_bytes(), raw)
                paths.append(path)
            samples = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
            self.assertNotEqual(samples[0]["api"]["sha256"], samples[1]["api"]["sha256"])
            self.assertEqual(samples[0]["api"]["series"]["CUUR0000SA0"]["value"], "336.040")

    def test_offline_signed_bounds_lead_lag_and_overlap(self):
        sid = probe.RELEASES["cpi"][1][0]
        for previous, visible, bounds in [(5, 11, (-24, -9)), (38, 44, (9, 24)), (25, 35, (-4, 15))]:
            with self.subTest(bounds=bounds), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                for label, state, times in [("z", "previous", (20, 22, previous, previous+1)),
                                            ("a", "visible", (28, 29, visible-1, visible)),
                                            ("b", "previous", (50, 52, 51, 53))]:
                    page = endpoint(state, *times[:2])
                    api = endpoint(state, *times[2:])
                    api["series"] = {sid: {"state": state}}
                    save_sample(folder, label, page, api)
                result = probe.summarize("cpi", "2026-11", folder)
                for key in ("api", sid):
                    self.assertEqual(result["api_minus_page_seconds"][key], dict(zip(("lower", "upper"), bounds)))
                self.assertTrue(result["windows"]["page"]["last_previous_request_at"].endswith("20.000000Z"))

    def test_offline_gaps_partial_visibility_and_period_isolation(self):
        payroll, jobless = probe.RELEASES["empsit"][1]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            denied = endpoint("unknown", 0, 1, status=403)
            mixed = endpoint("mixed", 8, 10)
            mixed["series"] = {payroll: {"state": "visible"}, jobless: {"state": "previous"}}
            save_sample(folder, "first", denied, mixed, release="empsit")
            save_sample(folder, "second", endpoint("visible", 18, 21), denied, release="empsit")
            result = probe.summarize("empsit", "2026-11", folder)
            self.assertIsNone(result["windows"]["page"]["last_previous_request_at"])
            self.assertIsNone(result["windows"][payroll]["last_previous_request_at"])
            self.assertIsNone(result["windows"][jobless]["first_visible_received_at"])
            self.assertEqual(result["api_minus_page_seconds"][payroll], {"lower": None, "upper": None})
            for key in ("api", jobless):
                self.assertEqual(result["api_minus_page_seconds"][key], {"lower": -13, "upper": None})
            save_sample(folder, "wrong-month", denied, denied, release="empsit", period="2026-12")
            with self.assertRaisesRegex(ValueError, "period mismatch"):
                probe.summarize("empsit", "2026-11", folder)

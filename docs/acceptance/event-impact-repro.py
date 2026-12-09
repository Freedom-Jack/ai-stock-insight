"""Replay public event research against predeclared references. Runs without a personal database."""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from stockinsight.impact_research import explore
from stockinsight.market_statements import named_listings


def load_inputs():
    raw = (HERE / "event-impact-inputs.json").read_bytes().replace(b"\r\n", b"\n")
    digest = hashlib.sha256(raw).hexdigest()
    if digest != "92c1a62ae8745f1d495658a61b67306d7064b5806fb6f645e04c09bbbf9d000b":
        raise ValueError("Frozen inputs changed. Version the evaluation before rerunning.")
    data = json.loads(raw)
    corpus = {}
    for key, (date, title, text, url, *received) in data["documents"].items():
        corpus[key] = dict(id=key, title=title, text=text, url=url,
                           published_at=date + "T23:59:00Z",
                           received_at=(received or [date])[0] + "T23:59:00Z")
    directory = [dict(ticker=ticker, name=name, cik=str(cik))
                 for ticker, name, cik in data["directory"]]
    return data, corpus, directory


def measure(case, outcome, corpus, directory, watch, repeat):
    seed = corpus[case["seed"]]
    findings = {d["id"]: d for d in outcome["findings"]}
    candidates = {c["ticker"]: c for c in outcome["candidates"]}
    source_ids = {s for c in candidates.values() for s in c["source_ids"]}
    expected = case["unknown"]
    names = {d["ticker"]: d["name"] for d in directory}
    seed_words = seed["title"] + " " + seed["text"]
    outside = [ticker for ticker, source in expected.items()
               if ticker in candidates and candidates[ticker]["scope"] == "outside_watchlist"
               and ticker not in watch and names[ticker].casefold() not in seed_words.casefold()
               and source in candidates[ticker]["source_ids"] and source in findings]
    exact = {i for i, d in findings.items()
             if i in corpus and d["url"] == corpus[i]["url"] and d["text"] == corpus[i]["text"]}
    rejected = sorted((set(findings) | source_ids) & set(case["excluded"]))
    noise = sorted(findings.keys() & set(case["distractors"]))
    path_hits = [k for k, v in case["paths"].items() if v in exact]
    false_candidates = sorted(candidates.keys() - set(case["acceptable_candidates"]))
    counter = findings.get(case["counter"], {}).get("role") == "counterevidence"
    gap = any(re.search(r"price|earnings", g, re.I) for g in outcome["gaps"])
    verified = (len(path_hits) == len(case["paths"]) and set(outside) == set(expected)
                and counter and not rejected and not noise and not false_candidates
                and len(exact) == len(findings) and gap and repeat
                and len(findings) <= outcome["budget"])
    return dict(passed=verified, paths=path_hits, path_total=len(case["paths"]),
                sources=[dict(id=d["id"], url=d["url"], role=d["role"]) for d in findings.values()],
                excerpt_url_matches=len(exact), candidate_ids={k:v["source_ids"] for k,v in candidates.items()},
                outside_hits=outside, outside_expected=list(expected), extra_candidates=false_candidates,
                counter_qualified=counter, excluded_hits=rejected, unrelated_hits=noise,
                stop=outcome["stop"], candidates_examined=outcome["examined"],
                selected=len(findings), repeats_equal=repeat, financial_effect_gap=gap,
                parent_trace=outcome["trace"])


def end_to_end(case, corpus, directory, budget):
    from contextlib import closing, redirect_stdout
    from datetime import datetime, timedelta
    from io import StringIO
    from tempfile import TemporaryDirectory

    from stockinsight import db, impact_research, monitor_stream
    from stockinsight.__main__ import main

    def observe(conn, key, text, received):
        d = corpus[key]
        item = dict(external_id=key, kind="news", status="published", title=d["title"],
                    summary=text, url=d["url"], published_at=d["published_at"])
        monitor_stream.record(conn, "public_replay", item, received_at=received,
                              reason="Public historical replay", attention="silent")

    with TemporaryDirectory() as temp:
        path = Path(temp) / "research.sqlite3"
        with closing(db.connect(path, fixture=True)) as conn:
            stamp = db.instant("2023-01-01T23:59:00Z")
            with db.write(conn) as seq:
                # A modeled, timestamped directory observation enables historical joins.
                conn.execute("""INSERT INTO instruments
                    (id,identity_key,provider_namespace,ticker,raw_label,resolution_status,
                    created_at,updated_at,commit_seq) VALUES (?,?,?,?,?,?,?,?,?)""",
                             ("anchor", "MSFT", "replay", "MSFT", "Microsoft", "resolved", stamp, stamp, seq))
                conn.execute("""INSERT INTO source_checks
                    (id,instrument_id,provider,started_at,finished_at,status,commit_seq)
                    VALUES (?,?,?,?,?,?,?)""", ("directory", "anchor", "sec_directory", stamp, stamp, "ok", seq))
                conn.executemany("INSERT INTO sec_directory_listings VALUES (?,?,?,?)",
                                 [("NYSE" if d["ticker"] in {"NET","ZIM","IBM"} else "NASDAQ",
                                   d["ticker"], d["cik"].zfill(10), d["name"]) for d in directory])
                for key in [case["seed"], *case["pool"]]:
                    observe(conn, key, corpus[key]["text"], corpus[key]["received_at"])
            event_id = conn.execute("SELECT event_id FROM feed_observations WHERE external_id=?",
                                    (case["seed"],)).fetchone()[0]
            output = StringIO()
            with redirect_stdout(output):
                status = main(["--data-dir", temp, "--fixture", "impact-research", event_id, "1",
                               "--as-of", case["cutoff"], "--budget", str(budget)])
            if status:
                raise RuntimeError("Public event replay failed at the desktop CLI")
            result = json.loads(output.getvalue())
            revised = next(iter(case["unknown"].values()))
            later = datetime.fromisoformat(case["cutoff"].replace("Z", "+00:00")) + timedelta(days=1)
            with db.write(conn):
                observe(conn, revised, "Subsequent corrected text for replay isolation.", later.isoformat())
        with closing(db.connect(path, fixture=True)) as conn:
            restored = impact_research.read(conn, result["edition"])
            rerun = impact_research.run(conn, event_id, 1, cutoff=case["cutoff"], budget=budget)
            cited = {f["url"]: f for f in restored["findings"]}
            candidates = {c["ticker"]: c for c in restored["candidates"]}
            paths = sum(corpus[key]["url"] in cited for key in case["paths"].values())
            excluded = [key for key in case["excluded"] if corpus[key]["url"] in cited]
            unrelated = [key for key in case["distractors"] if corpus[key]["url"] in cited]
            counter = cited.get(corpus[case["counter"]]["url"], {}).get("role") == "counterevidence"
            discovery = all(candidates.get(tick, {}).get("scope") == "unassessed"
                            and cited.get(corpus[key]["url"], {}).get("id") in candidates[tick]["source_ids"]
                            for tick, key in case["unknown"].items())
            immutable = (restored == result and rerun["edition"] == result["edition"]
                         and len(impact_research.prior(conn, event_id)) == 1)
            no_external = not result["requests"] and result["cost_usd"] == 0
            return dict(passed=immutable and no_external and paths == len(case["paths"])
                        and not excluded and not unrelated and counter and discovery,
                        paths=paths, selected=len(cited), counter_qualified=counter,
                        expected_issuers_with_citations=discovery,
                        historical_membership="unassessed", excluded_hits=excluded,
                        unrelated_hits=unrelated, persisted_after_reopen_and_revision=immutable,
                        edition=result["edition"], no_external_calls=no_external)


def evaluate():
    spec, corpus, directory = load_inputs()
    watch = spec["watch_symbols"]
    listings = [dict(ticker=d["ticker"], resolution_status="resolved", company_name=d["name"])
                for d in directory if d["ticker"] in watch]
    results = {}
    for case in spec["cases"]:
        seed = corpus[case["seed"]]
        docs = [corpus[i] for i in case["pool"]]
        args = dict(cutoff=case["cutoff"], budget=spec["budget"],
                    directory=directory, watch_symbols=watch)
        comparisons = dict(old_seed_names=named_listings(listings, seed["title"] + " " + seed["text"]))
        for mode in ("fixed_seed", "adaptive"):
            start = perf_counter()
            output = explore(seed, docs, expand=mode == "adaptive", **args)
            elapsed = perf_counter() - start
            repeat = explore(seed, list(reversed(docs)), expand=mode == "adaptive", **args)
            comparisons[mode] = measure(case, output, corpus, directory, watch, output == repeat)
            comparisons[mode]["elapsed_ms"] = round(1000 * elapsed, 3)
        comparisons["desktop_replay"] = end_to_end(case, corpus, directory, spec["budget"])
        results[case["id"]] = comparisons
    return results


def public_probe():
    from stockinsight import impact_sources
    from stockinsight.db import now

    spec, corpus, directory = load_inputs()
    results = {}
    for case in spec["cases"]:
        seed = corpus[case["seed"]]
        docs, requests, identities = impact_sources.collect(seed, budget=spec["budget"])
        report = explore(seed, docs, cutoff=now(), budget=spec["budget"],
                         directory=[*directory, *identities], watch_symbols=spec["watch_symbols"])
        selected = {f["url"] for f in report["findings"]}
        automatic = explore(seed, docs, cutoff=report["cutoff"], budget=spec["budget"],
                            directory=identities, watch_symbols=spec["watch_symbols"])
        awards = [{**{k: d.get(k) for k in ("id", "url", "recipient", "award_date", "award_amount",
                                              "text", "published_at", "received_at", "retention")},
                   "selected": d["url"] in selected} for d in docs if d.get("award_date")]
        results[case["id"]] = dict(at=now(), requests=requests, documents=len(docs),
                                   selected=[dict(id=f["id"], url=f["url"], title=f["title"])
                                             for f in report["findings"]],
                                   awards=awards,
                                   public_directory_candidates=[{k: c.get(k) for k in (
                                       "ticker", "name", "listing_key", "first_seen_in", "scope",
                                       "source_ids", "identity_source", "identity_url")}
                                       for c in automatic["candidates"]],
                                   frozen_urls_found=[key for key in case["paths"].values()
                                                      if corpus[key]["url"] in selected],
                                   candidates=[c["ticker"] for c in report["candidates"]])
    return results


def identity_probe():
    from time import monotonic
    from stockinsight import impact_sources, providers
    from stockinsight.db import now

    names = ["NXP Semiconductors", "ZIM Integrated Shipping Services"]
    probe = dict(at=now(), names=names, source=impact_sources.WIKIDATA)
    try:
        rows = impact_sources._listings(names, monotonic() + 15, providers._fetch_response)
        probe.update(status="ok", rows=rows)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        probe.update(status=getattr(exc, "status", "unavailable"), detail=str(exc))
    return probe


def verify_public_records():
    from contextlib import closing
    from http.client import HTTPSConnection
    from time import monotonic
    from stockinsight import impact_listings, providers
    from stockinsight.db import now
    from stockinsight.impact_research import _identity

    spec, corpus, _ = load_inputs()
    directory, _ = impact_listings.load(providers._fetch_response, monotonic() + 12)
    noise = dict(id="common-word", title="Quantum migration", text="The consumer price index increased.")
    samples = [corpus["pq2"], corpus["sh2"], noise]
    matches = _identity(samples, directory, set(spec["watch_symbols"]))
    verified = {s["id"]: [c["ticker"] for c in matches if s["id"] in c["source_ids"]] for s in samples}
    # Look up the award selected in the live run by primary record ID, independently of keyword search.
    award_id = "CONT_AWD_47QTCX26F0010_4732_47QTCA24D00CA_4732"
    path = "/api/v2/awards/" + award_id + "/"
    with closing(HTTPSConnection("api.usaspending.gov", timeout=10)) as api:
        api.request("GET", path, headers={"Accept": "application/json", "User-Agent": "StockInsight/1.0"})
        response = api.getresponse()
        body = response.read(400001)
        if response.status != 200 or len(body) > 400000:
            raise ValueError(f"Unusable award detail response, HTTP {response.status}")
    award = json.loads(body)
    recipient = award.get("recipient") or {}
    award_type = award.get("latest_transaction_contract_data") or {}
    return dict(at=now(), listing_rows=len(directory), matches=verified,
                listed_source=impact_listings.URL, detail_source="https://api.usaspending.gov" + path,
                agency=(award.get("awarding_agency") or {}).get("toptier_agency", {}).get("name"),
                award_id=award.get("generated_unique_award_id"),
                recipient=recipient.get("recipient_name"), recipient_parent=recipient.get("parent_recipient_name"),
                recipient_id=recipient.get("recipient_id"), total_obligation=award.get("total_obligation"),
                total_outlay=award.get("total_outlay"), date_signed=award.get("date_signed"),
                period_of_performance=award.get("period_of_performance"), description=award.get("description"),
                award_type=award_type.get("type_of_contract_pricing_description"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="Return nonzero for an unmet adaptive gate.")
    parser.add_argument("--public", action="store_true", help="Probe current keyless catalogs with public seeds.")
    parser.add_argument("--identity", action="store_true", help="Check public listing lookup on two known issuers.")
    parser.add_argument("--records", action="store_true", help="Look up a selected award and test listing-name controls.")
    args = parser.parse_args()
    if args.records:
        print(json.dumps(verify_public_records(), indent=2, ensure_ascii=False))
        sys.exit(0)
    if args.identity:
        print(json.dumps(identity_probe(), indent=2, ensure_ascii=False))
        sys.exit(0)
    if args.public:
        print(json.dumps(public_probe(), indent=2, ensure_ascii=False))
        sys.exit(0)
    with patch("socket.socket.connect", side_effect=AssertionError("Network call during offline evaluation")):
        results = evaluate()
    print(json.dumps(results, indent=2, ensure_ascii=False))
    if args.check and not all(r[mode]["passed"] for r in results.values()
                              for mode in ("adaptive", "desktop_replay")):
        sys.exit(1)

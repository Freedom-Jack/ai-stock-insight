"""Check whether the official Viasat / Inmarsat announcement can time the UK clearance.

Without arguments this uses a compact, attributed projection of the public GOV.UK
Content API responses. --source-dir accepts the complete vsat-case.json and
vsat-final.json responses. No network, accounts or personal workspace are used.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT=next(p for p in Path(__file__).resolve().parents if (p/"stockinsight"/"db.py").is_file())
sys.path.insert(0,str(ROOT))
from stockinsight import cma_announcements, merger_sources
from stockinsight.db import instant

CASE="/cma-cases/viasat-slash-inmarsat-merger-inquiry"
NEWS="/government/news/satellite-merger-approved-after-in-depth-cma-probe"
TITLE="Satellite merger approved after in-depth CMA probe"
ANNOUNCED="2023-05-09T11:13:15+01:00"

def originals(folder):
    if folder:
        return [json.loads((folder/filename).read_bytes()) for filename in ("vsat-case.json","vsat-final.json")]
    publisher={"primary_publishing_organisation":[{"base_path":"/government/organisations/competition-and-markets-authority"}]}
    case={"base_path":CASE,"title":"Viasat / Inmarsat merger inquiry","document_type":"cma_case",
          "description":"The CMA is investigating the anticipated acquisition by Viasat of Inmarsat.",
          "first_published_at":"2022-07-25T10:59:30+01:00","public_updated_at":"2023-05-10T14:34:50+01:00","links":publisher,
          "details":{"metadata":{"case_state":"closed","case_type":"mergers","outcome_type":"mergers-phase-2-clearance"},
                     "change_history":[{"public_timestamp":"2023-05-09T10:18:27Z","note":"Summary of final report published."}],
                     "body":f'<h3>Final report</h3><p>9 May 2023: The CMA has announced its final decision.</p><ul><li>Press release: <a href="https://www.gov.uk{NEWS}">{TITLE}.</a> (9.5.23)</li></ul>'}}
    news={"base_path":NEWS,"document_type":"press_release","title":TITLE,
          "description":"Following a provisional clearance in March, the CMA is now allowing the proposed merger of Viasat and Inmarsat to go ahead.",
          "links":publisher,"first_published_at":ANNOUNCED,"public_updated_at":ANNOUNCED,
          "details":{"body":f'<p>For more information, visit the <a href="https://www.gov.uk{CASE}">Viasat / Inmarsat merger inquiry page.</a></p>'}}
    return case,news

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir",type=Path)
    case,news=originals(parser.parse_args().source_dir)
    listing={"ticker":"VSAT","company_name":"VIASAT INC","cik":"0000797721"}
    received=instant("2023-05-11T16:00:00Z")
    rows=merger_sources.cma_rows(json.dumps(case).encode(),CASE,listing,received)
    decision=next(m for locator,*_ in rows if (m:=json.loads(locator))["stage"]=="uk_clearance")
    paths=cma_announcements.candidates(case)
    assert NEWS in paths, "The case directly links the dated CMA clearance announcement."
    result,reason=cma_announcements.verify(json.dumps(news).encode(),NEWS,listing,decision,received)
    expected=instant(ANNOUNCED)
    actual=result[0]["published"] if result else None
    print(json.dumps({"case":"https://www.gov.uk"+CASE,"announcement":"https://www.gov.uk"+NEWS,
                      "expected":expected,"actual":actual,"reason":reason},indent=2))
    if actual!=expected:
        raise SystemExit("The original publication time of the final disposition was missed.")

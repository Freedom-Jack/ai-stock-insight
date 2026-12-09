"""Create a new local desk with two attributable, historical 10-Q excerpts."""

import argparse
import json
import os
import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from stockinsight import db, evidence, selection, universe, watch_files


HEADER = "ticker,listing_exchange,security_type,currency\n"
ARCHIVE = "https://www.sec.gov/Archives/edgar/data"
FILINGS = (
    ("AMD", "0000002488", "0000002488-24-000123", "amd-20240629.htm", "2024-07-31", "5835", "5359"),
    ("INTC", "0000050863", "0000050863-24-000124", "intc-20240629.htm", "2024-08-02", "12833", "12949"),
)


def replay(folder):
    folder.mkdir(parents=True, exist_ok=False)
    filename = folder / "semiconductors.csv"
    filename.write_text(HEADER + "AMD,NASDAQ,STK,USD\n", encoding="utf-8")
    with closing(db.connect(folder / "research.sqlite3")) as conn:
        watch_files.bind(conn, "semiconductors", filename)
        replacement = filename.with_suffix(".new")
        replacement.write_text(filename.read_text() + "INTC,NASDAQ,STK,USD\nNVDA,NASDAQ,STK,USD\n", encoding="utf-8")
        os.replace(replacement, filename)
        watch_files.tick(conn)
        listings = {i["ticker"]: i for i in universe.active_instruments(conn)}
        # The Intel 10-Q cover identifies the exact Nasdaq listing and CIK.
        # This replay has no contemporaneous directory receipt.
        intel = listings["INTC"]
        with db.write(conn) as seq:
            company = db.uid("company")
            conn.execute("INSERT INTO companies VALUES(?,?,?,?,?)", (company, "Intel Corporation", FILINGS[1][1],
                         f"{ARCHIVE}/50863/000005086324000124/intc-20240629.htm", seq))
            conn.execute("""UPDATE instruments SET company_id=?,resolution_status='resolved',updated_at=?,
                            commit_seq=? WHERE id=?""", (company, db.now(), seq, intel["id"]))
        for ticker,cik,accession,primary,filed,current,prior in FILINGS:
            url = f"{ARCHIVE}/{int(cik)}/{accession.replace('-', '')}/{primary}"
            section = ("Condensed Consolidated Statements of Operations" if ticker == "AMD"
                       else "Consolidated Condensed Statements of Income")
            clock = db.now()
            cells = []
            for start,end,value in (("2024-03-31","2024-06-29",current),("2023-04-02","2023-07-01",prior)):
                fact = evidence.revenue("CIK"+cik, f"Three months ended {end}",start,end,value)
                fact.update(accession=accession,filed=filed)
                locator = f"Part I / Item 1 / {section} / Net revenue / Three months ended {end}"
                cells.append((locator, value+" USD million",clock,fact))
            excerpt = json.dumps([[cell[0],cell[1]] for cell in cells]).encode()
            staged = evidence._stage(conn,"selected_cells_and_hash",excerpt)
            with db.write(conn) as seq:
                evidence._save(conn,seq,listings[ticker]["id"],"historical_filing",url,ticker+" 10-Q archival excerpt",
                               staged,cells,clock,published=filed,precision="filing day",retention="selected_cells_and_hash")
        edition = selection.freeze(conn,"semiconductors","2024-06-29")
        result = selection.read(conn,edition)
        print("Open /selection/" + edition)
        for row in result["rows"]:
            print(row["label"], row.get("growth", row.get("gap")))
        print("Comparable:", result["comparable"], "/", result["total"])
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path,help="A new directory for this archive replay")
    replay(parser.parse_args().directory)

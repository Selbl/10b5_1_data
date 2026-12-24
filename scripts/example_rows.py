"""One example value for every column of the release, for the data structure appendix of the companion paper.

    python scripts/example_rows.py <release dir> <output csv> [plan_event_id]

The values follow one plan through every table (by default the plan of the paper's Table 2). Where that plan has no
value, the example comes from the first other row that has one, and same_plan is false. Reads the release only.
"""

import csv
import sys
from pathlib import Path

import duckdb

PLAN = "0001018724-25-000004:01"
KEY = {
    "plans": "plan_event_id",
    "trades": "trade_id",
    "plan_trade_links": "plan_id || trade_id",
    "footnote_plans": "insider_id || issuer_cik || adoption_date",
    "insiders": "insider_id",
    "insider_companies": "insider_id || issuer_cik",
    "filings": "accession",
}


def main(release: Path, out: Path, event: str) -> None:
    c = duckdb.connect()
    for t in KEY:
        c.execute(f"create view {t} as select * from '{release}/{t}.parquet'")
    c.execute("create table p as select * from plans where plan_event_id = ?", [event])
    if c.execute("select count(*) from p").fetchone()[0] != 1:
        sys.exit(f"{event} is not in {release.name}")
    first = "select trade_id from plan_trade_links join p using (plan_id) join trades using (trade_id)"
    first += " where transaction_code = 'S' order by transaction_date, trade_id limit 1"
    row = {
        "plans": "select * from p",
        "trades": f"select * from trades where trade_id = ({first})",
        "plan_trade_links": f"select l.* from plan_trade_links l join p using (plan_id) where trade_id = ({first})",
        "footnote_plans": "select f.* from footnote_plans f join p using (insider_id, issuer_cik, adoption_date)",
        "insiders": "select i.* from insiders i join p using (insider_id)",
        "insider_companies": "select i.* from insider_companies i join p using (insider_id, issuer_cik)",
        "filings": "select f.* from filings f join p on f.accession = p.filing_accession",
    }
    with out.open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["table", "column", "example", "same_plan"])
        for t, sql in row.items():
            cur = c.execute(sql)
            cols, values = [d[0] for d in cur.description], cur.fetchone()
            for i, col in enumerate(cols):
                value, same = values[i] if values else None, True
                if value is None:
                    same = False
                    value = c.execute(
                        f'select arg_min("{col}", {KEY[t]}) from {t} where "{col}" is not null'
                    ).fetchone()[0]
                w.writerow([t, col, value, same])


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else PLAN)

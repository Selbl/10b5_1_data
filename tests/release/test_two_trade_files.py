"""trades keeps the plan trades; every other Form 4 trade goes to other_trades."""

from datetime import date
from pathlib import Path

import duckdb
import pytest

from tenb51.release.build import build_release
from tenb51.release.corrections import CORRECTION_COLUMNS, CorrectionError, load_corrections
from tenb51.release.public_schema import TABLES
from tenb51.release.reconcile import split_trades

from . import sample_warehouse as W

REPO = Path(__file__).resolve().parents[2]


def trade(key, code="S", **kw):
    """A trade by someone with no plan, so it can only be kept for its own footnote or checkbox."""
    return W.trades()[0].model_copy(
        update=dict(
            accession=f"0001800009-24-{key:06d}",
            owner_cik=1800099,
            owner_name="NOPLAN PAT",
            insider_id="cik:1800099",
            transaction_code=code,
            aff10b5one=False,
        )
        | kw
    )


def build(tmp_path, *extra, corrections=()):
    folder = tmp_path / "corrections"
    folder.mkdir()
    lines = [",".join(CORRECTION_COLUMNS), *corrections]
    (folder / "corrections.csv").write_text("\n".join(lines) + "\n")
    wh = W.write_warehouse(tmp_path / "wh.duckdb", extra_trades=list(extra))
    out = build_release(wh, tmp_path / "out", "v2026.12", REPO, corrections_dir=folder).out_dir
    con = duckdb.connect()
    for name in TABLES:
        con.execute(f"CREATE VIEW {name} AS SELECT * FROM '{out / name}.parquet'")
    return con


def ids(con, table):
    return {r[0] for r in con.execute(f"SELECT accession FROM {table}").fetchall()}


def test_what_goes_where(tmp_path):
    keep = [
        trade(1, footnote_mentions_plan=True),
        trade(2, footnote_plan_date=date(2024, 1, 5)),
        trade(3, aff10b5one=True),
        trade(4, "M", aff10b5one=True),
        trade(5, "F", footnote_mentions_plan=True),  # its own footnote counts for any code
    ]
    move = [
        trade(11),
        trade(12, aff10b5one=None),
        *(trade(13 + i, code, aff10b5one=True) for i, code in enumerate("ADFWZ")),
    ]
    con = build(tmp_path, *keep, *move)
    linked = ids(con, "plan_trade_links JOIN trades USING (trade_id)")
    assert linked and {t.accession for t in keep} | linked <= ids(con, "trades")
    assert {t.accession for t in move} <= ids(con, "other_trades")
    # nothing lost, nothing twice, same columns in the same order
    n = con.execute(
        "SELECT count(*), count(DISTINCT trade_id) FROM (FROM trades UNION ALL FROM other_trades)"
    )
    assert n.fetchone() == (len(W.trades()) + len(keep) + len(move),) * 2
    assert TABLES["trades"].columns == TABLES["other_trades"].columns
    a, b = (con.execute(f"DESCRIBE {t}").fetchall() for t in ("trades", "other_trades"))
    assert a == b


def test_counts_use_both_files(tmp_path):
    con = build(tmp_path, trade(1, aff10b5one=True), trade(2), trade(3))
    for table in ("insiders", "insider_companies"):
        assert con.execute(f"SELECT n_trades FROM {table} WHERE insider_id = 'cik:1800099'").fetchone() == (
            3,
        )


def test_the_split_comes_after_corrections(tmp_path):
    def row(cid, table, key, field, old, new):
        d = dict.fromkeys(CORRECTION_COLUMNS, "")
        d |= dict(correction_id=cid, status="accepted", table=table, key=f"{key}:nd1", field=field)
        d |= dict(old_value=old, new_value=new)
        return ",".join(d.values())

    a, b = trade(1), trade(2)
    con = build(
        tmp_path,
        a,
        b,
        corrections=[
            row("C1", "other_trades", a.accession, "footnote_mentions_plan", "", "true"),
            row("C2", "trades", b.accession, "shares", "", "7"),
        ],
    )
    assert a.accession in ids(con, "trades") and a.accession not in ids(con, "other_trades")
    assert con.execute(
        f"SELECT shares, corrected FROM other_trades WHERE accession = '{b.accession}'"
    ).fetchone() == (
        7,
        True,
    )


def test_a_linked_trade_stays_whatever_its_code():
    con = duckdb.connect()
    con.execute("""CREATE TABLE trades AS SELECT * FROM (VALUES ('a', 'D', TRUE), ('b', 'D', TRUE), ('c', NULL, TRUE))
        t(trade_id, transaction_code, rule_10b5_1_checkbox)""")
    con.execute("ALTER TABLE trades ADD footnote_mentions_plan BOOLEAN")
    con.execute("ALTER TABLE trades ADD footnote_plan_adoption_date DATE")
    con.execute("CREATE TABLE plan_trade_links AS SELECT 'a' trade_id")
    split_trades(con)
    assert con.execute("SELECT trade_id FROM trades ORDER BY 1").fetchall() == [("a",), ("c",)]
    assert con.execute("SELECT trade_id FROM other_trades").fetchall() == [("b",)]


def test_added_rows_go_in_trades(tmp_path):
    from tenb51.release.corrections import apply_corrections

    (tmp_path / "additions").mkdir()
    (tmp_path / "additions" / "other_trades.csv").write_text("trade_id\nx\n")
    with pytest.raises(CorrectionError, match="trades.csv"):
        apply_corrections(duckdb.connect(), tmp_path, {"trades"})
    assert load_corrections(tmp_path / "none.csv") == []

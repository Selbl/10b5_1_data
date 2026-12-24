"""The same warehouse rows give the same files, in whatever order the database hands them over."""

from datetime import date
from pathlib import Path

import duckdb

from tenb51 import schema as S
from tenb51.release.build import build_release

from . import sample_warehouse as W

REPO = Path(__file__).resolve().parents[2]
ACC, DAY, ADOPTED = "0001800009-24-000001", date(2024, 8, 14), date(2024, 3, 1)
PAT = dict(owner_cik=1800099, insider_id="cik:1800099", accession=ACC, aff10b5one=False)


def trade(key, **kw):
    return W.trades()[0].model_copy(update=PAT | dict(row_key=key, owner_name="PAT NOPLAN") | kw)


def test_order_of_rows_does_not_matter(tmp_path):
    # sales whose shares give another last digit when added in another order
    dated = dict(footnote_mentions_plan=True, footnote_plan_date=ADOPTED)
    trades = [trade(f"s{i}", shares=n, **dated) for i, n in enumerate([1e6 + 0.7, 0.1, 0.2, 0.3, 33.33])]
    # two footnotes, both read by the model, give the same date
    trades.append(
        trade("f1", accession=ACC[:-1] + "3", footnote_mentions_plan=True, footnote_ids=["F1", "F2"])
    )
    # the same day's filing gives another spelling of the name
    trades.append(trade("n1", accession=ACC[:-1] + "2", owner_name="NOPLAN PATRICIA"))
    queue, records = [], []
    for note, sha in (("F1", "e" * 64), ("F2", "a" * 64)):
        queue.append(
            S.QueueItem(
                accession=ACC[:-1] + "3",
                cik=W.ALPHA,
                form="4",
                filed_date=DAY,
                section="form4_footnote",
                passage_text=f"Footnote {note}: sold under the plan adopted 3/1/24",
                passage_sha256=sha,
                footnote_id=note,
            )
        )
        records.append(
            S.PlanRecord(
                accession=ACC[:-1] + "3",
                cik=W.ALPHA,
                insider_name="NOPLAN PAT",
                action="adopt",
                arrangement_type="rule10b5_1",
                plan_date=ADOPTED,
                extraction_method="llm",
                passage_sha256=sha,
                **W.LLM,
            )
        )
    corrections = tmp_path / "corrections"
    corrections.mkdir()
    outs = []
    for i, step in enumerate((1, -1)):
        wh = W.write_warehouse(
            tmp_path / f"wh{i}.duckdb",
            extra_records=records[::step],
            extra_trades=trades[::step],
            queue=queue[::step],
        )
        res = build_release(
            wh, tmp_path / str(i), "v2026.12", REPO, corrections_dir=corrections, released="2026-12-01"
        )
        outs.append(res.out_dir)
    names = sorted(f.name for f in outs[0].iterdir())
    assert names == sorted(f.name for f in outs[1].iterdir())
    differ = [
        n for n in names if n != "manifest.json" and (outs[0] / n).read_bytes() != (outs[1] / n).read_bytes()
    ]
    assert not differ
    sha = duckdb.sql(
        f"SELECT passage_sha256 FROM '{outs[0]}/trades.parquet' WHERE trade_id = '{ACC[:-1]}3:f1'"
    )
    assert sha.fetchall() == [("a" * 64,)]

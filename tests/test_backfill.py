from datetime import date

from click.testing import CliRunner

from tenb51 import backfill
from tenb51.extract.pricing import PRICES, Workload, cost
from tenb51.fetch import fts
from tenb51.schema import QueueItem


def _item(acc, section, text):
    return QueueItem(
        accession=acc, cik=1, form="4" if section == "form4_footnote" else "10-Q", filed_date=date(2021, 5, 1),
        section=section, passage_text=text, passage_sha256=f"{acc}{section}", has_xbrl_tags=False,
    )  # fmt: skip


def test_cost_batch_and_cache():
    w = Workload(passages=1_000_000, system_tokens=1000, user_tokens=0, output_tokens=0)
    # 1M requests x 1k system tokens = 1B tokens at $0.10/M = $100; batch halves it
    assert round(cost("claude-haiku-5-5", w, batch=False), 2) == 100.0
    assert round(cost("claude-haiku-5-5", w), 2) == 50.0
    # all cache hits: 0.1x on Haiku 5.5
    assert round(cost("claude-haiku-5-5", w, cache_hit_rate=1.0), 2) == 5.0
    assert set(PRICES) >= {"claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"}


def test_measure_counts_distinct_prompts():
    same = "Reporting person: Doe Jane\nFootnote: sold under a Rule 10b5-1 plan adopted May 3, 2021."
    items = [
        _item("a", "form4_footnote", same),
        _item("b", "form4_footnote", same),
        _item("c", "item408", "x" * 400),
    ]
    m = backfill.measure(items)
    assert m["sections"]["form4_footnote"]["passages"] == 1 and m["sections"]["item408"]["passages"] == 1
    rows = {r["model"]: r for r in backfill.price_table(m)}
    assert rows["claude-haiku-5-5"]["batch_usd"] <= rows["claude-sonnet-5-5"]["batch_usd"]
    assert rows["claude-opus-5-5"]["batch_usd_high"] > rows["claude-opus-5-5"]["batch_usd"]  # thinking range


def test_quarters_split_at_quarter_ends():
    qs = list(backfill._quarters(date(2022, 11, 5), date(2023, 7, 2)))
    assert qs[0] == (date(2022, 11, 5), date(2022, 12, 31)) and qs[-1] == (date(2023, 7, 1), date(2023, 7, 2))
    assert len(qs) == 4


class FakeFts:
    offline = True  # no sleeping between retries

    def __init__(self, hits, errors=0):
        self.hits = hits
        self.errors = errors  # this many error answers first, as EDGAR sometimes gives
        self.calls = []

    def get_bytes(self, url, refresh=False):
        import json

        self.calls.append(refresh)
        if self.errors:
            self.errors -= 1
            return json.dumps({"errorType": "ConnectionError", "errorMessage": "getaddrinfo EBUSY"}).encode()
        off = int(url.split("from=")[1]) if "from=" in url else 0
        body = {"total": {"value": len(self.hits), "relation": "eq"}, "hits": self.hits[off : off + 100]}
        return json.dumps({"hits": body}).encode()


def test_fts_keeps_main_documents_once():
    def hit(adsh, ft):
        return {"_id": f"{adsh}:x.htm", "_source": {"adsh": adsh, "file_type": ft, "ciks": ["0000000042"],
                "display_names": ["Acme"], "form": "10-Q", "file_date": "2021-05-01"}}  # fmt: skip

    hits = [hit("0000000042-21-000001", "10-Q"), hit("0000000042-21-000001", "EX-10.1"),
            hit("0000000042-21-000002", "EX-14.1")] + [hit(f"0000000042-21-{i:06d}", "10-K") for i in range(3, 203)]  # fmt: skip
    es = list(fts.primary_entries(FakeFts(hits), '"10b5-1"', date(2021, 4, 1), date(2021, 6, 30)))
    accs = [e.accession for e in es]
    assert (
        len(accs) == len(set(accs)) == 201 and "0000000042-21-000002" not in accs
    )  # exhibit-only filing skipped
    assert es[0].cik == 42


def test_run_refuses_without_yes(monkeypatch, tmp_path):
    monkeypatch.setenv("TENB51_DATA_DIR", str(tmp_path))
    res = CliRunner().invoke(backfill.backfill, ["run", "--model", "claude-haiku-5-5"])
    assert res.exit_code != 0 and "--yes" in res.output
    res = CliRunner().invoke(backfill.backfill, ["run", "--model", "claude-nope"])
    assert res.exit_code != 0 and "no price" in res.output


def test_states_a_date_reads_the_footnote_not_the_header():
    from tenb51.fetch.form4 import footnote_passage, states_a_date

    assert states_a_date(footnote_passage(["DOE JANE"], "under a Rule 10b5-1 plan adopted on May 3, 2024"))
    assert states_a_date(footnote_passage(["DOE JANE"], "plan adopted 5/3/24"))
    assert states_a_date(footnote_passage(["DOE JANE"], "a 10b5-1 plan adopted in June 2021"))
    assert not states_a_date(footnote_passage(["MAY 2021 TRUST"], "sold under a Rule 10b5-1 trading plan"))
    assert not states_a_date("Reporting person: X\nFootnote: Weighted average price; range $10.01 to $10.55.")


def test_dated_only_keeps_every_labelled_adoption_date():
    import sys
    from pathlib import Path

    from tenb51.backfill import dated_only
    from tenb51.schema import QueueItem

    root = Path(__file__).parents[1] / "validation" / "pre2023"
    sys.path.insert(0, str(root))
    from footnote_labels import TERMINATIONS, label

    items = [QueueItem.model_validate_json(x) for x in (root / "sample_queue.jsonl").read_text().splitlines()]
    footnotes = [it for it in items if it.section == "form4_footnote"]
    kept = {it.passage_sha256 for it in dated_only(items)}
    dated = [i for i, it in enumerate(footnotes) if label(i)] + list(TERMINATIONS)
    assert dated and all(footnotes[i].passage_sha256 in kept for i in dated)
    assert all(it.passage_sha256 in kept for it in items if it.section != "form4_footnote")
    assert len(kept & {it.passage_sha256 for it in footnotes}) == 80  # of 150


def test_form4_pass_fills_gaps_left_by_a_later_from(monkeypatch, tmp_path):
    import tenb51.cli as cli
    import tenb51.fetch.pipeline as pipeline
    from tenb51.store import Store

    path = tmp_path / "wh.duckdb"
    with Store(path) as s:  # a run with --from 2026-01-01 loaded 2026q1 only
        s.set_state(f"{pipeline.LOADED}2026q1", "loaded")
    called = []

    def fake_ingest(client, store, quarters):
        called.extend(quarters)
        return pipeline.Counts()

    monkeypatch.setattr(cli, "_client", lambda: None)
    monkeypatch.setattr(cli, "_store", lambda: Store(path))
    monkeypatch.setattr(pipeline, "ingest_insider_datasets", fake_ingest)
    res = CliRunner().invoke(
        backfill.backfill, ["fetch", "--from", "2025-01-01", "--to", "2026-06-30", "--no-periodic"]
    )
    assert res.exit_code == 0, res.output
    assert called == [(2025, 1), (2025, 2), (2025, 3), (2025, 4), (2026, 2)]


def test_fts_error_answer_is_retried_not_read_as_no_hits():
    import pytest

    hit = {"_id": "a:x.htm", "_source": {"adsh": "0000000042-03-000001", "file_type": "10-Q",
           "ciks": ["0000000042"], "display_names": ["Acme"], "form": "10-Q", "file_date": "2003-11-14"}}  # fmt: skip
    client = FakeFts([hit], errors=2)
    es = list(fts.primary_entries(client, '"10b5-1"', date(2003, 10, 1), date(2003, 12, 31)))
    assert len(es) == 1 and client.calls == [False, True, True]  # the cached error is fetched again
    with pytest.raises(fts.FtsError):
        list(
            fts.primary_entries(
                FakeFts([hit], errors=10**6), '"10b5-1"', date(2003, 10, 1), date(2003, 12, 31)
            )
        )


def test_fts_range_that_always_fails_is_split():
    class Picky(FakeFts):
        def get_bytes(self, url, refresh=False):
            if "startdt=2003-10-01&enddt=2003-12-31" in url:
                return b'{"errorType": "ConnectionError"}'
            return super().get_bytes(url, refresh)

    hit = {"_id": "a:x.htm", "_source": {"adsh": "0000000042-03-000001", "file_type": "10-Q",
           "ciks": ["0000000042"], "display_names": ["Acme"], "form": "10-Q", "file_date": "2003-11-14"}}  # fmt: skip
    hs = fts.hits(Picky([hit]), '"10b5-1"', date(2003, 10, 1), date(2003, 12, 31))
    assert len(hs) == 2  # one per half (the fake answers every range with the same hit)

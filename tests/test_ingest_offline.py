"""End-to-end fetch stage against a pre-filled cache (no network)."""

import json
from datetime import date

from tenb51.fetch.edgar import EdgarClient, cache_path, document_url, master_index_url, submissions_url
from tenb51.fetch.pipeline import ingest_insider_datasets, ingest_periodic
from tenb51.store import Store


def _put(cache, url, data):
    p = cache_path(cache, url)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else data.encode())


def test_ingest_periodic_offline(tmp_path, fixtures):
    cache = tmp_path / "raw"
    _put(cache, master_index_url(2024, 1), (fixtures / "master_sample.idx").read_text())
    _put(cache, master_index_url(2024, 2), "")
    subs = {
        1000001: ("0001000001-24-000012", "10-Q", "2024-05-08", "acme_10q_2024q1.htm"),
        1000002: ("0001493152-24-008810", "10-K", "2024-03-01", "beta_10k_untagged.htm"),
    }
    for cik, (acc, form, filed, doc) in subs.items():
        _put(
            cache,
            submissions_url(cik),
            json.dumps(
                {
                    "name": f"Co {cik}",
                    "tickers": ["TKR"],
                    "filings": {
                        "recent": {
                            "accessionNumber": [acc],
                            "form": [form],
                            "filingDate": [filed],
                            "reportDate": [""],
                            "primaryDocument": [doc],
                            "isInlineXBRL": [1],
                        }
                    },
                }
            ),
        )
        _put(cache, document_url(cik, acc, doc), (fixtures / doc).read_bytes())

    client = EdgarClient(None, cache, offline=True)
    with Store(tmp_path / "w.duckdb") as st:
        # 10-K/A in the index has no submissions row: silently not resolved
        c = ingest_periodic(client, st, date(2024, 1, 1), date(2024, 6, 30))
        assert (c.filings, c.plan_records, c.queue, c.errors) == (2, 3, 2, 0)
        beta = st.read("filings", "cik = 1000002")[0]
        assert beta.has_ecd_408_tags is False and beta.has_item408_passage
        again = ingest_periodic(client, st, date(2024, 1, 1), date(2024, 6, 30))
        assert again.filings == 0  # already processed


def test_ingest_insider_offline(tmp_path, insider_zip):
    from tenb51.fetch.edgar import insider_dataset_url

    cache = tmp_path / "raw"
    _put(cache, insider_dataset_url(2024, 2), insider_zip)
    client = EdgarClient(None, cache, offline=True)
    with Store() as st:
        c = ingest_insider_datasets(client, st, [(2024, 2), (2024, 3)])
        assert (c.trades, c.queue, c.skipped) == (2, 1, 1)
        assert st.get_state("insider_dataset_last") == "2024q2"


def test_last_ended_quarter():
    from tenb51.fetch.pipeline import last_ended_quarter

    assert last_ended_quarter(date(2027, 1, 15)) == (2026, 4)
    assert last_ended_quarter(date(2027, 3, 31)) == (2026, 4)
    assert last_ended_quarter(date(2027, 4, 15)) == (2027, 1)
    assert last_ended_quarter(date(2026, 12, 20)) == (2026, 3)


def test_pending_insider_quarters(tmp_path, insider_zip):
    """The quarterly job loads every ended quarter not loaded yet; an unposted one stays pending."""
    from tenb51.fetch.edgar import insider_dataset_url
    from tenb51.fetch.pipeline import pending_insider_quarters

    cache = tmp_path / "raw"
    _put(cache, insider_dataset_url(2024, 2), insider_zip)  # 2024q3 and later: not posted yet
    client = EdgarClient(None, cache, offline=True)
    with Store() as st:
        assert pending_insider_quarters(st, date(2024, 10, 15)) == []  # no Form 4 rows: nothing to replace
        ingest_insider_datasets(client, st, [(2024, 2)])
        assert st.get_state("insider_dataset:2024q2") == "loaded"
        assert pending_insider_quarters(st, date(2024, 7, 15)) == []
        assert pending_insider_quarters(st, date(2025, 1, 15)) == [(2024, 3), (2024, 4)]
        c = ingest_insider_datasets(client, st, pending_insider_quarters(st, date(2025, 1, 15)))
        assert c.skipped == 2
        assert pending_insider_quarters(st, date(2025, 4, 15)) == [(2024, 3), (2024, 4), (2025, 1)]


def test_bulk_rows_replace_weekly_rows(tmp_path, insider_zip):
    from tenb51.fetch.edgar import insider_dataset_url

    cache = tmp_path / "raw"
    _put(cache, insider_dataset_url(2024, 2), insider_zip)
    with Store() as st:
        ingest_insider_datasets(EdgarClient(None, cache, offline=True), st, [(2024, 2)])
        bulk = st.read("trades")
        weekly = [t.model_copy(update={"row_key": "nonderiv:0", "source_url": "weekly"}) for t in bulk]
        st.delete_accessions("trades", [t.accession for t in bulk])
        st.upsert("trades", weekly)
        ingest_insider_datasets(EdgarClient(None, cache, offline=True), st, [(2024, 2)])
        assert sorted(t.row_key for t in st.read("trades")) == sorted(t.row_key for t in bulk)


def test_pending_refuses_a_backfill(tmp_path, monkeypatch, insider_zip):
    from click.testing import CliRunner

    from tenb51.cli import main
    from tenb51.config import load_settings

    monkeypatch.setenv("TENB51_DATA_DIR", str(tmp_path))
    from tenb51.fetch.form4 import parse_insider_dataset

    with Store(load_settings().warehouse) as st:
        st.upsert(
            "trades", parse_insider_dataset(insider_zip)[0]
        )  # Form 4 rows from 2024q2, no bulk quarter loaded
    res = CliRunner().invoke(main, ["fetch", "insider-datasets", "--pending", "--offline"])
    assert res.exit_code != 0 and "backfill" in res.output
    res = CliRunner().invoke(main, ["fetch", "insider-datasets", "--offline"])
    assert res.exit_code != 0 and "--pending" in res.output

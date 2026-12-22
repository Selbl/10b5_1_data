import json
from datetime import date
from urllib.parse import parse_qs, urlparse

from click.testing import CliRunner

from tenb51 import eightk
from tenb51.batch import read_gz
from tenb51.schema import QueueItem

PLAN = "<p>Item 8.01 Other Events. On October 27, 2014, Jane Doe, President, adopted a Rule 10b5-1 plan.</p>"


def _hit(n, file_type, filed="2014-10-28", name="a.htm"):
    acc = f"0000000042-14-{n:06d}"
    return {
        "_id": f"{acc}:{name}",
        "_source": {"ciks": ["0000000042"], "display_names": ["ACME (NEW) CORP  (ACME, ACMEW)  (CIK 0000000042)"],
                    "form": "8-K", "file_date": filed, "file_type": file_type, "items": ["8.01", "9.01"]},
    }  # fmt: skip


class FakeClient:
    def __init__(self, hits, cap=eightk.MAX_HITS, broken=()):
        self.hits, self.cap, self.broken, self.read = hits, cap, set(broken), []

    def get_json(self, url, **_):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert q["forms"] == "8-K" and q["q"] == '"10b5-1"'
        found = [h for h in self.hits if q["startdt"] <= h["_source"]["file_date"] <= q["enddt"]]
        total = {"value": min(len(found), self.cap), "relation": "gte" if len(found) > self.cap else "eq"}
        off = int(q["from"])
        return {"hits": {"total": total, "hits": found[off : off + 100]}}

    def get_bytes(self, url, **_):
        self.read.append(url)
        if url in self.broken:
            raise FileNotFoundError(url)
        return PLAN.encode()


def test_search_reads_every_page_and_splits_a_capped_range():
    hits = [_hit(i, "8-K", f"2014-10-{1 + i % 28:02d}") for i in range(250)]
    a, b = date(2014, 10, 1), date(2014, 12, 31)
    assert len(eightk.search(FakeClient(hits), a, b)) == 250
    assert len(eightk.search(FakeClient(hits, cap=100), a, b)) == 250
    d = eightk.search(FakeClient(hits[:1]), a, b)[0]
    assert (d.ticker, d.company_name, d.cik) == ("ACME", "ACME (NEW) CORP", 42)
    assert d.source_url == "https://www.sec.gov/Archives/edgar/data/42/000000004214000000/a.htm"


def test_document_kinds():
    kinds = [eightk.document_kind(t) for t in ("8-K", "8-K/A", "EX-99.1", "EX-99", "EX-10.1", "")]
    assert kinds == ["main", "main", "press_release", "press_release", "other", "other"]


def test_fetch_resumes_and_never_opens_the_warehouse(monkeypatch, tmp_path):
    monkeypatch.setenv("TENB51_DATA_DIR", str(tmp_path / "data"))
    hits = [_hit(1, "8-K"), _hit(2, "EX-99.1"), _hit(3, "EX-10.1")]
    bad = "https://www.sec.gov/Archives/edgar/data/42/000000004214000002/a.htm"
    client = FakeClient(hits, broken=[bad])
    monkeypatch.setattr(eightk, "_client", lambda rps: client)
    root = tmp_path / "8k"
    args = ["fetch", "--from", "2014-10-01", "--to", "2014-12-31", "--root", str(root)]

    assert CliRunner().invoke(eightk.eightk, args).exit_code == 0
    assert len(client.read) == 2  # the contract exhibit is not read
    assert not json.loads((root / "2014q4/manifest.json").read_text())["complete"]

    client.broken, client.read = set(), []
    assert CliRunner().invoke(eightk.eightk, args).exit_code == 0
    assert client.read == [bad]  # only what failed
    assert json.loads((root / "2014q4/manifest.json").read_text())["complete"]

    client.read = []
    assert CliRunner().invoke(eightk.eightk, args).exit_code == 0 and client.read == []
    queue = read_gz(root / "2014q4/queue.jsonl.gz", QueueItem)
    assert len(queue) == 2 and all("Jane Doe" in q.passage_text for q in queue)
    assert len(eightk.load_queue(root, main_only=True)) == 1
    assert not list(tmp_path.rglob("*.duckdb"))

    res = CliRunner().invoke(eightk.eightk, ["price", "--root", str(root)])
    assert res.exit_code == 0 and "claude-haiku-5-5" in res.output
    res = CliRunner().invoke(eightk.eightk, ["run", "--root", str(root)])
    assert res.exit_code != 0 and "--yes" in res.output
    assert not (tmp_path / "data").exists()  # nothing ran


def test_open_quarter_is_fetched_again(monkeypatch, tmp_path):
    today = date.today()
    monkeypatch.setattr(eightk, "_client", lambda rps: FakeClient([_hit(1, "8-K", today.isoformat())]))
    args = ["fetch", "--from", today.isoformat(), "--root", str(tmp_path)]
    assert CliRunner().invoke(eightk.eightk, args).exit_code == 0
    manifest = json.loads(next(tmp_path.glob("*/manifest.json")).read_text())
    assert manifest["documents"] == 1 and not manifest["complete"]


def test_scope_scales_the_sample(monkeypatch, tmp_path):
    hits = [_hit(i, "8-K") for i in range(20)] + [_hit(i, "EX-99.1") for i in range(20, 60)]
    monkeypatch.setattr(eightk, "_client", lambda rps: FakeClient(hits))
    args = ["scope", "--from", "2014-10-01", "--to", "2014-12-31", "--sample", "5", "--out", str(tmp_path)]
    assert CliRunner().invoke(eightk.eightk, args).exit_code == 0
    s = json.loads((tmp_path / "scope_summary.json").read_text())
    assert s["main"]["documents"] == s["main"]["passages"] == 20 and s["press_release"]["passages"] == 40
    assert s["prices_main_only"][0]["batch_usd"] <= s["prices_with_press_releases"][0]["batch_usd"]


def test_documents_are_read_in_parallel_and_kept_in_order():
    import threading

    docs = eightk.search(
        FakeClient([_hit(i, "8-K") for i in range(8)]), date(2014, 10, 1), date(2014, 12, 31)
    )
    together = threading.Barrier(4, timeout=10)  # passes only if four reads are under way at once

    class Client(FakeClient):
        def get_bytes(self, url, **kw):
            together.wait()
            return super().get_bytes(url)

    out = list(eightk.read_documents(Client([], broken=[docs[3].source_url]), docs, workers=4))
    assert [d for d, _ in out] == docs
    assert [isinstance(f, Exception) for _, f in out] == [i == 3 for i in range(8)]

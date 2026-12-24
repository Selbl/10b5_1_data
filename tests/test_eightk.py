import json
from datetime import date, datetime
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
    error = RuntimeError  # what a broken document raises

    def __init__(self, hits, cap=eightk.MAX_HITS, broken=()):
        self.hits, self.cap, self.broken, self.read = hits, cap, set(broken), []

    def get_json(self, url, **_):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert q["forms"] == "8-K" and q["q"] == eightk.PHRASE and '"10b-5-1"' in q["q"]
        found = [h for h in self.hits if q["startdt"] <= h["_source"]["file_date"] <= q["enddt"]]
        total = {"value": min(len(found), self.cap), "relation": "gte" if len(found) > self.cap else "eq"}
        off = int(q["from"])
        return {"hits": {"total": total, "hits": found[off : off + 100]}}

    def get_bytes(self, url, **_):
        self.read.append(url)
        if url in self.broken:
            raise self.error(url)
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

    res = CliRunner().invoke(eightk.eightk, args)
    assert res.exit_code != 0 and "re-run to finish: 2014q4" in res.output
    assert len(client.read) == 3  # both documents, the broken one again; not the contract exhibit
    assert not json.loads((root / "2014q4/manifest.json").read_text())["complete"]

    client.broken, client.read = set(), []
    assert CliRunner().invoke(eightk.eightk, args).exit_code == 0
    assert client.read == [bad]  # only what failed
    assert json.loads((root / "2014q4/manifest.json").read_text())["complete"]

    client.read = []
    assert CliRunner().invoke(eightk.eightk, args).exit_code == 0 and client.read == []
    client.hits.append(_hit(4, "8-K"))  # a complete quarter is searched again only when asked to
    assert CliRunner().invoke(eightk.eightk, args).exit_code == 0 and client.read == []
    assert CliRunner().invoke(eightk.eightk, [*args, "--again"]).exit_code == 0 and len(client.read) == 1
    queue = read_gz(root / "2014q4/queue.jsonl.gz", QueueItem)
    assert len(queue) == 3 and all("Jane Doe" in q.passage_text for q in queue)
    assert len(eightk.load_queue(root, main_only=True)) == 2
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


def test_a_failed_search_does_not_stop_the_other_quarters(monkeypatch, tmp_path):
    class Flaky(FakeClient):
        fail = 1

        def get_json(self, url, **_):
            if "startdt=2014-07-01" in url and self.fail:
                self.fail -= 1
                raise RuntimeError("giving up")
            return super().get_json(url)

    monkeypatch.setattr(eightk, "_client", lambda rps: Flaky([_hit(1, "8-K")]))
    args = ["fetch", "--from", "2014-07-01", "--to", "2014-12-31", "--root", str(tmp_path)]
    res = CliRunner().invoke(eightk.eightk, args)
    assert res.exit_code == 0, res.output
    for q in ("2014q3", "2014q4"):
        assert json.loads((tmp_path / q / "manifest.json").read_text())["complete"], q


def test_missing_files_and_pdf_copies_do_not_keep_a_quarter_open(monkeypatch, tmp_path):
    client = FakeClient([_hit(1, "8-K"), _hit(1, "8-K", name="a.pdf")])
    client.error, client.broken = (
        FileNotFoundError,
        {eightk.search(client, date(2014, 10, 1), date(2014, 12, 31))[0].source_url},
    )
    monkeypatch.setattr(eightk, "_client", lambda rps: client)
    args = ["fetch", "--from", "2014-10-01", "--to", "2014-12-31", "--root", str(tmp_path)]
    assert CliRunner().invoke(eightk.eightk, args).exit_code == 0
    m = json.loads((tmp_path / "2014q4/manifest.json").read_text())
    assert m["complete"] and m["documents"] == 1 and len(m["not_on_edgar"]) == 1


def test_run_saves_answers_next_to_the_passages(monkeypatch, tmp_path):
    import gzip

    from tenb51.extract import cli as extract_cli
    from tenb51.extract.providers import Completion, Provider

    class Fake(Provider):
        name, default_model = "fake", "m:1"

        def complete(self, system, user, schema):
            return Completion(text='{"plans": [], "states_no_plans": false}', input_tokens=1, output_tokens=1)

    monkeypatch.setenv("TENB51_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(extract_cli, "get_provider", lambda name, model=None, **kw: Fake(model))
    monkeypatch.setattr(eightk, "_client", lambda rps: FakeClient([_hit(1, "8-K")]))
    root = tmp_path / "8k"
    args = ["fetch", "--from", "2014-10-01", "--to", "2014-12-31", "--root", str(root)]
    assert CliRunner().invoke(eightk.eightk, args).exit_code == 0
    res = CliRunner().invoke(eightk.eightk, ["run", "--provider", "ollama", "--yes", "--root", str(root)])
    assert res.exit_code == 0, res.output
    runs = gzip.decompress((root / "results/fake__m-1/llm_runs.jsonl.gz").read_bytes()).decode().splitlines()
    assert json.loads(runs[0])["accession"] == "0000000042-14-000001"
    assert len(eightk.load_queue(root)) == 1  # results are not taken for a quarter


def test_new_answers_are_added_and_only_unread_passages_are_read(tmp_path):
    import gzip

    from tenb51.schema import ExtractionRun, QueueItem

    def item(n):
        return QueueItem(
            accession=f"a-{n}", cik=1, form="8-K", filed_date=date(2026, 12, 1), section="keyword_window",
            passage_text=f"t{n}", passage_sha256=f"s{n}", has_xbrl_tags=False, source_url="u",
        )  # fmt: skip

    def run(n, provider, status="ok", error=None):
        return ExtractionRun(
            accession=f"a-{n}", passage_sha256=f"s{n}", llm_provider=provider, llm_model="m",
            llm_prompt_version="p", schema_version="0.1.0", status=status, n_records=0, error=error,
            ran_at=datetime(2026, 12, 23),
        ).model_dump_json()  # fmt: skip

    results = tmp_path / "results"
    (results / "anthropic__m").mkdir(parents=True)
    (results / "anthropic__m/llm_runs.jsonl.gz").write_bytes(
        gzip.compress("\n".join([run(1, "anthropic"), run(2, "anthropic", "error", "x")]).encode())
    )
    items = [item(n) for n in (1, 2, 3, 4)]
    assert [i.accession for i in eightk.unread(items, results)] == ["a-2", "a-3", "a-4"]

    out = tmp_path / "out"
    out.mkdir()
    rows = [run(2, "ollama"), run(3, "ollama", "error", "down"), run(4, "ollama", "invalid_output", "bad")]
    (out / "llm_runs.jsonl").write_text("\n".join(rows))
    eightk.add_answers(out, results / "ollama__m")
    assert [i.accession for i in eightk.unread(items, results)] == ["a-3"]
    (out / "llm_runs.jsonl").write_text(run(3, "ollama"))
    eightk.add_answers(out, results / "ollama__m")
    assert eightk.unread(items, results) == []
    text = gzip.decompress((results / "ollama__m/llm_runs.jsonl.gz").read_bytes()).decode()
    assert len(text.splitlines()) == 3  # the failed one was replaced

import json

import pytest

from tenb51.release import build_release
from tenb51.release.zenodo import Zenodo, ZenodoError

from . import sample_warehouse as W
from .test_release import REPO


class FakeResp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body or {}
        self.content = json.dumps(self._body).encode()
        self.text = self.content.decode()

    def json(self):
        return self._body


class FakeSession:
    def __init__(self):
        self.headers, self.calls = {}, []

    def request(self, method, url, **kw):
        self.calls.append((method, url.replace("https://zenodo.org/api", "")))
        if url.endswith("/actions/newversion"):
            return FakeResp(body={"links": {"latest_draft": "https://zenodo.org/api/deposit/depositions/2"}})
        if method == "GET":
            return FakeResp(
                body={
                    "id": 2,
                    "files": [{"id": "old"}],
                    "links": {"bucket": "https://zenodo.org/api/files/b"},
                }
            )
        if method == "PUT" and url.endswith("/deposit/depositions/2"):
            md = kw["json"]["metadata"]
            assert md["version"] == "v2026.12" and md["license"] == "cc-by-4.0"
            return FakeResp(
                body={
                    "id": 2,
                    "links": {"html": "https://zenodo.org/deposit/2"},
                    "metadata": {"prereserve_doi": {"doi": "10.5281/zenodo.2"}},
                }
            )
        return FakeResp()


def test_new_version_draft(tmp_path):
    wh = W.write_warehouse(tmp_path / "wh.duckdb")
    corr = tmp_path / "c"
    corr.mkdir()
    out = build_release(
        wh, tmp_path / "out", "v2026.12", REPO, corrections_dir=corr, released="2026-12-01"
    ).out_dir
    s = FakeSession()
    res = Zenodo(token="t", session=s).archive(
        out, json.loads((REPO / "zenodo.json").read_text()), previous_id=1
    )
    assert res.doi == "10.5281/zenodo.2" and not res.published
    assert ("DELETE", "/deposit/depositions/2/files/old") in s.calls
    uploads = [u for m, u in s.calls if m == "PUT" and "/files/b/" in u]
    assert any(u.endswith("plans.parquet") for u in uploads) and any(
        u.endswith("manifest.json") for u in uploads
    )
    assert not any(u.endswith("/actions/publish") for _, u in s.calls)


def test_needs_token(monkeypatch):
    monkeypatch.delenv("ZENODO_TOKEN", raising=False)
    with pytest.raises(ZenodoError):
        Zenodo()


class DraftSession(FakeSession):
    def __init__(self, submitted):
        super().__init__()
        self.submitted = submitted

    def request(self, method, url, **kw):
        r = super().request(method, url, **kw)
        if method == "GET":
            r._body["submitted"] = self.submitted
        return r


def _release(tmp_path):
    wh = W.write_warehouse(tmp_path / "wh.duckdb")
    corr = tmp_path / "c"
    corr.mkdir()
    return build_release(
        wh, tmp_path / "out", "v2026.12", REPO, corrections_dir=corr, released="2026-12-01"
    ).out_dir


def test_refill_draft_keeps_the_record(tmp_path):
    s = DraftSession(submitted=False)
    md = json.loads((REPO / "zenodo.json").read_text())
    res = Zenodo(token="t", session=s).archive(_release(tmp_path), md, None, draft_id=2)
    assert res.deposition_id == 2 and res.doi == "10.5281/zenodo.2"
    assert s.calls[:2] == [("GET", "/deposit/depositions/2"), ("DELETE", "/deposit/depositions/2/files/old")]
    assert not any(m == "POST" for m, _ in s.calls)  # no new record, nothing published


def test_refill_refuses_a_published_record(tmp_path):
    s = DraftSession(submitted=True)
    with pytest.raises(ZenodoError, match="published already"):
        Zenodo(token="t", session=s).archive(_release(tmp_path), {}, None, draft_id=2)
    assert [m for m, _ in s.calls] == ["GET"]

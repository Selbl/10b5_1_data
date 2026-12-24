import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from tenb51.release import build_release
from tenb51.release.zenodo import Zenodo, ZenodoError, release_files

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


class _Server(BaseHTTPRequestHandler):
    """A stand-in for Zenodo's deposit API that keeps files and can drop a connection."""

    protocol_version = "HTTP/1.1"

    def _json(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _deposition(self):
        s = self.server
        files = [
            {"id": n, "filename": n, "checksum": hashlib.md5(b).hexdigest()} for n, b in s.stored.items()
        ]
        self._json(
            {
                "id": 7,
                "submitted": False,
                "files": files,
                "links": {"bucket": f"http://127.0.0.1:{s.server_port}/bucket", "html": "draft"},
                "metadata": {"prereserve_doi": {"doi": "10.5281/zenodo.7"}},
            }
        )

    def do_GET(self):
        self._deposition()

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self._deposition()

    def do_DELETE(self):
        self.server.log.append(("DELETE", self.path.rsplit("/", 1)[1]))
        self.server.stored.pop(self.path.rsplit("/", 1)[1])
        self._json({})

    def do_PUT(self):
        name, size = self.path.rsplit("/", 1)[1], int(self.headers["Content-Length"])
        if not self.path.startswith("/bucket"):
            self.rfile.read(size)
            return self._deposition()
        if name in self.server.drop:
            self.server.drop.remove(name)
            self.rfile.read(size // 2)
            self.close_connection = True
            self.connection.close()
            return None
        body = self.rfile.read(size)
        self.server.log.append(("PUT", name))
        if name in self.server.late:  # stored, but the gateway stops waiting for the answer
            self.server.late.remove(name)
            self.server.stored[name] = body
            return self._json({}, 504)
        if name in self.server.partial:
            self.server.partial.remove(name)
            self.server.stored[name] = body[: size // 2]
            return self._json({}, 504)
        self.server.stored[name] = body
        return self._json({"checksum": "md5:" + hashlib.md5(body).hexdigest()})

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    s = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    s.stored, s.log, s.drop, s.late, s.partial = {}, [], [], [], []
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def _client(server, **kw):
    session = requests.Session()
    session.trust_env = False
    z = Zenodo(token="t", session=session, **kw)
    z.base = f"http://127.0.0.1:{server.server_port}"
    return z


def test_upload_survives_a_drop_and_draft_sends_only_what_changed(tmp_path, server):
    out, md = _release(tmp_path), json.loads((REPO / "zenodo.json").read_text())
    names = {f.name for f in release_files(out)}
    lines, shown, waits = [], [], []
    server.drop = ["plans.parquet"]
    _client(server, log=lines.append, progress=shown.append, sleep=waits.append).archive(out, md, None)
    assert set(server.stored) == names and waits == [5]
    assert all(server.stored[n] == (out / n).read_bytes() for n in names)
    assert "--draft 7" in lines[0] and any("trying again" in line for line in lines)
    assert any("plans.parquet" in t and "(100%)" in t for t in shown)

    # One file changes and one that is not part of the release is on the draft.
    (out / "RELEASE_NOTES.md").write_text("new")
    server.stored["stray.txt"] = b"x"
    server.log.clear()
    _client(server).archive(out, md, None, draft_id=7)
    assert sorted(server.log) == [
        ("DELETE", "RELEASE_NOTES.md"),
        ("DELETE", "stray.txt"),
        ("PUT", "RELEASE_NOTES.md"),
    ]
    assert server.stored["RELEASE_NOTES.md"] == b"new" and set(server.stored) == names


def test_gives_up_with_a_clear_error(tmp_path, server):
    server.drop = ["plans.parquet"] * 10
    md = json.loads((REPO / "zenodo.json").read_text())
    with pytest.raises(ZenodoError, match=r"plans\.parquet: gave up after 6 attempts"):
        _client(server, sleep=lambda s: None).archive(_release(tmp_path), md, None)


def test_gateway_timeout_checks_what_arrived(tmp_path, server):
    out, md = _release(tmp_path), json.loads((REPO / "zenodo.json").read_text())
    server.late, server.partial = ["plan_trade_links.csv.gz"], ["insiders.parquet"]
    _client(server, sleep=lambda s: None).archive(out, md, None)
    assert server.log.count(("PUT", "plan_trade_links.csv.gz")) == 1  # it had arrived: not sent again
    assert ("DELETE", "insiders.parquet") in server.log
    assert all(server.stored[f.name] == f.read_bytes() for f in release_files(out))

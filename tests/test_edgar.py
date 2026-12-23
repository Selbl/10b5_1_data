import pytest

from tenb51.fetch.edgar import (
    EdgarClient,
    RateLimiter,
    UserAgentMissing,
    cache_path,
    document_url,
    insider_dataset_url,
    submissions_url,
    validate_user_agent,
)

UA = "Test Researcher test@example.edu"


class FakeResp:
    def __init__(self, status=200, content=b"ok", headers=None, text=""):
        self.status_code, self.content, self.headers, self.text = status, content, headers or {}, text

    def raise_for_status(self):
        raise RuntimeError(self.status_code)


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.calls = []

    def get(self, url, timeout=None):
        self.calls.append(url)
        return self.responses.pop(0)


def test_user_agent_required():
    with pytest.raises(UserAgentMissing):
        validate_user_agent(None)
    with pytest.raises(UserAgentMissing):
        validate_user_agent("python-requests")
    assert validate_user_agent(UA) == UA


def test_rate_limiter_spaces_calls():
    t = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        t[0] += s

    lim = RateLimiter(8, clock=lambda: t[0], sleep=sleep)
    for _ in range(9):
        lim.wait()
    assert t[0] == pytest.approx(1.0)  # 9 calls -> 8 intervals of 1/8 s
    with pytest.raises(ValueError):
        RateLimiter(11)


def test_cache_and_headers(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    sess = FakeSession([FakeResp(200, b"hello")])
    c = EdgarClient(UA, tmp_path, session=sess)
    assert sess.headers["User-Agent"] == UA
    url = "https://www.sec.gov/Archives/edgar/data/1/000000000124000001/a.htm"
    assert c.get_bytes(url) == b"hello"
    assert c.get_bytes(url) == b"hello"  # second call served from disk
    assert len(sess.calls) == 1
    assert cache_path(tmp_path, url).exists()


def test_retry_on_429_then_404(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    sess = FakeSession([FakeResp(429, headers={"Retry-After": "2"}), FakeResp(200, b"x"), FakeResp(404)])
    c = EdgarClient(UA, tmp_path, session=sess)
    assert c.get_bytes("https://www.sec.gov/a") == b"x"
    with pytest.raises(FileNotFoundError):
        c.get_bytes("https://www.sec.gov/b")


def test_offline_uses_cache_only(tmp_path):
    c = EdgarClient(None, tmp_path, offline=True)
    with pytest.raises(FileNotFoundError):
        c.get_bytes("https://www.sec.gov/missing")


def test_urls():
    assert submissions_url(320193) == "https://data.sec.gov/submissions/CIK0000320193.json"
    assert document_url(320193, "0000320193-24-000081", "aapl.htm").endswith(
        "/edgar/data/320193/000032019324000081/aapl.htm"
    )
    assert insider_dataset_url(2024, 2).endswith("/insider-transactions-data-sets/2024q2_form345.zip")


def test_find_insider_dataset_follows_a_moved_file(tmp_path, monkeypatch):
    import pytest

    from tenb51.fetch import edgar

    moved = "/files/elsewhere/2027q1_form345.zip"
    web = {
        edgar.INSIDER_DATASETS_PAGE: f'<a href="{moved}">2027 Q1</a>'.encode(),
        edgar.WWW + moved: b"zip",
    }

    def download(self, url):
        if url not in web:
            raise FileNotFoundError(url)
        return web[url]

    monkeypatch.setattr(edgar.EdgarClient, "_download", download)
    client = edgar.EdgarClient("Test test@example.com", tmp_path)
    assert edgar.find_insider_dataset(client, 2027, 1) == (b"zip", edgar.WWW + moved)
    with pytest.raises(FileNotFoundError):  # not listed: not out yet
        edgar.find_insider_dataset(client, 2027, 2)
    web[edgar.INSIDER_DATASETS_PAGE] = b"<html>We have moved</html>"
    with pytest.raises(RuntimeError):  # never taken for "not out yet"
        edgar.find_insider_dataset(client, 2027, 2)

"""Polite EDGAR HTTP client.

SEC fair-access rules: declare a User-Agent with a contact address and stay
under 10 requests per second. Every response is cached on disk by URL, so a
re-run downloads nothing it already has.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

log = logging.getLogger(__name__)

SEC_MAX_RPS = 10.0
WWW = "https://www.sec.gov"
DATA = "https://data.sec.gov"


class UserAgentMissing(RuntimeError):
    pass


class RateLimiter:
    """Simple spacing limiter: at most ``rps`` calls per second, thread safe."""

    def __init__(self, rps: float, clock=time.monotonic, sleep=time.sleep):
        if rps <= 0 or rps > SEC_MAX_RPS:
            raise ValueError(f"rps must be in (0, {SEC_MAX_RPS}]")
        self.interval = 1.0 / rps
        self._next = 0.0
        self._lock = threading.Lock()
        self._clock, self._sleep = clock, sleep

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            if now < self._next:
                self._sleep(self._next - now)
                now = self._next
            self._next = now + self.interval


def validate_user_agent(ua: str | None) -> str:
    if not ua or "@" not in ua or len(ua.split()) < 2:
        raise UserAgentMissing(
            "SEC requires a declared User-Agent with a contact email. "
            'Set TENB51_USER_AGENT, e.g. TENB51_USER_AGENT="Jane Doe jane@university.edu"'
        )
    return ua


def cache_path(cache_dir: Path, url: str) -> Path:
    """Map a URL to a readable path under the cache, keeping the EDGAR layout."""
    p = urlparse(url)
    path = p.path.lstrip("/") or "index"
    if p.query:
        path += "__" + hashlib.sha1(p.query.encode()).hexdigest()[:10]
    return cache_dir / p.netloc / path


class EdgarClient:
    def __init__(
        self,
        user_agent: str | None,
        cache_dir: str | Path,
        max_rps: float = 8.0,
        session: requests.Session | None = None,
        retries: int = 5,
        offline: bool = False,
    ):
        self.offline = offline
        self.user_agent = user_agent if offline else validate_user_agent(user_agent)
        self.cache_dir = Path(cache_dir)
        self.limiter = RateLimiter(max_rps)
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": self.user_agent or "", "Accept-Encoding": "gzip, deflate"})
        self.retries = retries

    def get_bytes(self, url: str, *, use_cache: bool = True, refresh: bool = False) -> bytes:
        path = cache_path(self.cache_dir, url)
        if use_cache and not refresh and path.exists():
            return path.read_bytes()
        if self.offline:
            raise FileNotFoundError(f"offline and not cached: {url} ({path})")
        body = self._download(url)
        if use_cache:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".part")
            tmp.write_bytes(body)
            tmp.replace(path)
        return body

    def get_text(self, url: str, **kw) -> str:
        raw = self.get_bytes(url, **kw)
        for enc in ("utf-8", "latin-1"):
            try:
                return raw.decode(enc)
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", "replace")

    def get_json(self, url: str, **kw) -> dict:
        return json.loads(self.get_bytes(url, **kw))

    def _download(self, url: str) -> bytes:
        delay = 1.0
        for attempt in range(1, self.retries + 1):
            self.limiter.wait()
            try:
                r = self.session.get(url, timeout=60)
            except requests.RequestException as e:
                log.warning("GET %s failed (%s), attempt %d", url, e, attempt)
            else:
                if r.status_code == 200:
                    return r.content
                if r.status_code == 404:
                    raise FileNotFoundError(url)
                if r.status_code == 403 and "Undeclared Automated Tool" in r.text:
                    raise UserAgentMissing("SEC rejected the User-Agent; set a real name and email.")
                if r.status_code not in (429, 500, 502, 503, 504):
                    r.raise_for_status()
                retry_after = r.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = max(delay, float(retry_after))
                log.warning("GET %s -> %s, backing off %.0fs", url, r.status_code, delay)
            time.sleep(delay)
            delay = min(delay * 2, 600)
        raise RuntimeError(f"giving up on {url} after {self.retries} attempts")


# ---------------------------------------------------------------- URL helpers


def accession_nodash(accession: str) -> str:
    return accession.replace("-", "")


def filing_dir_url(cik: int, accession: str) -> str:
    return f"{WWW}/Archives/edgar/data/{int(cik)}/{accession_nodash(accession)}"


def document_url(cik: int, accession: str, filename: str) -> str:
    return f"{filing_dir_url(cik, accession)}/{filename}"


def submissions_url(cik: int) -> str:
    return f"{DATA}/submissions/CIK{int(cik):010d}.json"


def master_index_url(year: int, quarter: int) -> str:
    return f"{WWW}/Archives/edgar/full-index/{year}/QTR{quarter}/master.idx"


def daily_master_index_url(day) -> str:
    q = (day.month - 1) // 3 + 1
    return f"{WWW}/Archives/edgar/daily-index/{day.year}/QTR{q}/master.{day:%Y%m%d}.idx"


INSIDER_DATASETS_PAGE = f"{WWW}/data-research/sec-markets-data/insider-transactions-data-sets"


def insider_dataset_url(year: int, quarter: int) -> str:
    """The SEC keeps the data sets from 2026q2 on in another folder than the older ones."""
    folder = "structureddata" if (year, quarter) < (2026, 2) else "datastandardsinnovation"
    return f"{WWW}/files/{folder}/data/insider-transactions-data-sets/{year}q{quarter}_form345.zip"


def find_insider_dataset(client: EdgarClient, year: int, quarter: int) -> tuple[bytes, str]:
    """The quarter's data set and its address. FileNotFoundError only if the SEC's page does not list it.

    A 404 at the usual address may mean that the SEC moved the file, not that it is not out yet.
    """
    url = insider_dataset_url(year, quarter)
    try:
        return client.get_bytes(url), url
    except FileNotFoundError:
        if client.offline:
            raise
    page = client.get_text(INSIDER_DATASETS_PAGE, use_cache=False)
    if "_form345.zip" not in page:
        raise RuntimeError(f"no data sets listed on {INSIDER_DATASETS_PAGE}: has the page moved?")
    link = re.search(rf'href="([^"]*/{year}q{quarter}_form345\.zip)"', page)
    if not link:
        raise FileNotFoundError(url)
    url = urljoin(WWW, link.group(1))
    if urlparse(url).hostname != urlparse(WWW).hostname:
        raise RuntimeError(f"unexpected address for {year}q{quarter}: {url}")
    return client.get_bytes(url), url


COMPANY_TICKERS_URL = f"{WWW}/files/company_tickers.json"

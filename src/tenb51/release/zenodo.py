"""Archive a built release on Zenodo, as a new version of one concept record.

Zenodo's GitHub integration archives only the repository source, not release
assets, so the data files are uploaded here through the Zenodo REST API.
Each release becomes a new version under one concept DOI (cite the concept
DOI for "the dataset", a version DOI for exact replication).

The record is left as a draft unless ``publish=True``: a published DOI cannot
be deleted, so review the draft on zenodo.org first.

Needs ``ZENODO_TOKEN`` (scopes deposit:write, deposit:actions) in the
environment. Use ``sandbox=True`` to try it on sandbox.zenodo.org.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import requests

from .build import EXTRACTION_FILES
from .public_schema import TABLES

UPLOAD = [
    "manifest.json",
    "datapackage.json",
    "DATA_DICTIONARY.md",
    "RELEASE_NOTES.md",
    "corrections_applied.csv",
    "LICENSE-DATA.md",
    "CITATION.cff",
]


ATTEMPTS = 6  # per request, with a growing wait in between
MB = 1_000_000


class ZenodoError(RuntimeError):
    pass


class _Reader(io.FileIO):
    """A file that reports how much of it has been read, for upload progress."""

    def __init__(self, path: Path, progress: Callable[[int], None]):
        super().__init__(path)
        self._progress, self._sent = progress, 0

    def read(self, size: int = -1) -> bytes:
        chunk = super().read(size)
        self._sent += len(chunk)
        self._progress(self._sent)
        return chunk


def md5(path: Path) -> str:
    with path.open("rb") as fh:
        return hashlib.file_digest(fh, "md5").hexdigest()


def _checksum(f: dict) -> str:
    """Zenodo's MD5 of a file: bare in a deposition, with an ``md5:`` prefix in an upload's answer."""
    return (f.get("checksum") or "").removeprefix("md5:")


class _Busy(ZenodoError):
    """A failure that may pass: worth trying again."""


@dataclass
class ZenodoDraft:
    deposition_id: int
    html_url: str
    doi: str | None
    concept_doi: str | None
    published: bool


def release_files(release_dir: Path) -> list[Path]:
    files = [release_dir / f"{n}{s}" for n in TABLES for s in (".parquet", ".csv.gz")]
    files += [release_dir / f"{n}.parquet" for n in EXTRACTION_FILES]
    files += [release_dir / f for f in UPLOAD]
    return [f for f in files if f.exists()]


def build_metadata(base: dict, manifest: dict) -> dict:
    """Zenodo metadata for one release: the repo's zenodo.json plus version details."""
    md = dict(base)
    md["version"] = manifest["version"]
    md["publication_date"] = manifest["released"]
    stats = manifest.get("stats", {})
    plans = stats.get("plans", {})
    extra = (
        f"<p>Release {manifest['version']} (schema {manifest['schema_version']}): "
        f"{plans.get('rows', 0):,} plan events, of which {plans.get('llm_rows', 0):,} were extracted by a "
        f"language model and {plans.get('needs_review', 0):,} are flagged for review.</p>"
    )
    md["description"] = md.get("description", "") + extra
    return md


class Zenodo:
    def __init__(
        self,
        token: str | None = None,
        sandbox: bool = False,
        session: requests.Session | None = None,
        log: Callable[[str], None] = lambda line: None,
        progress: Callable[[str], None] = lambda text: None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        """``log`` gets lines to keep; ``progress`` gets text that replaces the one before it."""
        token = token or os.environ.get("ZENODO_TOKEN")
        if not token:
            raise ZenodoError("set ZENODO_TOKEN (a Zenodo personal access token with deposit scopes)")
        self.base = "https://sandbox.zenodo.org/api" if sandbox else "https://zenodo.org/api"
        self.s = session or requests.Session()
        self.s.headers["Authorization"] = f"Bearer {token}"
        self.log, self.progress, self.sleep = log, progress, sleep

    def _req(self, method: str, url: str, **kw) -> dict:
        r = self.s.request(method, url if url.startswith("http") else self.base + url, timeout=600, **kw)
        if r.status_code == 429 or r.status_code >= 500:
            raise _Busy(f"{method} {url}: HTTP {r.status_code}: {r.text[:500]}")
        if r.status_code >= 400:
            raise ZenodoError(f"{method} {url}: HTTP {r.status_code}: {r.text[:500]}")
        return r.json() if r.content else {}

    def _retry(self, what: str, attempt: Callable[[], dict]) -> dict:
        """Run ``attempt`` again after a dropped connection or a busy server. Only for requests that
        can safely be repeated: never for one that creates or publishes a record."""
        for n in range(1, ATTEMPTS + 1):
            try:
                return attempt()
            except (
                requests.ConnectionError,
                requests.Timeout,
                requests.exceptions.ChunkedEncodingError,
                _Busy,
            ) as e:
                if n == ATTEMPTS:
                    raise ZenodoError(f"{what}: gave up after {ATTEMPTS} attempts ({e})") from e
                wait = 5 * 2 ** (n - 1)
                self.log(f"  {what}: connection problem, trying again in {wait} s ({n} of {ATTEMPTS - 1})")
                self.sleep(wait)
        raise AssertionError("unreachable")

    def draft_for(self, previous_id: int | None) -> dict:
        """A fresh draft: a new version of ``previous_id``, or a new record when None."""
        if previous_id is None:
            return self._req("POST", "/deposit/depositions", json={})
        nv = self._req("POST", f"/deposit/depositions/{previous_id}/actions/newversion")
        # A new version starts with the previous version's files; ``sync_files`` sorts them out.
        return self._retry("open draft", lambda: self._req("GET", nv["links"]["latest_draft"]))

    def reopen(self, draft_id: int) -> dict:
        """An unpublished draft, to be given new files. It keeps its reserved DOI."""
        draft = self._retry("open draft", lambda: self._req("GET", f"/deposit/depositions/{draft_id}"))
        if draft.get("submitted"):
            raise ZenodoError(f"{draft_id} is published already; use it as the previous version instead")
        return draft

    def sync_files(self, draft: dict, files: list[Path]) -> None:
        """Make the draft hold exactly ``files``. Files already there with the same MD5 are not sent again."""
        there = {f.get("filename"): f for f in draft.get("files", [])}
        sums = {p: md5(p) for p in files}
        same = {p for p in files if p.name in there and _checksum(there[p.name]) == sums[p]}
        keep = {p.name for p in same}
        for name, f in there.items():
            if name not in keep:
                self._delete(draft, f)
        todo = [p for p in files if p not in same]
        if same:
            self.log(f"{len(same)} file(s) are on the draft already and unchanged; not sent again.")
        self.log(f"Uploading {len(todo)} file(s), {sum(p.stat().st_size for p in todo) / MB:,.1f} MB.")
        for i, p in enumerate(todo, 1):
            self.upload(draft, p, sums[p], f"[{i}/{len(todo)}] {p.name}")

    def _delete(self, draft: dict, f: dict) -> None:
        def attempt() -> dict:
            try:
                return self._req("DELETE", f"/deposit/depositions/{draft['id']}/files/{f['id']}")
            except ZenodoError as e:
                if "HTTP 404" in str(e):  # an earlier attempt got through
                    return {}
                raise

        self._retry(f"remove {f.get('filename')}", attempt)

    def upload(self, draft: dict, path: Path, checksum: str, label: str) -> None:
        size = path.stat().st_size
        shown = -1

        def show(sent: int) -> None:
            nonlocal shown
            pct = 100 * sent // size if size else 100
            if pct != shown:
                shown = pct
                self.progress(f"{label}: {sent / MB:,.1f} of {size / MB:,.1f} MB ({pct}%)")

        tried = False

        def attempt() -> dict:
            nonlocal tried
            if tried:  # a gateway timeout can come after the file has arrived, whole or in part
                now = self._req("GET", f"/deposit/depositions/{draft['id']}")
                for f in now.get("files", []):
                    if f.get("filename") == path.name:
                        if _checksum(f) == checksum:
                            return f
                        self._delete(draft, f)
            tried = True
            with _Reader(path, show) as fh:
                got = self._req("PUT", f"{draft['links']['bucket']}/{path.name}", data=fh)
            if _checksum(got) not in ("", checksum):
                raise _Busy(f"{path.name} arrived damaged")
            return got

        self._retry(label, attempt)
        self.log(f"{label}: done ({size / MB:,.1f} MB)")

    def archive(
        self,
        release_dir: Path,
        base_metadata: dict,
        previous_id: int | None,
        publish: bool = False,
        draft_id: int | None = None,
    ) -> ZenodoDraft:
        if draft_id is not None and previous_id is not None:
            raise ZenodoError("give a draft to refill or a previous version, not both")
        manifest = json.loads((release_dir / "manifest.json").read_text())
        draft = self.reopen(draft_id) if draft_id is not None else self.draft_for(previous_id)
        self.log(f"Zenodo deposition {draft['id']}. If this stops, run it again with --draft {draft['id']}.")
        self.sync_files(draft, release_files(release_dir))
        dep = self._retry(
            "save details",
            lambda: self._req(
                "PUT",
                f"/deposit/depositions/{draft['id']}",
                json={"metadata": build_metadata(base_metadata, manifest)},
            ),
        )
        if publish:
            dep = self._req("POST", f"/deposit/depositions/{draft['id']}/actions/publish")
        md = dep.get("metadata", {})
        return ZenodoDraft(
            deposition_id=dep["id"],
            html_url=dep.get("links", {}).get("html", ""),
            doi=dep.get("doi") or md.get("prereserve_doi", {}).get("doi"),
            concept_doi=dep.get("conceptdoi"),
            published=bool(dep.get("submitted")),
        )

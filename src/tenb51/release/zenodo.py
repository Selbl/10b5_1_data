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

import json
import os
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


class ZenodoError(RuntimeError):
    pass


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
        self, token: str | None = None, sandbox: bool = False, session: requests.Session | None = None
    ):
        token = token or os.environ.get("ZENODO_TOKEN")
        if not token:
            raise ZenodoError("set ZENODO_TOKEN (a Zenodo personal access token with deposit scopes)")
        self.base = "https://sandbox.zenodo.org/api" if sandbox else "https://zenodo.org/api"
        self.s = session or requests.Session()
        self.s.headers["Authorization"] = f"Bearer {token}"

    def _req(self, method: str, url: str, **kw) -> dict:
        r = self.s.request(method, url if url.startswith("http") else self.base + url, timeout=600, **kw)
        if r.status_code >= 400:
            raise ZenodoError(f"{method} {url}: HTTP {r.status_code}: {r.text[:500]}")
        return r.json() if r.content else {}

    def draft_for(self, previous_id: int | None) -> dict:
        """A fresh draft: a new version of ``previous_id``, or a new record when None."""
        if previous_id is None:
            return self._req("POST", "/deposit/depositions", json={})
        nv = self._req("POST", f"/deposit/depositions/{previous_id}/actions/newversion")
        draft = self._req("GET", nv["links"]["latest_draft"])
        for f in draft.get("files", []):  # a new version starts with the previous version's files
            self._req("DELETE", f"/deposit/depositions/{draft['id']}/files/{f['id']}")
        return draft

    def reopen(self, draft_id: int) -> dict:
        """An unpublished draft, emptied of its files. It keeps its reserved DOI."""
        draft = self._req("GET", f"/deposit/depositions/{draft_id}")
        if draft.get("submitted"):
            raise ZenodoError(f"{draft_id} is published already; use it as the previous version instead")
        for f in draft.get("files", []):
            self._req("DELETE", f"/deposit/depositions/{draft_id}/files/{f['id']}")
        return draft

    def upload(self, draft: dict, path: Path) -> None:
        with path.open("rb") as fh:
            self._req("PUT", f"{draft['links']['bucket']}/{path.name}", data=fh)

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
        for f in release_files(release_dir):
            self.upload(draft, f)
        dep = self._req(
            "PUT",
            f"/deposit/depositions/{draft['id']}",
            json={"metadata": build_metadata(base_metadata, manifest)},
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

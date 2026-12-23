"""Copy a built release into the static site's data folder.

The site (``site/``) is plain HTML and JavaScript. It reads
``data/releases.json`` to find the latest version, then queries
``data/<version>/*.parquet`` in the browser with DuckDB-WASM, using HTTP range
requests, so only the row groups a query needs are downloaded.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .build import check_version
from .public_schema import TABLES

SITE_FILES = ("manifest.json", "datapackage.json", "RELEASE_NOTES.md", "DATA_DICTIONARY.md", "CITATION.cff")


def publish_to_site(
    release_dir: Path,
    site_dir: Path,
    *,
    doi: str | None = None,
    repo_url: str | None = None,
    keep_versions: int = 3,
) -> Path:
    release_dir, site_dir = Path(release_dir), Path(site_dir)
    manifest = json.loads((release_dir / "manifest.json").read_text())
    version = manifest["version"]
    check_version(version)

    data = site_dir / "data"
    dest = data / version
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    for name in (n for n, t in TABLES.items() if not t.optional):  # GitHub Pages is too small for the rest
        for suffix in (".parquet", ".csv.gz"):
            src = release_dir / f"{name}{suffix}"
            if src.exists():
                shutil.copy2(src, dest / src.name)
    for f in SITE_FILES:
        if (release_dir / f).exists():
            shutil.copy2(release_dir / f, dest / f)

    index_path = data / "releases.json"
    index = json.loads(index_path.read_text()) if index_path.exists() else {"releases": []}
    entries = [r for r in index["releases"] if r["version"] != version]
    entries.append(
        {
            "version": version,
            "released": manifest["released"],
            "schema_version": manifest["schema_version"],
            "doi": doi,
            "rows": {k: v["rows"] for k, v in manifest["tables"].items()},
            "stats": manifest.get("stats", {}),
        }
    )
    entries.sort(key=lambda r: _version_key(r["version"]), reverse=True)
    # Older versions stay on Zenodo and GitHub releases; the site keeps a few for comparison.
    for old in entries[keep_versions:]:
        shutil.rmtree(data / old["version"], ignore_errors=True)
    entries = entries[:keep_versions]
    index = {
        "latest": entries[0]["version"],
        "repo_url": repo_url or index.get("repo_url"),
        "releases": entries,
    }
    index_path.write_text(json.dumps(index, indent=2) + "\n")
    return dest


def _version_key(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.lstrip("v").split("."))

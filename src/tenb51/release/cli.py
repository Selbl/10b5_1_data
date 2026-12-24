"""``10b5 release`` commands."""

from __future__ import annotations

from pathlib import Path

import click

from .build import ReleaseError, build_release, default_version
from .dictionary import render_data_dictionary
from .site import publish_to_site


@click.group(help="Build versioned dataset releases and the browse site.")
def release() -> None:
    pass


@release.command("build")
@click.option(
    "--db",
    "database",
    type=click.Path(path_type=Path),
    default=Path("data/warehouse.duckdb"),
    show_default=True,
    help="Pipeline warehouse to release from.",
)
@click.option(
    "--out", "out_root", type=click.Path(path_type=Path), default=Path("dist/releases"), show_default=True
)
@click.option(
    "--version",
    "version",
    default=None,
    help="Release version, vYYYY.MM or vYYYY.MM.N (default: this month).",
)
@click.option(
    "--corrections",
    "corrections_dir",
    type=click.Path(path_type=Path),
    default=None,
    help="Corrections folder (default: data/corrections).",
)
@click.option(
    "--scoreboard",
    type=click.Path(path_type=Path),
    default=None,
    help="Markdown accuracy table from the validation stage, included in the release notes.",
)
@click.option("--released", default=None, help="Release date (YYYY-MM-DD); default today.")
@click.option(
    "--allow-errors", is_flag=True, help="Write the release even if validation fails (for inspection only)."
)
@click.option(
    "--eightk",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    multiple=True,
    help="Include Form 8-K plans from this folder of answers (pipeline/8k/results/<model>). Repeatable, "
    "best model first: a later folder adds only passages the earlier ones have not answered.",
)
@click.option(
    "--trusts",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    multiple=True,
    help="Include plans in the name of an insider's trust or company from this file "
    "(pipeline/trusts/<model>.jsonl.gz). Repeatable, best model first.",
)
@click.option(
    "--like",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="An earlier release folder. Tables that have not changed keep its files, so they need no new upload.",
)
def build_cmd(
    database, out_root, version, corrections_dir, scoreboard, released, allow_errors, eightk, trusts, like
):
    """Reconcile the warehouse and write a frozen release."""
    version = version or default_version()
    try:
        result = build_release(
            database,
            out_root,
            version,
            Path.cwd(),
            corrections_dir=corrections_dir,
            scoreboard=scoreboard,
            released=released,
            allow_errors=allow_errors,
            eightk=eightk,
            trusts=trusts,
            like=like,
        )
    except ReleaseError as e:
        raise click.ClickException(str(e)) from e
    click.echo(f"Release {result.version} written to {result.out_dir}")
    for name, n in result.row_counts.items():
        click.echo(f"  {name:<18} {n:>10,} rows")
    for p in result.problems:
        click.echo(f"  warning: {p}")


@release.command("site")
@click.argument("release_dir", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--site", "site_dir", type=click.Path(path_type=Path), default=Path("site"), show_default=True)
@click.option("--doi", default=None, help="Zenodo version DOI for this release, shown in the citation box.")
@click.option("--repo-url", default=None, help="Repository URL, for the corrections link.")
def site_cmd(release_dir, site_dir, doi, repo_url):
    """Copy a built release into the static site."""
    dest = publish_to_site(release_dir, site_dir, doi=doi, repo_url=repo_url)
    click.echo(f"Site data written to {dest}")


@release.command("dictionary")
@click.option(
    "--out", type=click.Path(path_type=Path), default=Path("docs/DATA_DICTIONARY.md"), show_default=True
)
def dictionary_cmd(out):
    """Regenerate the data dictionary in docs/."""
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_data_dictionary())
    click.echo(f"Wrote {out}")


@release.command("zenodo")
@click.argument("release_dir", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option(
    "--metadata", type=click.Path(exists=True, path_type=Path), default=Path("zenodo.json"), show_default=True
)
@click.option(
    "--previous",
    "previous_id",
    type=int,
    default=None,
    help="Deposition ID of the previous version (omit for the very first release).",
)
@click.option(
    "--draft",
    "draft_id",
    type=int,
    default=None,
    help="Deposition ID of an unpublished draft: send the files that changed, update its details and "
    "keep its reserved DOI. Also continues an upload that stopped.",
)
@click.option("--sandbox", is_flag=True, help="Use sandbox.zenodo.org.")
@click.option(
    "--publish",
    is_flag=True,
    help="Publish immediately. A published DOI cannot be deleted; default leaves a draft.",
)
def zenodo_cmd(release_dir, metadata, previous_id, draft_id, sandbox, publish):
    """Upload a built release to Zenodo as a new version (draft by default). Needs ZENODO_TOKEN."""
    import json
    import sys

    from .zenodo import Zenodo, ZenodoError

    live = sys.stdout.isatty()  # a line that rewrites itself makes a mess of a log file

    def log(line: str) -> None:
        click.echo(("\r\033[K" if live else "") + line)

    def progress(text: str) -> None:
        if live:
            click.echo("\r\033[K" + text, nl=False)

    try:
        res = Zenodo(sandbox=sandbox, log=log, progress=progress).archive(
            release_dir, json.loads(metadata.read_text()), previous_id, publish, draft_id
        )
    except ZenodoError as e:
        raise click.ClickException(str(e)) from e
    state = "published" if res.published else "draft (review and publish on Zenodo)"
    click.echo(f"Zenodo deposition {res.deposition_id}: {state}\n  {res.html_url}\n  DOI {res.doi}")

from __future__ import annotations

import csv
import gzip
import json
from datetime import date
from pathlib import Path

import duckdb
import pytest

from tenb51 import schema as S
from tenb51.release import build_release
from tenb51.release.build import ReleaseError, check_version
from tenb51.release.dictionary import render_data_dictionary
from tenb51.release.public_schema import TABLES
from tenb51.release.site import publish_to_site

from . import sample_warehouse as W

REPO = Path(__file__).resolve().parents[2]
CORR_HEADER = (
    "correction_id,status,table,key,field,old_value,new_value,reason,evidence_url,reported_by,issue\n"
)


@pytest.fixture
def warehouse(tmp_path):
    return W.write_warehouse(tmp_path / "warehouse.duckdb")


@pytest.fixture
def no_corrections(tmp_path):
    d = tmp_path / "corrections"
    d.mkdir()
    return d


def build(warehouse, tmp_path, corrections, version="v2026.12", **kw):
    return build_release(
        warehouse, tmp_path / "out", version, REPO, corrections_dir=corrections, released="2026-12-01", **kw
    )


def q(path: Path, sql: str):
    return duckdb.sql(sql.replace("{p}", f"'{path.as_posix()}'")).fetchall()


def plans_by(out: Path) -> dict[tuple, dict]:
    con = duckdb.connect()
    cur = con.execute(f"SELECT * FROM '{(out / 'plans.parquet').as_posix()}'")
    names = [d[0] for d in cur.description]
    rows = [dict(zip(names, r, strict=True)) for r in cur.fetchall()]
    return {(r["filing_accession"], r["insider_name"].split()[-1], r["action"]): r for r in rows}


# ------------------------------------------------------------------ outputs


def test_release_files_and_formats(warehouse, tmp_path, no_corrections):
    res = build(warehouse, tmp_path, no_corrections)
    out = res.out_dir
    for name in TABLES:
        assert (out / f"{name}.parquet").exists()
        assert (out / f"{name}.csv.gz").exists()
        pq_rows = q(out / f"{name}.parquet", "SELECT count(*) FROM {p}")[0][0]
        with gzip.open(out / f"{name}.csv.gz", "rt", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader)
            csv_rows = sum(1 for _ in reader)
        assert header == TABLES[name].column_names
        assert csv_rows == pq_rows == res.row_counts[name]
    for f in (
        "datapackage.json",
        "DATA_DICTIONARY.md",
        "RELEASE_NOTES.md",
        "manifest.json",
        "corrections_applied.csv",
        "LICENSE-DATA.md",
        "CITATION.cff",
    ):
        assert (out / f).exists(), f
    # 5 Alpha/Beta events, minus the superseded original 10-Q.
    assert res.row_counts["plans"] == 5
    assert res.row_counts["filings"] == 9  # 6 screened and the 3 Form 4s linked to a plan
    assert res.row_counts["trades"] == 4
    assert res.row_counts["other_trades"] == 1  # John's trade without the checkbox


def test_datapackage_matches_schema(warehouse, tmp_path, no_corrections):
    out = build(warehouse, tmp_path, no_corrections).out_dir
    dp = json.loads((out / "datapackage.json").read_text())
    assert dp["licenses"][0]["name"] == "CC-BY-4.0"
    assert dp["version"] == "2026.12"
    for res in dp["resources"]:
        assert [f["name"] for f in res["schema"]["fields"]] == TABLES[res["name"]].column_names
        assert res["hash"].startswith("sha256:")
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["tables"]["plans"]["rows"] == 5


def test_every_row_links_to_edgar(warehouse, tmp_path, no_corrections):
    out = build(warehouse, tmp_path, no_corrections).out_dir
    for name in ("filings", "plans", "trades"):
        bad = q(
            out / f"{name}.parquet",
            "SELECT count(*) FROM {p} WHERE source_url IS NULL OR source_url NOT LIKE 'https://www.sec.gov/Archives/edgar/data/%'",
        )
        assert bad[0][0] == 0, name
    derived = q(out / "filings.parquet", f"SELECT source_url FROM {{p}} WHERE accession = '{W.A_10K}'")[0][0]
    assert (
        derived
        == f"https://www.sec.gov/Archives/edgar/data/{W.ALPHA}/{W.A_10K.replace('-', '')}/{W.A_10K}-index.htm"
    )


def test_llm_rows_are_flagged(warehouse, tmp_path, no_corrections):
    out = build(warehouse, tmp_path, no_corrections).out_dir
    p = plans_by(out)
    term = p[(W.A_10K, "Doe", "terminate")]
    assert term["is_llm_extracted"] is True and term["extraction_method"] == "llm"
    assert term["llm_model"] == W.LLM["llm_model"] and term["llm_prompt_version"] == "p1"
    jane = p[(W.A_10Q, "Doe", "adopt")]
    assert jane["is_llm_extracted"] is False and jane["extraction_method"] == "xbrl"


def test_build_is_deterministic(warehouse, tmp_path, no_corrections):
    a = build(warehouse, tmp_path, no_corrections, "v2026.12")
    b = build(warehouse, tmp_path, no_corrections, "v2026.12.1")
    ma = json.loads((a.out_dir / "manifest.json").read_text())["tables"]
    mb = json.loads((b.out_dir / "manifest.json").read_text())["tables"]
    for name in TABLES:
        assert ma[name]["csv_gz"]["sha256"] == mb[name]["csv_gz"]["sha256"], name
        assert ma[name]["parquet"]["sha256"] == mb[name]["parquet"]["sha256"], name


# ------------------------------------------------------------------ reconciliation


def test_xbrl_and_llm_agree(warehouse, tmp_path, no_corrections):
    jane = plans_by(build(warehouse, tmp_path, no_corrections).out_dir)[(W.A_10Q, "Doe", "adopt")]
    assert jane["xbrl_llm_agree"] is True and jane["needs_review"] is False
    assert jane["insider_name"] == "Jane Q. Doe"  # XBRL value wins
    assert jane["direction"] == "sale" and jane["llm_filled_fields"] == "direction"
    assert jane["insider_cik"] == W.JANE_CIK and jane["insider_id"] == f"cik:{W.JANE_CIK}"


def test_disagreement_and_one_sided_finds_need_review(warehouse, tmp_path, no_corrections):
    p = plans_by(build(warehouse, tmp_path, no_corrections).out_dir)
    john = p[(W.A_10Q, "Smith", "adopt")]
    assert john["xbrl_llm_agree"] is False and john["needs_review"] is True
    assert str(john["action_date"]) == "2024-02-15"
    pat = p[(W.B_10Q_2, "Lee", "adopt")]  # tagged; LLM ran on the passage and found nothing
    assert pat["xbrl_llm_agree"] is False and pat["needs_review"] is True


def test_xbrl_only_without_llm_run_is_not_flagged(tmp_path, no_corrections):
    wh = W.write_warehouse(tmp_path / "wh.duckdb", with_runs=False)
    pat = plans_by(build(wh, tmp_path, no_corrections).out_dir)[(W.B_10Q_2, "Lee", "adopt")]
    assert pat["xbrl_llm_agree"] is None and pat["needs_review"] is False


def test_amendment_supersedes_original(warehouse, tmp_path, no_corrections):
    out = build(warehouse, tmp_path, no_corrections).out_dir
    p = plans_by(out)
    assert (W.B_10Q, "Roe", "adopt") not in p
    assert p[(W.B_10QA, "Roe", "adopt")]["aggregate_shares"] == 10000
    sup = q(out / "filings.parquet", f"SELECT superseded_by FROM {{p}} WHERE accession = '{W.B_10Q}'")[0][0]
    assert sup == W.B_10QA


def test_termination_shares_plan_id_with_adoption(warehouse, tmp_path, no_corrections):
    p = plans_by(build(warehouse, tmp_path, no_corrections).out_dir)
    adopt, term = p[(W.A_10Q, "Doe", "adopt")], p[(W.A_10K, "Doe", "terminate")]
    assert term["plan_id"] == adopt["plan_id"]
    assert str(term["adoption_date"]) == "2024-03-01"
    assert term["insider_id"] == adopt["insider_id"]


def test_trade_links(warehouse, tmp_path, no_corrections):
    out = build(warehouse, tmp_path, no_corrections).out_dir
    p = plans_by(out)
    links = {
        (r[0], r[1]): (r[2], r[3])
        for r in q(
            out / "plan_trade_links.parquet",
            "SELECT plan_id, trade_id, link_method, link_confidence FROM {p}",
        )
    }
    jane, john = p[(W.A_10Q, "Doe", "adopt")]["plan_id"], p[(W.A_10Q, "Smith", "adopt")]["plan_id"]
    assert links[(jane, "0001800001-24-000101:nd1")][0] == "checkbox_window"
    assert links[(jane, "0001800001-24-000102:nd1")] == ("footnote_date", 1.0)
    assert (jane, "0001800001-24-000103:nd1") not in links  # after termination
    assert links[(john, "0001800002-24-000201:nd1")][0] == "checkbox_window"
    assert len(links) == 3
    assert p[(W.A_10Q, "Doe", "adopt")]["n_trades_linked"] == 2


def test_form4_footnote_fills_trade_not_plans(tmp_path, no_corrections):
    """The LLM's reading of a Form 4 footnote dates the trade; it is not a plan event."""
    acc, sha = "0001800001-24-000104", "e" * 64
    trade = W.trades()[1].model_copy(
        update=dict(
            accession=acc,
            transaction_date=date(2024, 8, 12),
            filed_date=date(2024, 8, 14),
            footnote_plan_date=None,  # the regular expression found no date
            passage_sha256=None,
            llm_provider=None,
            llm_model=None,
            llm_quantization=None,
            llm_prompt_version=None,
        )
    )
    queued = S.QueueItem(
        accession=acc,
        cik=W.ALPHA,
        form="4",
        filed_date=date(2024, 8, 14),
        section="form4_footnote",
        passage_text="Reporting person: DOE JANE Q\nFootnote: sold under the plan adopted 3/1/24",
        passage_sha256=sha,
        footnote_id="F1",
    )
    record = S.PlanRecord(
        accession=acc,
        cik=W.ALPHA,
        insider_name="DOE JANE Q",
        action="adopt",
        arrangement_type="rule10b5_1",
        plan_date=date(2024, 3, 1),
        direction="sale",
        extraction_method="llm",
        passage_sha256=sha,
        **W.LLM,
    )
    wh = W.write_warehouse(
        tmp_path / "wh.duckdb", extra_records=[record], extra_trades=[trade], queue=[queued]
    )
    out = build(wh, tmp_path, no_corrections).out_dir
    assert not q(out / "plans.parquet", f"SELECT 1 FROM {{p}} WHERE filing_accession = '{acc}'")
    assert q(
        out / "trades.parquet",
        f"SELECT footnote_plan_adoption_date, llm_filled_fields, llm_model FROM {{p}} WHERE accession = '{acc}'",
    ) == [(date(2024, 3, 1), "footnote_plan_adoption_date", W.LLM["llm_model"])]
    jane = plans_by(out)[(W.A_10Q, "Doe", "adopt")]["plan_id"]
    assert q(
        out / "plan_trade_links.parquet",
        f"SELECT link_method FROM {{p}} WHERE plan_id = '{jane}' AND trade_id = '{acc}:nd1'",
    ) == [("footnote_date",)]


def test_insiders_table(warehouse, tmp_path, no_corrections):
    out = build(warehouse, tmp_path, no_corrections).out_dir
    rows = {
        r[0]: r for r in q(out / "insiders.parquet", "SELECT insider_id, n_plan_events, n_trades FROM {p}")
    }
    assert rows[f"cik:{W.JANE_CIK}"][1:] == (2, 3)
    assert f"name:{W.BETA}:alex roe" in rows


# ------------------------------------------------------------------ corrections


def write_corrections(d: Path, rows: list[str], additions: str | None = None) -> Path:
    (d / "corrections.csv").write_text(CORR_HEADER + "\n".join(rows) + "\n")
    if additions:
        (d / "additions").mkdir(exist_ok=True)
        (d / "additions" / "plans.csv").write_text(additions)
    return d


def test_corrections_are_applied_and_marked(warehouse, tmp_path):
    base = plans_by(
        build(warehouse, tmp_path, tmp_path, "v2026.11").out_dir
    )  # tmp_path has no corrections.csv
    john_id = base[(W.A_10Q, "Smith", "adopt")]["plan_event_id"]
    jane_id = base[(W.A_10Q, "Doe", "adopt")]["plan_event_id"]
    pat_id = base[(W.B_10Q_2, "Lee", "adopt")]["plan_event_id"]
    d = tmp_path / "corr"
    d.mkdir()
    write_corrections(
        d,
        [
            f"C0001,accepted,plans,{john_id},needs_review,true,false,Checked the filing,https://www.sec.gov/x,reviewer,12",
            f"C0002,accepted,plans,{jane_id},aggregate_shares,99,60000,Typo,,,13",  # stale: old value is 50000
            f"C0003,accepted,plans,{pat_id},__delete__,,,Not a 10b5-1 plan,,,14",
            f"C0004,pending,plans,{john_id},insider_title,,Lead Director,,,,15",
            "C0005,accepted,plans,0000000000-00-000000:01,insider_title,,X,,,,16",
        ],
        additions=(
            "plan_event_id,plan_id,issuer_cik,insider_id,insider_name,action,arrangement_type,action_date,"
            "filing_accession,filing_date,source_url\n"
            f"{W.A_10Q}:90,manual1,{W.ALPHA},name:{W.ALPHA}:sam poe,Sam Poe,adopt,rule10b5_1,2024-01-05,"
            f"{W.A_10Q},2024-05-02,https://www.sec.gov/Archives/edgar/data/{W.ALPHA}/000900000124000010/\n"
        ),
    )
    res = build(warehouse, tmp_path, d, "v2026.12")
    p = plans_by(res.out_dir)
    john = p[(W.A_10Q, "Smith", "adopt")]
    assert john["needs_review"] is False and john["corrected"] is True and john["correction_ids"] == "C0001"
    assert john["insider_title"] == "Director"  # pending correction not applied
    assert p[(W.A_10Q, "Doe", "adopt")]["aggregate_shares"] == 50000
    assert (W.B_10Q_2, "Lee", "adopt") not in p
    sam = p[(W.A_10Q, "Poe", "adopt")]
    assert (
        sam["extraction_method"] == "manual" and sam["corrected"] is True and sam["is_llm_extracted"] is False
    )
    m = json.loads((res.out_dir / "manifest.json").read_text())["corrections"]
    assert sorted(m["applied"]) == ["C0001", "C0003"]
    assert [s["correction_id"] for s in m["stale"]] == ["C0002"]
    assert m["missing_row"] == ["C0005"]
    assert m["additions"] == {"plans": 1}
    notes = (res.out_dir / "RELEASE_NOTES.md").read_text()
    assert "C0002 not applied" in notes


def test_bad_correction_rejected(warehouse, tmp_path):
    d = write_corrections(tmp_path, ["C1,accepted,plans,x:01,is_llm_extracted,,false,,,,"])
    with pytest.raises(ValueError, match="cannot be corrected"):
        build(warehouse, tmp_path, d)


# ------------------------------------------------------------------ guards


def test_release_is_immutable(warehouse, tmp_path, no_corrections):
    build(warehouse, tmp_path, no_corrections)
    with pytest.raises(ReleaseError, match="immutable"):
        build(warehouse, tmp_path, no_corrections)


@pytest.mark.parametrize("v", ["2026.12", "v2026.13", "v26.01", "v2026.1", "latest"])
def test_bad_versions(v):
    with pytest.raises(ReleaseError):
        check_version(v)


def test_validation_blocks_llm_row_without_model(tmp_path, no_corrections):
    bad = S.PlanRecord(
        accession=W.A_10K,
        cik=W.ALPHA,
        insider_name="Kim Ray",
        action="adopt",
        plan_date="2024-10-01",
        extraction_method="llm",
        llm_prompt_version="p1",
    )
    wh = W.write_warehouse(tmp_path / "wh.duckdb", extra_records=[bad])
    with pytest.raises(ReleaseError, match="without llm_model"):
        build(wh, tmp_path, no_corrections)
    assert not (tmp_path / "out" / "v2026.12").exists()


# ------------------------------------------------------------------ site and docs


def test_publish_to_site(warehouse, tmp_path, no_corrections):
    site = tmp_path / "site"
    for v in ("v2026.10", "v2026.11", "v2026.12", "v2027.01"):
        res = build(warehouse, tmp_path, no_corrections, v)
        publish_to_site(res.out_dir, site, doi=f"10.5281/zenodo.{v[-2:]}", keep_versions=3)
    index = json.loads((site / "data" / "releases.json").read_text())
    assert index["latest"] == "v2027.01"
    assert [r["version"] for r in index["releases"]] == ["v2027.01", "v2026.12", "v2026.11"]
    assert not (site / "data" / "v2026.10").exists()
    assert (site / "data" / "v2027.01" / "plans.parquet").exists()
    # the large optional file is linked from the site, not copied to it
    assert "other_trades" in index["releases"][0]["rows"]
    assert not list((site / "data").rglob("other_trades.*"))


def test_data_dictionary_in_docs_is_current():
    assert (REPO / "docs" / "DATA_DICTIONARY.md").read_text() == render_data_dictionary(), (
        "run `10b5 release dictionary` to regenerate docs/DATA_DICTIONARY.md"
    )


def test_release_ships_what_the_model_read_and_answered(warehouse, tmp_path, no_corrections):
    from tenb51.release.build import EXTRACTION_FILES
    from tenb51.release.zenodo import release_files

    out = build(warehouse, tmp_path, no_corrections).out_dir
    manifest = json.loads((out / "manifest.json").read_text())
    wh = duckdb.connect(str(warehouse), read_only=True)
    have = {r[0] for r in wh.execute("SELECT table_name FROM information_schema.tables").fetchall()}
    shipped = {n: t for n, t in EXTRACTION_FILES.items() if t in have}
    assert "extraction_records" in shipped and set(manifest["extraction"]) == set(shipped)
    for name, table in shipped.items():
        rows = q(out / f"{name}.parquet", "SELECT count(*) FROM {p}")[0][0]
        assert rows == wh.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        assert out / f"{name}.parquet" in release_files(out)
    # every model reading in the release can be traced to its passage by hash
    if "extraction_runs" in shipped:
        cols = [r[0] for r in q(out / "extraction_runs.parquet", "DESCRIBE SELECT * FROM {p}")]
        assert "passage_sha256" in cols and "llm_model" in cols

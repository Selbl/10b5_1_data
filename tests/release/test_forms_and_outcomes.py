"""8-K plans, plan-related filings, insider_companies and plan_outcome."""

from __future__ import annotations

import gzip
import json
from datetime import date

import duckdb
import pytest

from tenb51 import schema as S
from tenb51.eightk import EightKDocument
from tenb51.release import build_release
from tenb51.release.build import ReleaseError
from tenb51.release.eightk_source import screen

from . import sample_warehouse as W
from .test_release import REPO

K8, K8_REPEAT, K8_BUYBACK = "0009000001-24-000003", "0009000001-24-000004", "0009000001-24-000006"


def trade(acc, owner_cik, name, day, *, issuer=W.ALPHA, filed=None, **kw):
    base = W.trades()[0].model_dump() | dict(
        accession=acc,
        issuer_cik=issuer,
        owner_cik=owner_cik,
        owner_name=name,
        insider_id=S.make_insider_id(name, issuer, owner_cik),
        transaction_date=day,
        filed_date=filed or day,
        aff10b5one=None,
        source_url="https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/2024q1_form345.zip",
    )
    return S.Trade(**(base | kw))


def write_gz(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress("".join(r.model_dump_json() + "\n" for r in rows).encode()))


def write_eightk(root, plans):
    """``plans``: (accession, passage letter, filed, fields). Returns the results folder."""
    docs, queue, runs, records = [], [], [], []
    for acc, letter, filed, fields in plans:
        sha = letter * 64
        url = f"https://www.sec.gov/Archives/edgar/data/{W.ALPHA}/{acc.replace('-', '')}/{letter}.htm"
        common = dict(accession=acc, cik=W.ALPHA, source_url=url)
        docs.append(
            EightKDocument(**common, company_name="Alpha", form="8-K", filed_date=filed, document_type="8-K")
        )
        queue.append(
            S.QueueItem(
                **common, form="8-K", filed_date=filed, section="keyword_window", passage_text="x", passage_sha256=sha
            )
        )  # fmt: skip
        if fields is None:
            continue
        runs.append(
            S.ExtractionRun(
                accession=acc, passage_sha256=sha, status="ok", n_records=1, ran_at="2026-12-23T01:00:00Z", **W.LLM
            )
        )  # fmt: skip
        if fields:
            records.append(
                S.PlanRecord(
                    **common, action="adopt", extraction_method="llm", passage_sha256=sha, **W.LLM, **fields
                )
            )
    write_gz(root / "2024q1" / "documents.jsonl.gz", docs)
    write_gz(root / "2024q1" / "queue.jsonl.gz", queue)
    results = root / "results" / "ollama__qwen"
    write_gz(results / "llm_runs.jsonl.gz", runs)
    write_gz(results / "plan_records.jsonl.gz", records)
    return results


def build(tmp_path, eightk=None, **wh):
    (tmp_path / "corr").mkdir(exist_ok=True)
    db = W.write_warehouse(tmp_path / "wh.duckdb", **wh)
    return build_release(
        db, tmp_path / "out", "v2026.12", REPO, corrections_dir=tmp_path / "corr", released="2026-12-01", eightk=eightk
    )  # fmt: skip


def rows(res, table, where="TRUE"):
    cur = duckdb.connect().execute(f"SELECT * FROM '{res.out_dir / table}.parquet' WHERE {where}")
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def adoption(name, start, end, **kw):
    return S.PlanRecord(
        accession=W.A_10K, cik=W.ALPHA, insider_name=name, action="adopt", plan_date=start, plan_end_date=end,
        extraction_method="llm", passage_sha256="b" * 64, **W.LLM, **kw,
    )  # fmt: skip


# ------------------------------------------------------------------ 8-K


def test_eightk_plans_join_the_other_forms(tmp_path):
    results = write_eightk(
        tmp_path / "8k",
        [
            # Jane's plan, disclosed again in the tagged 10-Q
            (K8_REPEAT, "1", date(2024, 3, 4), dict(insider_name="Jane Doe", plan_date=date(2024, 3, 1))),
            # Ann's plan in the form, without its date, and in the press release with it
            (K8, "2", date(2024, 2, 5), dict(insider_name="Ann Ray", aggregate_shares=500)),
            (K8, "3", date(2024, 2, 5), dict(insider_name="Ann Ray", plan_date=date(2024, 2, 1))),
            (K8_BUYBACK, "4", date(2024, 3, 9), {}),  # read, no insider plan
            (K8_BUYBACK, "5", date(2024, 3, 9), None),  # not read yet
        ],
    )
    res = build(tmp_path, eightk=results)
    plans = rows(res, "plans")
    assert len(plans) == 6  # the 5 of the sample and Ann's
    ann = next(p for p in plans if p["insider_name"] == "Ann Ray")
    assert (ann["filing_form"], ann["filing_accession"], ann["action_date"]) == ("8-K", K8, date(2024, 2, 1))
    assert ann["issuer_name"] == "Alpha" and ann["source_url"].endswith("/3.htm")
    jane = next(p for p in plans if p["insider_cik"] == W.JANE_CIK and p["action"] == "adopt")
    assert jane["filing_accession"] == W.A_10Q and jane["extraction_method"] == "xbrl"
    assert jane["repeat_accessions"] == K8_REPEAT and jane["first_disclosed_date"] == date(2024, 3, 4)

    filings = {f["accession"]: f for f in rows(res, "filings", "form = '8-K'")}
    assert set(filings) == {K8, K8_REPEAT}  # not the buyback
    assert filings[K8]["n_plan_events"] == 1 and filings[K8_REPEAT]["n_plan_events"] == 0
    assert "1 Form 8-K passage(s) have no model answer yet" in res.problems
    assert len(rows(res, "extraction_passages", "form = '8-K'")) == 5


def test_two_dated_plans_of_one_8k_stay_apart(tmp_path):
    results = write_eightk(
        tmp_path / "8k",
        [
            (K8, "1", date(2024, 2, 5), dict(insider_name="Ann Ray")),
            (K8, "2", date(2024, 2, 5), dict(insider_name="Ann Ray", plan_date=date(2024, 2, 1))),
            (K8, "3", date(2024, 2, 5), dict(insider_name="Ann Ray", plan_date=date(2023, 11, 1))),
        ],
    )
    got = rows(build(tmp_path, eightk=results), "plans", "insider_name = 'Ann Ray'")
    assert {p["action_date"] for p in got} == {date(2024, 2, 1), date(2023, 11, 1)} and len(got) == 2


@pytest.mark.parametrize(
    "name, plan_date, quote, verdict",
    [
        ("Kurt Hall", None, "Kurt Hall intends to adopt a pre-arranged stock trading plan.", "planned"),
        (
            "Dean Taylor",
            "2008-06-09",
            "On June 9, 2008, Dean Taylor will enter into a trading plan.",
            "check",
        ),
        ("Al Bo", None, "Al Bo and Cy Dee have entered or plan to enter into a 10b5-1 plan.", "check"),
        ("James Boldt", None, "We repurchased shares under our 10b5-1 plan.", "buyback"),
        ("An Bao", None, "Mr. Bao adopted a share repurchase plan under Rule 10b5-1.", None),
        ("Paul Ricci", None, "The shares repurchased include those its Chief Executive Officer sold.", None),
        (
            "Al Bo",
            None,
            "Mr. Bo expects to exercise the Option and sell the shares via a Rule 10b5-1 plan.",
            "planned",
        ),
        ("Al Bo", None, "Mr. Bo plans to sell shares under a previously established trading plan.", None),
        ("Ann Ray", None, "Ann Ray adopted a plan. Sales will begin in May.", None),
        ("Bob Lee", None, "WHEREAS, the Seller desires to establish this Sales Plan to sell shares", None),
    ],
)
def test_screen_reads_the_quoted_sentence(name, plan_date, quote, verdict):
    assert screen({"action": "adopt", "insider_name": name, "plan_date": plan_date}, quote) == verdict


def test_plans_only_intended_are_marked(tmp_path):
    results = write_eightk(
        tmp_path / "8k",
        [
            (K8, "1", date(2024, 2, 5), dict(insider_name="Ann Ray")),
            (K8_BUYBACK, "2", date(2024, 3, 9), dict(insider_name="Kurt Hall")),
            (K8_BUYBACK, "7", date(2024, 3, 9), dict(insider_name="Kurt Hall")),
            (K8_BUYBACK, "6", date(2024, 3, 9), dict(insider_name="Bob Poe")),
            (K8_REPEAT, "3", date(2024, 3, 4), dict(insider_name="Dean Orr", plan_date=date(2024, 3, 4))),
        ],
    )
    quotes = [
        (K8, "1", "Ann Ray adopted a trading plan."),
        (K8_BUYBACK, "2", "Kurt Hall intends to adopt a trading plan."),
        (K8_BUYBACK, "7", "Under the plan Mr. Hall will sell 84% of the shares."),
        (K8_BUYBACK, "6", "We repurchased shares under our 10b5-1 plan."),
        (K8_REPEAT, "3", "On March 4, 2024 Dean Orr will enter into a trading plan."),
    ]
    details = [json.dumps({"accession": a, "passage_sha256": x * 64, "evidence": [q]}) for a, x, q in quotes]
    (results / "llm_extraction_details.jsonl.gz").write_bytes(gzip.compress("\n".join(details).encode()))
    res = build(tmp_path, eightk=results)
    got = {p["insider_name"]: p["needs_review"] for p in rows(res, "plans", "filing_form = '8-K'")}
    assert got == {"Ann Ray": False, "Kurt Hall": False, "Dean Orr": True}
    (kurt,) = rows(res, "plans", "intended_only")
    assert (kurt["insider_name"], kurt["plan_outcome"]) == ("Kurt Hall", "intended")
    assert kurt["notes"].startswith("The filing says the insider intends to adopt")
    assert len(rows(res, "extraction_records", "insider_name = 'Bob Poe'")) == 1
    assert (
        "1 more were left out as the company's own buyback. 1 event(s) are plans"
        in (res.out_dir / "RELEASE_NOTES.md").read_text()
    )


def test_missing_eightk_answers_block_the_release(tmp_path):
    with pytest.raises(ReleaseError, match="results"):
        build(tmp_path, eightk=tmp_path)
    assert not (tmp_path / "out" / "v2026.12").exists()


# ------------------------------------------------------------------ Form 4s


def test_only_plan_related_form4s_are_listed(tmp_path):
    footnote = trade(
        "0001800009-24-000001", 1800009, "POE SAM", date(2024, 5, 5),
        footnote_mentions_plan=True, footnote_plan_date=date(2022, 1, 5),
    )  # fmt: skip
    res = build(tmp_path, extra_trades=[footnote])
    got = {f["accession"]: f for f in rows(res, "filings", "form = '4'")}
    assert set(got) == {
        "0001800001-24-000101", "0001800001-24-000102", "0001800002-24-000201", footnote.accession,
    }  # fmt: skip
    f = got[footnote.accession]
    assert f["issuer_name"] == "Alpha Widgets Inc" and f["issuer_cik"] == W.ALPHA
    link = (
        f"https://www.sec.gov/Archives/edgar/data/{W.ALPHA}/000180000924000001/{footnote.accession}-index.htm"
    )
    assert f["source_url"] == link
    # the bulk rows' link is the SEC's zip; the release links the filing
    assert rows(res, "trades", f"accession = '{footnote.accession}'")[0]["source_url"] == link


# ------------------------------------------------------------------ insider_companies


def test_insider_companies_follow_a_move(tmp_path):
    moved = trade(
        "0001800001-25-000900", W.JANE_CIK, "DOE JANE Q", date(2025, 6, 1), issuer=W.BETA, filed=date(2025, 6, 3),
        is_officer=True, officer_title="Chief Executive Officer", issuer_ticker="BETA",
    )  # fmt: skip
    res = build(tmp_path, extra_trades=[moved])
    a, b = sorted(
        rows(res, "insider_companies", f"insider_id = 'cik:{W.JANE_CIK}'"), key=lambda r: r["issuer_cik"]
    )
    assert (a["issuer_cik"], a["title"], a["first_seen_date"], a["last_seen_date"]) == (
        W.ALPHA, "Chief Financial Officer", date(2024, 5, 2), date(2025, 2, 10),
    )  # fmt: skip
    assert (a["n_plan_events"], a["n_trades"]) == (2, 3)
    assert (b["issuer_name"], b["ticker"], b["title"], b["first_seen_date"]) == (
        "Beta Labs Corp", "BETA", "Chief Executive Officer", date(2025, 6, 3),
    )  # fmt: skip
    john = rows(res, "insider_companies", f"insider_id = 'cik:{W.JOHN_CIK}'")
    assert [r["title"] for r in john] == ["Director"]


# ------------------------------------------------------------------ plan_outcome


def test_plan_outcomes(tmp_path):
    start, end = date(2024, 2, 1), date(2024, 4, 30)
    people = {
        n: 1800100 + i for i, n in enumerate(["Al Sold", "Bo Bought", "Cy Quiet", "Di Open", "Ed Early"])
    }
    records = [
        adoption("Al Sold", start, end, direction="sale"),
        adoption("Bo Bought", start, end, direction="sale"),
        adoption("Cy Quiet", start, end),
        adoption("Di Open", start, date(2024, 12, 14)),
        adoption("Ed Early", date(2004, 1, 5), date(2005, 1, 5)),  # no Form 4s loaded then
        adoption("Flo Nomatch", start, end),
    ]
    # everyone is known from a Form 4 outside the plan; one filing a month covers the window
    trades = [
        trade(f"0001800100-24-0001{i:02d}", cik, n, date(2024, 1 + i, 15), transaction_code="A")
        for i, (n, cik) in enumerate(people.items())
    ]
    trades += [
        trade("0001800100-24-000201", people["Al Sold"], "Al Sold", date(2024, 3, 3)),
        trade(
            "0001800100-24-000202", people["Bo Bought"], "Bo Bought", date(2024, 3, 3), transaction_code="P"
        ),
    ]
    res = build(tmp_path, extra_records=records, extra_trades=trades)
    got = {p["insider_name"]: p["plan_outcome"] for p in rows(res, "plans", "action = 'adopt'")}
    assert got["Al Sold"] == "possible_trades"
    assert got["Bo Bought"] == "no_trades_seen"  # bought, under a plan to sell
    assert got["Cy Quiet"] == "no_trades_seen"
    assert got["Di Open"] == "still_open"  # the last Form 4 is of December 15: too soon to tell
    assert got["Ed Early"] == "unknown"
    assert got["Flo Nomatch"] == "unknown"
    assert got["John Smith"] == "traded"
    # Jane's plan traded and was then terminated: both of its rows say so
    jane = rows(res, "plans", f"insider_cik = {W.JANE_CIK}")
    assert [p["plan_outcome"] for p in jane] == ["terminated", "terminated"]
    assert max(p["n_trades_linked"] or 0 for p in jane) == 2


def test_a_month_without_form4s_is_not_no_trades(tmp_path):
    known = trade("0001800100-24-000101", 1800100, "Cy Quiet", date(2024, 1, 15), transaction_code="A")
    rec = adoption("Cy Quiet", date(2024, 2, 1), date(2024, 4, 30))
    res = build(tmp_path, extra_records=[rec], extra_trades=[known])  # nothing filed February to April
    assert rows(res, "plans", "insider_name = 'Cy Quiet'")[0]["plan_outcome"] == "unknown"


# ------------------------------------------------------------------ footnote_plans


def test_footnote_plans_add_up_one_security_and_direction(tmp_path):
    d = date(2022, 1, 5)

    def fn(n, day, **kw):
        kw = {"footnote_mentions_plan": True, "footnote_plan_date": d, "officer_title": "CEO", **kw}
        return trade(f"0001800009-24-{n:06d}", 1800009, "POE SAM", day, **kw)

    trades = [
        fn(1, date(2024, 5, 5), shares=100, security_title="Common Stock, par value $0.01 per share"),
        fn(2, date(2024, 6, 5), shares=50, security_title="COMMON STOCK"),
        fn(3, date(2024, 7, 5), shares=30, security_title="Class B Common Stock"),
        fn(4, date(2024, 8, 5), shares=7, transaction_code="P", officer_title="Chairman"),
        fn(5, date(2024, 4, 5), shares=999, transaction_code="M", table="deriv", security_title="Option"),
        fn(6, date(2024, 9, 5), shares=11, row_key="nd1:o1"),  # a joint filer's copy
        fn(7, date(2021, 9, 5), shares=11, footnote_plan_date=date(2022, 2, 2)),  # traded before adoption
    ]
    res = build(tmp_path, extra_trades=trades)
    first, odd = sorted(
        rows(res, "footnote_plans", "insider_cik = 1800009"), key=lambda r: r["adoption_date"]
    )
    assert (first["shares_sold"], first["n_sales"]) == (150, 2)
    assert (first["shares_purchased"], first["n_purchases"]) == (7, 1)
    assert first["other_securities"] == "Class B Common Stock" and first["n_trades"] == 5
    assert (first["first_trade_date"], first["last_trade_date"]) == (date(2024, 4, 5), date(2024, 8, 5))
    assert first["insider_title"] == "Chairman" and first["plan_id"] is None and not first["needs_review"]
    assert odd["needs_review"]
    assert not rows(res, "plans", "insider_cik = 1800009")
    # Jane's footnote gives the date of a plan the 10-Q disclosed
    (jane,) = rows(res, "footnote_plans", f"insider_cik = {W.JANE_CIK}")
    (plan,) = rows(res, "plans", f"insider_cik = {W.JANE_CIK} AND action = 'adopt'")
    assert jane["plan_id"] == plan["plan_id"] and jane["date_from_llm"]


def test_a_bare_surname_gets_the_full_name(tmp_path):
    results = write_eightk(
        tmp_path / "8k",
        [
            (K8, x, date(2024, 2, 5), dict(insider_name=n))
            for x, n in (("1", "Mr. Poe"), ("2", "Mr. Lee"), ("3", "Mr. Sam"))
        ],
    )
    owners = [
        trade(f"0001800009-24-{i:06d}", 1800009 + i, n, date(2024, 5, 5))
        for i, n in enumerate(["POE SAM R", "LEE ANN", "LEE BO"])
    ]
    res = build(tmp_path, eightk=results, extra_trades=owners)
    got = {p["insider_name"]: p for p in rows(res, "plans", "filing_form = '8-K'")}
    assert set(got) == {"Sam R. Poe", "Mr. Lee", "Mr. Sam"}  # two Lees; Sam is a first name
    assert got["Sam R. Poe"]["insider_cik"] == 1800009
    assert got["Sam R. Poe"]["notes"] == 'The filing names only "Mr. Poe".'


def test_a_relatives_plan_does_not_take_the_insiders_full_name(tmp_path):
    results = write_eightk(
        tmp_path / "8k",
        [(K8, "1", date(2024, 2, 5), dict(insider_name="Mr. Poe'", insider_title="Mr. Poe' spouse"))],
    )
    res = build(
        tmp_path,
        eightk=results,
        extra_trades=[trade("0001800009-24-000001", 1800010, "POE SAM R", date(2024, 5, 5))],
    )
    (p,) = rows(res, "plans", "filing_form = '8-K'")
    assert p["insider_name"] == "Mr. Poe'"


def test_a_second_model_adds_only_what_the_first_has_not_read(tmp_path):
    first = write_eightk(
        tmp_path / "8k",
        [
            (K8, "1", date(2024, 2, 5), dict(insider_name="Ann Ray")),
            (K8_REPEAT, "3", date(2024, 3, 4), dict(insider_name="Dean Orr", plan_date=date(2024, 3, 4))),
        ],
    )

    def lines(name):
        return gzip.decompress((first / name).read_bytes()).decode().splitlines()

    second = first.parent / "ollama__m"
    second.mkdir()
    for name in ("llm_runs.jsonl.gz", "plan_records.jsonl.gz"):  # the second model read both passages
        (second / name).write_bytes(
            gzip.compress(
                "\n".join(
                    x.replace("Ann Ray", "Not Ray").replace("Dean Orr", "Dee Orr") for x in lines(name)
                ).encode()
            )
        )  # and the first only one
        kept = [x for x in lines(name) if K8_REPEAT not in x]
        (first / name).write_bytes(gzip.compress("\n".join(kept).encode()))
    quote = {"accession": K8_REPEAT, "passage_sha256": "3" * 64}
    quote["evidence"] = ["On March 4, 2024 Dee Orr will enter into a trading plan."]
    (second / "llm_extraction_details.jsonl.gz").write_bytes(gzip.compress(json.dumps(quote).encode()))
    res = build(tmp_path, eightk=[first, second])
    got = {p["insider_name"]: p["needs_review"] for p in rows(res, "plans", "filing_form = '8-K'")}
    assert got == {"Ann Ray": False, "Dee Orr": True}  # the verdict stays with its row

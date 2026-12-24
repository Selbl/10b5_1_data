"""Reconcile warehouse rows into the public release tables.

Reads the pipeline warehouse (attached as ``wh``) and creates the public
tables in the connection's ``main`` schema, with the columns of
``public_schema``:

* ``plan_records`` from XBRL tags and from the LLM are matched within each
  filing. Matched pairs become one row (XBRL values win, the LLM fills gaps);
  mismatches and one-sided finds are flagged ``needs_review``.
* Amendments whose Item 408 disclosure restates the original supersede it.
* Insider names are matched to Form 4 reporting owners of the same issuer to
  get a CIK, so plans and trades share ``insider_id``.
* A plan disclosed again in later filings is kept once (``matching.collapse_repeats``).
  Names are matched fuzzily within the company; a repeat that is not certain is kept
  and marked with ``possible_repeat_of``.
* Plans the 8-K routine read (``eightk_source``) join the others before names and repeats are
  matched, so a plan announced in an 8-K and disclosed again in a 10-Q is one row.
* Terminations are matched to the insider's earlier adoption so both events
  share a ``plan_id``.
* Form 4 rows restated by a later 4/A get ``superseded_by`` and are not linked to plans.
* Form 4 footnotes read by the LLM are not plan events (``plans`` holds what
  companies disclose in 10-Ks, 10-Qs and 8-Ks); the adoption date the LLM read fills the trade's
  ``footnote_plan_adoption_date`` where the regular expression found none.
* Trades are linked to plans by footnote adoption dates or by the Rule 10b5-1
  checkbox and the plan's date window.
* ``filings`` holds every screened 10-K/10-Q, and the 8-Ks and Form 4s that report a plan or a
  trade under one.
* ``footnote_plans`` lists the plans that Form 4 footnotes date, with the trades reported under each.
* ``plan_outcome`` sums up what happened to each plan, from its termination and trades.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import duckdb

from tenb51.fetch.form4 import not_adoption_dates, plan_made_date
from tenb51.schema import make_insider_id, make_plan_id, normalize_name

from .context import (
    dates_in,
    ended_plan_dates,
    ended_plan_end,
    is_buyback,
    notes,
    plan_ran_out,
    read_context,
    says_when,
    type_marked_in_table,
)
from .corrections import DELETE, Correction, same_value
from .eightk_source import has_eightk
from .matching import (
    _SUFFIX,
    NEAR_DAYS,
    best_unique,
    clean_tagged_name,
    collapse_repeats,
    full_name,
    is_entity,
    is_group,
    is_relative,
    name_score,
    surname_only,
)
from .public_schema import DUCKDB_TYPES, REVIEW_REASONS, TABLES
from .trust_source import has_trusts

TEN_K_Q = "(form LIKE '10-K%' OR form LIKE '10-Q%')"
# Fields compared between XBRL and LLM readings of the same event.
COMPARED = ("plan_date", "plan_end_date", "aggregate_shares", "arrangement_type")
# Fields the LLM may fill on an XBRL row when the tags leave them empty.
FILLABLE = (
    "insider_title",
    "plan_end_date",
    "duration_text",
    "aggregate_shares",
    "direction",
    "arrangement_type",
)
# A field on which the tag and the text differ -> the reason given in review_reason
DIFFERS = {
    "aggregate_shares": "shares_differ",
    "plan_date": "dates_differ",
    "plan_end_date": "dates_differ",
    "arrangement_type": "type_differs",
}
CHECKBOX_LINK_SCORE = 0.8
# Plan dates in the footnotes of other rows of a Form 4 speak for a row without one, unless they are this close.
SAME_FORM_DAYS = 20
# Rule 10b5-1 as amended: no trade in the first 90 days of an officer's or director's plan
AMENDED = "2023-02-27"
COOLING_OFF_DAYS = 90
# A price this many times off what other Form 4s report within this many days is unusual
PRICE_FACTOR = 1.5
PRICE_DAYS = 10
PAR_VALUE = (
    r"""'[,(]?\s*(without |no |with |\$|usd|us\$|par )[^)]*par.*$|[,(]?\s*(\$|us\$|par )\s*[\d.].*$'"""
)
# An adoption date in the filing of the termination this close to a plan's is the same plan mistyped
TYPO_DAYS = 14
RULE_10B5_1 = dt.date(2000, 10, 23)  # in force from this day
REPORT_DAYS = 215  # a plan is reported in the next 10-Q or 10-K
# a plan adopted this shortly before a termination in the same filing usually replaces the plan ended
REPLACED_DAYS = 14
END_FROM_ADOPTION = "The scheduled end is from the plan's adoption, not from the filing of the termination."
# Grants and shares withheld for tax: the checkbox, and often a footnote, covers the whole Form 4
NOT_PLAN_TRADES = "('A', 'F')"
# Transactions the insider does not trade in: grants, returns to the company, tax withholding, inheritances and
# voting trusts. The checkbox covers the whole Form 4, so on these it is no sign of a plan by itself.
CHECKBOX_SAYS_NOTHING = "('A', 'D', 'F', 'W', 'Z')"
# How far a tagged share count is off when its scale was set wrong.
SCALES = (1_000, 1_000_000)
# A Form 4 is due two business days after the trade; with a weekend, four days.
FORM4_LAG_DAYS = 4


@dataclass
class ReconcileStats:
    matched: int = 0
    xbrl_only: int = 0
    llm_only: int = 0
    disagreements: int = 0
    superseded_filings: int = 0
    duplicate_events_dropped: int = 0
    possible_repeats: int = 0
    insiders_matched_to_cik: int = 0
    insider_name_variants_joined: int = 0
    terminations_matched: int = 0
    plans_that_ran_out: int = 0
    scheduled_ends_read: int = 0
    scheduled_ends_from_adoptions: int = 0
    footnote_records: int = 0
    footnote_dates_filled: int = 0
    footnote_dates_disagree: int = 0
    trades_superseded: int = 0
    eightk_plan_events: int = 0
    group_names_flagged: int = 0
    corrected_early: set[str] = field(default_factory=set)
    company_plans_dropped: int = 0
    footnote_dates_from_rule: int = 0
    eightk_set_aside: int = 0
    intended_only: int = 0
    surnames_completed: int = 0
    shares_rescaled: int = 0
    double_tags_folded: int = 0
    names_from_text: int = 0
    modifications_from_text: int = 0
    types_from_text: int = 0
    non_rule_plans_left_out: int = 0
    scheduled_ends_tagged_as_terminations: int = 0
    terminations_after_filing: int = 0
    empty_tags_dropped: int = 0
    trust_plans: int = 0
    footnote_dates_not_adoptions: int = 0
    announcement_dates_cleared: int = 0
    announcement_dates_confirmed: int = 0
    announced_dates: int = 0
    events_with_notes: int = 0
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- helpers


def _rows(con: duckdb.DuckDBPyConnection, sql: str, params: list | None = None) -> list[dict[str, Any]]:
    cur = con.execute(sql, params or [])
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r, strict=True)) for r in cur.fetchall()]


def _wh_tables(con: duckdb.DuckDBPyConnection) -> set[str]:
    return {
        r[0]
        for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_catalog = 'wh'"
        ).fetchall()
    }


def _wh_columns(con: duckdb.DuckDBPyConnection, table: str) -> set[str]:
    return {r[0] for r in con.execute(f'DESCRIBE wh."{table}"').fetchall()}


def _col(have: set[str], name: str, sql_type: str, alias: str | None = None) -> str:
    alias = alias or name
    if name in have:
        return f'TRY_CAST("{name}" AS {sql_type}) AS "{alias}"'
    return f'CAST(NULL AS {sql_type}) AS "{alias}"'


def _same_value(a, b) -> bool:
    if a is None or b is None:
        return True  # only compare when both sources give a value
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= 0.01 * max(abs(a), abs(b), 1)
    if a == "unknown" or b == "unknown":
        return True
    return a == b


# ---------------------------------------------------------------- plans


def _llm_ran(con, tables: set[str]) -> tuple[set[str], bool]:
    """Accessions whose passage was read by the LLM, and whether llm_runs exists."""
    if "llm_runs" in tables:
        return {
            r[0]
            for r in con.execute("SELECT DISTINCT accession FROM wh.llm_runs WHERE status = 'ok'").fetchall()
        }, True
    if "plan_records" in tables:
        return {
            r[0]
            for r in con.execute(
                "SELECT DISTINCT accession FROM wh.plan_records WHERE extraction_method = 'llm'"
            ).fetchall()
        }, False
    return set(), False


def _merge_pair(x: dict, lr: dict | None, llm_ran: bool, xbrl_present: bool) -> dict:
    """Combine an XBRL record and its LLM match (either may be None) into one event."""
    if x and lr:
        row = dict(x)
        filled = []
        for f in FILLABLE:
            if (row.get(f) in (None, "", "unknown")) and lr.get(f) not in (None, "", "unknown"):
                row[f] = lr[f]
                filled.append(f)
        agree = all(_same_value(x.get(f), lr.get(f)) for f in COMPARED)
        row["llm_filled_fields"] = ";".join(filled) or None
        for k in ("llm_provider", "llm_model", "llm_quantization", "llm_prompt_version"):
            row[k] = lr.get(k)
        row["extraction_method"] = "xbrl"
        row["xbrl_llm_agree"] = agree
        row["confidence"] = 1.0 if agree else min(x.get("confidence") or 1.0, lr.get("confidence") or 0.5)
        row["needs_review"] = bool(x.get("needs_review") or lr.get("needs_review") or not agree)
        row["why"] = [why for f, why in DIFFERS.items() if not _same_value(x.get(f), lr.get(f))]
        if lr.get("needs_review"):
            row["why"].append("reading_check")
        if "type_differs" in row["why"]:
            row["read_type"], row["read_passage"] = lr.get("arrangement_type"), lr.get("passage_sha256")
        return row
    if x:
        row = dict(x)
        row["llm_filled_fields"] = None
        row["xbrl_llm_agree"] = False if llm_ran else None
        row["needs_review"] = bool(x.get("needs_review") or llm_ran)
        row["why"] = ["not_in_text"] if llm_ran else []
        row["confidence"] = x.get("confidence") if x.get("confidence") is not None else 1.0
        return row
    row = dict(lr)
    row["llm_filled_fields"] = None
    row["xbrl_llm_agree"] = False if xbrl_present else None
    row["needs_review"] = bool(lr.get("needs_review") or xbrl_present)
    row["why"] = ["not_in_tags"] * xbrl_present + ["reading_check"] * bool(lr.get("needs_review"))
    return row


def _agreement(x: dict, lr: dict) -> tuple:
    def equal(f):
        return x.get(f) == lr.get(f) if f != "aggregate_shares" else _same_shares(x.get(f), lr.get(f))

    return (
        equal("plan_date"),
        equal("aggregate_shares") + equal("plan_end_date"),
        name_score(x["insider_name"], lr["insider_name"]),
    )


def _same_shares(a, b) -> bool:
    return a == b if a is None or b is None else _same_value(a, b)


def _is_scaled(tagged, text) -> bool:
    """The tag is the text's number times 1,000 or 1,000,000: a scale set wrong when tagging."""
    return bool(tagged and text and text >= 100 and any(abs(tagged - text * k) < 0.5 for k in SCALES))


def _same_person(x: dict, r: dict) -> bool:
    """The same insider, or the trust or company in whose name the insider's plan is."""
    return bool(
        name_score(r["insider_name"], x["insider_name"])
        or (r.get("held_by") and normalize_name(r["held_by"]) == normalize_name(x["insider_name"]))
        or _by_surname(x["insider_name"], r["insider_name"])
    )


def _spelling_of(a: str, b: str) -> bool:
    """One person written two ways: the same surname, and first names that start alike or are missing."""
    (*first_a, last_a), (*first_b, last_b) = (normalize_name(n).split() or [""] for n in (a, b))
    return last_a == last_b != "" and (not first_a or not first_b or first_a[0][:3] == first_b[0][:3])


def _by_surname(full: str, short: str) -> bool:
    """The text has only "Mr. Krauss" for the tag's "Seth Krauss"."""
    word = surname_only(short)
    return bool(word and word in normalize_name(full).split()[1:])


def _unscale(xbrl: list[dict], llm: list[dict], stats: ReconcileStats) -> list[dict]:
    """Replace a tagged share count 1,000 or 1,000,000 times the one read for that person and action."""
    out = []
    for x in xbrl:
        read = [
            r["aggregate_shares"]
            for r in llm
            if r["action"] in (x["action"], "modify") and _same_person(x, r) and r.get("aggregate_shares")
        ]
        s = x.get("aggregate_shares")
        if s and s not in read and (hit := next((v for v in read if _is_scaled(s, v)), None)):
            x = x | {"aggregate_shares": hit, "tagged_shares": s}
            stats.shares_rescaled += 1
        out.append(x)
    return out


def _fold_double_tags(xbrl: list[dict], llm: list[dict], stats: ReconcileStats) -> list[dict]:
    """One plan tagged both as a Rule 10b5-1 plan and as a non-Rule arrangement is one row, of the type read."""
    out: list[dict] = []
    for x in xbrl:
        twin = next(
            (
                o
                for o in out
                if o["action"] == x["action"]
                and {o["arrangement_type"], x["arrangement_type"]} == {"rule10b5_1", "non_rule10b5_1"}
                and o.get("plan_date") == x.get("plan_date")
                and o.get("aggregate_shares") == x.get("aggregate_shares")
                and _same_value(o.get("plan_end_date"), x.get("plan_end_date"))
                and name_score(o["insider_name"], x["insider_name"])
            ),
            None,
        )
        types = [
            r["arrangement_type"]
            for r in llm
            if r["action"] in (x["action"], "modify")
            and _same_person(x, r)
            and _same_value(r.get("plan_date"), x.get("plan_date"))
            and _same_value(r.get("aggregate_shares"), x.get("aggregate_shares"))
        ]
        if twin and len(types) == 1 and types[0] in ("rule10b5_1", "non_rule10b5_1"):
            keep, other = (twin, x) if twin["arrangement_type"] == types[0] else (x, twin)
            merged = {k: v if v is not None else other.get(k) for k, v in keep.items()}
            out[out.index(twin)] = merged
            stats.double_tags_folded += 1
        else:
            out.append(x)
    return out


def _match_filing(records: list[dict], llm_ran: bool, stats: ReconcileStats) -> list[dict]:
    xbrl = [r for r in records if r["extraction_method"] == "xbrl"]
    llm = [r for r in records if r["extraction_method"] == "llm"]
    other = [r for r in records if r["extraction_method"] not in ("xbrl", "llm")]
    xbrl = _fold_double_tags(_unscale(xbrl, llm, stats), llm, stats)
    out: list[dict] = []
    unused = list(llm)
    ends = [(r, r["plan_end_date"]) for r in llm if r.get("plan_end_date") and r["action"] != "terminate"]
    ended = [  # "terminations" on the day the text gives as the plan's scheduled end
        x
        for x in xbrl
        if x["action"] == "terminate"
        and x.get("plan_date")
        and any(end == x["plan_date"] and _same_person(x, r) for r, end in ends)
        and not any(
            r["action"] == "terminate" and r.get("plan_date") == x["plan_date"] and _same_person(x, r)
            for r in llm
        )
    ]
    stats.scheduled_ends_tagged_as_terminations += len(ended)
    xbrl = [x for x in xbrl if not any(x is e for e in ended)]
    pairs: dict[int, dict] = {}  # position in xbrl -> its reading
    for i, x in enumerate(xbrl):
        cands = [lr for lr in unused if lr["action"] == x["action"] and _same_person(x, lr)]
        # Someone with several plans: take the reading that agrees on date, then on shares and end date.
        lr = max(cands, key=lambda c: _agreement(x, c), default=None)
        if lr:
            unused.remove(lr)
            pairs[i] = lr
    # The tag names someone else, but date and shares are those of one plan in the text: the text has the name.
    renamed: set[int] = set()
    for i, x in enumerate(xbrl):
        if i in pairs or not x.get("plan_date") or not x.get("aggregate_shares"):
            continue
        cands = [
            lr
            for lr in unused
            if all(lr.get(f) == x.get(f) for f in ("action", "plan_date", "aggregate_shares"))
        ]
        if len(cands) == 1:
            pairs[i] = cands[0]
            unused.remove(cands[0])
            renamed.add(i)
            stats.names_from_text += 1
    # The tags have no flag for a modification, so a company tags one as an adoption, a termination or both.
    modified: dict[int, list[int]] = {}  # position in unused -> tags, at most one of each action
    taken: set[int] = set()
    for n, lr in enumerate(unused):
        if lr["action"] != "modify" or not lr.get("plan_date"):
            continue
        for action in ("adopt", "terminate"):
            fits = [
                i
                for i, x in enumerate(xbrl)
                if i not in pairs
                and i not in taken
                and x["action"] == action
                and x.get("plan_date") == lr["plan_date"]
                and _same_person(x, lr)
            ]
            if fits:
                best = max(fits, key=lambda i: (*_agreement(xbrl[i], lr), -i))
                modified.setdefault(n, []).append(best)
                taken.add(best)
    done: set[int] = set()
    for n, tags in modified.items():
        # the new terms are on the adoption, which comes first
        row = _merge_pair(xbrl[tags[0]] | {"action": "modify"}, unused[n], llm_ran, True)
        row["needs_review"] = True
        row["why"].append("modification_from_text")
        stats.modifications_from_text += len(tags)
        stats.matched += 1
        out.append(_text_name(row, xbrl[tags[0]], unused[n], False))
        done.update(tags)
    unused = [lr for n, lr in enumerate(unused) if not modified.get(n)]

    for i, x in enumerate(xbrl):
        if i in done:
            continue
        lr = pairs.get(i)
        if lr is None and not any(
            x.get(f) for f in ("plan_date", "plan_end_date", "aggregate_shares", "duration_text")
        ):
            full = [r for r in (*llm, *xbrl) if r is not x and r.get("plan_date") and _same_person(x, r)]
            if full:
                stats.empty_tags_dropped += 1
                continue
        if lr:
            stats.matched += 1
        else:
            stats.xbrl_only += 1
        row = _merge_pair(x, lr, llm_ran, True)
        if lr:
            row = _text_name(row, x, lr, i in renamed)
        if x.get("tagged_shares"):
            row["xbrl_llm_agree"], row["needs_review"] = False, True
            row["why"].append("shares_rescaled")
        if row["xbrl_llm_agree"] is False:
            stats.disagreements += 1
        out.append(row)
    for lr in unused:
        stats.llm_only += 1
        row = _merge_pair(None, lr, True, bool(xbrl))
        if row["xbrl_llm_agree"] is False:
            stats.disagreements += 1
        out.append(row)
    for x in ended:
        day = x["plan_date"]
        for row in out:
            if (
                row["action"] != "terminate"
                and row.get("plan_end_date") in (None, day)
                and _same_person(row, x)
            ):
                row["plan_end_date"] = row["end_tagged_as_termination"] = day
                break
    for r in other:
        r = dict(r)
        r.setdefault("llm_filled_fields", None)
        r.setdefault("xbrl_llm_agree", None)
        out.append(r)
    return out


def _text_name(row: dict, x: dict, lr: dict, renamed: bool) -> dict:
    """Put the insider named in the text on a row whose tag names someone else, or the insider's trust."""
    for k in ("held_by", "owner_cik"):
        row[k] = lr.get(k)
    if renamed:
        row["xbrl_llm_agree"], row["needs_review"] = False, True
        row["why"].append("name_from_text")
    if surname_only(lr["insider_name"]) and _spelling_of(lr["insider_name"], x["insider_name"]):
        return row
    if renamed or (lr.get("held_by") and not name_score(x["insider_name"], lr["insider_name"])):
        row["insider_name"], row["tagged_name"] = lr["insider_name"], x["insider_name"]
        row["insider_title"] = lr.get("insider_title") or row.get("insider_title")
    return row


def _owner_index(con, tables: set[str]) -> dict[int, list[tuple[int, str]]]:
    if "trades" not in tables:
        return {}
    idx: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for cik, owner_cik, owner_name in con.execute(
        "SELECT DISTINCT issuer_cik, owner_cik, owner_name FROM wh.trades WHERE owner_cik IS NOT NULL"
    ).fetchall():
        idx[int(cik)].append((int(owner_cik), owner_name))
    return idx


def _assign_insiders(
    events: list[dict], owners: dict[int, list[tuple[int, str]]], stats: ReconcileStats
) -> None:
    """Set ``insider_cik`` and ``insider_id`` on every event.

    Names are compared within one issuer: first with its Form 4 reporting owners, which gives a
    CIK, then with the other names its filings use, so "Bob Smith" and "Robert A. Smith" share an
    ID. A name that fits two people is not assigned to either.
    """
    by_issuer: dict[int, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for e in events:
        by_issuer[e["issuer_cik"]][e["insider_name"]].append(e)
    for cik, by_name in by_issuer.items():
        filers: dict[object, set[str]] = defaultdict(set)
        entities: dict[object, set[str]] = defaultdict(set)
        for owner_cik, owner_name in owners.get(cik, []):
            (entities if is_entity(owner_name) else filers)[owner_cik].add(owner_name)

        ids: dict[str, tuple[int | None, str]] = {}
        people: dict[object, set[str]] = defaultdict(set)  # insider_id -> names seen
        rest: list[tuple[str, bool]] = []
        for name in sorted(by_name):
            owner, ambiguous = best_unique(name, entities if is_entity(name) else filers, surname_first=True)
            if not owner and not ambiguous:  # the tag may spell the name as Form 4 does
                for tagged in sorted({e["tagged_name"] for e in by_name[name] if e.get("tagged_name")}):
                    if not owner and _spelling_of(tagged, name):
                        owner, ambiguous = best_unique(tagged, filers, surname_first=True)
            if owner:
                iid = make_insider_id(name, cik, owner)
                ids[name] = (owner, iid)
                people[iid].add(name)
            else:
                rest.append((name, ambiguous))
        # Fullest names first; bare surnames ("Mr. Houston") last, once everyone else is known.
        rest.sort(key=lambda r: (surname_only(r[0]) is not None, -len(normalize_name(r[0]).split()), r[0]))
        for name, ambiguous in rest:
            known, _ = (None, False) if ambiguous else best_unique(name, people)
            iid = known or make_insider_id(name, cik)
            owner = int(iid[4:]) if iid.startswith("cik:") else None
            if known and normalize_name(name) not in {normalize_name(n) for n in people[iid]}:
                stats.insider_name_variants_joined += 1
            ids[name] = (owner, iid)
            people[iid].add(name)
        _join_same_letters(ids)
        for name, evs in by_name.items():
            # "Mr. Paradis' spouse" is not Mr. Paradis: keep the reading's own words
            relative = any(is_relative(name, e.get("insider_title")) for e in evs)
            full = None if relative else _full_name(name, ids[name], people, filers)
            for e in evs:
                e["insider_cik"], e["insider_id"] = ids[name]
                if full:
                    e["insider_name"], e["named_only_as"] = full, name
                    stats.surnames_completed += 1
                stats.insiders_matched_to_cik += ids[name][0] is not None


def _join_same_letters(ids: dict[str, tuple[int | None, str]]) -> None:
    """One company's "Todd Du Chene" and "Todd DuChene" are one person: only spaces and hyphens differ."""

    def letters(name: str) -> tuple:  # Harrison, Jr. and Harrison, III are two people
        return "".join(normalize_name(name).split()), "".join(_SUFFIX.findall(name)).lower()

    known = defaultdict(set)
    for name, found in ids.items():
        known[letters(name)].add(found)
    for name in ids:
        same = known[letters(name)]
        with_cik = sorted(f for f in same if f[0])
        if len(with_cik) == 1:
            ids[name] = with_cik[0]
        elif not with_cik:
            ids[name] = min(same, key=lambda f: f[1])


def _full_name(name: str, found: tuple, people: dict, filers: dict) -> str | None:
    """The full name of an insider a filing calls only "Mr. Kimmel": from another filing, else from Form 4."""
    if not surname_only(name):
        return None
    owner, iid = found
    known = [n for n in people[iid] if len(normalize_name(n).split()) > 1]
    if known:
        return max(sorted(known), key=len)
    return next(
        filter(None, (full_name(name, n) for n in sorted(filers.get(owner, ()), key=len, reverse=True))), None
    )


def _supersessions(
    filings: list[dict], events_by_acc: dict[str, list], stats: ReconcileStats
) -> dict[str, str]:
    """Map original accession -> amendment accession that replaces its Item 408 disclosure."""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for f in filings:
        if f["period_of_report"] is None:
            continue
        base = f["form"].split("/")[0]
        groups[(f["cik"], f["period_of_report"], base)].append(f)
    out: dict[str, str] = {}
    for fs in groups.values():
        amends = [f for f in fs if f.get("is_amendment") or "/A" in f["form"]]
        # Only an amendment that restates Item 408 replaces the original; many 10-K/As only add Part III.
        restating = [a for a in amends if events_by_acc.get(a["accession"]) or a.get("has_item408_passage")]
        if not restating:
            continue
        latest = max(restating, key=lambda f: (f["filed_date"], f["accession"]))
        for f in fs:
            if f["accession"] != latest["accession"] and f["filed_date"] <= latest["filed_date"]:
                out[f["accession"]] = latest["accession"]
    stats.superseded_filings = len(out)
    return out


def _footnote_passages(con, tables: set[str]) -> set[tuple[str, str]]:
    """(accession, passage_sha256) of every queued Form 4 footnote."""
    if "llm_queue" not in tables:
        return set()
    rows = con.execute(
        "SELECT accession, passage_sha256 FROM wh.llm_queue WHERE section = 'form4_footnote'"
    ).fetchall()
    return {(a, h) for a, h in rows}


# One row per 8-K: the form and its press releases are separate documents.
EIGHTK_FILINGS = """
    SELECT accession, min(cik) AS cik, min(company_name) AS company_name, min(ticker) AS ticker,
           min(form) AS form, min(filed_date) AS filed_date
    FROM eightk_documents GROUP BY accession"""


def build_plans(
    con, tables: set[str], stats: ReconcileStats, corrections: list[Correction] = ()
) -> tuple[list[dict], list[dict]]:
    """Return (plan events, filings) as dicts in public-schema shape."""
    fcols = _wh_columns(con, "filings") if "filings" in tables else set()
    filings = (
        _rows(
            con,
            f"""
        SELECT accession, CAST(cik AS BIGINT) cik, {_col(fcols, "company_name", "VARCHAR")},
               {_col(fcols, "ticker", "VARCHAR")}, form, CAST(filed_date AS DATE) filed_date,
               {_col(fcols, "period_of_report", "DATE")}, {_col(fcols, "is_amendment", "BOOLEAN")},
               {_col(fcols, "is_inline_xbrl", "BOOLEAN")}, {_col(fcols, "has_ecd_408_tags", "BOOLEAN")},
               {_col(fcols, "has_item408_passage", "BOOLEAN")}, {_col(fcols, "source_url", "VARCHAR")}
        FROM wh.filings WHERE {TEN_K_Q}""",
        )
        if "filings" in tables
        else []
    )
    fby = {f["accession"]: f for f in filings}

    records = _rows(con, "SELECT * FROM wh.plan_records") if "plan_records" in tables else []
    for r in records:
        if r["extraction_method"] == "xbrl" and r.get("insider_name"):
            r["insider_name"] = clean_tagged_name(r["insider_name"])
    if not records and "plans" in tables:
        # A warehouse that already holds reconciled plans (for example a hand-built sample).
        records = _rows(con, "SELECT * FROM wh.plans")
        stats.notes.append("plan_records was empty; used wh.plans as already reconciled")
    footnotes = _footnote_passages(con, tables)
    if footnotes:
        n = len(records)
        records = [r for r in records if (r["accession"], r.get("passage_sha256")) not in footnotes]
        stats.footnote_records = n - len(records)
    if has_eightk(con):
        eightk = _rows(con, "SELECT * FROM eightk_plan_records")
        records += eightk
        stats.eightk_plan_events = len(eightk)
        stats.eightk_set_aside = _rows(con, "SELECT count(*) n FROM eightk_records")[0]["n"] - len(eightk)
        for f in _rows(con, EIGHTK_FILINGS):
            fby[f["accession"]] = f
    if has_trusts(con):
        trusts = _rows(con, "SELECT * FROM trust_records WHERE section <> 'form4_footnote'")
        trusts = [r for r in trusts if r["accession"] in fby]
        records += trusts
        stats.trust_plans = len(trusts)
    ran, has_runs = _llm_ran(con, tables)
    if not has_runs:
        stats.notes.append("no llm_runs table; treated any LLM record in a filing as 'LLM ran'")

    by_acc: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        by_acc[r["accession"]].append(r)
    events_by_acc = {acc: _match_filing(rs, acc in ran, stats) for acc, rs in by_acc.items()}

    superseded = _supersessions(filings, events_by_acc, stats)
    for f in filings:
        f["superseded_by"] = superseded.get(f["accession"])

    owners = _owner_index(con, tables)
    events: list[dict] = []
    for acc, rs in events_by_acc.items():
        if acc in superseded:
            continue
        f = fby.get(acc, {})
        rs.sort(
            key=lambda r: (
                normalize_name(r["insider_name"]),
                r["action"],
                str(r.get("plan_date") or ""),
                str(r.get("plan_end_date") or ""),
                r.get("aggregate_shares") or 0,
            )
        )
        for seq, r in enumerate(rs, 1):
            cik = int(r["cik"])
            e = {
                "plan_event_id": f"{acc}:{seq:02d}",
                "issuer_cik": cik,
                "issuer_name": f.get("company_name"),
                "ticker": f.get("ticker"),
                "insider_name": r["insider_name"],
                "insider_title": r.get("insider_title"),
                "action": r["action"],
                "intended_only": bool(r.get("intended_only")),
                "is_buyback": None,  # not known: no passage
                "why": list(r.get("why") or ["reading_check"]),
                **{
                    k: r.get(k)
                    for k in (
                        "held_by",
                        "owner_cik",
                        "tagged_name",
                        "tagged_shares",
                        "end_tagged_as_termination",
                        "read_type",
                        "read_passage",
                    )
                },
                "arrangement_type": r.get("arrangement_type") or "unknown",
                "action_date": r.get("plan_date"),
                "plan_end_date": r.get("plan_end_date"),
                "duration_text": r.get("duration_text"),
                "direction": r.get("direction") or "unknown",
                "aggregate_shares": r.get("aggregate_shares"),
                "filing_accession": acc,
                "filing_form": f.get("form"),
                "filing_date": f.get("filed_date"),
                "period_of_report": f.get("period_of_report"),
                "xbrl_llm_agree": r.get("xbrl_llm_agree"),
                "source_url": r.get("source_url") or f.get("source_url"),
                **{
                    k: r.get(k)
                    for k in (
                        "extraction_method",
                        "llm_filled_fields",
                        "passage_sha256",
                        "llm_provider",
                        "llm_model",
                        "llm_quantization",
                        "llm_prompt_version",
                        "confidence",
                        "needs_review",
                    )
                },
            }
            if (
                e["action"] == "terminate"
                and e["extraction_method"] == "xbrl"
                and e["action_date"]
                and e["filing_date"]
                and e["action_date"] > e["filing_date"]
            ):
                e["termination_after_filing"] = e["needs_review"] = True
                e["why"].append("termination_after_filing")
                stats.terminations_after_filing += 1
            if is_group(e["insider_name"]):
                # a group or an unnamed role, not one insider: kept, but flagged
                e["needs_review"] = True
                e["why"].append("not_one_person")
                stats.group_names_flagged += 1
            if e["filing_date"] is None:
                stats.notes.append(f"{acc}: plan records with no matching filing row")
            events.append(e)

    _read_contexts(con, tables, events, stats)
    _fix_scale_from_text(con, tables, events, stats)
    _settle_types(con, tables, events, stats)
    _assign_insiders(events, owners, stats)
    for e in events:
        if e.get("owner_cik"):  # a trust's plan: the insider is known from Form 4
            e["insider_cik"] = e["owner_cik"]
            e["insider_id"] = make_insider_id(e["insider_name"], e["issuer_cik"], e["owner_cik"])
    _confirm_from_footnotes(con, tables, events, stats)
    kept = [e for e in events if not _is_company(e)]
    stats.company_plans_dropped = len(events) - len(kept)
    events = kept
    unsure, checks = _unsure_8ks(con), _failed_checks(con, tables)
    events, stats.duplicate_events_dropped = collapse_repeats(events)
    stats.corrected_early = _correct_plans(events, corrections)
    stats.non_rule_plans_left_out = _leave_out_non_rule(events)
    for e in events:
        e["notes"] = notes(e)
        e["review_reason"] = _review_reason(e, unsure, checks)
    stats.intended_only = sum(e["intended_only"] for e in events)
    stats.announced_dates = sum(e["announced_date"] is not None for e in events)
    stats.events_with_notes = sum(e["notes"] is not None for e in events)
    stats.possible_repeats = sum(e["possible_repeat_of"] is not None for e in events)
    _read_ended_plans(con, tables, events)
    _settle_plans_that_ran_out(events, stats)
    _assign_plan_ids(events, stats)
    _drop_plans_that_ended_on_time(events, stats)
    _set_scheduled_ends(events, stats)
    return events, filings


def _read_contexts(con, tables: set[str], events: list[dict], stats: ReconcileStats) -> None:
    """Set the context fields (announcement date and the like) from the passage each event was read from.

    Where a model gave the announcement date as the plan's date and the passage does not say the
    plan was adopted that day, ``action_date`` is emptied.
    """
    by_passage: dict[tuple, list[dict]] = defaultdict(list)
    for e in events:
        if e.get("passage_sha256"):
            by_passage[(e["filing_accession"], e["passage_sha256"])].append(e)
    queues = (["wh.llm_queue"] if "llm_queue" in tables else []) + (
        ["eightk_queue"] if has_eightk(con) else []
    )
    if not by_passage or not queues:
        return
    con.execute("CREATE TEMP TABLE context_keys (accession VARCHAR, passage_sha256 VARCHAR)")
    con.execute(
        "INSERT INTO context_keys SELECT unnest(?::VARCHAR[]), unnest(?::VARCHAR[])",
        [[k[0] for k in by_passage], [k[1] for k in by_passage]],
    )
    for queue in queues:
        cur = con.execute(f"""
            SELECT DISTINCT accession, passage_sha256, passage_text
            FROM {queue} SEMI JOIN context_keys USING (accession, passage_sha256)""")
        for acc, sha, text in cur.fetchall():
            here = by_passage[(acc, sha)]
            names = [e["insider_name"] for e in here]
            for e in here:
                e["is_buyback"] = is_buyback(text)
            for e in here:
                args = dict(filed=e["filing_date"], others=names)
                day = e["action_date"]
                context = read_context(text, e["insider_name"], e["action"], action_date=day, **args)
                if (
                    day
                    and context.announced_date == day
                    and e["extraction_method"] == "llm"
                    and not says_when(text, e["action"], day)
                ):
                    e["action_date"] = None
                    e["cleared_date"] = day
                    stats.announcement_dates_cleared += 1
                    context = read_context(text, e["insider_name"], e["action"], **args)
                e.update(vars(context))
    con.execute("DROP TABLE context_keys")


def _settle_types(con, tables: set[str], events: list[dict], stats: ReconcileStats) -> None:
    """Take the type from the text where a tag and the reading paired with it disagree.

    A table with a column for each type settles it by the column that is marked. Otherwise a reading that says
    Rule 10b5-1 goes before a tag that says non-Rule, the common mistake in tagging; the row stays flagged.
    """
    both = {"rule10b5_1", "non_rule10b5_1"}
    odd = [e for e in events if {e["arrangement_type"], e.get("read_type")} == both]
    tagged = defaultdict(list)
    for e in events:
        tagged[e["filing_accession"]].append(e)
    texts = {}
    if odd and "llm_queue" in tables:
        texts = {
            (acc, sha): text
            for acc, sha, text in con.execute(
                "SELECT DISTINCT accession, passage_sha256, passage_text FROM wh.llm_queue "
                "WHERE accession IN (SELECT unnest(?::VARCHAR[]))",
                [sorted({e["filing_accession"] for e in odd})],
            ).fetchall()
        }
    for e in odd:
        text = texts.get((e["filing_accession"], e["read_passage"])) or ""
        marked = type_marked_in_table(text, e["insider_name"], e["action"], e["action_date"])
        settled = marked or ("rule10b5_1" if e["read_type"] == "rule10b5_1" else e["arrangement_type"])
        # a plan tagged once as each type already has its row
        twin = settled == "rule10b5_1" and any(
            o is not e
            and o["extraction_method"] == "xbrl"
            and all(o[k] == e[k] for k in ("insider_name", "action", "action_date"))
            and (o["aggregate_shares"], o["arrangement_type"]) == (e["aggregate_shares"], settled)
            for o in tagged[e["filing_accession"]]
        )
        if settled != e["arrangement_type"] and not twin:
            e["tagged_type"], e["arrangement_type"] = e["arrangement_type"], settled
            stats.types_from_text += 1


def _leave_out_non_rule(events: list[dict]) -> int:
    """Drop the arrangements that are not under Rule 10b5-1, once tags, text and corrections have settled the type.

    They go before plans get their IDs and trades are linked, so nothing in the release points to one. Rows of
    unknown type stay. The readings are still in the extraction files.
    """
    out = {e["plan_event_id"] for e in events if e["arrangement_type"] == "non_rule10b5_1"}
    events[:] = [e for e in events if e["plan_event_id"] not in out]
    for e in events:
        if e["possible_repeat_of"] in out:
            e["possible_repeat_of"] = None
    return len(out)


def _fix_scale_from_text(con, tables: set[str], events: list[dict], stats: ReconcileStats) -> None:
    """Undo a wrong scale on a tagged share count that no reading was paired with.

    Only when the passage does not have the tagged number, has it divided by 1,000 or 1,000,000,
    and writes no amount in words ("1.5 million"), or the tag is above a billion shares.
    """
    odd: dict[str, list[dict]] = defaultdict(list)
    for e in events:
        s = e["aggregate_shares"]
        if e["extraction_method"] == "xbrl" and s and s >= 1e5 and s % 1000 == 0 and not e["tagged_shares"]:
            odd[e["filing_accession"]].append(e)
    if not odd or "llm_queue" not in tables:
        return
    rows = con.execute(
        "SELECT accession, string_agg(passage_text, chr(10) ORDER BY passage_text) FROM wh.llm_queue "
        "WHERE section <> 'form4_footnote' AND accession IN (SELECT unnest(?::VARCHAR[])) GROUP BY 1",
        [list(odd)],
    ).fetchall()

    def states(text: str, n: float) -> bool:
        n = int(n)
        return bool(re.search(rf"(?<![\d,.])(?:{n:,}|{n})(?![\d]|,\d|\.\d)", text))

    for acc, text in rows:
        for e in odd[acc]:
            s = e["aggregate_shares"]
            if states(text, s) or (s < 1e9 and re.search(r"million|thousand", text, re.I)):
                continue
            hit = next((s / k for k in SCALES if s % k == 0 and s / k >= 100 and states(text, s / k)), None)
            if hit:
                e["aggregate_shares"], e["tagged_shares"] = hit, s
                e["xbrl_llm_agree"], e["needs_review"] = False, True
                e["why"].append("shares_rescaled")
                stats.shares_rescaled += 1


def _footnote_adoption_dates(con, tables: set[str]) -> set[tuple[int, str, object]]:
    """(issuer CIK, insider ID, date) for every plan adoption date a Form 4 footnote gives."""
    found: set[tuple[int, str, object]] = set()
    if "trades" not in tables:
        return found
    have = _wh_columns(con, "trades")
    if "footnote_plan_date" in have:
        found |= set(
            con.execute(
                "SELECT DISTINCT CAST(issuer_cik AS BIGINT), insider_id, CAST(footnote_plan_date AS DATE) "
                "FROM wh.trades WHERE footnote_plan_date IS NOT NULL"
            ).fetchall()
        )
    if {"plan_records", "llm_queue"} <= tables and "footnote_ids" in have:
        found |= set(
            con.execute("""
            SELECT DISTINCT CAST(t.issuer_cik AS BIGINT), t.insider_id, CAST(r.plan_date AS DATE)
            FROM wh.llm_queue q
            JOIN wh.plan_records r ON r.accession = q.accession AND r.passage_sha256 = q.passage_sha256
            JOIN wh.trades t ON t.accession = q.accession AND list_contains(t.footnote_ids, q.footnote_id)
            WHERE q.section = 'form4_footnote' AND r.extraction_method = 'llm'
              AND r.action = 'adopt' AND r.plan_date IS NOT NULL""").fetchall()
        )
    return found


def _confirm_from_footnotes(con, tables: set[str], events: list[dict], stats: ReconcileStats) -> None:
    """Give back an announcement date that a Form 4 footnote gives as the plan's adoption date.

    ``_read_contexts`` empties a plan date that the text gives only for the announcement. Where the
    insider's own Form 4 footnotes say the plan was adopted that very day, the date is the adoption
    date after all: it is restored, ``announced_date`` stays, and ``notes`` says why.
    """
    cleared = [e for e in events if e.get("cleared_date") and not e.get("intended_only")]
    if not cleared:
        return
    dates = _footnote_adoption_dates(con, tables)
    for e in cleared:
        if (e["issuer_cik"], e["insider_id"], e["cleared_date"]) in dates:
            e["action_date"] = e["cleared_date"]
            e["date_confirmed_by_form4"] = True
            stats.announcement_dates_confirmed += 1


def _is_company(e: dict) -> bool:
    """The "insider" is the company itself ("Websense", "the Company", "TDS"): its own buyback, not an insider's plan.

    Never when the name fits a Form 4 filer of the company, such as a founder it is named after.
    """
    if e["insider_cik"] or e.get("held_by"):
        return False
    words = normalize_name(re.sub(r"['\u2019]s\b", "", e["insider_name"])).split()
    company = normalize_name(re.sub(r"['\u2019]s\b", "", e["issuer_name"] or "")).split()
    if words[:1] == ["the"]:
        words = words[1:]
    if words in (["company"], ["registrant"], ["corporation"]):
        return e["is_buyback"] is not False
    if not words or not company or is_group(e["insider_name"]) or not e["is_buyback"]:
        return False
    initials = "".join(w[0] for w in company if w not in ("the", "of", "and"))
    return company[: len(words)] == words or (
        len(words) == 1 and len(words[0]) >= 3 and initials.startswith(words[0])
    )


def _unsure_8ks(con) -> set[tuple]:
    """8-K readings whose quote speaks of a plan to come and of one adopted (``eightk_source.screen``)."""
    if not has_eightk(con):
        return set()
    return set(
        con.execute("""SELECT accession, passage_sha256, insider_name FROM eightk_records r
                       JOIN eightk_verdicts v ON v.pos = r.rowid WHERE v.verdict = 'check'""").fetchall()
    )


# A failed check of the model's answer, as stored in review_flags -> the reason given in review_reason
FAILED_CHECKS = {
    "evidence_not_in_passage": "quote_not_in_text",
    "evidence_missing": "quote_not_in_text",
    "plan_date_not_in_passage": "date_not_in_text",
    "plan_date_invalid": "date_not_in_text",
    "plan_date_too_early": "date_not_in_text",
    "plan_end_date_not_in_passage": "end_date_not_in_text",
    "plan_date_after_filing": "date_after_filing",
}


def _failed_checks(con, tables: set[str]) -> dict[tuple[str, str | None], set[str]]:
    """(filing, insider or None) -> reasons, from the checks made when the model's answers came in."""
    found = defaultdict(set)
    for table, there in (
        ("wh.review_flags", "review_flags" in tables),
        ("eightk_review_flags", has_eightk(con)),
    ):
        if not there:
            continue
        rows = con.execute(f"SELECT accession, insider_name, kind, field, note FROM {table}").fetchall()
        for acc, name, kind, field_, note in rows:
            if kind == "llm_problem" and (why := FAILED_CHECKS.get((note or "").split(":", 1)[-1])):
                found[acc, None].add(why)
            elif kind == "llm_only_plan" and name:
                found[acc, normalize_name(name)].add("not_in_tags")
            elif kind == "field_mismatch" and name:
                found[acc, normalize_name(name)].add(DIFFERS.get(field_, "other_field_differs"))
    return found


def _review_reason(e: dict, unsure: set[tuple], checks: dict[tuple, set[str]]) -> str | None:
    """Why the row is flagged, as codes in REVIEW_REASONS."""
    if not e["needs_review"] and e["xbrl_llm_agree"] is not False:
        return None
    why = set(e["why"])
    name = e.get("named_only_as") or e["insider_name"]
    if "reading_check" in why:
        why.remove("reading_check")
        failed = set(checks.get((e["filing_accession"], None), ()))
        if e["action_date"]:  # the check empties a date it does not find
            failed.discard("date_not_in_text")
        why |= failed or checks.get((e["filing_accession"], normalize_name(name)), set())
        if (e["filing_accession"], e["passage_sha256"], name) in unsure:
            why.add("adopted_or_intended")
        if e.get("held_by") or is_entity(name):
            why.add("not_one_person")
        elif surname_only(name) or len(normalize_name(name).split()) < 2:
            why.add("surname_only")
    if why and why <= e.get("settled", set()):  # a reviewed correction answered every question
        e["needs_review"] = False
        return None
    why -= e.get("settled", set())
    return ";".join(r for r in REVIEW_REASONS if r in why) or "other_check"


# Fields that decide a plan's ID, its repeats and its notes, and the review reasons a correction of each one settles
EARLY = {
    "action": set(),
    "action_date": {"dates_differ", "date_not_in_text", "date_after_filing", "termination_after_filing"},
    "adoption_date": set(),
    "aggregate_shares": {"shares_differ", "shares_rescaled"},
    "arrangement_type": {"type_differs"},
    "direction": set(),
    "insider_name": {"surname_only"},
    "intended_only": set(),
}


def _correct_plans(events: list[dict], corrections: list[Correction]) -> set[str]:
    """Put accepted corrections of names, dates, shares and type in, and drop removed rows, before plans get their IDs.

    A removed row can then no longer give its plan ID or date to another row. Returns the correction IDs used.

    ``corrections.apply_corrections`` runs later on the finished table and records them; a correction whose
    ``old_value`` is not found here is left for it to report.
    """
    by_id = {e["plan_event_id"]: e for e in events}
    used: set[str] = set()
    removed: set[str] = set()
    for c in corrections:
        e = by_id.get(c.key)
        if c.status != "accepted" or c.table != "plans" or e is None:
            continue
        if c.field == DELETE:
            removed.add(c.key)
            used.add(c.correction_id)
            continue
        if c.field not in EARLY:
            continue
        if c.field == "adoption_date":
            if e["action"] == "terminate":  # which plan was ended; on an adoption it follows from action_date
                e["ended_dates"] = (dt.date.fromisoformat(c.new_value) if c.new_value else None, None)
                e["ended_corrected"] = True
                used.add(c.correction_id)
            continue
        now = e[c.field]
        kind = {
            "action": "string",
            "aggregate_shares": "number",
            "arrangement_type": "string",
            "direction": "string",
            "insider_name": "string",
            "intended_only": "boolean",
        }.get(c.field, "date")
        if c.old_value and not same_value("" if now is None else str(now), c.old_value, kind):
            continue
        if c.field == "aggregate_shares":
            e["shares_removed"] = (now, c.reason) if now and not c.new_value else None
        if kind == "boolean":
            e[c.field] = c.new_value.lower() == "true"
        elif not c.new_value or kind == "string":
            e[c.field] = c.new_value or None
        else:
            e[c.field] = float(c.new_value) if kind == "number" else dt.date.fromisoformat(c.new_value)
        if c.field == "insider_name":  # somebody else's plan: nothing known about the first name holds
            e["insider_cik"], e["insider_title"] = None, None
            e["insider_id"] = make_insider_id(e["insider_name"], e["issuer_cik"])
            if is_group(e["insider_name"]) and "not_one_person" not in e["why"]:
                e["why"].append("not_one_person")
                e["needs_review"] = True
        e["corrected"] = True
        e.setdefault("settled", set()).update(EARLY[c.field])
        if c.field == "action_date" and e.get("termination_after_filing"):
            e["termination_after_filing"] = bool(
                e["action_date"] and e["filing_date"] and e["action_date"] > e["filing_date"]
            )
        used.add(c.correction_id)
    events[:] = [e for e in events if e["plan_event_id"] not in removed]
    for e in events:
        if e["possible_repeat_of"] in removed:
            e["possible_repeat_of"] = None
    # A corrected row can turn out to repeat another filing's row. Repeats were folded before; mark this one.
    first: dict[tuple, dict] = {}
    for e in sorted(events, key=lambda e: (e["filing_date"] or dt.date.max, e["plan_event_id"])):
        if e["action_date"]:
            key = (
                e["issuer_cik"],
                e["insider_id"],
                e["action"],
                e["action_date"],
                e["aggregate_shares"],
                e["arrangement_type"],
            )
            same = first.setdefault(key, e)
            fixed = e.get("settled") or same.get("settled")
            if fixed and same["filing_accession"] != e["filing_accession"] and not e["possible_repeat_of"]:
                e["possible_repeat_of"] = same["plan_event_id"]
    return used


def _ended_by(e: dict) -> dt.date | None:
    """The day a plan had ended by: its termination or, when that has no date, the filing."""
    return e["action_date"] or e["filing_date"]


def _read_ended_plans(con, tables: set[str], events: list[dict]) -> None:
    """Read about the plan each termination ended: ``ended_dates``, when the filing says it was adopted and last
    amended; ``ended_end``, when it was scheduled to end; ``ran_out``, that nobody ended it, it expired."""
    ends = defaultdict(list)
    for e in events:
        if e["action"] == "terminate" and _ended_by(e):
            ends[e["filing_accession"]].append(e)
    queues = (["wh.llm_queue"] if "llm_queue" in tables else []) + (
        ["eightk_queue"] if has_eightk(con) else []
    )
    names = defaultdict(set)
    for e in events:
        names[e["filing_accession"]].add(e["insider_name"])
    for queue in queues if ends else []:
        rows = con.execute(
            f"SELECT accession, string_agg(DISTINCT passage_text, '. ' || chr(10) ORDER BY passage_text) FROM {queue} "
            "WHERE coalesce(section, '') <> 'form4_footnote' AND accession IN (SELECT unnest(?::VARCHAR[])) GROUP BY 1",
            [list(ends)],
        ).fetchall()
        for acc, text in rows:
            for e in ends[acc]:
                who = (e["insider_name"], _ended_by(e), names[acc])
                if not e.get("ended_corrected"):
                    e["ended_dates"] = ended_plan_dates(text, *who)
                if e["action_date"]:
                    e["ended_end"] = ended_plan_end(text, *who, shares=e["aggregate_shares"])
                    e["ran_out"] = plan_ran_out(text, *who)


def _settle_plans_that_ran_out(events: list[dict], stats: ReconcileStats) -> None:
    """A plan that expired was not terminated: its day becomes the end of the adoption, which the filing may date."""
    for e in [e for e in events if e.get("ran_out")]:
        stats.plans_that_ran_out += 1
        adopted, end = (e.get("ended_dates") or (None, None))[0], _scheduled_end(e) or e["action_date"]
        same = [
            a
            for a in events
            if a["action"] != "terminate"
            and (a["issuer_cik"], a["insider_id"]) == (e["issuer_cik"], e["insider_id"])
            and a["action_date"]
            and a["action_date"] < e["action_date"]
        ]
        plan = _dated_plan(same, (adopted,))
        if adopted and not plan:
            e["action"], e["plan_end_date"], e["action_date"] = "adopt", end, adopted
            continue
        if plan and plan.get("plan_end_date") is None:
            plan["plan_end_date"] = end
        events.remove(e)


def _drop_plans_that_ended_on_time(events: list[dict], stats: ReconcileStats) -> None:
    """Some filings say a plan was terminated on the very day an earlier filing gave as its end: it ran out."""
    for e in [e for e in events if e["action"] == "terminate" and e["action_date"]]:
        a = e.get("ended_plan")
        if (
            a
            and a.get("plan_end_date") == e["action_date"]
            and a["filing_date"]
            and a["filing_date"] < e["action_date"]
        ):
            stats.plans_that_ran_out += 1
            events.remove(e)


def _dated_plan(cands: list[dict], dates: Iterable[dt.date | None]) -> dict | None:
    """The plan adopted (or amended) on one of ``dates``, the last given first; a near date may be a typo."""
    for day in dates:
        near = [
            a for a in cands if day and a["action_date"] and abs((a["action_date"] - day).days) <= TYPO_DAYS
        ]
        if near:
            return min(near, key=lambda a: (abs((a["action_date"] - day).days), a["plan_event_id"]))
    return None


def _assign_plan_ids(events: list[dict], stats: ReconcileStats) -> None:
    """Give every plan its own ID; terminations take the ID of the adoption they end."""
    used: dict[str, int] = defaultdict(int)

    def plan_id(e: dict, kind: str) -> str:
        # Without a date, the filing that disclosed the plan tells it from the insider's other plans.
        if not e["action_date"]:
            kind = f"{kind}:{e['filing_accession']}"
        base = make_plan_id(e["issuer_cik"], e["insider_id"], kind, e["action_date"])
        used[base] += 1
        if used[base] == 1:
            return base
        return make_plan_id(e["issuer_cik"], e["insider_id"], f"{kind}#{used[base]}", e["action_date"])

    ordered = sorted(events, key=lambda e: (e["filing_date"] or dt.date.max, e["plan_event_id"]))
    adoptions: dict[tuple, list[dict]] = defaultdict(list)
    for e in ordered:
        if e["action"] in ("adopt", "modify"):
            e["adoption_date"] = e["action_date"]
            e["plan_id"] = plan_id(e, e["arrangement_type"])
            if not e["intended_only"]:
                adoptions[(e["issuer_cik"], e["insider_id"])].append(e)
    ended: set[str] = set()

    def replaces(a: dict, e: dict) -> bool:
        """A plan disclosed with the termination and adopted just before it usually replaces the plan ended."""
        return (
            a["filing_accession"] == e["filing_accession"]
            and a["action_date"] is not None
            and (not e["action_date"] or (e["action_date"] - a["action_date"]).days <= REPLACED_DAYS)
        )

    def fit(a: dict, e: dict) -> tuple:
        """How well adoption ``a`` fits termination ``e``; the best of several is the plan ended."""
        end = _scheduled_end(e)
        return (
            a["plan_id"] not in ended,
            not replaces(a, e),
            _equal_counts(a, e) + bool(end and a.get("plan_end_date") == end),
            a["action_date"] or dt.date.min,
            a["filing_date"] or dt.date.min,
        )

    def could_end(a: dict, e: dict) -> bool:
        """Leave out a plan that was over by then, and one that differs in both its shares and its end."""
        over, end = a.get("plan_end_date"), _scheduled_end(e)
        slack = dt.timedelta(0 if e["action_date"] else REPORT_DAYS)
        if over and _ended_by(e) and over + slack < _ended_by(e):
            return False
        if (
            not e["action_date"]
            and str(e.get("filing_form")).startswith("8-K")
            and a["filing_accession"] == e["filing_accession"]
        ):
            return False
        if not a["action_date"] and a["filing_date"] and _ended_by(e):
            if (a["filing_date"] - _ended_by(e)).days > REPORT_DAYS:
                return False  # first reported long after this one ended
        if not e["action_date"] and a["action_date"] and a["filing_date"] and e["filing_date"]:
            # adopted days before the undated termination was filed, and reported later: the plan that replaces it
            if (
                a["filing_date"] > e["filing_date"]
                and (e["filing_date"] - a["action_date"]).days <= REPLACED_DAYS
            ):
                return False
        counts = a["aggregate_shares"] and e["aggregate_shares"]
        if counts and not _equal_counts(a, e) and replaces(a, e):
            return False
        return not (counts and not _equal_counts(a, e) and end and over and over != end)

    unknown: set[tuple] = set()  # plans the filings date but the data does not have
    # Terminations whose filing dates the ended plan choose first, so that no guess takes their plan.
    # Those without a day of their own choose last: they are often a first report of one that a later filing dates.
    for e in sorted(ordered, key=lambda e: (not any(e.get("ended_dates") or ()), e["action_date"] is None)):
        if e["action"] != "terminate":
            continue
        cands = [
            a
            for a in adoptions.get((e["issuer_cik"], e["insider_id"]), [])
            if a["arrangement_type"] in (e["arrangement_type"], "unknown")
            or e["arrangement_type"] == "unknown"
            # a plan adopted that same day is the one that replaces the plan ended
            if a["action_date"] is None or a["action_date"] < (_ended_by(e) or dt.date.max)
        ]
        adopted, amended = e.get("ended_dates") or (None, None)
        named, stated = _dated_plan(cands, (amended, adopted)), None
        # Of two terminations on one day, the filing's date is for one of them.
        # the date is for this one: a reviewed correction, or a filing that gives no day for the end
        sure = e.get("ended_corrected") or not e["action_date"]
        if named and (sure or named["plan_id"] not in ended):
            cands = [named]
        elif e.get("ended_corrected") and not adopted:
            cands = []  # the filing does not say when the ended plan was adopted, and the guess was wrong
        elif (
            adopted
            and not named
            and ((key := (e["issuer_cik"], e["insider_id"], adopted)) not in unknown or sure)
        ):
            unknown.add(key)
            # An adoption without a date is this plan if it was reported in the months after that day.
            undated = [
                a
                for a in cands
                if a["action_date"] is None and 0 <= (a["filing_date"] - adopted).days <= REPORT_DAYS
            ]
            if not undated:
                e["adoption_date"] = adopted
                e["plan_id"] = plan_id(e, f"{e['arrangement_type']}:terminate")
                continue
            cands, stated = undated, adopted  # the adoption's own filing gives no date, this one does
        else:  # nothing says which plan it was
            cands = [a for a in cands if could_end(a, e)]
        if cands:
            a = max(cands, key=lambda a: fit(a, e))
            e["plan_id"], e["adoption_date"] = a["plan_id"], a["action_date"] or stated
            e["ended_plan"], e["ended_plan_stated"] = a, a is named
            if not e.get("termination_after_filing"):
                ended.add(a["plan_id"])
            stats.terminations_matched += 1
        else:
            # Usually a plan adopted before Item 408 took effect (2023), so no adoption was disclosed.
            e["adoption_date"] = None
            e["plan_id"] = plan_id(e, f"{e['arrangement_type']}:terminate")


def _equal_counts(a: dict, b: dict) -> bool:
    return a["aggregate_shares"] is not None and a["aggregate_shares"] == b["aggregate_shares"]


def _scheduled_end(e: dict) -> dt.date | None:
    """When the plan a termination ended was to end, as its own filing says: from the text or the duration."""
    if e.get("ended_end"):
        return e["ended_end"]
    later = {d for d in dates_in(e.get("duration_text") or "") if e["action_date"] and d > e["action_date"]}
    return later.pop() if len(later) == 1 else None


def _set_scheduled_ends(events: list[dict], stats: ReconcileStats) -> None:
    """Fill ``plan_end_date`` of terminations: from the filing, or else from the plan's adoption.

    The adoption's date is used only if the filing dates the plan, gives the same share count, or itself reports
    the adoption more than REPLACED_DAYS earlier; for other matches it was wrong too often. A stored date gives way to the filing's text only where it is the end of
    another plan of the insider in the same filing, the one that replaces the plan ended.
    """
    ends = defaultdict(set)
    for a in events:
        if a["action"] != "terminate":
            ends[(a["filing_accession"], a["insider_id"])].add(a.get("plan_end_date"))
    for e in events:
        if e["action"] != "terminate" or not e["action_date"]:
            continue
        now, end = e.get("plan_end_date"), _scheduled_end(e)
        if end and (now is None or (now != end and now in ends[(e["filing_accession"], e["insider_id"])])):
            e["plan_end_date"] = end
            stats.scheduled_ends_read += 1
        elif now is None and (a := e.get("ended_plan")):
            end = a.get("plan_end_date")
            here = (
                a["filing_accession"] == e["filing_accession"]
                and a["action_date"]
                and (e["action_date"] - a["action_date"]).days > REPLACED_DAYS
            )
            if end and end > e["action_date"] and (e["ended_plan_stated"] or _equal_counts(a, e) or here):
                e["plan_end_date"] = end
                e["notes"] = " ".join(filter(None, (e.get("notes"), END_FROM_ADOPTION)))
                stats.scheduled_ends_from_adoptions += 1


# ---------------------------------------------------------------- tables


def _check_prices(con) -> None:
    """Set ``price_check`` and ``price_check_reason``: open-market prices far from other Form 4s' prices.

    Uses no outside prices. A trade is compared only when at least two other Form 4s report the same
    security of the company within PRICE_DAYS days, on both sides of the trade (so a jump or a split
    in between is not taken for an error), and agree with each other.
    """
    con.execute(f"""
        CREATE TEMP TABLE priced AS
        SELECT trade_id, issuer_cik, accession, transaction_date AS d, filing_date, price, shares,
               transaction_code AS code, acquired_disposed AS way,
               superseded_by IS NULL AND NOT coalesce(is_joint_filer_copy, FALSE) AS peer,
               -- "Common Stock, par value $0.01" is "Common Stock"; classes and preferred stock stay apart
               trim(regexp_replace(regexp_replace(lower(coalesce(security_title, '')), {PAR_VALUE}, ''), '[^a-z]+', ' ', 'g')) AS s
        FROM trades WHERE transaction_code IN ('P', 'S') AND NOT is_derivative AND price > 0""")
    con.execute("""
        CREATE TEMP TABLE price_days AS
        SELECT issuer_cik, s, d, accession, min(price) FILTER (WHERE peer) AS lo, max(price) FILTER (WHERE peer) AS hi
        FROM priced GROUP BY ALL""")
    con.execute(f"""
        CREATE TEMP TABLE compared AS
        WITH near AS (
            SELECT a.issuer_cik, a.s, a.d, a.accession, min(b.lo) AS lo, max(b.hi) AS hi
            FROM price_days a JOIN price_days b ON a.issuer_cik = b.issuer_cik AND a.s = b.s AND a.accession <> b.accession
             AND b.lo IS NOT NULL AND b.d BETWEEN a.d - {PRICE_DAYS} AND a.d + {PRICE_DAYS}
            GROUP BY ALL
            HAVING count(DISTINCT b.accession) >= 2 AND bool_or(b.d <= a.d) AND bool_or(b.d >= a.d)
               AND max(b.hi) <= {PRICE_FACTOR} * min(b.lo))
        SELECT p.*, sqrt(n.lo * n.hi) AS usual,
               p.price > {PRICE_FACTOR} * n.hi OR p.price * {PRICE_FACTOR} < n.lo AS off
        FROM priced p JOIN near n USING (issuer_cik, s, d, accession)""")
    con.execute("""
        CREATE TEMP TABLE price_reasons AS
        SELECT trade_id, CASE
            WHEN way <> CASE code WHEN 'P' THEN 'A' ELSE 'D' END THEN 'direction_contradicts_code'
            WHEN EXISTS (SELECT 1 FROM trades o WHERE o.accession = c.accession AND o.price = c.price
                         AND o.transaction_code IN ('M', 'X', 'C')) THEN 'option_exercise_price'
            WHEN price = shares OR abs(price / (shares * usual) - 1) < 0.1 THEN 'share_count_or_total'
            WHEN abs(log10(price / usual)) > 0.9
             AND abs(log10(price / usual) - round(log10(price / usual))) < 0.06 THEN 'decimal_point'
            WHEN year(filing_date) <> year(d) AND abs(filing_date - d) > 60 AND EXISTS (
                SELECT 1 FROM price_days b WHERE b.issuer_cik = c.issuer_cik AND b.s = c.s AND b.accession <> c.accession
                AND abs(b.d - (d + to_years((year(filing_date) - year(d))::INT))::DATE) <= 10
                AND c.price BETWEEN b.lo / 1.1 AND b.hi * 1.1) THEN 'transaction_year'
            ELSE 'unexplained' END AS reason
        FROM compared c WHERE off""")
    con.execute("""
        UPDATE trades SET price_check = CASE WHEN c.off THEN 'unusual' ELSE 'in_line' END
        FROM compared c WHERE trades.trade_id = c.trade_id""")
    con.execute("""
        UPDATE trades SET price_check_reason = r.reason FROM price_reasons r WHERE trades.trade_id = r.trade_id""")
    for table in ("priced", "price_days", "compared", "price_reasons"):
        con.execute(f"DROP TABLE {table}")


def _create_from_dicts(con, table_name: str, rows: list[dict]) -> None:
    table = TABLES[table_name]
    cols = ", ".join(f'"{c.name}" {DUCKDB_TYPES[c.type]}' for c in table.columns)
    con.execute(f'CREATE TABLE "{table_name}" ({cols})')
    if not rows:
        return
    names = table.column_names
    placeholders = ", ".join("?" for _ in names)
    con.executemany(
        f'INSERT INTO "{table_name}" VALUES ({placeholders})',
        [[r.get(n) for n in names] for r in rows],
    )


def _create_trades(con, tables: set[str], stats: ReconcileStats | None = None) -> None:
    table = TABLES["trades"]
    if "trades" not in tables:
        _create_from_dicts(con, "trades", [])
        return
    have = _wh_columns(con, "trades")

    def c(name, t, alias=None):
        return _col(have, name, t, alias)

    select = f"""
        SELECT accession || ':' || row_key AS trade_id, accession, {c("form", "VARCHAR")},
               CAST(issuer_cik AS BIGINT) AS issuer_cik, {c("issuer_ticker", "VARCHAR", "ticker")},
               insider_id, {c("owner_cik", "BIGINT", "insider_cik")}, {c("owner_name", "VARCHAR", "insider_name")},
               {c("is_director", "BOOLEAN")}, {c("is_officer", "BOOLEAN")}, {c("is_ten_percent_owner", "BOOLEAN")},
               {c("officer_title", "VARCHAR")}, {c("filed_date", "DATE", "filing_date")},
               {c("transaction_date", "DATE")}, {c("security_title", "VARCHAR")},
               ("table" = 'deriv') AS is_derivative, {c("transaction_code", "VARCHAR")},
               {c("shares", "DOUBLE")}, {c("price", "DOUBLE")}, {c("acquired_disposed", "VARCHAR")},
               {c("shares_owned_after", "DOUBLE")}, {c("direct_indirect", "VARCHAR")},
               {c("aff10b5one", "BOOLEAN", "rule_10b5_1_checkbox")},
               CAST(NULL AS VARCHAR) AS superseded_by,
               regexp_matches(row_key, ':o[1-9][0-9]*$') AS is_joint_filer_copy,
               'not_checked' AS price_check, CAST(NULL AS VARCHAR) AS price_check_reason,
               coalesce({'"footnote_mentions_plan"' if "footnote_mentions_plan" in have else "NULL"}, FALSE) AS footnote_mentions_plan,
               {c("footnote_plan_date", "DATE", "footnote_plan_adoption_date")},
               {c("source_url", "VARCHAR")}, {c("extraction_method", "VARCHAR")},
               FALSE AS is_llm_extracted, CAST(NULL AS VARCHAR) AS llm_filled_fields,
               {c("passage_sha256", "VARCHAR")}, {c("llm_provider", "VARCHAR")}, {c("llm_model", "VARCHAR")},
               {c("llm_quantization", "VARCHAR")}, {c("llm_prompt_version", "VARCHAR")},
               {c("confidence", "DOUBLE")}, coalesce({'"needs_review"' if "needs_review" in have else "NULL"}, FALSE) AS needs_review,
               FALSE AS corrected, CAST(NULL AS VARCHAR) AS correction_ids
        FROM wh.trades"""
    con.execute(f"CREATE TABLE trades AS {select}")
    if {"plan_records", "llm_queue"} <= tables and "footnote_ids" in have:
        _fill_footnote_dates(con, stats or ReconcileStats())
        _fill_plain_dates(con, stats or ReconcileStats())
    # Footnote dates read by the LLM: the row's values come from Form 4 XML, the date from the LLM.
    con.execute("""
        UPDATE trades SET llm_filled_fields = 'footnote_plan_adoption_date'
        WHERE footnote_plan_adoption_date IS NOT NULL AND llm_model IS NOT NULL AND llm_model <> ''""")
    _mark_superseded_trades(con, stats or ReconcileStats())
    _check_prices(con)
    assert [r[0] for r in con.execute("DESCRIBE trades").fetchall()] == table.column_names


def _fill_footnote_dates(con, stats: ReconcileStats) -> None:
    """Adoption dates the LLM read from a trade's plan footnote.

    One footnote, one adoption date: a footnote naming two plans (or none) is left to the
    regular expression. Where both found a date and they differ, the trade is flagged.
    When several footnotes give the date, the trade names the one with the lowest hash, so that every build picks the same.
    """
    trusts = (
        """UNION ALL SELECT accession, passage_sha256, plan_date, extraction_method, action, llm_provider,
                  llm_model, llm_quantization, llm_prompt_version FROM trust_records WHERE section = 'form4_footnote'"""
        if has_trusts(con)
        else ""
    )
    con.execute(f"""
        CREATE TEMP TABLE fn_dates AS
        SELECT q.accession, q.footnote_id, min(r.plan_date) AS d,
               min({{'sha': r.passage_sha256, 'provider': r.llm_provider, 'model': r.llm_model,
                    'quant': r.llm_quantization, 'prompt': r.llm_prompt_version}}) AS src
        FROM wh.llm_queue q
        JOIN (SELECT accession, passage_sha256, plan_date, extraction_method, action, llm_provider, llm_model,
                     llm_quantization, llm_prompt_version FROM wh.plan_records
              {trusts}) r ON r.accession = q.accession AND r.passage_sha256 = q.passage_sha256
        WHERE q.section = 'form4_footnote' AND r.extraction_method = 'llm'
          AND r.action = 'adopt' AND r.plan_date IS NOT NULL
        GROUP BY q.accession, q.footnote_id
        HAVING count(DISTINCT r.plan_date) = 1""")
    con.execute("""
        CREATE TEMP TABLE fn_trades AS
        SELECT t.accession || ':' || t.row_key AS trade_id, min(f.d) AS d, min(f.src) AS src
        FROM wh.trades t JOIN fn_dates f
          ON f.accession = t.accession AND list_contains(t.footnote_ids, f.footnote_id)
        GROUP BY 1 HAVING count(DISTINCT f.d) = 1""")
    stats.footnote_dates_disagree = con.execute("""
        UPDATE trades SET needs_review = TRUE FROM fn_trades f
        WHERE trades.trade_id = f.trade_id AND trades.footnote_plan_adoption_date IS NOT NULL
          AND trades.footnote_plan_adoption_date <> f.d""").fetchone()[0]
    stats.footnote_dates_filled = con.execute("""
        UPDATE trades SET footnote_plan_adoption_date = f.d, passage_sha256 = f.src.sha,
               llm_provider = f.src.provider, llm_model = f.src.model, llm_quantization = f.src.quant,
               llm_prompt_version = f.src.prompt
        FROM fn_trades f
        WHERE trades.trade_id = f.trade_id AND trades.footnote_plan_adoption_date IS NULL""").fetchone()[0]
    con.execute("DROP TABLE fn_trades")
    con.execute("DROP TABLE fn_dates")
    stats.footnote_dates_not_adoptions = _drop_limit_dates(con)


def _fill_plain_dates(con, stats: ReconcileStats) -> None:
    """Dates such as "adopted on August 26,2008" that neither the loader nor the model gave (``plan_made_date``)."""
    rows = con.execute("""
        SELECT accession, footnote_id, passage_text FROM wh.llm_queue q
        WHERE section = 'form4_footnote' AND accession IN (
            SELECT accession FROM trades WHERE footnote_mentions_plan AND footnote_plan_adoption_date IS NULL)""").fetchall()
    dated = [(a, f, d) for a, f, text in rows if (d := plan_made_date(text)) and d >= RULE_10B5_1]
    if not dated:
        return
    con.execute("CREATE TEMP TABLE plain_dates (accession VARCHAR, footnote_id VARCHAR, d DATE)")
    con.execute(
        "INSERT INTO plain_dates SELECT unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), unnest(?::DATE[])",
        [list(c) for c in zip(*dated, strict=True)],
    )
    stats.footnote_dates_from_rule = con.execute("""
        UPDATE trades SET footnote_plan_adoption_date = f.d
        FROM (SELECT t.accession || ':' || t.row_key AS trade_id, min(p.d) AS d
              FROM wh.trades t JOIN plain_dates p
                ON p.accession = t.accession AND list_contains(t.footnote_ids, p.footnote_id)
              GROUP BY 1 HAVING count(DISTINCT p.d) = 1) f
        WHERE trades.trade_id = f.trade_id AND trades.footnote_plan_adoption_date IS NULL
          AND f.d <= trades.transaction_date""").fetchone()[0]
    con.execute("DROP TABLE plain_dates")


def _drop_limit_dates(con) -> int:
    """Empty a footnote date that is not an adoption date ("adopted prior to February 27, 2023")."""
    notes = con.execute("""
        SELECT accession, footnote_id, passage_text FROM wh.llm_queue WHERE section = 'form4_footnote'
        AND regexp_matches(passage_text, '(?i)\\b(prior to|before|expir|ending|terminat|until|through)')""").fetchall()
    limits = [(a, f, d) for a, f, text in notes for d in not_adoption_dates(text)]
    if not limits:
        return 0
    con.execute("CREATE TEMP TABLE limit_dates (accession VARCHAR, footnote_id VARCHAR, d DATE)")
    con.execute(
        "INSERT INTO limit_dates SELECT unnest(?::VARCHAR[]), unnest(?::VARCHAR[]), unnest(?::DATE[])",
        [list(c) for c in zip(*limits, strict=True)],
    )
    n = con.execute("""
        UPDATE trades SET footnote_plan_adoption_date = NULL, llm_filled_fields = NULL
        WHERE trade_id IN (
            SELECT t.accession || ':' || t.row_key FROM wh.trades t JOIN limit_dates l
              ON l.accession = t.accession AND list_contains(t.footnote_ids, l.footnote_id)
            JOIN trades p ON p.trade_id = t.accession || ':' || t.row_key AND p.footnote_plan_adoption_date = l.d)
    """).fetchone()[0]
    con.execute("DROP TABLE limit_dates")
    return n


def _mark_superseded_trades(con, stats: ReconcileStats) -> None:
    """Set ``superseded_by`` on Form 4 rows that a later 4/A reports again.

    A 4/A does not say in the data which filing it amends, so rows are paired: same issuer,
    owner, date, code, table and direction. Pass 1 pairs rows with the same shares and price,
    pass 2 rows with the same shares (the price was corrected), and pass 3 a single left-over
    row on each side with the same price (the shares were corrected).
    A 4/A often repeats only some rows, so unpaired rows stay. Where a left-over row
    faces a left-over 4/A row and nothing agrees, the original is flagged for review.
    """
    con.execute("""
        CREATE TEMP TABLE am AS
        SELECT trade_id, accession, issuer_cik, insider_id, transaction_date AS td,
               coalesce(transaction_code, '') AS code, is_derivative AS dv,
               coalesce(acquired_disposed, '') AS ad, shares, price, filing_date, (form LIKE '%/A') AS is_a
        FROM trades SEMI JOIN (SELECT DISTINCT issuer_cik, insider_id FROM trades WHERE form LIKE '%/A') k
          USING (issuer_cik, insider_id)
        WHERE transaction_date IS NOT NULL AND filing_date IS NOT NULL""")
    con.execute("CREATE TEMP TABLE sup (old VARCHAR, new VARCHAR, new_acc VARCHAR, new_filed DATE)")
    key = "issuer_cik, insider_id, td, code, dv, ad"
    on_key = " AND ".join(f"o.{c} = n.{c}" for c in key.split(", "))
    later = (
        "n.is_a AND n.accession <> o.accession AND (n.filing_date, n.is_a, n.accession) "
        "> (o.filing_date, o.is_a, o.accession)"
    )
    for same in (
        "o.shares IS NOT DISTINCT FROM n.shares AND o.price IS NOT DISTINCT FROM n.price",
        "o.shares = n.shares AND o.shares > 0",
    ):
        part = "shares, price" if "price" in same else "shares"
        con.execute(f"""
            INSERT INTO sup
            WITH r AS (SELECT *, row_number() OVER (
                           PARTITION BY accession, {key}, {part} ORDER BY trade_id) AS rn FROM am)
            SELECT o.trade_id, n.trade_id, n.accession, n.filing_date
            FROM r o JOIN r n ON {on_key} AND o.rn = n.rn AND {later} AND {same}
            WHERE o.trade_id NOT IN (SELECT old FROM sup) AND n.trade_id NOT IN (SELECT new FROM sup)""")
    con.execute(f"""
        CREATE TEMP TABLE left_over AS
        SELECT o.trade_id AS old, n.trade_id AS new, n.accession AS new_acc, n.filing_date AS new_filed,
               coalesce(o.price = n.price AND o.price > 0, FALSE) AS agrees,
               count(*) OVER (PARTITION BY o.trade_id, n.accession) AS n_new,
               count(*) OVER (PARTITION BY n.trade_id) AS n_old
        FROM am o JOIN am n ON {on_key} AND {later}
        WHERE o.trade_id NOT IN (SELECT old FROM sup) AND n.trade_id NOT IN (SELECT new FROM sup)""")
    con.execute("""
        INSERT INTO sup SELECT old, new, new_acc, new_filed FROM left_over
        WHERE agrees AND n_new = 1 AND n_old = 1""")
    con.execute("""
        UPDATE trades SET needs_review = TRUE
        WHERE trade_id IN (SELECT old FROM left_over) AND trade_id NOT IN (SELECT old FROM sup)""")
    stats.trades_superseded = con.execute("""
        UPDATE trades SET superseded_by = s.acc
        FROM (SELECT old, max_by(new_acc, (new_filed, new_acc)) AS acc FROM sup GROUP BY old) s
        WHERE trades.trade_id = s.old""").fetchone()[0]
    for t in ("am", "sup", "left_over"):
        con.execute(f"DROP TABLE {t}")


def _create_links(con) -> None:
    con.execute("""
        CREATE OR REPLACE TEMP TABLE plan_windows AS
        SELECT a.plan_id, a.issuer_cik, a.insider_id, a.action_date AS start_date,
               -- a "termination" dated after its filing is a scheduled end
               coalesce(min(t.action_date) FILTER (WHERE t.action_date <= t.filing_date),
                        max(a.plan_end_date), min(t.action_date)) AS end_date
        FROM plans a
        LEFT JOIN plans t ON t.plan_id = a.plan_id AND t.action = 'terminate'
        WHERE a.action IN ('adopt', 'modify') AND a.action_date IS NOT NULL AND NOT a.intended_only
        GROUP BY ALL""")
    con.execute("""
        CREATE OR REPLACE TEMP TABLE form_dates AS
        SELECT accession, insider_id, list(DISTINCT footnote_plan_adoption_date) AS dates
        FROM trades WHERE footnote_plan_adoption_date IS NOT NULL GROUP BY ALL""")
    con.execute(f"""
        CREATE TABLE plan_trade_links AS
        WITH fn AS (
            SELECT w.plan_id, t.trade_id, 'footnote_date' AS link_method,
                   1.0 / count(*) OVER (PARTITION BY t.trade_id) AS link_confidence
            FROM trades t JOIN plan_windows w
              ON t.issuer_cik = w.issuer_cik AND t.insider_id = w.insider_id
             AND t.footnote_plan_adoption_date = w.start_date
            WHERE t.superseded_by IS NULL AND coalesce(t.transaction_code, '') NOT IN {NOT_PLAN_TRADES}
        ),
        cb AS (
            SELECT w.plan_id, t.trade_id, 'checkbox_window' AS link_method,
                   {CHECKBOX_LINK_SCORE} / count(*) OVER (PARTITION BY t.trade_id) AS link_confidence
            FROM trades t LEFT JOIN form_dates d USING (accession, insider_id) JOIN plan_windows w
              ON t.issuer_cik = w.issuer_cik AND t.insider_id = w.insider_id
             AND t.transaction_date >= w.start_date
             AND (w.end_date IS NULL OR t.transaction_date <= w.end_date)
            WHERE t.rule_10b5_1_checkbox AND t.superseded_by IS NULL AND t.trade_id NOT IN (SELECT trade_id FROM fn)
              AND coalesce(t.transaction_code, '') NOT IN {NOT_PLAN_TRADES}
              -- still in the plan's cooling-off period: the trade is under an older plan
              AND (w.start_date < DATE '{AMENDED}' OR t.transaction_date - w.start_date >= {COOLING_OFF_DAYS})
              -- the footnote names another plan; a few days apart is one plan with a mistyped date
              AND (t.footnote_plan_adoption_date IS NULL
                   OR abs(t.footnote_plan_adoption_date - w.start_date) <= {NEAR_DAYS})
              -- no footnote of its own, but others on the same Form 4 name plans and none is near this one
              AND (t.footnote_plan_adoption_date IS NOT NULL OR d.dates IS NULL
                   OR len(list_filter(d.dates, lambda x: abs(x - w.start_date) <= {SAME_FORM_DAYS})) > 0)
        )
        SELECT * FROM fn UNION ALL SELECT * FROM cb""")


def _set_outcomes(con) -> None:
    """Fill ``plans.plan_outcome``: one value per plan, on all its rows.

    The first that applies: intended, terminated, traded, unknown, still_open, possible_trades,
    no_trades_seen. "No trades" is only said when Form 4s are loaded for the whole window: every
    month from adoption to the end date, and far enough past it for the last trade to be reported.
    """
    con.execute(f"""
        CREATE OR REPLACE TEMP TABLE outcomes AS
        WITH pl AS (
            SELECT plan_id, min(issuer_cik) AS issuer_cik, min(insider_id) AS insider_id,
                   min(insider_cik) AS insider_cik, bool_or(action = 'terminate' AND NOT coalesce(action_date > filing_date, FALSE)) AS ended,
                   bool_and(intended_only) AS intended,
                   min(action_date) FILTER (WHERE action <> 'terminate') AS s,
                   max(plan_end_date) FILTER (WHERE action <> 'terminate') AS e,
                   bool_or(direction = 'purchase') AS buys, bool_or(direction = 'sale') AS sells
            FROM plans GROUP BY plan_id
        ),
        months AS (SELECT DISTINCT date_trunc('month', filing_date) AS m FROM trades WHERE filing_date IS NOT NULL),
        cutoff AS (SELECT max(filing_date) - {FORM4_LAG_DAYS} AS d FROM trades),
        covered AS (
            SELECT plan_id FROM pl JOIN months ON m BETWEEN date_trunc('month', s) AND date_trunc('month', e)
            GROUP BY plan_id, s, e HAVING count(*) = date_diff('month', s, e) + 1
        ),
        other_plan AS (SELECT trade_id FROM plan_trade_links WHERE link_method = 'footnote_date'),
        maybe AS (
            SELECT DISTINCT pl.plan_id FROM trades t LEFT JOIN form_dates d USING (accession, insider_id) JOIN pl
              ON t.issuer_cik = pl.issuer_cik AND t.insider_id = pl.insider_id
             AND t.transaction_date BETWEEN pl.s AND pl.e
            WHERE t.superseded_by IS NULL AND t.trade_id NOT IN (SELECT trade_id FROM other_plan)
              AND (t.footnote_plan_adoption_date IS NULL OR abs(t.footnote_plan_adoption_date - pl.s) <= {NEAR_DAYS})
              AND (t.footnote_plan_adoption_date IS NOT NULL OR d.dates IS NULL
                   OR len(list_filter(d.dates, lambda x: abs(x - pl.s) <= {SAME_FORM_DAYS})) > 0)
              AND ((t.transaction_code = 'S' AND NOT (buys AND NOT sells))
                   OR (t.transaction_code = 'P' AND NOT (sells AND NOT buys)))
        )
        SELECT plan_id, CASE
            WHEN intended THEN 'intended'
            WHEN ended THEN 'terminated'
            WHEN plan_id IN (SELECT plan_id FROM plan_trade_links) THEN 'traded'
            WHEN s IS NULL OR e IS NULL OR insider_cik IS NULL OR d IS NULL THEN 'unknown'
            WHEN e > d THEN 'still_open'
            WHEN plan_id IN (SELECT plan_id FROM maybe) THEN 'possible_trades'
            WHEN plan_id IN (SELECT plan_id FROM covered) THEN 'no_trades_seen'
            ELSE 'unknown' END AS outcome
        FROM pl CROSS JOIN cutoff""")
    con.execute("UPDATE plans SET plan_outcome = o.outcome FROM outcomes o WHERE o.plan_id = plans.plan_id")
    con.execute("DROP TABLE outcomes")


def _create_footnote_plans(con) -> None:
    """One row per insider, company and plan adoption date that a Form 4 footnote gives.

    Rows a later 4/A replaced and the copies for joint filers are left out. Shares are added up
    only within one security, the one with the most shares sold or bought, and sales and purchases apart.
    They are added in a fixed order with fsum, because the order can change the last digit of a sum.
    """
    con.execute("""
        CREATE TABLE footnote_plans AS
        WITH t AS (
            SELECT *, footnote_plan_adoption_date AS d,
                   NOT is_derivative AND transaction_code IN ('S', 'P') AND shares IS NOT NULL AS counted,
                   -- "Common Stock, par value $0.01" and "COMMON STOCK" are one security
                   coalesce(trim(regexp_replace(regexp_replace(regexp_replace(lower(security_title),
                       '[,( ]*(\\$ ?[0-9.]+ )?(no )?par value.*$', ''), '[^a-z0-9]+', ' ', 'g'), '\\bshares\\b', 'share')), '') AS sec
            FROM trades
            WHERE footnote_plan_adoption_date IS NOT NULL AND superseded_by IS NULL AND NOT is_joint_filer_copy
        ), per_sec AS (
            SELECT insider_id, issuer_cik, d, sec, min(security_title) AS title
            FROM t WHERE counted GROUP BY insider_id, issuer_cik, d, sec
            QUALIFY row_number() OVER (PARTITION BY insider_id, issuer_cik, d ORDER BY fsum(shares ORDER BY shares) DESC, sec) = 1
        ), g AS (
            SELECT t.insider_id, t.issuer_cik, t.d, max(t.insider_cik) AS insider_cik,
                   max_by(t.insider_name, (t.filing_date, t.trade_id)) AS insider_name,
                   max_by(coalesce(nullif(trim(t.officer_title), ''),
                          CASE WHEN t.is_officer THEN 'Officer' WHEN t.is_director THEN 'Director'
                               WHEN t.is_ten_percent_owner THEN '10% owner' END), (t.filing_date, t.trade_id)) AS title,
                   max_by(t.ticker, (t.filing_date, t.trade_id)) AS ticker,
                   any_value(m.title) AS security_title,
                   fsum(t.shares ORDER BY t.shares) FILTER (WHERE t.counted AND t.sec = m.sec AND t.transaction_code = 'S') AS shares_sold,
                   fsum(t.shares ORDER BY t.shares) FILTER (WHERE t.counted AND t.sec = m.sec AND t.transaction_code = 'P') AS shares_purchased,
                   count(*) FILTER (WHERE t.counted AND t.sec = m.sec AND t.transaction_code = 'S') AS n_sales,
                   count(*) FILTER (WHERE t.counted AND t.sec = m.sec AND t.transaction_code = 'P') AS n_purchases,
                   count(*) AS n_trades,
                   string_agg(DISTINCT t.security_title, '; ' ORDER BY t.security_title)
                       FILTER (WHERE t.counted AND t.sec <> m.sec) AS other_securities,
                   min(t.transaction_date) AS first_trade_date, max(t.transaction_date) AS last_trade_date,
                   count(DISTINCT t.accession) AS n_form4s,
                   bool_or(coalesce(t.llm_filled_fields, '') = 'footnote_plan_adoption_date') AS is_llm_extracted,
                   bool_or(t.needs_review) OR coalesce(t.d > min(t.transaction_date), FALSE) AS needs_review
            FROM t LEFT JOIN per_sec m USING (insider_id, issuer_cik, d)
            GROUP BY t.insider_id, t.issuer_cik, t.d
        ), p AS (
            SELECT insider_id, issuer_cik, action_date AS d, min_by(plan_id, plan_event_id) AS plan_id,
                   count(DISTINCT plan_id) AS n
            FROM plans WHERE action IN ('adopt', 'modify') AND action_date IS NOT NULL AND NOT intended_only
            GROUP BY ALL
        ), names AS (
            SELECT issuer_cik, max_by(issuer_name, (filing_date, accession)) AS issuer_name FROM filings GROUP BY 1
        )
        SELECT g.insider_id, g.issuer_cik, g.d AS adoption_date, insider_cik, insider_name, title AS insider_title,
               issuer_name, ticker, p.plan_id, coalesce(p.n, 0) AS n_matching_plans, first_trade_date, last_trade_date,
               n_trades, security_title, n_sales, shares_sold, n_purchases, shares_purchased, other_securities,
               n_form4s, is_llm_extracted AS date_from_llm, needs_review
        FROM g LEFT JOIN p USING (insider_id, issuer_cik, d) LEFT JOIN names USING (issuer_cik)""")


def _add_plan_filings(con) -> None:
    """Add to ``filings`` the 8-Ks that report a released plan and the Form 4s that reflect one."""
    if has_eightk(con):
        con.execute(f"""
            INSERT INTO filings BY NAME
            SELECT accession, cik AS issuer_cik, company_name AS issuer_name, ticker, form,
                   filed_date AS filing_date, (form LIKE '%/A') AS is_amendment
            FROM ({EIGHTK_FILINGS})
            WHERE accession NOT IN (SELECT accession FROM filings) AND accession IN (
                SELECT filing_accession FROM plans UNION ALL
                SELECT unnest(string_split(repeat_accessions, ';')) FROM plans WHERE repeat_accessions IS NOT NULL)""")
    con.execute("""
        INSERT INTO filings BY NAME
        WITH names AS (
            SELECT issuer_cik, max_by(issuer_name, (filing_date, accession)) AS issuer_name FROM filings GROUP BY 1
        ), f4 AS (
            SELECT accession, min(issuer_cik) AS issuer_cik, min(ticker) AS ticker,
                   min(coalesce(form, '4')) AS form, min(filing_date) AS filing_date
            FROM trades
            WHERE filing_date IS NOT NULL AND (footnote_plan_adoption_date IS NOT NULL
                  OR trade_id IN (SELECT trade_id FROM plan_trade_links))
            GROUP BY accession
        )
        SELECT f4.*, issuer_name, (form LIKE '%/A') AS is_amendment
        FROM f4 LEFT JOIN names USING (issuer_cik)
        WHERE accession NOT IN (SELECT accession FROM filings)""")


def count_filing_events(con) -> None:
    con.execute("""
        UPDATE filings SET n_plan_events =
            (SELECT count(*) FROM plans p WHERE p.filing_accession = filings.accession)""")


def _create_insider_companies(con) -> None:
    """One row per insider and company, with the filing dates that name them there."""
    con.execute("""
        CREATE TABLE insider_companies AS
        WITH a AS (
            SELECT insider_id, issuer_cik, insider_cik, insider_name, ticker, 'plan' AS src,
                   plan_event_id AS id, nullif(trim(insider_title), '') AS title,
                   coalesce(first_disclosed_date, filing_date) AS d1,
                   coalesce(last_disclosed_date, filing_date) AS d2
            FROM plans
            UNION ALL
            SELECT insider_id, issuer_cik, insider_cik, insider_name, ticker, 'trade', trade_id,
                   coalesce(nullif(trim(officer_title), ''),
                            CASE WHEN is_officer THEN 'Officer' WHEN is_director THEN 'Director'
                                 WHEN is_ten_percent_owner THEN '10% owner' END),
                   coalesce(filing_date, transaction_date), coalesce(filing_date, transaction_date)
            FROM trades
        ), names AS (
            SELECT issuer_cik, max_by(issuer_name, (filing_date, accession)) AS issuer_name FROM filings GROUP BY 1
        ), g AS (
            SELECT insider_id, issuer_cik, max(insider_cik) AS insider_cik,
                   max_by(insider_name, (coalesce(d2, DATE '1900-01-01'), src, id)) AS insider_name,
                   max_by(ticker, (coalesce(d2, DATE '1900-01-01'), src, id)) AS ticker,
                   max_by(title, (coalesce(d2, DATE '1900-01-01'), src, id)) AS title,
                   min(d1) AS first_seen_date, max(d2) AS last_seen_date,
                   count(*) FILTER (WHERE src = 'plan') AS n_plan_events,
                   count(*) FILTER (WHERE src = 'trade') AS n_trades
            FROM a GROUP BY insider_id, issuer_cik
        )
        SELECT insider_id, issuer_cik, insider_cik, insider_name, issuer_name, ticker, title,
               first_seen_date, last_seen_date, n_plan_events, n_trades
        FROM g LEFT JOIN names USING (issuer_cik)""")


def _create_insiders(con) -> None:
    con.execute("""
        CREATE TABLE insiders AS
        WITH p AS (
            SELECT insider_id, insider_cik, insider_name, issuer_cik, insider_title, filing_date AS d, 'plan' AS src, plan_event_id AS id FROM plans
        ), t AS (
            SELECT insider_id, insider_cik, insider_name, issuer_cik, officer_title AS insider_title, filing_date AS d, 'trade' AS src, trade_id AS id FROM trades
        ), a AS (SELECT * FROM p UNION ALL SELECT * FROM t)
        SELECT insider_id,
               max(insider_cik) AS insider_cik,
               max_by(insider_name, (coalesce(d, DATE '1900-01-01'), src, id)) AS insider_name,
               NULL::VARCHAR AS normalized_name,
               string_agg(DISTINCT CAST(issuer_cik AS VARCHAR), ';' ORDER BY CAST(issuer_cik AS VARCHAR)) AS issuer_ciks,
               max_by(insider_title, (coalesce(d, DATE '1900-01-01'), src, id)) FILTER (WHERE src = 'plan') AS latest_title,
               count(*) FILTER (WHERE src = 'plan') AS n_plan_events,
               count(*) FILTER (WHERE src = 'trade') AS n_trades
        FROM a GROUP BY insider_id""")
    rows = con.execute("SELECT insider_id, insider_name FROM insiders").fetchall()
    con.executemany(
        "UPDATE insiders SET normalized_name = ? WHERE insider_id = ?",
        [[normalize_name(n or ""), i] for i, n in rows],
    )


def reconcile(con: duckdb.DuckDBPyConnection, corrections: list[Correction] = ()) -> ReconcileStats:
    """Create filings, plans and trades in ``main`` from the warehouse attached as ``wh``."""
    stats = ReconcileStats()
    tables = _wh_tables(con)
    for t in ("filings", "plan_records"):
        if t not in tables:
            stats.notes.append(f"warehouse has no {t} table")

    events, filings = build_plans(con, tables, stats, corrections)
    n_by_acc: dict[str, int] = defaultdict(int)
    for e in events:
        n_by_acc[e["filing_accession"]] += 1
    filing_rows = [
        {
            "accession": f["accession"],
            "issuer_cik": f["cik"],
            "issuer_name": f["company_name"],
            "ticker": f["ticker"],
            "form": f["form"],
            "filing_date": f["filed_date"],
            "period_of_report": f["period_of_report"],
            "is_amendment": f["is_amendment"],
            "is_inline_xbrl": f["is_inline_xbrl"],
            "has_ecd_xbrl": f["has_ecd_408_tags"],
            "has_item408_passage": f["has_item408_passage"],
            "n_plan_events": n_by_acc.get(f["accession"], 0),
            "superseded_by": f["superseded_by"],
            "source_url": f["source_url"],
        }
        for f in filings
    ]
    for e in events:
        e.setdefault("is_llm_extracted", e.get("extraction_method") == "llm")
        e.setdefault("corrected", False)
        e.setdefault("correction_ids", None)
        e.setdefault("n_trades_linked", None)
    _create_from_dicts(con, "filings", filing_rows)
    _create_from_dicts(con, "plans", events)
    _create_trades(con, tables, stats)
    return stats


def split_trades(con: duckdb.DuckDBPyConnection) -> None:
    """Move trades with no sign of a plan to ``other_trades``. Runs last: everything else needs all trades."""
    con.execute(f"""
        CREATE OR REPLACE TABLE other_trades AS SELECT * FROM trades
        WHERE trade_id NOT IN (SELECT trade_id FROM plan_trade_links)
          AND NOT coalesce(footnote_mentions_plan, FALSE) AND footnote_plan_adoption_date IS NULL
          AND NOT (coalesce(rule_10b5_1_checkbox, FALSE)
                   AND coalesce(transaction_code, '') NOT IN {CHECKBOX_SAYS_NOTHING})""")
    con.execute("DELETE FROM trades WHERE trade_id IN (SELECT trade_id FROM other_trades)")


def build_dependents(con: duckdb.DuckDBPyConnection, after_links=None) -> None:
    """Create the tables and columns that follow from the (corrected) plans and trades.

    These are plan_trade_links, insiders, insider_companies, footnote_plans, the 8-K and Form 4 rows of filings,
    the trade counts and the plan outcomes.

    ``after_links`` is called between the two, so link corrections can apply before
    the insider counts are taken.
    """
    for t in ("plan_trade_links", "insiders", "insider_companies", "footnote_plans"):
        con.execute(f'DROP TABLE IF EXISTS "{t}"')
    con.execute("DROP TABLE IF EXISTS plan_windows")
    _create_links(con)
    if after_links:
        after_links()
    con.execute("""
        UPDATE plans SET n_trades_linked = CASE WHEN action IN ('adopt', 'modify') THEN coalesce(
            (SELECT count(*) FROM plan_trade_links l WHERE l.plan_id = plans.plan_id), 0) END""")
    _set_outcomes(con)
    _add_plan_filings(con)
    _create_footnote_plans(con)
    _create_insiders(con)
    _create_insider_companies(con)

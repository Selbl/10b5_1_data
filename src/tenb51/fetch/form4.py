"""Form 4 trades, from SEC Insider Transactions Data Sets or single Form 4 XML.

The quarterly data sets (``YYYYqN_form345.zip``) hold tab-separated tables
keyed by ACCESSION_NUMBER: SUBMISSION, REPORTINGOWNER, NONDERIV_TRANS,
DERIV_TRANS, FOOTNOTES and others. Column lookups here are case-insensitive
and tolerate missing columns, because the SEC adds fields over time (the
AFF10B5ONE checkbox flag appeared after the April 2023 Form 4 amendments).
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import defaultdict
from collections.abc import Iterable, Iterator
from datetime import date

from lxml import etree

from tenb51.fetch.dates import parse_date
from tenb51.fetch.passages import KEYWORDS
from tenb51.schema import ExtractionMethod, QueueItem, Section, Trade, make_insider_id, sha256_text

csv.field_size_limit(10**8)

_DAY = r"[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}/\d{1,2}/\d{2,4}|\d{4}-\d{2}-\d{2}"
_FN_DATE = re.compile(rf"(?i)\b(?:adopted|entered\s+into|established|effective)\b[^.;]{{0,80}}?({_DAY})")


FOOTNOTE_HEADER = "Reporting person: {owner}\nFootnote: "

# any written date: "May 3, 2024", "Sept. 3 2024", "5/3/24", "2024-05-03", "June 2021"
_ANY_DATE = re.compile(
    r"(?i)\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b\d{4}-\d{2}-\d{2}\b"
    r"|\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{4}\b"
)


def footnote_passage(owner_names: list[str], text: str) -> str:
    """The footnote as queued for the LLM, with who filed it.

    Form 4 footnotes say "the reporting person", so without the filer's name the model
    has no one to attach the plan to.
    """
    owner = "; ".join(n for n in owner_names if n) or "unknown"
    return FOOTNOTE_HEADER.format(owner=owner) + text


def mentions_plan(text: str | None) -> bool:
    return bool(text and KEYWORDS.search(text))


def states_a_date(passage: str) -> bool:
    """True if a queued footnote writes any date. One that does not ("sold under a Rule 10b5-1
    plan") can tell the LLM nothing the keyword flag on the trade does not already say: on the
    150 labelled 2021 footnotes, the 70 without a date held none of the 65 adoption dates."""
    return bool(_ANY_DATE.search(passage.split("\nFootnote: ", 1)[-1]))


# "adopted prior to February 27, 2023", "adopted ... that will expire on March 3, 2024": not the adoption date
_NOT_ADOPTION = r"\b(?:prior to|before|expir\w*(?: on| date(?: of)?)?|ending(?: on)?|terminat\w+ on|until|through)(?: the)?\s+"
_NOT_ADOPTION_DATE = re.compile(rf"(?i){_NOT_ADOPTION}({_DAY})")
_ANY_DAY = re.compile(rf"({_DAY})")


def not_adoption_dates(text: str | None) -> set[date]:
    """Dates a footnote gives only as a limit or an end, never as the day the plan was adopted."""
    limits = {(m.start(1), parse_date(m.group(1))) for m in _NOT_ADOPTION_DATE.finditer(text or "")}
    if not limits:
        return set()
    at = {pos for pos, _ in limits}
    others = {parse_date(m.group(1)) for m in _ANY_DAY.finditer(text or "") if m.start(1) not in at}
    return {d for _, d in limits if d} - others


def footnote_plan_date(text: str | None) -> date | None:
    """Plan adoption date stated in a footnote, e.g. 'pursuant to a Rule 10b5-1 plan adopted on May 3, 2024'."""
    if not mentions_plan(text):
        return None
    m = _FN_DATE.search(text or "")
    found = parse_date(m.group(1)) if m else None
    return None if found in not_adoption_dates(text) else found


# The same dates as filers also write them: "August 26,2008", "March 8th, 2021", "Febuary 12, 2024", "11-3-16"
_LOOSE_DAY = (
    r"(?!mary)(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*\d{1,2}(?:st|nd|rd|th)?\s*,?\s*(?:19|20)\d\d\b"
    r"|\d{1,2}[/-]\d{1,2}[/-](?:20)?\d\d\b|20\d\d-\d{2}-\d{2}"
)
# Words that give the date to something other than the adoption
_OTHER_EVENT = (
    r"(?!\b(?:vest|grant|report(?!ing\s+(?:person|owner))|disclos|fil(?:ed|ing)|expir|terminat|trust\s+(?:dated|dtd|u)|grats?\b|"
    r"prior\s+to|before|after|between|connection|design|anticipat|due\b|in\s+[a-z]+\s+\d{4}|divorce|through|until|amend|modif|cover|satisf|sale|sold)|(?<!\binc)(?<!\bltd)(?<!\bcorp)(?<!\bco)(?<!l\.p)(?<!\bmr)(?<!\bms)(?<!\bdr)(?<!\bjr)[.;]\s)"
)
_PLAN_MADE = re.compile(
    r"(?:\b(?:plans?|programs?|instructions?|arrangements?)\b|10b-?5-?1(?:\(c\))?(?:\(1\))?(?:\s+(?:sales\s+|trading\s+)?agreement)?)"
    r"[)\"\u201d\u2019'\s,]*(?:\([^)]{0,60}\)[\s,\"]*)?"
    r"(?:(?:which|that|as|was|were|is|had\s+been|has\s+been|been|previously|originally|initially|duly|properly|the|"
    r"reporting\s+person|he|she|they|it|I)\s+){0,6}"
    r"(?:adopted|entered\s+into|established|dated|executed|signed|implemented|created)\b"
    rf"(?:{_OTHER_EVENT}[^;]){{0,110}}?[\s,(]*(?P<day>{_LOOSE_DAY})"
    rf"(?P<more>\s*,?\s*(?:and|&|or|to|through|,)\s*(?:(?:on|as\s+of|dated)\s+)?(?:{_LOOSE_DAY}))?",
    re.I,
)
_AWARD_PLAN = re.compile(
    r"\b(?:incentive|options?|equity|compensation|bonus|award|benefit|retirement|savings|deferred|employee\s+stock\s+purchase)\s+$",
    re.I,
)


def _loose_date(text: str) -> date | None:
    if m := re.match(r"([A-Za-z]{3})[a-z]*\.?\s*(\d{1,2})(?:st|nd|rd|th)?\s*,?\s*(\d{4})$", text.strip()):
        text = f"{m[1]} {m[2]}, {m[3]}"
    return parse_date(re.sub(r"^(\d{1,2})-(\d{1,2})-(\d{2,4})$", r"\1/\2/\3", text.strip()))


def plan_made_date(text: str | None) -> date | None:
    """The one day a footnote gives for making the plan, also in spellings ``footnote_plan_date`` misses.

    For "plan dated March 8th, 2021" or "adopted by the Trust on August 26,2008". None if the
    footnote gives two such days, or the day only as a limit.
    """
    t = " ".join((text or "").split("\nFootnote: ", 1)[-1].split())
    if not mentions_plan(t):
        return None
    found = [m for m in _PLAN_MADE.finditer(t) if not _AWARD_PLAN.search(t[: m.start()])]
    days = {_loose_date(m["day"]) for m in found}
    if len(days) != 1 or any(m["more"] for m in found):
        return None
    day = days.pop()
    return None if day in not_adoption_dates(t) else day


def _bool(v: str | None) -> bool | None:
    if v is None:
        return None
    v = v.strip().lower()
    if v in ("1", "true", "y", "yes", "x"):
        return True
    if v in ("0", "false", "n", "no"):
        return False
    return None


def _float(v: str | None) -> float | None:
    if v is None or not v.strip():
        return None
    try:
        return float(v.replace(",", "").replace("$", ""))
    except ValueError:
        return None


def _int(v: str | None) -> int | None:
    try:
        return int(v) if v and v.strip() else None
    except ValueError:
        return None


class _Row(dict):
    def g(self, *names: str) -> str | None:
        for n in names:
            v = self.get(n.upper())
            if v is not None and v != "":
                return v
        return None


def _read_tsv(zf: zipfile.ZipFile, stem: str) -> Iterator[_Row]:
    names = {n.rsplit("/", 1)[-1].upper(): n for n in zf.namelist()}
    member = names.get(f"{stem}.TSV")
    if not member:
        return
    with zf.open(member) as fh:
        reader = csv.DictReader(
            io.TextIOWrapper(fh, encoding="utf-8", errors="replace"), delimiter="\t", quoting=csv.QUOTE_NONE
        )
        for r in reader:
            yield _Row(
                {(k or "").strip().upper(): (v.strip() if isinstance(v, str) else v) for k, v in r.items()}
            )


def _fn_ids(row: _Row) -> list[str]:
    ids: set[str] = set()
    for k, v in row.items():
        if k.endswith("_FN") and v:
            ids.update(x.strip() for x in v.split(",") if x.strip())
    return sorted(ids)


def parse_insider_dataset(data: bytes, source_url: str | None = None) -> tuple[list[Trade], list[QueueItem]]:
    """Trades (non-derivative and derivative) and plan-related footnotes from one quarterly zip."""
    zf = zipfile.ZipFile(io.BytesIO(data))
    subs = {r["ACCESSION_NUMBER"]: r for r in _read_tsv(zf, "SUBMISSION")}
    owners: dict[str, list[_Row]] = defaultdict(list)
    for r in _read_tsv(zf, "REPORTINGOWNER"):
        owners[r["ACCESSION_NUMBER"]].append(r)
    notes: dict[str, dict[str, str]] = defaultdict(dict)
    for r in _read_tsv(zf, "FOOTNOTES"):
        notes[r["ACCESSION_NUMBER"]][r.g("FOOTNOTE_ID") or ""] = r.g("FOOTNOTE_TXT") or ""

    trades: list[Trade] = []
    for table, stem, sk in (
        ("nonderiv", "NONDERIV_TRANS", "NONDERIV_TRANS_SK"),
        ("deriv", "DERIV_TRANS", "DERIV_TRANS_SK"),
    ):
        for r in _read_tsv(zf, stem):
            acc = r["ACCESSION_NUMBER"]
            sub = subs.get(acc)
            if sub is None:
                continue
            form = sub.g("DOCUMENT_TYPE") or "4"
            if not form.startswith("4"):
                continue
            fn_ids = _fn_ids(r)
            fn_texts = [notes[acc].get(i, "") for i in fn_ids]
            plan_fns = [t for t in fn_texts if mentions_plan(t)]
            issuer = _int(sub.g("ISSUERCIK")) or 0
            owns = owners.get(acc) or [_Row()]
            for j, o in enumerate(owns):
                trades.append(
                    _trade_from_rows(
                        acc,
                        table,
                        _row_key(None, r.g(sk) or str(len(trades)), j, len(owns)),
                        r,
                        sub,
                        o,
                        issuer,
                        form,
                        fn_ids,
                        plan_fns,
                        source_url,
                    )
                )
    queue = [
        QueueItem(
            accession=acc,
            cik=_int(subs[acc].g("ISSUERCIK")) or 0,
            form=subs[acc].g("DOCUMENT_TYPE") or "4",
            filed_date=parse_date(subs[acc].g("FILING_DATE")) or date.min,
            section=Section.form4_footnote,
            passage_text=(
                p := footnote_passage([o.g("RPTOWNERNAME") or "" for o in owners.get(acc, [])], txt)
            ),
            passage_sha256=sha256_text(p),
            footnote_id=fid,
            source_url=source_url,
        )
        for acc, fns in notes.items()
        if acc in subs and (subs[acc].g("DOCUMENT_TYPE") or "4").startswith("4")
        for fid, txt in fns.items()
        if mentions_plan(txt)
    ]
    return trades, queue


def _row_key(table: str | None, row, owner: int, n_owners: int) -> str:
    """Key of one trade row: the transaction, plus which reporting owner when a Form 4 has several.

    A joint filing (an executive and their fund, say) repeats each transaction once per owner,
    so the transaction alone does not identify the row.
    """
    key = f"{row}" if table is None else f"{table}:{row}"
    return f"{key}:o{owner}" if n_owners > 1 else key


def _trade_from_rows(acc, table, row_key, r, sub, o, issuer, form, fn_ids, plan_fns, source_url) -> Trade:
    rel = (o.g("RPTOWNER_RELATIONSHIP") or "").lower()
    owner_cik = _int(o.g("RPTOWNERCIK"))
    owner_name = o.g("RPTOWNERNAME") or ""
    fn_date = next((d for d in (footnote_plan_date(t) for t in plan_fns) if d), None)
    return Trade(
        accession=acc,
        source_url=source_url,
        extraction_method=ExtractionMethod.form4_xml,
        issuer_cik=issuer,
        issuer_ticker=sub.g("ISSUERTRADINGSYMBOL"),
        owner_cik=owner_cik,
        owner_name=owner_name,
        insider_id=make_insider_id(owner_name, issuer, owner_cik),
        is_director="director" in rel if rel else None,
        is_officer="officer" in rel if rel else None,
        is_ten_percent_owner=("tenpercent" in rel.replace(" ", "") or "10%" in rel) if rel else None,
        officer_title=o.g("RPTOWNER_TITLE"),
        table=table,
        row_key=f"{table}:{row_key}",
        security_title=r.g("SECURITY_TITLE"),
        transaction_date=parse_date(r.g("TRANS_DATE")),
        transaction_code=r.g("TRANS_CODE"),
        shares=_float(r.g("TRANS_SHARES")),
        price=_float(r.g("TRANS_PRICEPERSHARE")),
        acquired_disposed=r.g("TRANS_ACQUIRED_DISP_CD"),
        shares_owned_after=_float(r.g("SHRS_OWND_FOLWNG_TRANS")),
        direct_indirect=r.g("DIRECT_INDIRECT_OWNERSHIP"),
        form=form,
        filed_date=parse_date(sub.g("FILING_DATE")),
        aff10b5one=_bool(sub.g("AFF10B5ONE")),
        footnote_ids=fn_ids,
        footnote_mentions_plan=bool(plan_fns),
        footnote_plan_date=fn_date,
    )


# ------------------------------------------------------------ single Form 4 XML


def _x(el, path: str) -> str | None:
    found = el.find(path)
    if found is None:
        return None
    v = found.find("value")
    t = (v.text if v is not None else found.text) or ""
    return t.strip() or None


def _xml_fn_ids(el) -> list[str]:
    return sorted({f.get("id") for f in el.iter("footnoteId") if f.get("id")})


def parse_form4_xml(
    xml: bytes | str, *, accession: str, filed_date: date | None = None, source_url: str | None = None
) -> tuple[list[Trade], list[QueueItem]]:
    """Parse one ownershipDocument (the XML primary document of a Form 4)."""
    if isinstance(xml, str):
        xml = xml.encode("utf-8")
    root = etree.fromstring(xml, etree.XMLParser(recover=True, resolve_entities=False, no_network=True))
    form = _x(root, "documentType") or "4"
    issuer = _int(_x(root, "issuer/issuerCik")) or 0
    ticker = _x(root, "issuer/issuerTradingSymbol")
    aff = _bool(_x(root, "aff10b5One"))
    notes = {f.get("id"): " ".join("".join(f.itertext()).split()) for f in root.iter("footnote")}
    owners = root.findall("reportingOwner")
    owner_names = [_x(o, "reportingOwnerId/rptOwnerName") or "" for o in owners]
    trades: list[Trade] = []
    for table, path in (
        ("nonderiv", "nonDerivativeTable/nonDerivativeTransaction"),
        ("deriv", "derivativeTable/derivativeTransaction"),
    ):
        for i, t in enumerate(root.findall(path)):
            fn_ids = _xml_fn_ids(t)
            plan_fns = [notes.get(f, "") for f in fn_ids if mentions_plan(notes.get(f))]
            for j, o in enumerate(owners):
                rel = o.find("reportingOwnerRelationship")
                ocik = _int(_x(o, "reportingOwnerId/rptOwnerCik"))
                oname = _x(o, "reportingOwnerId/rptOwnerName") or ""
                trades.append(
                    Trade(
                        accession=accession,
                        source_url=source_url,
                        extraction_method=ExtractionMethod.form4_xml,
                        issuer_cik=issuer,
                        issuer_ticker=ticker,
                        owner_cik=ocik,
                        owner_name=oname,
                        insider_id=make_insider_id(oname, issuer, ocik),
                        is_director=_bool(_x(rel, "isDirector")) if rel is not None else None,
                        is_officer=_bool(_x(rel, "isOfficer")) if rel is not None else None,
                        is_ten_percent_owner=_bool(_x(rel, "isTenPercentOwner")) if rel is not None else None,
                        officer_title=_x(rel, "officerTitle") if rel is not None else None,
                        table=table,
                        row_key=_row_key(table, i, j, len(owners)),
                        security_title=_x(t, "securityTitle"),
                        transaction_date=parse_date(_x(t, "transactionDate")),
                        transaction_code=_x(t, "transactionCoding/transactionCode"),
                        shares=_float(_x(t, "transactionAmounts/transactionShares")),
                        price=_float(_x(t, "transactionAmounts/transactionPricePerShare")),
                        acquired_disposed=_x(t, "transactionAmounts/transactionAcquiredDisposedCode"),
                        shares_owned_after=_float(
                            _x(t, "postTransactionAmounts/sharesOwnedFollowingTransaction")
                        ),
                        direct_indirect=_x(t, "ownershipNature/directOrIndirectOwnership"),
                        form=form,
                        filed_date=filed_date,
                        aff10b5one=aff,
                        footnote_ids=fn_ids,
                        footnote_mentions_plan=bool(plan_fns),
                        footnote_plan_date=next((d for d in map(footnote_plan_date, plan_fns) if d), None),
                    )
                )
    queue = [
        QueueItem(
            accession=accession,
            cik=issuer,
            form=form,
            filed_date=filed_date or date.min,
            section=Section.form4_footnote,
            passage_text=(p := footnote_passage(owner_names, txt)),
            passage_sha256=sha256_text(p),
            footnote_id=fid,
            source_url=source_url,
        )
        for fid, txt in notes.items()
        if mentions_plan(txt)
    ]
    return trades, queue


def plan_trades(trades: Iterable[Trade]) -> list[Trade]:
    """Trades flagged as plan trades by the checkbox or a footnote."""
    return [t for t in trades if t.aff10b5one or t.footnote_mentions_plan]

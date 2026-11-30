"""Read Item 408(a) trading-arrangement tags (SEC ECD taxonomy) from Inline XBRL.

Element names follow the ECD Taxonomy Guide (2025-03-17), Section 13:
flags Rule10b51ArrAdoptedFlag / NonRule10b51ArrAdoptedFlag /
Rule10b51ArrTrmntdFlag / NonRule10b51ArrTrmntdFlag, plus TrdArrIndName,
TrdArrIndTitle, TrdArrAdoptionDate, TrdArrTerminationDate,
TrdArrExpirationDate, TrdArrDuration, TrdArrSecuritiesAggAvailAmt and the
MtrlTermsOfTrdArrTextBlock. Individuals and arrangements are separated by
explicit members on ecd:IndividualAxis and ecd:TradingArrAxis; either or both
may be used, or neither when a filer reports one person.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from lxml import etree

from tenb51.fetch.dates import parse_date
from tenb51.schema import Action, ArrangementType, ExtractionMethod, PlanRecord

IX_NS = "http://www.xbrl.org/2013/inlineXBRL"
XBRLI_NS = "http://www.xbrl.org/2003/instance"
XBRLDI_NS = "http://xbrl.org/2006/xbrldi"

AXES = ("IndividualAxis", "TradingArrAxis")
FLAGS = {
    "Rule10b51ArrAdoptedFlag": (Action.adopt, ArrangementType.rule10b5_1),
    "NonRule10b51ArrAdoptedFlag": (Action.adopt, ArrangementType.non_rule10b5_1),
    "Rule10b51ArrTrmntdFlag": (Action.terminate, ArrangementType.rule10b5_1),
    "NonRule10b51ArrTrmntdFlag": (Action.terminate, ArrangementType.non_rule10b5_1),
}
ITEM408_ELEMENTS = set(FLAGS) | {
    "TrdArrIndName",
    "TrdArrIndTitle",
    "TrdArrAdoptionDate",
    "TrdArrTerminationDate",
    "TrdArrExpirationDate",
    "TrdArrDuration",
    "TrdArrSecuritiesAggAvailAmt",
    "MtrlTermsOfTrdArrTextBlock",
}
_TRUE = {"true", "yes", "x", "☒", "✓", "✔", "1"}
_FALSE = {"false", "no", "☐", "0", ""}


@dataclass
class Fact:
    name: str  # ECD local name
    context: str
    value: str
    fmt: str | None = None


@dataclass
class Item408Result:
    has_tags: bool = False
    records: list[PlanRecord] = field(default_factory=list)
    text_block: str | None = None
    facts: list[Fact] = field(default_factory=list)
    unresolved_groups: list[str] = field(default_factory=list)


def _local(qname: str) -> tuple[str | None, str]:
    if ":" in qname:
        p, n = qname.split(":", 1)
        return p, n
    return None, qname


def _is_ecd(el: etree._Element, qname: str) -> bool:
    prefix, _ = _local(qname)
    uri = el.nsmap.get(prefix) if prefix else None
    return bool(uri and "xbrl.sec.gov/ecd" in uri) or prefix == "ecd"


def _text(el: etree._Element) -> str:
    parts: list[str] = []

    def walk(e):
        if (
            isinstance(e.tag, str)
            and etree.QName(e).localname == "exclude"
            and etree.QName(e).namespace == IX_NS
        ):
            if e.tail:
                parts.append(e.tail)
            return
        if e.text:
            parts.append(e.text)
        for c in e:
            walk(c)
        if e is not el and e.tail:
            parts.append(e.tail)

    walk(el)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def parse_html(html: bytes | str) -> etree._Element:
    if isinstance(html, str):
        html = html.encode("utf-8")
    parser = etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False, no_network=True)
    root = etree.fromstring(html, parser)
    if root is None:
        raise ValueError("not parseable as XHTML")
    return root


def _contexts(root) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for ctx in root.iter(f"{{{XBRLI_NS}}}context"):
        dims: dict[str, str] = {}
        for m in ctx.iter(f"{{{XBRLDI_NS}}}explicitMember", f"{{{XBRLDI_NS}}}typedMember"):
            axis = _local(m.get("dimension", ""))[1]
            if axis in AXES:
                dims[axis] = _local((m.text or "").strip())[1] or _text(m)
        out[ctx.get("id")] = dims
    return out


def _continuations(root) -> dict[str, etree._Element]:
    return {c.get("id"): c for c in root.iter(f"{{{IX_NS}}}continuation")}


def _fact_value(el, conts) -> str:
    val = _text(el)
    nxt, seen = el.get("continuedAt"), set()
    while nxt and nxt in conts and nxt not in seen:
        seen.add(nxt)
        val += " " + _text(conts[nxt])
        nxt = conts[nxt].get("continuedAt")
    return val.strip()


def _flag(f: Fact) -> bool | None:
    fmt = (f.fmt or "").lower()
    # ixt:fixed-true / ixt:fixed-false, and the older ixt:booleantrue / ixt:booleanfalse
    if fmt.endswith(("fixed-true", "booleantrue")):
        return True
    if fmt.endswith(("fixed-false", "booleanfalse")):
        return False
    v = f.value.strip().lower()
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    return None


def _number(f: Fact, scale: str | None, sign: str | None) -> float | None:
    if (f.fmt or "").lower().endswith(("fixed-zero", "zerodash")):
        return 0.0
    s = re.sub(r"[^\d.]", "", f.value)
    if not s:
        return None
    try:
        n = float(s) * (10 ** int(scale or 0))
    except ValueError:
        return None
    return -n if sign == "-" else n


def extract_item408(
    html: bytes | str, *, accession: str, cik: int, source_url: str | None = None
) -> Item408Result:
    res = Item408Result()
    try:
        root = parse_html(html)
    except (ValueError, etree.XMLSyntaxError):
        return res
    ctx = _contexts(root)
    conts = _continuations(root)
    groups: dict[tuple, dict[str, list[tuple[Fact, etree._Element]]]] = defaultdict(lambda: defaultdict(list))

    for tag in ("nonNumeric", "nonFraction"):
        for el in root.iter(f"{{{IX_NS}}}{tag}"):
            qn = el.get("name", "")
            if not _is_ecd(el, qn):
                continue
            name = _local(qn)[1]
            if name not in ITEM408_ELEMENTS:
                continue
            res.has_tags = True
            value = _fact_value(el, conts)
            if name == "TrdArrIndName":
                value = _complete_name(el, value)
            f = Fact(name, el.get("contextRef", ""), value, el.get("format"))
            res.facts.append(f)
            if name == "MtrlTermsOfTrdArrTextBlock":
                if not res.text_block or len(f.value) > len(res.text_block):
                    res.text_block = f.value
                continue
            dims = ctx.get(f.context, {})
            key = tuple((a, dims[a]) for a in AXES if a in dims)
            groups[key][name].append((f, el))

    def first(g, name):
        return g[name][0][0].value if g.get(name) else None

    def has_event(g) -> bool:
        return any(_flag(f) for flag in FLAGS for f, _ in g.get(flag, [])) or bool(
            g.get("TrdArrAdoptionDate") or g.get("TrdArrTerminationDate")
        )

    # Individual-only groups ("parents") and their IndividualAxis x TradingArrAxis children.
    # A child with its own flag or date is a separate arrangement and inherits whatever it
    # lacks (name, title, dates, flags) from its parent. A child without one is a tranche of
    # the parent's arrangement (Loews tags one expiry per SAR tranche): its expiration and
    # amount are folded into the parent, which is then reported once.
    tranche_amounts: dict[tuple, list] = defaultdict(list)
    skip: set[tuple] = set()
    for key in list(groups):
        k = dict(key)
        if "IndividualAxis" not in k or "TradingArrAxis" not in k:
            continue
        pkey = (("IndividualAxis", k["IndividualAxis"]),)
        parent, child = groups.get(pkey), groups[key]
        if parent is None:
            continue
        if has_event(child):
            for name, facts in parent.items():
                if name not in child:
                    child[name] = list(facts)
            skip.add(pkey)
        else:
            parent["TrdArrExpirationDate"].extend(child.get("TrdArrExpirationDate", []))
            tranche_amounts[pkey].extend(child.get("TrdArrSecuritiesAggAvailAmt", []))
            skip.add(key)

    for key, g in groups.items():
        if key in skip:
            continue
        k = dict(key)
        ind = k.get("IndividualAxis")
        name = first(g, "TrdArrIndName")
        title = first(g, "TrdArrIndTitle")
        adopt_d = parse_date(first(g, "TrdArrAdoptionDate"))
        term_d = parse_date(first(g, "TrdArrTerminationDate"))
        exp_dates = [d for f, _ in g.get("TrdArrExpirationDate", []) if (d := parse_date(f.value))]
        exp_d = max(exp_dates) if exp_dates else None
        dur = first(g, "TrdArrDuration")
        agg = None
        if g.get("TrdArrSecuritiesAggAvailAmt"):
            f, el = g["TrdArrSecuritiesAggAvailAmt"][0]
            agg = _number(f, el.get("scale"), el.get("sign"))
        elif tranche_amounts.get(key):
            parts = [_number(f, el.get("scale"), el.get("sign")) for f, el in tranche_amounts[key]]
            agg = sum(x for x in parts if x is not None) if any(x is not None for x in parts) else None

        events: list[tuple[Action, ArrangementType]] = []
        for flag, ev in FLAGS.items():
            if any(_flag(f) for f, _ in g.get(flag, [])):
                events.append(ev)
        if not events:
            if adopt_d:
                events.append((Action.adopt, ArrangementType.unknown))
            if term_d:
                events.append((Action.terminate, ArrangementType.unknown))
        if not events:
            continue  # e.g. filing-level "false" flags: nothing adopted or terminated
        # the same person tagged as both a Rule 10b5-1 and a non-Rule 10b5-1 adoption (or
        # termination) without a TradingArrAxis split is usually a filer tagging slip
        conflicting = any(
            (act, ArrangementType.rule10b5_1) in events and (act, ArrangementType.non_rule10b5_1) in events
            for act in (Action.adopt, Action.terminate)
        )
        member = "|".join(f"{a}={m}" for a, m in key) or None
        if not name:
            res.unresolved_groups.append(member or "(no dimensions)")
            name = _humanize_member(ind) if ind else None
        if not name:
            continue
        for action, atype in events:
            res.records.append(
                PlanRecord(
                    accession=accession,
                    cik=cik,
                    source_url=source_url,
                    extraction_method=ExtractionMethod.xbrl,
                    insider_name=name,
                    insider_title=title,
                    action=action,
                    arrangement_type=atype,
                    plan_date=adopt_d if action == Action.adopt else (term_d or adopt_d),
                    plan_end_date=exp_d,
                    duration_text=dur,
                    aggregate_shares=agg,
                    xbrl_member=member,
                    needs_review=conflicting or not first(g, "TrdArrIndName"),
                )
            )
    return res


_CUT_INITIAL = re.compile(r"(^|\s)[A-Z]$")
_NAME_REST = re.compile(r"^\.\s*([A-Z][\w'’\-]+(?:\s+(?:[A-Z][\w'’\-]+|Jr\.?|Sr\.?|I{1,3}|IV))*)")


def _complete_name(el, value: str) -> str:
    """'David R' + '. Epstein, Director' in the text after the tag -> 'David R. Epstein'.

    Seen live (Tempus AI 10-Q, Nov 2024): the tag closed before the middle initial's period.
    """
    if not _CUT_INITIAL.search(value):
        return value
    after = "".join(el.xpath("following::text()[position() <= 3]"))
    m = _NAME_REST.match(after)
    return f"{value}. {m.group(1)}" if m else value


def _humanize_member(member: str | None) -> str | None:
    """'JaneQDoeMember' -> 'Jane Q Doe' (last resort when no name fact is tagged)."""
    if not member:
        return None
    base = re.sub(r"Member$", "", member)
    words = re.findall(r"[A-Z][a-z]*|[a-z]+|\d+", base)
    return " ".join(words) or None

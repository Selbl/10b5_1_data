"""Read what a passage says about a plan that no other column holds, with fixed rules and no model.

Before Item 408 many filings name an insider's plan without its adoption date, but give another
date: when the company announced it, the month it was adopted, or when trading starts. These
go to ``announced_date`` and ``notes``. Each rule looks at one sentence at a time, and only at a
sentence about this insider's plan; two different answers for one plan count as none.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, fields
from functools import lru_cache

from tenb51.schema import normalize_name

_MONTHS = "january february march april may june july august september october november december".split()
_MONTH = r"(?:jan(?:uary|\.)?|feb(?:ruary|\.)?|mar(?:ch|\.)?|apr(?:il|\.)?|may|june?|july?|aug(?:ust|\.)?|" \
    r"sept?(?:ember|\.)?|oct(?:ober|\.)?|nov(?:ember|\.)?|dec(?:ember|\.)?)"  # fmt: skip
_DAY = rf"(?P<m>{_MONTH})\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y>(?:19|20)\d\d)\b|" \
    r"(?P<nm>\d{1,2})/(?P<nd>\d{1,2})/(?P<ny>(?:19|20)\d\d|\d\d)\b"  # fmt: skip
_DATE = re.compile(_DAY, re.I)
_PERIOD = re.compile(
    rf"\b(?:in|during)\s+(?:(?P<part>early|mid|late)[\s-]+)?(?:the\s+month\s+of\s+)?(?P<m>{_MONTH})(?:\s+of)?,?\s+"
    r"(?P<y>20\d\d)\b|\b(?:in|during)\s+the\s+(?:company.s\s+|our\s+)?(?P<fiscal>fiscal\s+)?"
    r"(?P<q>first|second|third|fourth)\s+(?:fiscal\s+)?quarter\s+of\s+(?P<fy>fiscal\s+(?:year\s+)?)?(?P<qy>20\d\d)\b",
    re.I,
)
_TWO_PERIODS = re.compile(rf"\s*,?\s*(?:and|or|through|to)\s+(?:in\s+)?(?:early\s+|late\s+)?{_MONTH}\s", re.I)
_PLAN = re.compile(
    r"10b[-\s(]*5[-\s()]*1\b|\b(?:trading|selling|sales?|stock|diversification|purchase|disposition)\s+"
    r"(?:plans?|programs?|arrangements?)\b|\bplans?\b",
    re.I,
)
_INSIDERS = re.compile(r"\b(?:officers?|directors?|executives?|insiders?|chairman|president)\b", re.I)
_BUYBACK = re.compile(r"\b(?:re-?purchas|buy-?\s?back)", re.I)
_ANNOUNCE = re.compile(
    r"\b(?:announc(?:ed|es|ing|e)|disclosed|publicly\s+reported|(?:issued|released)\s+a\s+(?:press|news)\s+release|"
    r"press\s+release|(?:filed|furnished)\s+(?:a|its)\s+(?:current\s+)?report|"
    r"(?:filed|furnished)\s+(?:a|its)\s+(?:current\s+report\s+on\s+)?form\s+8-k|(?:the\s+company|we)\s+reported)\b",
    re.I,
)
_NOTIFIED = re.compile(r"\b(?:notified|informed|advised)\b", re.I)
_ADOPT = r"adopt(?:ed|s|ion)?|enter(?:ed|s|ing)?\s+into|establish(?:ed|es)?|implement(?:ed)?|set\s+up|initiated|put\s+in\s+place"
_ACTED = {
    "adopt": re.compile(rf"\b(?:{_ADOPT})\b(?!\s+by\s+the\s+(?:SEC|Securities|Commission|U\.?S)\b)", re.I),
    "modify": re.compile(r"\b(?:(?<!as )amend(?:ed|ment)?|modif(?:ied|ication)|extended|revised)\b", re.I),
    "terminate": re.compile(r"\b(?:terminat(?:ed|ion)|cancell?ed|cancellation|discontinued)\b", re.I),
}
_DATED_ACT = {
    k: re.compile(
        p.pattern
        + r"|\b(?:signed|executed|created)\b|\bplans?,?\s+(?:(?:which|that)\s+)?(?:is\s+|are\s+|becomes?\s+)?(?=dated\b|effective\b)",
        re.I,
    )
    for k, p in _ACTED.items()
}
_ANY_ACT = re.compile("|".join(p.pattern for p in _ACTED.values()), re.I)
_START = re.compile(
    r"\b(?:commenc(?:e|es|ed|ing)|begin(?:s|ning)?|start(?:s|ed|ing)?|into\s+effect)\s+"
    r"(?:(?:no|not)\s+(?:earlier|sooner)\s+than\s+(?:[^\s.;]+\s+){0,8}?(?:on\s+)?|on\s+or\s+(?:about|after)\s+|on\s+|after\s+|as\s+of\s+)?"
    rf"(?:{_DAY})",
    re.I,
)
_DEAL = re.compile(r"\b(?:sell|sale|exercise|purchase|buy|diversif\w+)\b", re.I)
# Another date sits between a verb and the plan's own: "established a plan for options expiring in March".
_OTHER_DATE = re.compile(
    r"\b(?:expir|end(?:s|ing)?\b|begin|commenc|start|grant|until|through|vest|terminat|sales?\s+(?:will|may)|acquir|complet)",
    re.I,
)
# A sentence about an earlier plan of the same person, not the one this event reports.
_EARLIER_PLAN = re.compile(
    r"\b(?:previous|prior|similar|existing|earlier|expired|expiring|replac(?:e|es|ed|ing))\s+(?:\S+\s+){0,4}(?:plans?|programs?)\b",
    re.I,
)
_ENDED = re.compile(
    r"\b(?:has|have|had|was|were)\s+(?:been\s+)?(?:\w+\s+)?(?:terminated|expired|completed|cancell?ed|concluded)\b",
    re.I,
)
_NOT_A_TRADING_PLAN = re.compile(
    r"\bplans?\s+of\s+(?:merger|reorgani[sz]ation|arrangement)\b|"
    r"\b(?:options?|incentive|compensation|bonus|benefits?|retirement|401\(k\)|repurchase|buyback)"
    r"\s+(?:plans?|programs?)\b",
    re.I,
)
_BACK_REFERENCE = re.compile(
    r"\b(?:as|previously|(?:which|that)\s+(?:was|were))\s+(?:previously\s+)?(?:announced|disclosed|reported)\b",
    re.I,
)
_EFFECTIVE = re.compile(rf"\bplans?\b[^.;]{{0,30}}?\beffective\s+(?:on\s+|as\s+of\s+)?(?:{_DAY})", re.I)
_TODAY = re.compile(r"\bannounc(?:ed|es|ing)\s+today\b|\btoday\s+(?:announc|issued)", re.I)
_EVENT_DATE = re.compile(rf"\bevent\s+reported\s*\)?\s*:?\s*\|?\s*(?:{_DAY})", re.I)
_TRADE_FORM = re.compile(r"\bforms?\s+(?:4|144)\b", re.I)
_HEADER = re.compile(r"^.*(?:earliest\s+event\s+reported|\bitem\s+\d\.\d\d\.?)", re.I)
_ABBREVIATION = re.compile(
    r"(?:\b(?:mr|mrs|ms|dr|jr|sr|esq|inc|corp|co|ltd|no|vs|st|u\.s|ph\.d|m\.d|jan|feb|mar|apr|aug|sept?|oct|nov|dec)|\b[a-z])\.$",
    re.I,
)


@dataclass(frozen=True)
class Context:
    announced_date: dt.date | None = None
    notified_date: dt.date | None = None
    action_period: str | None = None  # as "2006-02", "the first quarter of 2008"
    start_date: dt.date | None = None


@lru_cache(maxsize=64)  # a passage is read once for each insider it names
def sentences(text: str) -> tuple[str, ...]:
    text = re.sub(r"\s+", " ", text)
    start = 0
    out = []
    for m in re.finditer(r"[.;][\"”)]?\s+(?=[A-Z\"“(])", text):
        if not _ABBREVIATION.search(text[start : m.start() + 1]):
            out.append(text[start : m.end()].strip())
            start = m.end()
    return (*out, text[start:].strip())


def _as_date(m: re.Match) -> dt.date | None:
    g = m.groupdict()
    try:
        if g["m"]:
            return dt.date(int(g["y"]), _month(g["m"]), int(g["d"]))
        y = int(g["ny"])
        return dt.date(y if y > 99 else 2000 + y, int(g["nm"]), int(g["nd"]))
    except ValueError:
        return None


def _month(name: str) -> int:
    return next(i for i, m in enumerate(_MONTHS, 1) if m.startswith(name.lower()[:3]))


def dates_in(text: str) -> set[dt.date]:
    """Every full date in ``text``."""
    return {d for d in map(_as_date, _DATE.finditer(text)) if d}


def _surname(name: str) -> str | None:
    words = [w for w in normalize_name(name.split(",")[0]).split() if len(w) > 1]
    return words[-1] if words else None


def _only(values: Iterable) -> object | None:
    found = {v for v in values if v}
    return found.pop() if len(found) == 1 else None


def _dates_near(verb: re.Pattern, s: str) -> Iterator[dt.date]:
    """Dates that belong to ``verb``: "On May 13, 2002, the Company announced", "announced on May 13, 2002"."""
    dates = list(_DATE.finditer(s))
    for v in verb.finditer(s):
        for d in dates:
            before = d.end() <= v.start()
            between = s[d.end() : v.start()] if before else s[v.end() : d.start()]
            if len(between) > (150 if before else 60) or _ANY_ACT.search(between) or _DATE.search(between):
                continue
            if not before and re.search(r"\bthat,?\s+on\s*$|^\s*,\s*on\s*$", between, re.I):
                continue  # "announced that on May 13 she adopted a plan" dates the plan
            if (follows := _DATE.search(s, d.end())) and re.fullmatch(
                r",?\s*(?:and\s*)?", s[d.end() : follows.start()]
            ):
                continue  # "in reports filed on March 13, 2009 and June 18, 2008": no telling which
            lead = s[max(0, d.start() - 12) : d.start()].lower()
            today = before and re.search(r"\btoday\s*$", between, re.I)  # a press release's own date
            if (
                today
                or re.search(r"\bon\s*$", lead)
                or (before and d.start() < 3)
                or (
                    # "a press release dated May 13", but not "announced that the trust dated May 13"
                    re.search(r"\bdated(?:\s+as\s+of)?\s*$", lead)
                    and (before or re.search(r"release|report\b|8-k", v[0], re.I))
                )
            ):
                yield _as_date(d)
                break


def _periods(act: re.Pattern, s: str) -> Iterator[str]:
    for p in _PERIOD.finditer(s):
        if _TWO_PERIODS.match(s, p.end()):  # "in December 2003 and January 2004, A and B adopted"
            continue
        for a in act.finditer(s):
            before = p.end() <= a.start()
            between = s[p.end() : a.start()] if before else s[a.end() : p.start()]
            if (
                len(between) <= (700 if before else 160)
                and not _OTHER_DATE.search(between)
                and not re.search(r"[;|]", between)
            ):
                yield _period(p)
                break


def _period(p: re.Match) -> str:
    if p["m"]:
        return f"{p['part'].lower() + ' ' if p['part'] else ''}{p['y']}-{_month(p['m']):02d}"
    fiscal = "fiscal " if p["fiscal"] or p["fy"] else ""
    return f"the {p['q'].lower()} quarter of {fiscal}{p['qy']}"


def read_context(
    passage: str, name: str, action: str, *, filed: dt.date | None, action_date: dt.date | None = None,
    others: Iterable[str] = (),
) -> Context:  # fmt: skip
    """What ``passage`` says about the plan of ``name``. ``others``: the other insiders it reports a plan of."""
    surname = _surname(name)
    rest = {o for o in map(_surname, others) if o and o != surname}
    alone = not rest
    act = _ACTED[action]
    announced, notified, periods, starts = [], [], [], []
    lead_in: list[
        tuple[int, dt.date | None]
    ] = []  # announced deals of this insider, before the plan is named
    lead_dates = []
    for i, s in enumerate(sentences(passage)):
        s = _HEADER.sub("", s)
        if not _PLAN.search(_NOT_A_TRADING_PLAN.sub("", s)):
            # "On May 1 the Company announced that Ms. Doe intends to exercise her options. She expects
            # to sell the shares via a 10b5-1 plan."
            if action == "adopt" and surname in normalize_name(s).split() and _DEAL.search(s):
                lead_in += [(i, d) for d in _dates_near(_ANNOUNCE, s) if not _TRADE_FORM.search(s)]
            continue
        words = set(normalize_name(s).split())
        named = surname in words
        if not named and (_BUYBACK.search(s) or rest & words or not (alone or _INSIDERS.search(s))):
            continue
        if _EARLIER_PLAN.search(s) or (action != "terminate" and _ENDED.search(s)):
            continue
        if named:
            lead_dates += [d for j, d in lead_in if i - j <= 2]
        if action == "adopt" or act.search(s):
            # A plan's end or change has its own announcement, not that of the plan it ends.
            of_plan = action != "adopt" and (_BACK_REFERENCE.search(s) or _ACTED["adopt"].search(s))
            if not of_plan and not _TRADE_FORM.search(s):  # "filed a Form 4 which disclosed sales"
                found = list(_dates_near(_ANNOUNCE, s))
                if not found and _TODAY.search(s) and (event := _EVENT_DATE.search(passage)):
                    # "announced today", in an 8-K filed on the day of its event. An earlier event may be
                    # the adoption itself.
                    found = [d for d in [_as_date(event)] if d == filed]
                announced += [(named, d) for d in found]
            if act.search(s):  # not "was informed that she sold shares under the plan"
                notified += [(named, d) for d in _dates_near(_NOTIFIED, s)]
            if not action_date:
                periods += [(named, p) for p in _periods(act, s)]
        if action != "terminate" and (named or alone):
            # not "during the period beginning February 1 and ending February 3, each adopted a plan"
            starts += [(named, _as_date(m)) for m in _START.finditer(s) if not act.search(s, m.end())]
            # "adopted a plan effective December 3": when trading starts, if that is still to come
            later = [_as_date(m) for m in _EFFECTIVE.finditer(s)]
            starts += [(named, d) for d in later if d and filed and d > filed]

    def pick(found: list[tuple[bool, object]]):
        own = [v for named, v in found if named]
        return _only(own or [v for _, v in found])

    def past(d: dt.date | None) -> dt.date | None:
        ok = d and d.year >= 2000 and (not filed or d <= filed) and (not action_date or d >= action_date)
        return d if ok else None

    period = pick(periods)
    month = period and re.search(r"(\d{4})-(\d\d)$", period)
    if month and filed and (int(month[1]), int(month[2])) > (filed.year, filed.month):
        period = None
    told, start = past(pick(notified)), pick(starts)
    return Context(
        past(pick(announced) if announced else _only(lead_dates)),
        told if told != action_date else None,
        period,
        start if start and (not action_date or start > action_date) else None,
    )


_LINKS_DATE = re.compile(r"\b(?:on|of|dated|effective|as\s+of)\s*(?:or\s+about\s+)?$", re.I)
_NAMES_RELEASE = re.compile(r"\b(?:release|report|8-k|regarding|announc\w+|reported|disclosed)\b", re.I)


def says_when(passage: str, action: str, day: dt.date) -> bool:
    """Whether ``passage`` ties ``day`` to the adoption (or other ``action``) itself.

    False for "On May 1 the Company announced that she has adopted a plan": May 1 is then the date
    of the announcement only. Used where a model gave the announcement date as the plan's date.
    """
    act = _DATED_ACT[action]
    for s in sentences(passage):
        s = _HEADER.sub("", s)
        if not _PLAN.search(_NOT_A_TRADING_PLAN.sub("", s)) or "duly authorized" in s:
            continue
        for d in _DATE.finditer(s):
            # "announced on May 1 that she adopted", "a press release dated May 1", "On May 1 the Company announced"
            if _as_date(d) != day or _NAMES_RELEASE.search(s[max(0, d.start() - 40) : d.start()]):
                continue
            for a in act.finditer(s):
                before = d.end() <= a.start()
                between = s[d.end() : a.start()] if before else s[a.end() : d.start()]
                if len(between) > 250 or _NAMES_RELEASE.search(between) or _DATE.search(between):
                    continue
                if before:
                    # not "CONTACT: May 1, 2008 | Jane Doe Adopts Trading Plan", a press release's own date
                    if d.start() < 3 or re.search(r"\b(?:on|effective|as\s+of)\s*$", s[: d.start()], re.I):
                        return True
                    continue
                if _LINKS_DATE.search(s[: d.start()]) and not _ANNOUNCE.search(s[d.end() :][:200]):
                    return True
    return False


CONTEXT_FIELDS = tuple(f.name for f in fields(Context))


def share_context(kept: dict, repeats: list[dict]) -> None:
    """Give the kept row of a repeated plan what only its other disclosures say."""
    for f in CONTEXT_FIELDS:
        if kept.get(f):
            continue
        value = next((e[f] for e in repeats if e.get(f)), None)
        if f != "action_period" and value and kept["action_date"] and value < kept["action_date"]:
            value = None
        kept[f] = value
    # Intended in one filing and adopted in another: adopted.
    kept["intended_only"] = all(e.get("intended_only") for e in [kept, *repeats])


_ACTION_WORD = {"adopt": "Adopted", "modify": "Modified", "terminate": "Terminated"}


def notes(e: dict) -> str | None:
    """The ``notes`` text of a plan event, from the context fields set on it."""
    parts = []
    if e.get("intended_only"):
        parts.append("The filing says the insider intends to adopt the plan, not that it was adopted.")
    if e.get("announced_date"):
        parts.append(f"Announced by the company on {e['announced_date']}.")
    if e.get("date_confirmed_by_form4"):
        parts.append(
            "The adoption date, that of the announcement, is confirmed by the insider's Form 4 footnotes."
        )
    if e.get("notified_date"):
        parts.append(f"The company was told of it on {e['notified_date']}.")
    if e.get("action_period") and not e.get("action_date") and not e.get("intended_only"):
        parts.append(f"{_ACTION_WORD[e['action']]} in {e['action_period']}, exact day not given.")
    start, end = e.get("start_date"), e.get("plan_end_date")
    if start:
        until = f" and ends by {end}" if end and end > start else ""
        parts.append(f"Trading under the plan starts on or after {start}{until}.")
    if e.get("held_by"):
        parts.append(f"The plan is in the name of {e['held_by']}.")
    if e.get("tagged_name") and e["tagged_name"] != e.get("held_by"):
        parts.append(
            f"The filing's tag names {e['tagged_name'].strip(' ,')}; the text names {e['insider_name']}."
        )
    if e.get("shares_removed"):
        n, why = e["shares_removed"]
        parts.append(f"A share count of {n:,.0f} was removed. {why.rstrip('.')}.")
    elif e.get("tagged_shares") and e["aggregate_shares"]:
        parts.append(
            f"The filing's tag gives {e['tagged_shares']:,.0f} shares; the text gives {e['aggregate_shares']:,.0f}."
        )
    if e.get("tagged_type") == "non_rule10b5_1":
        parts.append("The filing's tag says a non-Rule 10b5-1 arrangement; the text says a Rule 10b5-1 plan.")
    if e.get("end_tagged_as_termination"):
        parts.append(
            f"The filing tags {e['end_tagged_as_termination']}, the plan's scheduled end, as a termination."
        )
    if e.get("termination_after_filing"):
        parts.append(
            "The tagged termination date is after the filing, so it is probably the scheduled end; "
            "the plan is not counted as terminated."
        )
    if e.get("named_only_as"):
        parts.append(f'The filing names only "{e["named_only_as"]}".')
    return " ".join(parts) or None


_NON_RULE_HEAD = re.compile(r"\bnon.{0,2}rule\s*10b5", re.I)
_RULE_HEAD = re.compile(r"\brule\s*10b5", re.I)
_MARK = re.compile(r"^[x✓✔☒√]\W*(\(\w\)|\[\w\])?\W*$", re.I)
_ACTION_IN_TABLE = {"adopt": "adopt|enter", "terminate": "terminat", "modify": "modif|amend"}


def type_marked_in_table(text: str, name: str, action: str, day: dt.date | None) -> str | None:
    """The type marked for this plan in a table with one column for each type, or None.

    ``table_to_text`` keeps one line per row and " | " between cells, so a mark's place is its column.
    """
    words = [w for w in normalize_name(name).split() if len(w) > 1]
    columns, found = None, set()
    for line in text.split("\n"):
        cells = [c.strip() for c in line.split("|")]
        heads = [(i, c) for i, c in enumerate(cells) if len(c) < 60 and _RULE_HEAD.search(c)]
        if len(cells) > 2 and len(heads) == 2:
            non = [i for i, c in heads if _NON_RULE_HEAD.search(c)]
            columns = (next(i for i, _ in heads if i not in non), non[0]) if len(non) == 1 else None
            continue
        if not columns or len(cells) <= max(columns) or not words:
            continue
        here = normalize_name(line).split()
        if (
            words[0] not in here
            or words[-1] not in here
            or not re.search(_ACTION_IN_TABLE[action], line, re.I)
        ):
            continue
        if day and day not in {_as_date(m) for m in _DATE.finditer(line)}:
            continue
        rule, non_rule = (bool(_MARK.match(cells[i])) for i in columns)
        if rule != non_rule:
            found.add("rule10b5_1" if rule else "non_rule10b5_1")
    return found.pop() if len(found) == 1 else None


_MADE = r"(?:adopted|adoption|entered\s+into|established|dated|executed|signed|put\s+in\s+place)"
_NO_STOP = r"(?:(?!\bterminat|\bexpir|\bintend(?!ed\s+to\s+(?:satisfy|comply|qualify|meet))|\bnew\b)[^;])"
_ENDED_PLAN = (
    # "terminated the plan he had adopted on May 1, 2024"
    re.compile(
        rf"\b(?:terminat(?:ed|ion\s+of)|cancell?ed)\b{_NO_STOP}{{0,260}}?\b{_MADE}\s+(?:by\s+[^,;]{{3,60}}?\s+)?"
        rf"(?:on\s+|as\s+of\s+|effective\s+)?(?:or\s+about\s+)?(?:{_DAY})",
        re.I,
    ),
    # "the plan adopted on May 1, 2024 was terminated"; "adopted a plan on ... and later terminated the plan"
    re.compile(
        rf"\b{_MADE}\s+(?:an?\s+[^;]{{0,80}}?\s+)?(?:by\s+[^,;]{{3,60}}?\s+)?(?:on\s+|as\s+of\s+)?(?:or\s+about\s+)?(?:{_DAY}){_NO_STOP}{{0,160}}?"
        r"\b(?:(?:was|were|has\s+been|had\s+been)\s+(?:\w+\s+)?(?:terminated|cancell?ed)\b"
        r"|terminated\s+(?:the|this|that|such|his|her)\s+(?:trading\s+|rule\s+)?(?:10b5-1\s+)?(?:trading\s+)?(?:plan|arrangement))",
        re.I,
    ),
)
# The sentence after the termination: "The plan was originally adopted on May 1, 2024."
_FIRST_MADE = re.compile(
    rf"\b(?:originally|previously|initially|first|had\s+been|prior|terminated\s+(?:\S+\s+){{0,4}}?(?:plan|arrangement)\s+was|"
    r"^(?:the|this|his|her)\s+(?:trading\s+|10b5-1\s+)*(?:plan|arrangement),?\s+(?:which|that)\s+was)\b"
    rf"[^;]{{0,120}}?\b{_MADE}\s+(?:on\s+|as\s+of\s+)?(?:or\s+about\s+)?(?:{_DAY})",
    re.I,
)


# "It was adopted on May 1, 2024", "The trading arrangement, which was adopted on ...", "Ms. Doe's plan was adopted on ..."
_IT_WAS_MADE = re.compile(
    rf"^(?:it|(?:the|this|that|such|his|her)\s+(?:[\w-]+\s+){{0,4}}?(?:plan|arrangement)|\S+(?:\s+\S+){{0,3}}?[’']s?\s+(?:[\w-]+\s+){{0,5}}?(?:plan|arrangement)),?"
    rf"\s+(?:which\s+|that\s+)?(?:was|had\s+been)\s+(?:\w+\s+)?{_MADE}\s+(?:by\s+[^,;]{{3,60}}?\s+)?(?:on\s+|as\s+of\s+)?(?:or\s+about\s+)?(?:{_DAY})",
    re.I,
)
# "On May 1, 2024, Ms. Doe adopted a plan ... . On July 1, 2024, Ms. Doe terminated that plan."
_ON_DAY_MADE = re.compile(
    rf"\bon\s+(?:{_DAY}),?\s+(?:(?!\bterminat|\bexpir)[^;]){{0,160}}?\b(?:adopted|entered\s+into|established)\b",
    re.I,
)
_ENDED_THAT = re.compile(
    r"\bterminated\s+(?:that|this|such|the\s+foregoing|the\s+same)\s+(?:[\w-]+\s+){0,4}?(?:plan|arrangement)\b",
    re.I,
)


_TRADING_PLAN = re.compile(r"\b(?:plans?|arrangements?|programs?|instructions?|contract)\b|10b5", re.I)
_MORE_DATES = re.compile(rf"\s*,?\s*(?:and\s+)?(?:{_DAY})", re.I)
_AMENDED_ON = re.compile(
    rf"[^;]{{0,40}}?\b(?:amended|modified)\s+(?:on\s+|as\s+of\s+|effective\s+)?(?:{_DAY})", re.I
)


def ended_plan_dates(
    passage: str, insider: str, end: dt.date, others: Iterable[str] = ()
) -> tuple[dt.date | None, dt.date | None]:
    """When the plan that ``insider`` terminated on ``end`` was adopted, and last amended, as the filing says.

    Only a date tied to the termination and to this insider: the last person named before it, or
    the one it was "terminated by". Lists of dates are left alone. If the filing gives two dates,
    the one in the same sentence as ``end`` counts; otherwise none does.
    """
    me = _surname(insider)
    if not me:
        return None, None
    names = {n for n in map(_surname, others) if n} | {me}
    any_name = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    whose = re.compile(rf"\b(?:{any_name})\b", re.I)
    ender = re.compile(rf"\s+by\s+(?:\S+\s+){{0,3}}?({any_name})\b", re.I)
    said: list[tuple[dt.date, dt.date | None, bool]] = []
    ss = sentences(passage)
    for i, s in enumerate(ss):
        if re.search(r"\brespective(?:ly)?\b", s, re.I):
            continue
        found = [
            m
            for p in _ENDED_PLAN
            for m in p.finditer(s)
            if _TRADING_PLAN.search(s[max(0, m.start() - 60) : m.end()])
        ]
        follows = i > 0 and re.search(r"\bterminated\b", ss[i - 1], re.I)
        back = 1
        if not found and follows:
            found = list(_FIRST_MADE.finditer(s)) or list(_IT_WAS_MADE.finditer(s))
        elif not found and i > 1 and re.search(r"\bterminated\b", ss[i - 2], re.I):
            # one sentence about the plan may stand in between, but not one about another plan or person
            if not re.search(rf"\b{_MADE}\b", ss[i - 1], re.I):
                found, back = list(_IT_WAS_MADE.finditer(s)), 2
        if (
            not found
            and i > 0
            and _ENDED_THAT.search(s)
            and not re.search(rf"\b{_MADE}\b", s[: _ENDED_THAT.search(s).end()], re.I)
        ):
            made = list(_ON_DAY_MADE.finditer(ss[i - 1]))
            who = whose.findall(ss[i - 1]), whose.findall(s[: _ENDED_THAT.search(s).start()])
            if len(made) == 1 and all(w and {x.lower() for x in w} == {me.lower()} for w in who):
                day = _as_date(made[0])
                if day and day < end:
                    said.append((day, None, any(_as_date(d) == end for d in _DATE.finditer(s))))
        for m in found:
            day = _as_date(m)
            if not day or day >= end or _MORE_DATES.match(s, m.end("y") if m["y"] else m.end("ny")):
                continue
            by = ender.match(s, m.end())
            before = " ".join(ss[max(0, i - back) : i]) + " " + s[: m.end()]
            who = [by[1]] if by else whose.findall(before) or ([me] if names == {me} else [])
            if not who or who[-1].lower() != me.lower():
                continue
            amended = None
            if a := _AMENDED_ON.match(s, m.end("y") if m["y"] else m.end("ny")):
                while a:  # "amended on May 1, 2023 and June 2, 2023"
                    amended = _as_date(a)
                    a = _MORE_DATES.match(s, a.end("y") if a["y"] else a.end("ny"))
            near = s + (" " + " ".join(ss[i - back : i]) if follows or back == 2 else "")
            same = any(_as_date(d) == end for d in _DATE.finditer(near))
            said.append((day, amended, same))
    day = _only(d for d, _, same in said if same) or _only(d for d, _, _ in said)
    return day, _only(a for d, a, _ in said if d == day and a and a < end)


_OUR_PLAN = re.compile(r"10b-?5-?1|\btrading\s+plan\b", re.I)
_OTHER_HOLDER = re.compile(
    r"\b(?:members|officers?|directors?|executives?|employees|insiders?|advis[eo]r|sponsor|stockholders|shareholder)\b(?!\s+value)",
    re.I,
)


def is_buyback(passage: str) -> bool:
    """Every sentence on a trading plan is about a company buying back its shares, and none about insiders."""
    ss = sentences(passage)
    about = [i for i, s in enumerate(ss) if _OUR_PLAN.search(s)]
    near = [" ".join(ss[max(0, i - 1) : i + 2]) for i in about]
    said = [re.sub(r"\bboard\s+of\s+directors\b", "board", ss[i], flags=re.I) for i in about]
    return bool(near) and all(map(_BUYBACK.search, near)) and not any(map(_OTHER_HOLDER.search, said))


_ENDS_ON = re.compile(
    r"\b(?:expir(?:es?|ed|ing|ation|y)|end(?:s|ed|ing)?|(?:have|be|been)\s+terminated|terminat(?:es?|ing|ion)|until|through|in\s+effect|conclud\w*|complet\w*)\b"
    r"(?:(?!\badopt|\bentered\s+into|\bcommenc|\bbegin|\bstart)[^;]){0,70}$",
    re.I,
)
_BETWEEN = re.compile(rf"\b(?:between|from)\s+(?:{_DAY})\s+(?:and|to|through|until)\s+$", re.I)
# "would have expired on December 9, 2024 had it not been terminated on August 5, 2024"
_WOULD_HAVE_ENDED = re.compile(
    rf"\b(?:would\s+have|was\s+(?:scheduled|set|due)\s+to)\s+(?:otherwise\s+)?(?:expired?|ended?|terminated?)\s+(?:on\s+)?(?:{_DAY})",
    re.I,
)
_NOT_THE_PLAN = re.compile(
    r"\b(?:following|after|upon|since)\s+(?:the\s+|such\s+|his\s+|her\s+)?(?:termination|expiration)\b|\bemployment\b|\bcooling|\b(?:filed|effective)\s+(?:on\s+|as\s+of\s+)?$|"
    r"\b(?:between|from|beginning|starting|commencing|on\s+or\s+after)\s+(?:on\s+)?$|"
    r"\boptions?\s+(?:that\s+)?(?:expir|which)|\b(?:service|officer|director|retire\w*|resign\w*)\s+(?:\w+\s+){0,3}(?:until|through|effective|on)\s+$",
    re.I,
)
_REPORTING = re.compile(
    r"\b(?:quarter|quarterly\s+period|period|months?|weeks?|year)\s+(?:ended|ending)\s+$", re.I
)
_NEW_PLAN = re.compile(
    r"\b(?:new|adopts?|adopted|entered\s+into|enters?\s+into|replac\w*|amend\w*|modif\w*)\b", re.I
)


def ended_plan_end(
    passage: str, insider: str, end: dt.date, others: Iterable[str] = (), shares: float | None = None
) -> dt.date | None:
    """The day the plan that ``insider`` terminated on ``end`` was scheduled to end, as the filing says.

    Read from the row of a table on terminations, or from the sentence on the termination and those after it, up
    to one on another person or another plan. Only a day after ``end``, and only if there is just one. ``shares``
    tells apart the rows of someone who ended several plans on one day.
    """
    me = _surname(insider)
    if not me:
        return None
    names = {n for n in map(_surname, others) if n} | {me}
    rows, person = [], None
    for line in passage.split("\n"):
        if line.count("|") < 3:
            person = None
            continue
        here = {n for n in names if re.search(rf"\b{re.escape(n)}\b", line, re.I)}
        person = here or person  # a row without a name goes on about the person above it
        days = [_as_date(m) for m in _DATE.finditer(line)]
        if person != {me} or end not in days or not re.search(r"terminat", line, re.I):
            continue
        if not re.search(r"\badopt", line, re.I):
            same = bool(shares) and bool(re.search(rf"(?<![\d,./]){shares:,.0f}(?![\d,/])", line))
            rows.append((same, bool(here), {d for d in days if d and d > end}))
    if rows:
        fits = [r for r in rows if r[0]] or ([r for r in rows if r[1]] if len(rows) == 1 else [])
        return next(iter(fits[0][2])) if len(fits) == 1 and len(fits[0][2]) == 1 else None
    whose = re.compile(
        rf"\b(?:{'|'.join(re.escape(n) for n in sorted(names, key=len, reverse=True))})\b", re.I
    )

    def people(x: str) -> set[str]:
        return {w.lower() for w in whose.findall(x)}

    found: set[dt.date] = set()
    ss = [s for part in passage.split("\n") if "|" not in part for s in sentences(part)]
    for i, s in enumerate(ss):
        if people(s) == {me.lower()} and end in map(_as_date, _DATE.finditer(s)):
            found.update(d for m in _WOULD_HAVE_ENDED.finditer(s) if (d := _as_date(m)) and d > end)
        t = re.search(r"\bterminated\b", s, re.I)
        if (
            not t
            or re.search(r"\bnew\b", s[: t.start()], re.I)
            or end not in map(_as_date, _DATE.finditer(s))
        ):
            continue
        if (people(s) or people(ss[i - 1] if i else "")) != {me.lower()}:
            continue
        for j, x in enumerate(ss[i : i + 5]):
            if j and (people(x) - {me.lower()} or re.match(r"on\s", x, re.I)):
                break
            again = _NEW_PLAN.search(x, t.end()) if j == 0 else _NEW_PLAN.search(x)
            if again and re.search(
                r"(?:previously|originally|initially|had|he|she|which|was|were|been|prior)\W+(?:\w+\W+){0,3}$",
                x[: again.start()],
                re.I,
            ):
                again = None  # when this same plan was adopted
            for d in _DATE.finditer(x, t.end() if j == 0 else 0):
                day, before = _as_date(d), x[: d.start()]
                if again and d.start() > again.start():
                    break
                if (
                    day
                    and day > end
                    and not _REPORTING.search(before)
                    and not _NOT_THE_PLAN.search(before[-160:])
                ):
                    if _ENDS_ON.search(before) or _BETWEEN.search(before):
                        found.add(day)
            if again:
                break
    return found.pop() if len(found) == 1 else None


_RAN_OUT = re.compile(
    r"\bexpired\b|\bterminated\s+(?:automatically|by\s+its\s+(?:own\s+)?terms|(?:in\s+accordance\s+with|pursuant\s+to)\s+its\s+terms)"
    r"|\bautomatically\s+(?:terminated|expired)\b|\bterminated\s+(?:up)?on\s+(?:the\s+)?(?:completion|execution|sale)\s+of\s+(?:all|the\s+(?:sale|final|last))"
    r"|\bterminated\b[^.;]{0,60}\b(?:up)?on\s+its\s+(?:scheduled\s+)?expiration"
    r"|\bterminated\b[^.;]{0,60}\b(?:as|because|since|after|following|once)\s+(?:the\s+sale\s+of\s+)?all\s+(?:of\s+)?(?:the\s+)?(?:shares|units|transactions)\b"
    r"|\bfully\s+(?:exercised|executed|completed|sold)\s+and\s+(?:therefore\s+|thus\s+)?terminated\b",
    re.I,
)
_ENDED_EARLY = re.compile(
    r"\b(?:prior\s+to|before|in\s+advance\s+of|early|earlier\s+than)\b|\bwould\s+have\b|\bhad\s+not\b|\bnot\s+(?:yet\s+)?expired\b"
    r"|\b(?:he|she|director|officer|president|counsel|chair\w*)\b[\s,]+(?:voluntarily\s+)?terminated\b|\bdeath\b|\bresign\w*|\bmerger\b",
    re.I,
)


def plan_ran_out(passage: str, insider: str, end: dt.date | None, others: Iterable[str] = ()) -> bool:
    """The filing says the insider's plan expired or was used up on ``end``, not that someone ended it."""
    me = _surname(insider)
    if not me or not end:
        return False
    names = {n for n in map(_surname, others) if n} | {me}
    for part in passage.split("\n"):
        if part.count("|") >= 3:
            continue
        for s in sentences(part):
            here = {n for n in names if re.search(rf"\b{re.escape(n)}\b", s, re.I)}
            if here != {me} or end not in map(_as_date, _DATE.finditer(s)):
                continue
            if _RAN_OUT.search(s) and not _ENDED_EARLY.search(s):
                return True
    return False

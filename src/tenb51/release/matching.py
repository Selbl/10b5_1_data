"""Decide when two names are one person, and when two disclosures are one plan.

Names are only ever compared within one company, so the candidates are a handful of
directors and officers and a fuzzy match is safe where it would not be across EDGAR.
A match must also be unique: a name that fits two people is left alone.
"""

from __future__ import annotations

import datetime as dt
import re
from difflib import SequenceMatcher
from functools import lru_cache

from tenb51.schema import normalize_name

from .context import share_context

# Scores returned by ``name_score``.
SAME, VARIANT, TYPO = 1.0, 0.9, 0.8
TYPO_RATIO = 0.88  # Catherine/Katherine 0.89 passes; Daniel/Danielle 0.86 does not
NEAR_DAYS = 3  # adoption dates this close may be one date misreported
REPEAT_WINDOW_DAYS = 400  # an undated plan is compared with filings of about the last year

_NICKNAMES = [
    set(g.split())
    for g in """
    robert bob rob bobby robbie
    william bill will billy willie
    james jim jimmy jamie
    john jack johnny jon
    jonathan jon
    joseph joe joey
    thomas tom tommy
    timothy tim
    richard rick dick rich ricky
    michael mike mick
    matthew matt
    daniel dan danny
    david dave
    donald don
    edward ed eddie ted
    theodore ted theo
    charles charlie chuck
    christopher chris
    christine christina chris tina
    anthony tony
    andrew andy drew
    alexander alex
    alexandra alex
    benjamin ben
    samuel sam
    samantha sam
    stephen steven steve stephan
    gregory greg gregg
    jeffrey jeff geoffrey geoff jeffery
    kenneth ken kenny
    lawrence larry laurence
    leonard len lenny leo
    nicholas nick nicolas
    patrick pat
    patricia pat patty tricia
    peter pete
    philip phil phillip
    raymond ray
    ronald ron
    russell russ
    vincent vince
    walter walt
    frederick fred
    gerald gerry jerry
    jerome jerry
    harold hal harry
    henry hank harry
    eugene gene
    douglas doug
    bradley brad
    zachary zach zack
    nathan nate nathaniel
    joshua josh
    jacob jake
    elizabeth liz beth betsy
    katherine kathy kate katie catherine cathy kathryn
    margaret maggie peggy meg
    jennifer jen jenny
    jessica jess
    susan sue suzanne
    deborah debbie deb debra
    barbara barb
    rebecca becky
    pamela pam
    cynthia cindy
    kimberly kim
    victoria vicky
    victor vic
    judith judy
    abigail abby
    mohamad mohammed mohammad muhammad mohamed
    """.strip().splitlines()
]

_ENTITY = re.compile(
    r"\b(?:trust|trustee|llc|lp|llp|inc|corp|corporation|company|ltd|limited|fund|funds|partner|partners|partnership|"
    r"foundation|capital|holdings|ventures|estate|associates|advisors|management|investments?|plc|sa|gmbh)\b"
)
_SUFFIX = re.compile(r"\b(jr|sr|ii|iii|iv)\b\.?", re.I)


_GROUP = re.compile(
    r"^(?:certain|several|some|various|multiple|two|three|four|five|ten|each|all|other|unnamed|unknown|both|any)\b"
    r"|\b(?:officers|directors|executives|members|individuals|employees|persons|people|insiders|affiliates|holders|"
    r"stockholders|shareholders|trustees)\b"
    r"|^(?:a|an|one|the|our|its|their)\s+(?:\w+\s+){0,3}(?:director|officer|executive|employee|member|insider|"
    r"individual|person|founder|stockholder|shareholder)\b"
)


# a title alone, "President and Chief Executive Officer": no person is named
_TITLE = r"(?:chief|executive|operating|financial|legal|medical|senior|vice|general|corporate|president|officer|counsel|secretary|director|chairman|chairwoman|chair|member|treasurer|board|ceo|cfo|coo)"
_ONLY_TITLE = re.compile(rf"^{_TITLE}(?:\s+(?:and|of|the|our|{_TITLE}))*$")


def is_group(name: str) -> bool:
    """True for a group or an unnamed role ("certain of our executive officers", "one director")."""
    name = normalize_name(name or "")
    return bool(_GROUP.search(name) or _ONLY_TITLE.search(name))


_RELATIVE = re.compile(
    r"\b(?:spouse|wife|husband|son|daughter|child|children|family|relative|brother|sister|mother|father|parent)s?\b",
    re.I,
)


def is_relative(name: str, title: str | None = None) -> bool:
    """True when a reading names an insider's relative ("Mr. Paradis' spouse"), not the insider."""
    return bool(re.search(r"['\u2019]s?\s*$", name or "") or _RELATIVE.search(f"{name or ''} {title or ''}"))


def is_entity(name: str) -> bool:
    """True for a trust, fund or company rather than a person."""
    return bool(_ENTITY.search(normalize_name(name or "")))


_JOB = re.compile(
    r"(?:\s*[,/\u2013-]\s*|\s+|(?<=[a-z]))(?:our\s+)?(?:(?:senior|executive|former|interim|co)[\s-]+)*"
    r"(?:vice\s+(?:president|chair\w*)|president|chief\s\w+|chairman|chair|director|managing\s+director|general\s+counsel|cvp)\b.*$",
    re.I | re.S,
)


def clean_tagged_name(name: str) -> str:
    """The person's name from a tag that also holds a job title, a footnote mark or stray punctuation.

    "Dan Arnold, President" and "Ann Mather(5)" become "Dan Arnold" and "Ann Mather". A name that is only a job
    title, or a trust or company, keeps its words.
    """
    out = re.sub(r"\s+", " ", name or "").strip()
    out = re.sub(r"(?:[\s,]*\(\s*\d*\s*\)?)+\s*$", "", out)
    out = re.sub(r"[\s,;:*]+$", "", out)
    if not is_entity(out) and not is_group(out) and not is_relative(out):
        short = _JOB.sub("", out)
        if len(short.split()) > 1 and not re.match(
            r"(?:board|chief|president|vice|director|officer)\b", short, re.I
        ):
            out = short
    return out or name


def _suffix(name: str) -> str | None:
    m = _SUFFIX.search(name or "")
    return m.group(1).lower() if m else None


def _token_score(a: str, b: str) -> float:
    if a == b:
        return SAME
    if len(a) == 1 or len(b) == 1:
        return VARIANT if a[0] == b[0] else 0.0
    if any(a in g and b in g for g in _NICKNAMES):
        return VARIANT
    if min(len(a), len(b)) >= 5 and SequenceMatcher(None, *sorted((a, b))).ratio() >= TYPO_RATIO:
        return TYPO
    return 0.0


@lru_cache(maxsize=200_000)
def name_score(a: str, b: str) -> float:
    """How well two person names agree: 1.0 same words, 0.9 nickname or initial, 0.8 one misspelling, 0 no.

    Word order is ignored ("DOE JANE Q" is "Jane Q. Doe"). Every word of the shorter name must
    have a partner in the longer one, so "John A. Smith" is not "John B. Smith".
    """
    ta, tb = normalize_name(a or "").split(), normalize_name(b or "").split()
    small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(small) < 2:
        return 0.0
    sa, sb = _suffix(a), _suffix(b)
    if sa and sb and sa != sb:
        return 0.0
    left = list(big)
    scores: list[float] = []
    full = 0
    initial = False
    # Exact partners first, so an initial cannot take the word another token needs.
    todo = []
    for t in small:
        if t in left:
            left.remove(t)
            scores.append(SAME)
            full += len(t) > 1
        else:
            todo.append(t)
    for t in sorted(todo, key=len, reverse=True):
        best = max(left, key=lambda u: _token_score(t, u), default=None)
        s = _token_score(t, best) if best else 0.0
        if not s:
            return 0.0
        left.remove(best)
        scores.append(s)
        initial |= min(len(t), len(best)) == 1
        full += s == TYPO
    if not full or scores.count(TYPO) > 1:
        return 0.0
    # An initial is weak evidence: "Russo Fidelma" must not fit "Russo Patricia F", so nothing but
    # initials may be left over once one was used.
    if initial and any(len(t) > 1 for t in left):
        return 0.0
    return min(scores)


def surname_only(name: str) -> str | None:
    """'houston' for "Mr. Houston"; None for a name with more than one word."""
    toks = normalize_name(name or "").split()
    return toks[0] if len(toks) == 1 and len(toks[0]) > 1 else None


_PARTICLES = set("van von de del della der den di da la le los las mc mac st san el al bin".split())


def _has_surname(name: str, surname: str, surname_first: bool) -> bool:
    words = normalize_name(name).split()
    if not surname_first:
        return bool(words) and words[-1] == surname
    for w in words:  # "VAN HORN RICHARD"
        if w == surname:
            return True
        if w not in _PARTICLES:
            return False
    return False


def full_name(surname: str, owner_name: str) -> str | None:
    """'Roger H. Kimmel' for the bare surname "Mr. Kimmel" and the Form 4 owner "KIMMEL ROGER H"."""
    word = surname_only(surname)
    shown = re.sub(r"^\s*(?:mr|mrs|ms|dr)\b\.?\s*", "", surname, flags=re.I).strip()
    words = re.sub(r"[^\w\s'’-]", " ", owner_name).split()
    at = next((i for i, w in enumerate(words) if normalize_name(w) == word), None)
    if at is None:
        return None
    given = words[at + 1 :]
    suffix = [w for w in given if _SUFFIX.fullmatch(w)]
    given = [w for w in given if w not in suffix]
    if not given or len(normalize_name(given[0])) < 2:
        return None
    parts = [f"{w.upper()}." if len(w) == 1 else w.title() if w.isupper() else w for w in given]
    parts += [w.lower() if w.isupper() else w for w in words[:at]] + [shown]
    return " ".join(
        parts + [w.upper() if w.upper() in ("II", "III", "IV") else f"{w.title()}." for w in suffix]
    )


def best_unique(
    name: str, people: dict[object, set[str]], *, surname_first: bool = False
) -> tuple[object | None, bool]:
    """The one person in ``people`` (key -> known names) that ``name`` fits, and whether it was ambiguous.

    ``surname_first``: the known names are written as in Form 4s ("DOE JANE Q").
    """
    alone = surname_only(name)
    if alone:
        hits = [k for k, names in people.items() if any(_has_surname(n, alone, surname_first) for n in names)]
        return (hits[0], False) if len(hits) == 1 else (None, len(hits) > 1)
    scored = {k: max((name_score(name, n) for n in names), default=0.0) for k, names in people.items()}
    top = max(scored.values(), default=0.0)
    if not top:
        return None, False
    hits = [k for k, s in scored.items() if s == top]
    return (hits[0], False) if len(hits) == 1 else (None, True)


# ------------------------------------------------------------------ plans


def _cmp_number(a, b) -> bool | None:
    if a is None or b is None:
        return None
    return abs(a - b) <= 0.01 * max(abs(a), abs(b), 1)


def _cmp(a, b) -> bool | None:
    return None if a is None or b is None else a == b


def same_source(a: dict, b: dict) -> bool:
    """Two rows one reader listed side by side: tags of one filing, or one passage."""
    if a["filing_accession"] != b["filing_accession"] or a["extraction_method"] != b["extraction_method"]:
        return False
    return a["extraction_method"] == "xbrl" or a.get("passage_sha256") == b.get("passage_sha256")


def _is_8k(e: dict) -> bool:
    return (e.get("filing_form") or "").startswith("8-K")


def _one_plan_in_8k(members: list[dict], e: dict) -> bool:
    """An 8-K often gives one plan twice, in the form and in its press release, once without the date.

    Passages of one 8-K are one plan when nothing conflicts and a date is missing. Two different
    dates, or two rows of one passage, stay apart.
    """
    if not members or not _is_8k(e):
        return False
    for m in members:
        verdict = compare_events(m, e)[0]
        undated = not (m["action_date"] and e["action_date"])
        if not (verdict == "same" or (verdict == "possible" and undated)):
            return False
    return True


def compare_events(a: dict, b: dict) -> tuple[str, int]:
    """('same' | 'possible' | 'different', strength) for two disclosures by one insider.

    The caller has already checked company, insider and action. ``strength`` ranks candidates.
    """
    if "unknown" not in (a["arrangement_type"], b["arrangement_type"]) and (
        a["arrangement_type"] != b["arrangement_type"]
    ):
        return "different", 0
    ha, hb = (normalize_name(e.get("held_by") or "") for e in (a, b))
    if ha != hb and (same_source(a, b) or (ha and hb)):
        return "different", 0  # the plans of two trusts, or the insider's own and a trust's
    shares = _cmp_number(a.get("aggregate_shares"), b.get("aggregate_shares"))
    end = _cmp(a.get("plan_end_date"), b.get("plan_end_date"))
    da, db = a.get("action_date"), b.get("action_date")
    strength = 2 * (shares is True) + 2 * (end is True) - (shares is False) - (end is False)

    if same_source(a, b):
        # Two rows of one table are two plans, unless nothing at all tells them apart.
        same = (
            da == db
            and a.get("aggregate_shares") == b.get("aggregate_shares")
            and a.get("plan_end_date") == b.get("plan_end_date")
        )
        return ("same", 10) if same else ("different", 0)

    if da and db:
        if da == db:
            return ("possible" if shares is False and end is False else "same"), 10 + strength
        near = abs((da - db).days) <= NEAR_DAYS
        if near and shares is not False and end is not False:
            return ("same" if shares or end else "possible"), 5 + strength
        if shares and end:
            return "possible", strength  # one plan with a mistyped date, or a renewal on the same terms
        return "different", 0

    # At least one has no exact date.
    if shares is False or end is False:
        return "different", 0
    fa, fb = a.get("filing_date"), b.get("filing_date")
    if fa and fb and abs((fa - fb).days) > REPEAT_WINDOW_DAYS:
        return "different", 0
    for dated, undated_filed in ((da, fb), (db, fa)):
        if dated and undated_filed and dated > undated_filed:
            return "different", 0  # adopted after the other filing was made
    return ("same" if shares and end else "possible"), strength


def collapse_repeats(events: list[dict]) -> tuple[list[dict], int]:
    """Keep each event once. Returns (kept events, number of repeats folded in).

    ``events`` need ``insider_id`` set. The kept row is the earliest disclosure that gives an
    exact date (else the earliest), and a 10-K or 10-Q before an 8-K: Item 408 asks for more
    detail, often in tags. It records how often and when the plan was disclosed.
    An event that may be a repeat is kept, with ``possible_repeat_of`` naming the earlier one.
    """
    groups: dict[tuple, list[list[dict]]] = {}
    order = sorted(events, key=lambda e: (e["filing_date"] or dt.date.max, e["plan_event_id"]))
    maybe: list[tuple[list[dict], list[dict]]] = []
    i = 0
    while i < len(order):  # one filing at a time, so its rows are matched one to one
        acc = order[i]["filing_accession"]
        j = i
        while j < len(order) and order[j]["filing_accession"] == acc:
            j += 1
        batch, i = order[i:j], j
        by_key: dict[tuple, list[dict]] = {}
        for e in batch:
            by_key.setdefault((e["issuer_cik"], e["insider_id"], e["action"]), []).append(e)
        for key, rows in by_key.items():
            if _is_8k(rows[0]):  # dated rows first, so an undated one can join them
                rows.sort(key=lambda e: e["action_date"] is None)
            known = groups.setdefault(key, [])
            earlier = list(known)
            pairs = []
            for ri, e in enumerate(rows):
                for ci, c in enumerate(earlier):
                    verdict, s = max((compare_events(m, e) for m in c), key=_rank)
                    if verdict != "different":
                        pairs.append((verdict == "same", s, -ri, ci))
            placed: dict[int, list[dict]] = {}
            taken: set[int] = set()
            for same, _, nri, ci in sorted(pairs, reverse=True):
                if same and -nri not in placed and ci not in taken:
                    placed[-nri] = earlier[ci]
                    taken.add(ci)
            fresh: list[list[dict]] = []
            for ri, e in enumerate(rows):
                if ri in placed:
                    placed[ri].append(e)
                    continue
                twin = None
                for c in [*placed.values(), *fresh]:
                    here = [m for m in c if m["filing_accession"] == acc]
                    if any(compare_events(m, e)[0] == "same" for m in here) or _one_plan_in_8k(here, e):
                        twin = c
                        break
                if twin is not None:
                    twin.append(e)
                    continue
                c = [e]
                fresh.append(c)
                known.append(c)
                options = [(s, ci) for _, s, nri, ci in pairs if -nri == ri and ci not in taken]
                if options:
                    maybe.append((c, earlier[max(options)[1]]))
    kept: list[dict] = []
    keeper: dict[int, dict] = {}
    for clusters in groups.values():
        for c in clusters:
            dated = [e for e in c if e["action_date"]]
            k = next((e for e in dated if not _is_8k(e)), dated[0] if dated else c[0])
            dates = [e["filing_date"] for e in c if e["filing_date"]]
            k["first_disclosed_date"] = min(dates, default=None)
            k["last_disclosed_date"] = max(dates, default=None)
            accs = {e["filing_accession"] for e in c}
            k["n_filings_disclosing"] = len(accs)
            k["repeat_accessions"] = ";".join(sorted(accs - {k["filing_accession"]})) or None
            k["possible_repeat_of"] = None
            share_context(k, c)
            keeper[id(c)] = k
            kept.append(k)
    for later, first in maybe:
        keeper[id(later)]["possible_repeat_of"] = keeper[id(first)]["plan_event_id"]
    kept_ids = {id(e) for e in kept}
    return [e for e in events if id(e) in kept_ids], len(events) - len(kept)


def _rank(v: tuple[str, int]) -> tuple[int, int]:
    return ({"same": 2, "possible": 1, "different": 0}[v[0]], v[1])

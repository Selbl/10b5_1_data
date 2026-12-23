"""Plans in the name of a director's or officer's own trust or company.

The prompt gives such a plan to the insider, but a model often answers with the trust's name, and
``llm_schema.check_plan`` drops every answer named after a trust or company. ``owner_of`` finds the
one director or officer the passage ties the trust to. Fixed rules, no model: an answer that fits
nobody, or two people, stays out, as do funds, the company itself and groups.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from tenb51.schema import normalize_name

_TRUST = re.compile(r"\btrusts?\b|\btrustees?\b|\bfoundation\b|\bestate\b", re.I)
_FUND = re.compile(
    r"\b(?:funds?|ventures?|\w*capital|advis[eo]rs|management|bank|bancorp|securities|equity|private|global|group)\b",
    re.I,
)
_NOT_ONE = re.compile(
    r"\b(?:officers?|directors?|executives?|employees|stockholders|shareholders|affiliates|entities|"
    r"name not stated|unnamed|certain)\b", re.I
)  # fmt: skip
_TIE = re.compile(
    r"\b(?:trustees?|controlled|controls|affiliated?|beneficial(?:ly)?|beneficiar(?:y|ies)|owned|on behalf of|"
    r"general partner|managing (?:member|partner)|manager|indirect(?:ly)?|benefit of|established by|family|"
    r"sole (?:member|owner)|of which|his|her|spouse|grantor|settlor|through)\b", re.I
)  # fmt: skip
_BROKER = re.compile(r"\b(?:broker|agent|with|by and between|repurchas\w*|buy-?\s?back)\b", re.I)
_LEGAL = set("the inc llc lp llp ltd corp corporation company co plc of and trust family limited".split())
_PARTICLES = {"van", "von", "de", "del", "della", "der", "la", "le", "st", "mc", "mac"}
_SUFFIX = {"jr", "sr", "ii", "iii", "iv", "md", "phd"}


def _words(text: str) -> list[str]:
    return [w for w in normalize_name(text).split() if w not in _LEGAL]


def _split_owner(name: str) -> tuple[str, list[str]]:
    """Surname and given names of a Form 4 owner ("GILES JEFFREY D")."""
    toks = [t for t in normalize_name(name).split() if t not in _SUFFIX]
    if len(toks) > 2 and toks[0] == "o":  # "O HANLEY RONALD P"
        toks = [toks[0] + toks[1], *toks[2:]]
    i = 0
    while i < len(toks) - 2 and toks[i] in _PARTICLES:
        i += 1
    return (toks[i] if toks else ""), toks[i + 1 :]


def display_name(owner: str) -> str:
    """'Martin F. Roper' for the Form 4 owner "ROPER MARTIN F"."""
    words = [w.strip(".,") for w in owner.split()]
    ends = [w for w in words if w.lower() in _SUFFIX]
    words = [w for w in words if w and w not in ends]
    n = 2 if len(words) > 2 and words[0].lower() in (_PARTICLES | {"o"}) else 1
    last, given = words[:n], words[n:]

    def show(w: str) -> str:
        return f"{w.upper()}." if len(w) == 1 else w.title() if w.isupper() or w.islower() else w

    surname = f"O'{last[1].title()}" if n == 2 and last[0].lower() == "o" else " ".join(map(show, last))
    return " ".join(
        [
            *map(show, given),
            surname,
            *(w.upper() if w.lower() in ("ii", "iii", "iv") else show(w) for w in ends),
        ]
    )


def _other_person(owner: str, given: str, surname: str, entity: str, text: str) -> bool:
    """The text means a relative of the same name: "John K. Hanson" for the owner "HANSON JOHN V", a Jr. for a III."""
    ends = {
        m.lower() for m in re.findall(r"\b(jr|sr|ii|iii|iv)\b", normalize_name(entity) + " " + entity, re.I)
    }
    own = {m.lower() for m in re.findall(r"\b(jr|sr|ii|iii|iv)\b", owner, re.I)}
    if ends and own and not ends & own:
        return True
    initials = [t for t in normalize_name(owner).split() if len(t) == 1]
    seen = re.findall(rf"\b{re.escape(given)}\s+([a-z])\.?\s+{re.escape(surname)}\b", text.lower())
    return bool(initials and seen and not set(seen) & set(initials))


def _sentences(text: str, entity: str) -> str:
    """The sentences and table rows of ``text`` that name ``entity``."""
    flat = re.sub(r"[ \t]+", " ", text)
    parts = re.split(r"(?<=[a-z)\d]{2}[.;])\s+(?=[A-Z(“\"])|\n", flat)
    key = " ".join(entity.split()).lower()
    return " ".join(p for p in parts if key in " ".join(p.split()).lower())


def owner_of(
    entity: str,
    title: str | None,
    evidence: str,
    passage: str,
    insiders: Mapping[int, Iterable[str]],
    issuer: str | None,
) -> int | None:
    """The one insider behind ``entity``: a key of ``insiders`` (SEC number -> names on Form 4s)."""
    if _NOT_ONE.search(entity):
        return None
    ours, theirs = set(_words(issuer or "")), set(_words(entity))
    trust = bool(_TRUST.search(entity))
    if not trust and theirs and (theirs <= ours or (ours and ours <= theirs)):
        return None  # the company itself
    near = f"{evidence} {_sentences(passage, entity)} {title or ''}"
    said = set(normalize_name(near).split())
    everywhere = set(normalize_name(passage).split()) | said
    exact: set[int] = set()  # the entity has the insider's full name
    named: set[int] = set()  # only the surname
    tied: set[int] = set()  # the insider is named next to it
    for key, names in insiders.items():
        for name in names:
            surname, given = _split_owner(name)
            first = next((g for g in given if len(g) > 1), None)
            if len(surname) < 2 or not first:
                continue
            if _other_person(name, first, surname, entity, f"{passage} {evidence}"):
                continue
            if surname in theirs and first in theirs:
                exact.add(key)
            elif surname in theirs and first in everywhere:
                named.add(key)
            elif surname in said and first in everywhere:
                tied.add(key)
    for found in (exact, named):
        if found:
            return next(iter(found)) if len(found) == 1 else None
    if len(tied) != 1 or _FUND.search(entity) or not _TIE.search(near):
        return None
    if (
        not trust
        and _BROKER.search(near)
        and not re.search(r"\b(?:controlled|beneficial|affiliate|indirect)", near, re.I)
    ):
        return None
    return next(iter(tied))


_NOT_PERSON = re.compile(
    r"[&/\d]|\bl\.?\s?p\b|\bl\.?\s?l\.?\s?c\b|\b(?:ag|gmbh|plc|associates|funds?|partners)\b", re.I
)


def owner_on_form4(entity: str, owners: Mapping[int, str]) -> int | None:
    """The one director or officer who filed the Form 4 together with ``entity`` (not a fund)."""
    people = {k: n for k, n in owners.items() if not _NOT_PERSON.search(n)}
    if len(people) != 1:
        return None
    key, name = next(iter(people.items()))
    return key if _split_owner(name)[0] in _words(entity) or not _FUND.search(entity) else None

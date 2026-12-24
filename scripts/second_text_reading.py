"""Read the plans that come only from text a second time, with other questions, and compare.

    python scripts/second_text_reading.py read dist/releases/v2026.12.9      # free, local model, hours; resumable
    python scripts/second_text_reading.py compare dist/releases/v2026.12.9   # writes differences.csv

The first reading asked for a plan's dates and share amounts. The errors found since were mostly a right number
with the wrong meaning: a group's total, an amount per month, dollars, shares already sold, a start date. So this
reading makes the model say what each number and date is. It never sees the stored values. Answers stay in
data/second_text_reading/ (not in git). A difference is a row to look at in the filing, not a correction.
"""

import csv
import hashlib
import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

import click
from pydantic import BaseModel, Field

OUT = Path("data/second_text_reading")
MODEL = "qwen3.6:35b-a3b-q8_0"


class Amount(BaseModel):
    number: float
    unit: Literal["shares", "options", "dollars", "percent"]
    covers: Literal["this_person", "several_people_together"]
    meaning: Literal[
        "most_the_whole_plan_may_trade",
        "one_part_of_the_plan",
        "amount_per_day_week_month_or_quarter",
        "already_traded",
        "left_unsold_or_cancelled",
        "owned_or_kept",
        "something_else",
    ]


class Plan(BaseModel):
    insider_name: str
    event: Literal["adopted", "terminated", "changed", "only_planned_or_allowed", "ended_by_itself"]
    event_date: str | None = Field(description="YYYY-MM-DD")
    event_date_is: Literal[
        "day_of_the_event", "first_day_of_trading", "announcement_or_filing", "as_of_date", "other", "no_date"
    ]
    end_date: str | None = Field(description="YYYY-MM-DD")
    end_date_is: Literal["plan_ends", "options_expire", "other", "no_date"]
    trades: Literal["sale", "purchase", "both", "gift_only", "not_stated"]
    amounts: list[Amount]
    quote: str


class Reading(BaseModel):
    plans: list[Plan]


SYSTEM = """\
You check passages from SEC filings for trading plans of directors and officers (Rule 10b5-1 plans and similar). \
Read slowly. Give one entry in "plans" for each person and each event: if one sentence names five people, give five entries. \
Use only what the passage says. Leave out the company's own share buyback plans, plans of people or funds that are \
not directors or officers, exhibit lists, and general statements about policy.

event
- "adopted": the passage says the person has adopted, established or entered into a plan, or has one in place.
- "only_planned_or_allowed": the person intends, expects, may or is entitled to set up a plan but has not yet.
- "terminated": someone ended the plan early. "ended_by_itself": it expired or all its shares were sold.
- "changed": the plan was amended or modified.

event_date: the day of that event, YYYY-MM-DD. For "terminated" it is the day the plan was ended, not the day it was adopted. \
Null if the day is not given; a month alone is not a day.
event_date_is: say honestly what the date you gave is. A date after "sales may begin on", "commencing" or "effective" is \
"first_day_of_trading". The date of a press release, letter or report is "announcement_or_filing". "As of May 1" is "as_of_date".

end_date: the last day the plan can run. If the passage gives only the day some options expire, give that and say "options_expire".

amounts: every number of shares, options or dollars said about this person's plan, each one once, with its meaning.
- "most_the_whole_plan_may_trade": the total for the whole plan. Give this only if the passage states that total.
- "one_part_of_the_plan": one of several blocks, awards or option grants that together make the plan.
- "amount_per_day_week_month_or_quarter": a limit or rate for a period, such as "10,000 shares each month".
- "already_traded": shares sold or bought so far. "left_unsold_or_cancelled": what remained when the plan ended.
- "owned_or_kept": shares the person holds, or will still hold afterwards.
- covers is "several_people_together" when one number is given for a group and not for each person.
- A number with a $ sign is "dollars", never "shares".

trades: "gift_only" if the plan only gives shares away. "not_stated" if the passage does not say.
quote: the words of the passage that report this plan, copied exactly, at most 60 words.
If the passage reports no such plan, return an empty list.

Answer with JSON only, in this shape. Where words are separated by "|", choose the one that fits:
{"plans": [{"insider_name": "...",
  "event": "adopted|terminated|changed|only_planned_or_allowed|ended_by_itself",
  "event_date": "YYYY-MM-DD" or null,
  "event_date_is": "day_of_the_event|first_day_of_trading|announcement_or_filing|as_of_date|other|no_date",
  "end_date": "YYYY-MM-DD" or null,
  "end_date_is": "plan_ends|options_expire|other|no_date",
  "trades": "sale|purchase|both|gift_only|not_stated",
  "amounts": [{"number": 1000, "unit": "shares|options|dollars|percent",
    "covers": "this_person|several_people_together",
    "meaning": "most_the_whole_plan_may_trade|one_part_of_the_plan|amount_per_day_week_month_or_quarter|already_traded|left_unsold_or_cancelled|owned_or_kept|something_else"}],
  "quote": "..."}]}
"""  # noqa: E501


# Ollama can force an answer into a JSON schema, but this model then picks wrong labels ("not_stated" for "a plan to
# sell 80,000 shares"). So it writes free JSON, and Reading checks the shape afterwards.
KEY = hashlib.sha256((SYSTEM + MODEL).encode()).hexdigest()[:16]


def tidy(a: dict) -> dict:
    """Undo two harmless slips of free JSON: the list under another key, and an amount without a number."""
    a = a.get("properties", a)
    for p in a.get("plans", []):
        p["amounts"] = [x for x in p.get("amounts") or [] if x.get("number") is not None]
        p["event_date"], p["end_date"] = p.get("event_date") or None, p.get("end_date") or None
    return a


def db() -> sqlite3.Connection:
    OUT.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(OUT / "answers.sqlite", timeout=60)
    con.execute(
        "create table if not exists a (sha text, prompt text, answer text, error text, at real, primary key(sha, prompt))"
    )
    return con


def rows_of(rel: Path) -> list[dict]:
    import duckdb

    cur = duckdb.sql(
        f"""select p.*, x.passage_text, x.form from '{rel}/plans.parquet' p left join
        (select passage_sha256, any_value(passage_text) passage_text, any_value(form) form
         from '{rel}/extraction_passages.parquet' group by 1) x using (passage_sha256)
        where p.extraction_method = 'llm' order by p.plan_event_id"""
    )
    return [dict(zip(cur.columns, r, strict=True)) for r in cur.fetchall()]


def tagged_rows(rel: Path, ids: set[str]) -> list[dict]:
    """Rows from tags, each with the passage that names the person: the tags themselves have no passage."""
    import duckdb

    con = duckdb.connect()
    cur = con.execute(
        f"""select p.* exclude (passage_sha256), x.passage_sha256, x.passage_text from '{rel}/plans.parquet' p
        join '{rel}/extraction_passages.parquet' x on x.accession = p.filing_accession
        where p.extraction_method = 'xbrl' order by p.plan_event_id, length(x.passage_text) desc"""
    )
    names, out = [d[0] for d in cur.description], {}
    for r in cur.fetchall():
        r = dict(zip(names, r, strict=True))
        k = r["plan_event_id"]
        if (
            k in ids
            and k not in out
            and surname(r["insider_name"]) in re.sub(r"[^a-z]", "", r["passage_text"].lower())
        ):
            out[k] = r
    return list(out.values())


@click.group()
def cli() -> None:
    pass


@cli.command()
@click.argument("release", type=click.Path(path_type=Path, exists=True))
@click.option("--only", type=click.Path(path_type=Path), help="A file of plan_event_ids, one per line.")
@click.option("--tagged", is_flag=True, help="The ids in --only are rows from tags.")
@click.option("--limit", type=int)
@click.option("--streams", type=int, default=2, show_default=True)
def read(release: Path, only: Path | None, tagged: bool, limit: int | None, streams: int) -> None:
    from tenb51.extract.providers import get_provider

    con = db()
    done = {s for (s,) in con.execute("select sha from a where prompt=? and answer is not null", [KEY])}
    want = set(only.read_text().split()) if only else None
    todo = {
        r["passage_sha256"]: r
        for r in (tagged_rows(release, want or set()) if tagged else rows_of(release))
        if (want is None or r["plan_event_id"] in want) and r["passage_sha256"] not in done
    }
    todo = list(todo.items())[:limit]
    prov, t0 = get_provider("ollama", MODEL), time.time()
    click.echo(f"{len(done)} answered, {len(todo)} to read")

    def one(kv):
        sha, r = kv
        user = f"Form: {r['filing_form']}\nFiled: {r['filing_date']}\nPassage:\n<<<\n{r['passage_text'].strip()}\n>>>"
        try:
            text = prov.complete(SYSTEM, user, "json").text
            text = json.dumps(tidy(json.loads(text)))
            Reading.model_validate_json(text)
            return sha, text, None
        except Exception as e:  # kept, and tried again by the next run
            return sha, None, f"{type(e).__name__}: {e}"[:300]

    bad = 0
    with ThreadPoolExecutor(streams) as ex:
        for n, (sha, text, err) in enumerate(ex.map(one, todo), 1):
            con.execute("insert or replace into a values (?,?,?,?,?)", [sha, KEY, text, err, time.time()])
            con.commit()
            bad += err is not None
            if n % 100 == 0 or n == len(todo):
                click.echo(f"{n} of {len(todo)}, {bad} failed, {60 * n / (time.time() - t0):.1f} a minute")


# ---------------------------------------------------------------- compare

EVENT = {
    "adopted": "adopt",
    "terminated": "terminate",
    "changed": "modify",
    "only_planned_or_allowed": "adopt",
}
_SUFFIX = re.compile(r",? (jr|sr|ii|iii|iv|m\.?d|ph\.?d|esq|cpa)\b\.?", re.I)


def surname(name: str) -> str:
    name = re.sub(r"\(.*?\)", " ", _SUFFIX.sub(" ", name or "")).replace(",", " ").strip()
    return re.sub(r"[^a-z]", "", name.split()[-1].lower()) if name.split() else ""


def shares_of(p: dict) -> tuple[float | None, set[str]]:
    """The plan's own total by this reading, and what else its numbers were said to be."""
    own = [
        a
        for a in p["amounts"]
        if a["covers"] == "this_person" and a["unit"] in ("shares", "options") and a["number"] > 0
    ]
    whole = [a["number"] for a in own if a["meaning"] == "most_the_whole_plan_may_trade"]
    parts = [a["number"] for a in own if a["meaning"] == "one_part_of_the_plan"]
    other = {
        "group"
        if a["covers"] != "this_person"
        else a["unit"]
        if a["unit"] in ("dollars", "percent")
        else a["meaning"]
        for a in p["amounts"]
    } - {"most_the_whole_plan_may_trade", "one_part_of_the_plan"}
    return (max(whole) if whole else sum(parts) or None), other


def differences(r: dict, plans: list[dict]) -> tuple[list[str], dict | None]:
    last = surname(r["insider_name"])
    same = [p for p in plans if last and last == surname(p["insider_name"])]
    if not same:
        return ["person_not_found"], None

    def score(p):
        s, _ = shares_of(p)
        return (
            EVENT.get(p["event"]) == r["action"],
            p["event_date"] == str(r["action_date"]),
            s == r["aggregate_shares"],
        )

    p = max(same, key=score)
    out = []
    if EVENT.get(p["event"]) != r["action"]:
        out.append(f"action:{p['event']}")
    elif (p["event"] == "only_planned_or_allowed") != bool(r["intended_only"]):
        out.append(f"intended:{p['event']}")
    real = p["event_date"] if p["event_date_is"] == "day_of_the_event" else None
    if r["action_date"] and str(r["action_date"]) != real:
        out.append(f"date:{p['event_date']}:{p['event_date_is']}")
    elif real and not r["action_date"]:
        out.append(f"date_missing:{real}")
    end = p["end_date"] if p["end_date_is"] in ("plan_ends", "options_expire") else None
    if r["plan_end_date"] and str(r["plan_end_date"]) != end:
        out.append(f"end:{p['end_date']}:{p['end_date_is']}")
    elif end and not r["plan_end_date"] and r["action"] != "terminate":
        out.append(f"end_missing:{end}:{p['end_date_is']}")
    n, other = shares_of(p)
    if r["aggregate_shares"] and r["aggregate_shares"] != n:
        kinds = [
            "group"
            if a["covers"] != "this_person"
            else a["unit"]
            if a["unit"] in ("dollars", "percent")
            else a["meaning"]
            for a in p["amounts"]
            if a["number"] == r["aggregate_shares"]
        ]
        out.append(f"shares:{n}:{'/'.join(kinds) or 'not_given'}")
    elif n and not r["aggregate_shares"]:
        out.append(f"shares_missing:{n}")
    d = {"gift_only": "unknown", "not_stated": "unknown"}.get(p["trades"], p["trades"])
    if d != r["direction"]:
        out.append(f"direction:{p['trades']}")
    return out, p


@cli.command()
@click.argument("release", type=click.Path(path_type=Path, exists=True))
@click.option("--out", type=click.Path(path_type=Path), default=OUT / "differences.csv", show_default=True)
@click.option(
    "--tagged", type=click.Path(path_type=Path), help="A file of ids of rows from tags to compare instead."
)
def compare(release: Path, out: Path, tagged: Path | None) -> None:
    got = {
        s: json.loads(a)["plans"]
        for s, a in db().execute("select sha, answer from a where prompt=? and answer is not null", [KEY])
    }
    source = tagged_rows(release, set(tagged.read_text().split())) if tagged else rows_of(release)
    rows = [r for r in source if r["passage_sha256"] in got]
    kinds: dict[str, int] = {}
    keep = "plan_event_id insider_name action action_date plan_end_date aggregate_shares direction intended_only needs_review corrected source_url".split()
    n = 0
    with out.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([*keep, "differences", "second_reading"])
        for r in rows:
            d, p = differences(r, got[r["passage_sha256"]])
            for x in d:
                kinds[x.split(":")[0]] = kinds.get(x.split(":")[0], 0) + 1
            if d:
                n += 1
                w.writerow([*(r[k] for k in keep), " ".join(d), json.dumps(p)])
    click.echo(f"{len(rows)} rows read twice, {n} differ: {kinds}")


if __name__ == "__main__":
    cli()

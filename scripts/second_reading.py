"""A second, blind reading of plans where the filing's XBRL tag and Haiku's reading of its text differ.

    python scripts/second_reading.py prepare dist/releases/v2026.12.5     # free: picks the rows, prices them
    python scripts/second_reading.py run --max-usd 6 --yes                # PAID, needs ANTHROPIC_API_KEY
    python scripts/second_reading.py recover                              # free: after a run that died
    python scripts/second_reading.py score                                # free: what it would correct

The model gets the prompt Haiku got and is told neither value. Everything goes in DIR (default
data/second_reading): its own answer cache and spending ledger, so Haiku's answers, the warehouse
and the release are never written to. Answers are cached as each batch ends; a re-run sends only
what is missing. ``prepare`` also adds control rows, where tag and Haiku agree: how often the
second reading departs from those is how often it would "correct" a value that was right.
"""

from __future__ import annotations

import csv
import json
import random
import re
from pathlib import Path

import click

from tenb51.extract.budget import Budget, Ledger, Usage, usage_cost
from tenb51.extract.llm_schema import LlmExtraction, build_user_prompt
from tenb51.extract.pricing import PRICES
from tenb51.extract.runner import Extractor, ResultCache
from tenb51.schema import QueueItem

MODEL = "claude-opus-5-5"
SYSTEM_TOKENS = 2720  # prompt and schema, as billed in the four-model pilot
CHARS_PER_TOKEN = 3.0
CONTROLS = 60
SEED = 20261223

ROWS = """
with rec as (
  select accession, action, extraction_method as m, passage_sha256 as sha,
    lower(split_part(insider_name,' ',-1)) as last, plan_date, aggregate_shares as sh
  from read_parquet('{rel}/extraction_records.parquet')
), pairs as (
  select p.plan_event_id, p.xbrl_llm_agree as agree, p.insider_name, p.action, p.action_date, p.aggregate_shares as released,
    p.n_trades_linked, p.source_url, l.sha, x.plan_date as tag_date, l.plan_date as haiku_date, x.sh as tag_shares, l.sh as haiku_shares
  from read_parquet('{rel}/plans.parquet') p
  join rec x on x.m='xbrl' and x.accession=p.filing_accession and x.action=p.action and x.last=lower(split_part(p.insider_name,' ',-1))
  join rec l on l.m='llm' and l.accession=p.filing_accession and l.action=p.action and l.last=lower(split_part(p.insider_name,' ',-1))
  where p.extraction_method='xbrl' and p.llm_model is not null and l.sha is not null
  qualify row_number() over (partition by plan_event_id
    order by (x.plan_date=l.plan_date) desc nulls last, (x.sh=l.sh) desc nulls last, l.sha)=1
)
"""
# A tag exactly 1,000 or 1,000,000 times the text is a known slip the release already corrects.
TARGET = """agree=false and (tag_shares<>haiku_shares or tag_date<>haiku_date)
  and not (released=haiku_shares and tag_shares in (1000*haiku_shares, 1000000*haiku_shares)
           and tag_date is not distinct from haiku_date)"""
CONTROL = "agree and tag_shares=haiku_shares and tag_date=haiku_date and released=tag_shares"


def rows_of(rel: Path) -> list[dict]:
    import duckdb

    c = duckdb.connect()
    base = ROWS.format(rel=rel)
    cols = (
        "plan_event_id, insider_name, action, action_date, released, tag_shares, haiku_shares, tag_date, "
        "haiku_date, n_trades_linked, source_url, sha"
    )
    names = [n.strip() for n in cols.split(",")]
    out = [
        dict(zip(names, r, strict=True), kind="target")
        for r in c.execute(
            f"{base} select {cols} from pairs where {TARGET} order by plan_event_id"
        ).fetchall()
    ]
    ctrl = [
        dict(zip(names, r, strict=True), kind="control")
        for r in c.execute(
            f"{base} select {cols} from pairs where {CONTROL} order by plan_event_id"
        ).fetchall()
    ]
    # Other rows for the same person, action and day in the same filing: a plan the tags split into parts, or tagged twice.
    twins = {
        k: v
        for k, *v in c.execute(
            f"""select a.plan_event_id, count(*) filter (a.action = b.action), sum(b.aggregate_shares) from '{rel}/plans.parquet' a join '{rel}/plans.parquet' b
            on split_part(a.plan_event_id, ':', 1) = split_part(b.plan_event_id, ':', 1)
            and a.plan_event_id <> b.plan_event_id
            and lower(split_part(a.insider_name, ' ', -1)) = lower(split_part(b.insider_name, ' ', -1))
            and a.action_date is not distinct from b.action_date group by 1"""
        ).fetchall()
    }
    for r in out + ctrl:
        r["twins"], r["twin_shares"] = twins.get(r["plan_event_id"], (0, None))
    taken = {r["sha"] for r in out}
    ctrl = [r for r in ctrl if r["sha"] not in taken]
    return out + sorted(
        random.Random(SEED).sample(ctrl, min(CONTROLS, len(ctrl))), key=lambda r: r["plan_event_id"]
    )


def items_of(rel: Path, shas: set[str]) -> list[QueueItem]:
    import duckdb

    c = duckdb.connect()
    c.execute("create table want (sha varchar)")
    c.executemany("insert into want values (?)", [(s,) for s in sorted(shas)])
    cur = c.execute(
        f"""select accession, cik, form, filed_date, section, passage_text, passage_sha256, char_start, char_end,
        has_xbrl_tags, footnote_id, source_url from read_parquet('{rel}/extraction_passages.parquet')
        where passage_sha256 in (select sha from want)
        qualify row_number() over (partition by passage_sha256 order by accession)=1 order by passage_sha256"""
    )
    names = [d[0] for d in cur.description]
    return [QueueItem(**dict(zip(names, r, strict=True))) for r in cur.fetchall()]


def load(folder: Path) -> tuple[list[dict], list[QueueItem]]:
    rows = json.loads((folder / "rows.json").read_text())
    lines = (folder / "queue.jsonl").read_text().splitlines()
    return rows, [QueueItem.model_validate_json(x) for x in lines]


def estimate(items: list[QueueItem], plans: dict[str, int], model: str) -> dict[str, float]:
    """USD at the batch price: system prompt cached (as in the pilot), and with no caching at all."""
    user = sum(len(build_user_prompt(i)) for i in items) / CHARS_PER_TOKEN
    out = sum(40 + 200 * max(1, plans.get(i.passage_sha256, 1)) for i in items)
    n, sys = len(items), SYSTEM_TOKENS
    hit = Usage(input=int(user), cache_read=n * sys, output=int(out))
    miss = Usage(input=int(user) + n * sys, output=int(2 * out))  # and answers twice as long
    return {"expected": usage_cost(model, hit, batch=True), "high": usage_cost(model, miss, batch=True)}


def provider_for(model: str):
    from tenb51.extract.providers import get_provider

    return get_provider("anthropic", model)


@click.group(help=__doc__)
@click.option(
    "--dir", "folder", type=click.Path(path_type=Path), default=Path("data/second_reading"), show_default=True
)
@click.pass_context
def cli(ctx, folder) -> None:
    ctx.obj = folder


@cli.command()
@click.argument("release", type=click.Path(exists=True, path_type=Path))
@click.option("--force", is_flag=True, help="Replace the row list although answers were already paid for.")
@click.pass_obj
def prepare(folder: Path, release: Path, force: bool) -> None:
    """Pick the rows from a release and price them. Calls no model."""
    import duckdb

    if (folder / "answers.sqlite").exists() and not force:
        raise click.ClickException(f"{folder} already has answers; use another --dir, or --force")
    rows = rows_of(release)
    items = items_of(release, {r["sha"] for r in rows})
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "rows.json").write_text(json.dumps(rows, indent=1, default=str))
    (folder / "queue.jsonl").write_text("".join(i.model_dump_json() + "\n" for i in items))
    (folder / "release.txt").write_text(f"{release.name}\n")
    plans = dict(
        duckdb.sql(
            f"""select passage_sha256, count(*) from read_parquet('{release}/extraction_records.parquet')
            where extraction_method='llm' group by 1"""
        ).fetchall()
    )
    n = sum(r["kind"] == "target" for r in rows)
    linked = sum(r["kind"] == "target" and (r["n_trades_linked"] or 0) > 0 for r in rows)
    click.echo(
        f"{release.name}: {n} rows ({linked} with linked trades) + {len(rows) - n} controls, {len(items)} passages"
    )
    for model in ("claude-sonnet-5-5", "claude-opus-5-5"):
        e = estimate(items, plans, model)
        click.echo(f"  {model}: about ${e['expected']:.2f}, at most about ${e['high']:.2f}")


@cli.command()
@click.option("--model", default=MODEL, show_default=True)
@click.option("--max-usd", type=float, required=True, help="Hard cap on what this run is billed.")
@click.option("--yes", is_flag=True, help="Required: confirms you accept the cost.")
@click.pass_obj
def run(folder: Path, model: str, max_usd: float, yes: bool) -> None:
    """PAID. Send the passages through the Message Batches API, up to the cap."""
    _, items = load(folder)
    if model not in PRICES:
        raise click.UsageError(f"no price for {model}; add it to tenb51/extract/pricing.py")
    if not yes:
        raise click.ClickException(
            f"not started: {len(items)} passages to {model}; add --yes to run (this spends money)"
        )
    provider = provider_for(model)
    ledger = Ledger(folder / "spend.sqlite")
    budget = Budget(model, max_usd, batch=True, max_output_tokens=provider.max_tokens, ledger=ledger)
    cache = ResultCache(folder / "answers.sqlite")
    ex = Extractor(provider, cache, budget=budget)
    click.echo(
        "Sending. A batch usually ends within an hour, 24 hours at most; if this stops, use `recover`."
    )
    try:
        results = ex.run(items, batch=True)
    finally:
        click.echo(budget.describe())
        cache.close()
        ledger.close()
    ok = sum(r.status == "ok" for r in results)
    click.echo(
        f"{ok} of {len(items)} passages answered"
        + (f", {len(ex.skipped)} held back by the cap" if ex.skipped else "")
    )


@cli.command()
@click.option("--model", default=MODEL, show_default=True)
@click.pass_obj
def recover(folder: Path, model: str) -> None:
    """Free. Read a stopped run's finished batches back into the answer cache."""
    from tenb51.extract.recover import recover as read_back

    _, items = load(folder)
    rec = read_back(provider_for(model), items, ResultCache(folder / "answers.sqlite"),
                    ledger_path=str(folder / "spend.sqlite"), echo=click.echo)  # fmt: skip
    click.echo(f"{rec.new} answers added. Run again with the same command to send what is missing.")


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is b
    if isinstance(a, float | int) and isinstance(b, float | int):
        return abs(a - b) < 0.5
    return str(a) == str(b)


def judge(row: dict, plans: list) -> dict:
    """Compare the second reading of one passage with the two values. ``plans`` are PlanRecords."""
    last = row["insider_name"].split()[-1].lower()
    mine = [p for p in plans if p.insider_name.split()[-1].lower() == last and str(p.action) == row["action"]]
    dated = [p for p in mine if str(p.plan_date) in (str(row["tag_date"]), str(row["haiku_date"]))]
    pick = dated if dated else mine
    if len(pick) != 1:
        return {"verdict": "not found" if not pick else "several plans fit", "shares": None, "date": None}
    p = pick[0]
    shares, day = p.aggregate_shares, str(p.plan_date) if p.plan_date else None

    def side(tag, haiku, got) -> str:
        if _same(tag, haiku):
            return "agrees" if _same(got, tag) else "differs"
        return "tag" if _same(got, tag) else "haiku" if _same(got, haiku) else "third"

    s = side(row["tag_shares"], row["haiku_shares"], shares)
    d = side(row["tag_date"], row["haiku_date"], day)
    return {"verdict": f"shares: {s}, date: {d}", "shares": shares, "date": day, "s": s, "d": d}


# Words that mean two amounts overlap ("up to 75,000 shares, including 50,100 RSUs"), are not both sales (a gift), or
# are an instalment and its total. Adding them up is then wrong, and Opus and Haiku both add them.
OVERLAP = re.compile(
    r"includ|consist|compris|of which|gift|donat|charit|lesser of|proceeds|purchase of|subsequent sale|"
    r"for a total|maximum number|every (?:month|three)|monthly|quarterly basis|each director|"
    r"acquired and held|to fulfill|options to be exercised|obligations arising from the exercise",
    re.I,
)


def advise_shares(amounts: list[float], tag: float | None, passage: str) -> str:
    """'apply' when the new share count is plain in the text, 'look' when a person should decide."""
    text = " ".join(passage.split())
    at = [text.find(f"{int(a):,}") for a in amounts]
    if not amounts or min(at) < 0:
        return "look"
    if len(amounts) == 1:
        # a tag under 100 is a percentage of a grant, unless it is the same number in thousands
        small = tag is not None and 0 < tag < 100
        return "look" if small and not _same(tag * 1000, amounts[0]) else "apply"
    if len(amounts) > 2 and _same(2 * max(amounts), sum(amounts)):
        return "look"  # one amount is the total of the others
    if len(set(amounts)) < len(amounts) or max(at) - min(at) > 450:
        return "look"
    if f"{int(sum(amounts)):,}" in text:
        return "apply"
    if re.search(r"\d *\| *[\d(]", text[min(at) : max(at) + 1]):
        return "look"  # neighbouring table columns, such as options exercised and shares sold
    return "look" if OVERLAP.search(text[max(0, min(at) - 110) : max(at) + 130]) else "apply"


@cli.command()
@click.option("--model", default=MODEL, show_default=True)
@click.option("--sample", default=40, show_default=True, help="Rows to put in the hand-check file.")
@click.pass_obj
def score(folder: Path, model: str, sample: int) -> None:
    """Free. What the second reading backs, what it would change, and a file to check by hand."""
    from tenb51.extract.providers import ModelInfo

    rows, items = load(folder)
    cache = ResultCache(folder / "answers.sqlite")
    ex = Extractor.__new__(Extractor)  # interpretation only: no provider, so nothing can be sent
    ex._info, ex.clock = (
        ModelInfo("anthropic", model),
        lambda: __import__("datetime").datetime.now().astimezone(),
    )
    read, text, raw = {}, {}, {}
    for it in items:
        comp = cache.get(ResultCache.key(ex._info, build_user_prompt(it)))
        text[it.passage_sha256] = it.passage_text
        if comp:
            read[it.passage_sha256] = ex._interpret(it, comp, cached=True).plans
            raw[it.passage_sha256] = LlmExtraction.model_validate_json(comp.text).plans
    counts: dict[str, dict[str, int]] = {"target": {}, "control": {}}
    changes = {"shares": 0, "date": 0}
    plain = {"shares": 0, "date": 0}
    shown = []
    with open(folder / "result.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow("kind plan_event_id insider_name action verdict released_shares second_shares tag_shares haiku_shares "
                   "released_date second_date tag_date haiku_date n_trades_linked would_change shares_advice date_advice second_amounts source_url".split())  # fmt: skip
        for r in rows:
            if r["sha"] not in read:
                j = {"verdict": "no answer yet", "shares": None, "date": None}
            else:
                j = judge(r, read[r["sha"]])
            counts[r["kind"]][j["verdict"]] = counts[r["kind"]].get(j["verdict"], 0) + 1
            # A change is proposed only where the second reading backs one of the two values.
            ch = []
            if j.get("s") in ("tag", "haiku", "differs") and not _same(j["shares"], r["released"]):
                ch.append("shares")
            if j.get("d") in ("tag", "haiku", "differs") and not _same(j["date"], r["action_date"]):
                ch.append("date")
            advice = {"shares": "", "date": ""}
            am = []
            if "shares" in ch:
                last = r["insider_name"].split()[-1].lower()
                am = [p.share_amounts for p in raw[r["sha"]] if p.insider_name.split()[-1].lower() == last
                      and str(p.action) == r["action"] and _same(sum(p.share_amounts), j["shares"])]  # fmt: skip
                advice["shares"] = advise_shares(am[0] if am else [], r["tag_shares"], text[r["sha"]])
                both = (r["released"] or 0) + (r.get("twin_shares") or 0)
                if r.get("twins") or (r.get("twin_shares") and _same(both, j["shares"])):
                    # the new total may cover the other row too
                    advice["shares"] = "look"
            if "date" in ch:
                advice["date"] = "apply" if j["date"] else "look"
            if r["kind"] == "target":
                for k in ch:
                    changes[k] += 1
                    plain[k] += advice[k] == "apply"
                # A total printed in brackets and read as negative is a sign slip: nothing to check by hand.
                if "apply" in advice.values() and not (r["released"] or 0) < 0:
                    shown.append((r, j))
            w.writerow([r["kind"], r["plan_event_id"], r["insider_name"], r["action"], j["verdict"], r["released"], j["shares"],
                        r["tag_shares"], r["haiku_shares"], r["action_date"], j["date"], r["tag_date"], r["haiku_date"],
                        r["n_trades_linked"], "+".join(ch), advice["shares"], advice["date"],
                        " + ".join(f"{a:,.0f}" for a in am[0]) if am else "", r["source_url"]])  # fmt: skip
    # Hand check without knowing which value came from where: values in random order, key kept apart.
    rng = random.Random(SEED)
    pick = rng.sample(shown, min(sample, len(shown)))
    with (
        open(folder / "hand_check.csv", "w", newline="") as fh,
        open(folder / "hand_check_key.csv", "w", newline="") as kh,
    ):
        w, k = csv.writer(fh), csv.writer(kh)
        w.writerow(
            [
                "id",
                "insider_name",
                "action",
                "values (shares / date)",
                "right shares",
                "right date",
                "source_url",
                "passage",
            ]
        )
        k.writerow(["id", "plan_event_id", "tag", "haiku", "second reading", "released"])
        for i, (r, j) in enumerate(pick, 1):
            vals = {
                "tag": f"{r['tag_shares']} / {r['tag_date']}",
                "haiku": f"{r['haiku_shares']} / {r['haiku_date']}",
                "second": f"{j['shares']} / {j['date']}",
            }
            distinct = sorted(set(vals.values()))
            rng.shuffle(distinct)
            w.writerow(
                [
                    i,
                    r["insider_name"],
                    r["action"],
                    "  OR  ".join(distinct),
                    "",
                    "",
                    r["source_url"],
                    text[r["sha"]],
                ]
            )
            k.writerow([i, r["plan_event_id"], *vals.values(), f"{r['released']} / {r['action_date']}"])
    for kind in ("target", "control"):
        click.echo(f"{kind}: {sum(counts[kind].values())} rows")
        for v, n in sorted(counts[kind].items(), key=lambda x: -x[1]):
            click.echo(f"  {n:>5}  {v}")
    click.echo(
        f"Would change {changes['shares']} share counts and {changes['date']} dates. Nothing was changed."
    )
    click.echo(
        f"Plain in the text: {plain['shares']} share counts and {plain['date']} dates. A person should look at the rest."
    )
    click.echo(f"Wrote result.csv, hand_check.csv ({len(pick)} rows) and hand_check_key.csv in {folder}")


if __name__ == "__main__":
    cli()

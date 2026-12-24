"""Have a larger model read the filings behind an error sample, without seeing the stored values.

    python scripts/error_sample.py draw <release> <folder>/sample.csv
    python scripts/error_sample_reader.py read <release> <folder> --dry-run   # free: how many passages, no key
    python scripts/error_sample_reader.py read <release> <folder>             # PAID, stops before --cap
    python scripts/error_sample_reader.py compare <release> <folder>          # free: writes differences.csv

``read`` sends each passage once, at the half price for batches, and stops before the total would pass the cap.
It is safe to run again: it first picks up a batch already sent, then sends only what has no answer. The API key
is asked for if ANTHROPIC_API_KEY is not set, and is neither shown nor saved. A difference is a row to look at in
the filing, not an error; and rows without one can still be wrong, because two readers can make the same mistake.
"""

import csv
import getpass
import json
import os
import re
import sys
import time
from pathlib import Path

import click

sys.path.insert(0, str(Path(__file__).parent))
import second_text_reading as S  # noqa: E402

MODEL = "claude-opus-5-6"
PRICE_IN, PRICE_OUT = 2.00, 10.00  # US dollars per million tokens, in batches


class Plan(S.Plan):
    adopted_on: str | None = None


class Reading(S.Reading):
    plans: list[Plan]


ASK = "end_date: the last day the plan can run."
SHAPE = '  "end_date": "YYYY-MM-DD" or null,'
assert S.SYSTEM.count(ASK) == S.SYSTEM.count(SHAPE) == 1
SYSTEM = S.SYSTEM.replace(
    ASK,
    'adopted_on: only for "terminated", "changed" and "ended_by_itself": the day that same plan was first adopted. '
    "Null if the passage does not say.\n\n" + ASK,
).replace(SHAPE, '  "adopted_on": "YYYY-MM-DD" or null,\n' + SHAPE)


def sampled(release: Path, folder: Path) -> list[dict]:
    """The sampled rows with the passage to read; for a tagged row, the longest one that names the person."""
    with (folder / "sample.csv").open() as f:
        ids = [r["plan_event_id"] for r in csv.DictReader(f)]
    found = {r["plan_event_id"]: r for r in S.rows_of(release) if r["plan_event_id"] in set(ids)}
    found |= {r["plan_event_id"]: r for r in S.tagged_rows(release, set(ids))}
    without = [i for i in ids if i not in found or not found[i]["passage_text"]]
    if without:
        click.echo(
            f"{len(without)} rows have no passage naming the person, to read by hand: {' '.join(without)}"
        )
    return [found[i] for i in ids if i not in without]


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


def spent(folder: Path) -> float:
    return sum(x["usd"] for x in lines(folder / "spend.jsonl"))


def collect(client, folder: Path, batch_id: str) -> None:
    while client.messages.batches.retrieve(batch_id).processing_status != "ended":
        click.echo("  waiting for the batch to finish...")
        time.sleep(20)
    tokens_in = tokens_out = bad = 0
    out = []
    for e in client.messages.batches.results(batch_id):
        if e.result.type != "succeeded":  # not billed, so the next run sends it again
            bad += 1
            continue
        m, answer, error = e.result.message, None, None
        u = m.usage
        tokens_in += u.input_tokens + (u.cache_creation_input_tokens or 0) + (u.cache_read_input_tokens or 0)
        tokens_out += u.output_tokens
        raw = "".join(x.text for x in m.content if x.type == "text")
        try:
            if m.stop_reason != "end_turn":
                raise ValueError(f"stopped: {m.stop_reason}")
            answer = S.tidy(json.loads(re.search(r"\{.*\}", raw, re.S)[0]))
            Reading.model_validate(answer)
        except Exception as x:  # billed, so it is kept and not sent again
            answer, error, bad = None, f"{type(x).__name__}: {x}"[:300], bad + 1
        out.append(
            {"passage_sha256": e.custom_id, "answer": answer, "error": error, "raw": raw if error else None}
        )
    usd = (tokens_in * PRICE_IN + tokens_out * PRICE_OUT) / 1e6
    with (folder / "answers.jsonl").open("a") as f:
        f.writelines(json.dumps(x) + "\n" for x in out)
    with (folder / "spend.jsonl").open("a") as f:
        f.write(json.dumps({"batch": batch_id, "input": tokens_in, "output": tokens_out, "usd": usd}) + "\n")
    (folder / "pending.json").unlink(missing_ok=True)
    click.echo(f"  batch read: {bad} failed, ${usd:.2f}; ${spent(folder):.2f} so far")


def run(client, rows: list[dict], folder: Path, cap: float, step: int) -> None:
    pending = folder / "pending.json"
    if pending.exists():
        collect(client, folder, json.loads(pending.read_text())["id"])
    passages = {r["passage_sha256"]: r for r in rows}
    seen = {x["passage_sha256"] for x in lines(folder / "answers.jsonl")}
    todo = [(k, r) for k, r in passages.items() if k not in seen]
    click.echo(f"{len(passages)} passages, {len(todo)} to send to {MODEL}")
    while todo:
        part, todo = todo[:step], todo[step:]
        n = len(lines(folder / "answers.jsonl"))
        # the price so far says what the next batch costs; before that, 3 cents each is well above the test's 1.35
        each = 1.25 * spent(folder) / n if n else 0.03
        if spent(folder) + each * len(part) > cap:
            click.echo(
                f"Stopped at ${spent(folder):.2f}: the next batch could pass ${cap:.2f}. {n} are read."
            )
            return
        batch = client.messages.batches.create(
            requests=[
                {
                    "custom_id": k,
                    "params": {
                        "model": MODEL,
                        "max_tokens": 6000,
                        "system": SYSTEM,
                        "messages": [
                            {
                                "role": "user",
                                "content": f"Form: {r['filing_form']}\nFiled: {r['filing_date']}\n"
                                f"Passage:\n<<<\n{r['passage_text'].strip()}\n>>>",
                            }
                        ],
                    },
                }
                for k, r in part
            ]
        )
        pending.write_text(json.dumps({"id": batch.id}))
        click.echo(f"sent {len(part)}")
        collect(client, folder, batch.id)
    click.echo(f"Done. Total ${spent(folder):.2f}. You can close this window.")


@click.group()
def cli() -> None:
    pass


@cli.command()
@click.argument("release", type=click.Path(path_type=Path, exists=True))
@click.argument("folder", type=click.Path(path_type=Path, exists=True))
@click.option("--cap", type=float, default=9.0, show_default=True, help="US dollars.")
@click.option("--step", type=int, default=50, show_default=True, help="Passages per batch.")
@click.option("--dry-run", is_flag=True, help="Count the passages and send nothing.")
def read(release: Path, folder: Path, cap: float, step: int, dry_run: bool) -> None:
    """PAID: read the sampled passages with the larger model."""
    rows = sampled(release, folder)
    if dry_run:
        texts = {r["passage_sha256"]: r["passage_text"] for r in rows}
        click.echo(f"{len(rows)} rows, {len(texts)} passages, {sum(map(len, texts.values())):,} characters")
        return
    import anthropic

    key = os.environ.get("ANTHROPIC_API_KEY") or getpass.getpass("Anthropic API key (not shown): ").strip()
    run(anthropic.Anthropic(api_key=key), rows, folder, cap, step)


@cli.command()
@click.argument("release", type=click.Path(path_type=Path, exists=True))
@click.argument("folder", type=click.Path(path_type=Path, exists=True))
def compare(release: Path, folder: Path) -> None:
    """List every sampled row with what the second reader said differently (empty if nothing)."""
    answers = {x["passage_sha256"]: x["answer"] for x in lines(folder / "answers.jsonl") if x["answer"]}
    shown = "plan_event_id insider_name action action_date adoption_date plan_end_date aggregate_shares direction intended_only needs_review source_url".split()
    n = differ = 0
    with (folder / "differences.csv").open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow([*shown, "differences", "second_reading"])
        rows = sampled(release, folder)
        with (folder / "sample.csv").open() as g:
            missing = [
                x for x in csv.DictReader(g) if x["plan_event_id"] not in {r["plan_event_id"] for r in rows}
            ]
        for x in missing:
            w.writerow(
                [
                    x["plan_event_id"],
                    x["value_name"],
                    x["value_action"],
                    *[""] * (len(shown) - 4),
                    x["source_url"],
                    "not_read",
                    "",
                ]
            )
        for r in rows:
            if r["passage_sha256"] not in answers:
                w.writerow([*(r[k] for k in shown), "not_read", ""])
                continue
            found, plan = S.differences(r, answers[r["passage_sha256"]]["plans"])
            if plan and r["action"] != "adopt":
                first = plan.get("adopted_on")
                if (str(r["adoption_date"]) if r["adoption_date"] else None) != (first or None):
                    found.append(f"adopted_on:{first}")
            n, differ = n + 1, differ + bool(found)
            w.writerow([*(r[k] for k in shown), " ".join(found), json.dumps(plan) if plan else ""])
    click.echo(f"{n} rows read twice, {differ} differ")


if __name__ == "__main__":
    cli()

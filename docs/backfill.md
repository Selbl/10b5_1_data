# Backfill: history from 2001, and what the LLM step costs

```bash
export TENB51_USER_AGENT="Name email@example.com"
10b5 backfill fetch --from 2001-01-01          # EDGAR only, free; resumes where it stopped
10b5 backfill price                            # estimate per Claude model; calls no model
10b5 backfill run --provider anthropic --model claude-haiku-5-5 --max-usd 50 --yes
10b5 backfill spent                            # what paid runs were billed; calls no API
10b5 backfill run --provider ollama            # the local model instead: free, slow
```

## Fetch (free)

- **10-K/10-Q filed before Item 408 (2023-07-01).** Only a filing whose main document
  mentions Rule 10b5-1 can give a passage. EDGAR full-text search finds those, quarter by
  quarter: about 27,700 filings from 2001 to mid-2023, instead of every 10-K and 10-Q.
  Full-text search starts in 2001; Rule 10b5-1 took effect in October 2000.
- **10-K/10-Q from 2023-07-01.** Every filing, from the full index (about 6,000 a quarter),
  because the Item 408 XBRL tags are read from all of them.
- **Form 4 footnotes.** The SEC's quarterly insider data sets, from 2006 Q1 (the first one
  published). Form 4 footnotes before 2006 are not covered.

`fetch` skips filings already in the warehouse and records the last quarter it finished, so
it can be stopped and re-run. Expect most of a day at EDGAR's rate limit.

## Run (paid on Claude)

`run` sends every queued passage the model has not answered yet. Identical prompts (the same
footnote on many Form 4s) are sent once. The run:

- uses the Message Batches API: half price, results within 24 hours, 5,000 requests a batch;
- marks the system prompt for prompt caching (a cache hit inside a batch is best effort);
- keeps thinking to the least each model allows, because thinking is billed as output.
  Haiku 5.5 runs with thinking off, Sonnet 5.5 with `between_tools`, and Opus 5.5 and Fable
  5.2 (which cannot turn it off) at effort `low`. To let the model think as it likes, set
  `thinking = "adaptive"` under `[options]` in the extract config.

It refuses to start without `--yes`. Each batch's answers are cached locally
(`data/cache/llm_cache.sqlite`) as soon as the batch ends, so a run that stops can be re-run
and pays only for what is left. (Before 2026-12-23 they were cached only when the whole run
ended; for a run that died then, use `recover` below.) Credentials: `ANTHROPIC_API_KEY`, set
in your own terminal.

### Watching a run

`10b5 progress` (free, read-only) shows each paid run (the main run and the 8-K run): requests
answered out of the total, dollars billed, and time left at the pace so far. Answers arrive a
batch of up to 5,000 at a time, so the count moves in steps. `10b5 progress --watch 10`
refreshes every 10 minutes and sends a Mac notification at 25%, 50% and 75%, and when a run
finishes or stops. With `ANTHROPIC_API_KEY` set it also shows the batch Anthropic is working on.

### When a run dies

A batch keeps running on Anthropic's side, is billed, and its answers stay downloadable for 29
days. `10b5 backfill recover` (or `10b5 eightk recover`) reads every finished batch of the last
3 days back into the cache for free, including one that was in flight when the run died, and
puts what each cost in the ledger. Then re-run the same command: it sends only what is missing.
Recovery maps each answer back to its passage by its place in the queue, and checks that the
quotes in the answers are in those passages, so the other run's batches are left alone.

## The spending cap

`--max-usd` (default $50, on `backfill run` and on `extract --provider anthropic`) is a hard
cap on what one run is billed:

- Before each batch, every request is counted at its worst case: all input at the cache-write
  rate (the dearest input rate, with about 2 characters a token, well above Claude's real
  ~3) and an answer that uses all of `max_tokens` (4,096). A batch is only as large as what
  is left of the cap could pay for at that worst case.
- When a batch ends, its worst case is replaced by what the API billed (`usage`: input,
  cache-write, cache-read and output tokens, priced in `tenb51/extract/pricing.py`).
  Refused and truncated answers are billed, and counted.
- If a batch's results are lost after it was sent (the connection fails for good), the run
  stops and that batch is counted at its worst case.
- When nothing more fits, the run stops. Filings with a passage not yet sent are left for
  the next run; answers already received are cached and not paid for again.
- Every batch's cost goes in a ledger, `data/cache/llm_spend.sqlite`; `10b5 backfill spent`
  adds it up. The cap is per run: the ledger and the Console's spend limit are what limit the
  total.

The cap can only fail if Anthropic's prices go above those in `pricing.py`. Set a spend
limit in the Claude Console as well (Settings → Spend limits), on a workspace of its own for
this project.

## The pilot

`scripts/pilot_claude.sh --yes` runs the four models on the 396 labelled passages in
`validation/pre2023`, cheapest first, with caps of $1, $3, $5 and $6 ($15 in all), and
scores each. Estimated cost with no cache hits: Haiku $0.07, Sonnet $1.32, Opus $3.84,
Fable $7.67 (Fable may stop at its cap with most of the set done).

## What it would cost

Measured on 2026-12-20 (`scripts/backfill_scope.py`, results in `validation/backfill/`),
with the published prices from that day:

| | Passages | Claude tokens in (each) | Tokens out (each) |
|---|---:|---:|---:|
| Form 4 footnotes that write a date, 2006 Q1 to 2026 Q4 (53% of 4,775 a quarter) | 214,000 | 85 | 170 |
| 10-K/10-Q before Item 408 (27,672 filings mentioning 10b5-1) | 43,000 | 930 | 65 |
| 10-K/10-Q after Item 408, without XBRL tags | 7,800 | 325 | 80 |
| System prompt + output schema, every request | | 2,200 | |

| Model | Batch, 90% cache hits | Batch, no cache hits | Without batch |
|---|---:|---:|---:|
| Claude Haiku 5.5 | $19 | $42 | $84 |
| Claude Sonnet 5.5 | $359 | $842 | $1,684 |
| Claude Opus 5.5 | $717 to $1,511 | $2,478 | $4,955 |
| Claude Fable 5.2 | $1,382 to $2,970 | $4,955 | $9,911 |

With `--all-footnotes` (all 401,000 footnotes): Haiku $32 / $71 / $143, Sonnet $603 / $1,428 /
$2,855.

### Only footnotes that write a date

Footnotes are queued only if they mention Rule 10b5-1. The backfill then sends one to the
model only if it also writes a date ("May 3, 2024", "5/3/24", "June 2021"). A footnote like
"sold under a Rule 10b5-1 trading plan" can only tell the model that a plan exists, which the
plan flag on the trade already records. On the 150 labelled 2021 footnotes, 70 write no date,
and none of the 65 adoption dates or the one termination is among them
(`tests/test_backfill.py`). Skipped footnotes stay in the queue; `--all-footnotes` sends them.
The weekly pipeline is unchanged. The 53% share comes from that one sample.

### Footnote prompts carry no filing date

Since prompt 2026-12-22.1 a footnote's prompt has no `Filed:` line, so the same footnote on
an insider's later Form 4s is one request. On the fetched queue (2026-12-22) that cuts the
dated footnotes from 219,752 distinct prompts to 76,471, and Haiku 5.5 from $23 / $51 to
$13 / $29 (90% / no cache hits). The local 35B model scored the same on the labelled set
with and without the date: footnotes 137/137 found, 135/136 adoption dates; 10-K/10-Q 45/45.

Also sending the 59,000 Item 408 passages that have XBRL tags (a cross-check against the tags,
not needed for the data) adds about 11% (Haiku: $3.50).

Where the numbers come from:
- **Passage counts.** Full-text search hit counts per quarter. Per-quarter footnote counts in
  11 sampled insider data sets from 2006 to 2025 (4,171 to 5,655 distinct prompts a quarter).
  Passages per filing come from the validation samples: 1.56 per filing before Item 408, and
  0.09 per filing for untagged filings after it.
- **Token sizes.**
  - Measured with Qwen 3.6's tokenizer (about 4 characters a token), then raised 30%,
    because Claude's current tokenizer gives about that many more tokens for the same text.
  - Answer lengths are Qwen's measured means on the same passages.
  - Opus 5.5 and Fable 5.2 get a range: 0 to 300 thinking tokens a passage at effort `low`.
    Only a pilot can pin that down.
- **The cost driver.** The 400,000 footnotes are 88% of the requests. Most of their input is
  the shared system prompt, which is why caching matters so much.

For comparison, the local Qwen 3.6 35B-A3B model is free. On the Mac it averaged 3.4 seconds a
passage in the weekly drain (474 in 27 minutes), so the ~265,000 passages above take about 10 days
of continuous running (6 to 15 depending on the mix). With `--all-footnotes` (~450,000) it is
closer to 2 to 3 weeks.



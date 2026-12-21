# Backfill: history from 2001, and what the LLM step costs

```bash
export TENB51_USER_AGENT="Name email@example.com"
10b5 backfill fetch --from 2001-01-01          # EDGAR only, free; resumes where it stopped
10b5 backfill price                            # estimate per Claude model; calls no model
10b5 backfill run --provider anthropic --model claude-haiku-5-5 --max-usd 60 --yes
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

It refuses to start without `--yes`, or when its estimate is above `--max-usd`. That
estimate assumes no cache hits, so it is the high end. Answers are cached locally
(`data/cache/llm_cache.sqlite`), so a run that stops can be re-run and pays only for what is
left. Credentials: `ANTHROPIC_API_KEY`.

## What it would cost

Measured on 2026-12-20 (`scripts/backfill_scope.py`, results in `validation/backfill/`),
with the published prices from that day:

| | Passages | Claude tokens in (each) | Tokens out (each) |
|---|---:|---:|---:|
| Form 4 footnotes, 2006 Q1 to 2026 Q4 (4,775 a quarter) | 401,000 | 85 | 170 |
| 10-K/10-Q before Item 408 (27,672 filings mentioning 10b5-1) | 43,000 | 930 | 65 |
| 10-K/10-Q after Item 408, without XBRL tags | 7,800 | 325 | 80 |
| System prompt + output schema, every request | | 2,200 | |

| Model | Batch, 90% cache hits | Batch, no cache hits | Without batch |
|---|---:|---:|---:|
| Claude Haiku 5.5 | $32 | $71 | $143 |
| Claude Sonnet 5.5 | $603 | $1,428 | $2,855 |
| Claude Opus 5.5 | $1,207 to $2,563 | $4,211 | $8,422 |
| Claude Fable 5.2 | $2,325 to $5,036 | $8,422 | $16,844 |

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

For comparison, the local Qwen model is free but takes 5 to 12 seconds a passage on the Mac:
one to two months of continuous running for the whole backfill.

A pilot first: running all four models on the 396 labelled passages in `validation/pre2023`
costs under $15 in total, and scores each model against the labels before anything larger.

# Stage 2: LLM extraction and validation

`10b5 extract` reads every plan passage in `llm_queue` (10-K Item 9B, 10-Q Part II
Item 5, keyword windows and plan-related Form 4 footnotes), tagged or not, and asks a
language model for the trading arrangements it reports. For filings with ECD Item 408
XBRL tags, the model's answer is compared with the tags and every disagreement is
written to `review_flags`.

Outputs (warehouse mode):

| Table | Contents |
|---|---|
| `llm_runs` | One row per passage per model and prompt version, even when nothing was found (`status`, `n_records`, `error`) |
| `plan_records` | One row per reported plan event, `extraction_method = 'llm'`, with `llm_provider`, `llm_model`, `llm_quantization`, `llm_prompt_version`, `schema_version` and `needs_review` |
| `review_flags` | Tag/LLM disagreements and rule problems, with the XBRL and LLM values side by side |

Re-running with the same model and prompt replaces that model's earlier rows, so runs are
idempotent. Raw model output is cached in `data/cache/llm_cache.sqlite`, keyed by
provider, model (and file digest for Ollama), prompt version, schema version and the
passage, so a re-run is free and a prompt change re-extracts everything.

## Default: a local model on a Mac

The default is Qwen 3.6 35B-A3B at 8-bit through [Ollama](https://ollama.com), with the
output constrained to a JSON schema.

```bash
ollama pull qwen3.6:35b-a3b-q8_0      # check the exact tag on ollama.com; pass --model if it differs
ollama serve                           # if the app is not already running

10b5 extract --dry-run                 # how many passages, how many already cached
10b5 extract --since 2024-01-01        # drain the queue into the warehouse
```

Other local runtimes:

```bash
# mlx-lm in process, with Outlines for constrained output (Apple Silicon)
pip install -e ".[mlx]"
10b5 extract --provider mlx --model mlx-community/Qwen3.6-35B-A3B-8bit

# LM Studio, llama.cpp llama-server, vLLM, or any OpenAI-compatible server
10b5 extract --provider openai-compatible --base-url http://localhost:1234/v1 --model qwen3.6-35b-a3b
```

Temperature is 0 and the seed is fixed (`--seed`) for local models. The Ollama tag
`qwen3.6:35b-a3b-q8_0` is checked (it needs Ollama 0.40 or newer); the mlx name is a guess.

### Which local model

On 231 real passages (see `validation/README.md`), Qwen 3.6 35B-A3B and the dense Qwen 3.6
27B found the same plans with the same names, dates and Rule/non-Rule types; 27B was a
little better at totalling share amounts and six times slower (12.5 vs 2.1 seconds per
passage on an M5 Pro). The default stays 35B-A3B. Use 27B as the second opinion on
flagged rows (next section), where its extra care is cheap.

## Paid models

API keys come only from environment variables (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`,
`GEMINI_API_KEY`), never from the config file.

```bash
pip install -e ".[anthropic]"
export ANTHROPIC_API_KEY=...
10b5 extract --provider anthropic --model claude-haiku-5-5 --effort low --dry-run
10b5 extract --provider anthropic --model claude-haiku-5-5 --effort low --batch   # Message Batches, half price

10b5 extract --provider openai --model <model>
10b5 extract --provider gemini --model <model>
10b5 extract --config extract.toml
```

`extract.toml`:

```toml
provider = "anthropic"
model = "claude-haiku-5-5"

[options]
effort = "low"
max_tokens = 4096
```

The official release is built with the default local model. A paid-model run is a
user's own run; its rows are labelled with its provider and model.

## Cross-checking flagged rows with a second model

```bash
duckdb data/warehouse.duckdb -noheader -list \
  "SELECT DISTINCT accession FROM review_flags WHERE severity = 'high'" > flagged.txt
10b5 extract --model qwen3.6:27b-q8_0 --only-accessions flagged.txt
10b5 review --model qwen3.6:27b-q8_0
```

## Without the warehouse

Every command also works on JSONL files, which is handy for tests and for sharing a run:

```bash
10b5 extract --queue queue.jsonl --xbrl xbrl_plan_records.jsonl --out-dir runs/
10b5 review --run-dir runs/ollama__qwen3.6-35b-a3b-q8_0 --xbrl xbrl_plan_records.jsonl --out flags.csv
```

## Validation against a hand-labelled sample

There are no surviving dissertation labels, so the gold set starts from scratch.

```bash
# 1. Draw a stratified sample (period x form x tagged/untagged, hard cases oversampled,
#    20% marked for a second labeller). Label files are never overwritten.
10b5 gold sample -n 400 --out validation/gold.jsonl

# 2. Label in your editor, one passage at a time; progress is saved after each.
#    --prefill-dir starts from a model's answer (marked "[prefilled]" in notes).
10b5 gold label validation/gold.jsonl --labeler SS
10b5 gold label validation/gold.jsonl --labeler XY --second      # the double-labelled 20%
10b5 gold agreement validation/gold.jsonl validation/gold.XY.second.jsonl

# 3. Score any number of model runs; writes the release scoreboard and can gate a release.
10b5 gold score validation/gold.jsonl --db data/warehouse.duckdb --markdown scoreboard.md \
  --min-recall 0.9 --min-field plan_date=0.9
```

Metrics: record-level precision, recall and F1 (did we find every plan in the passage,
matching people by name), "no plan" accuracy, and per-field accuracy on matched records
(normalised name, title, action, arrangement type, direction, dates, shares). Scores are
reported overall and per stratum.

The XBRL comparison is the free "silver" check: `10b5 review` prints recall against the
tags and per-field agreement for 2024+ filings.

The CI test suite runs the scoring code on a small fixture gold set with a mock model;
running a real model in CI needs either an API key or a self-hosted runner, so the
regression gate on the real gold set is a local step for now.

#!/usr/bin/env bash
# Paid pilot: the four Claude models on the 396 labelled 2020-2022 passages, then scores.
#
#   export ANTHROPIC_API_KEY=...          # in your own terminal, never in a file
#   scripts/pilot_claude.sh --yes
#
# Each model has its own hard cap (below; $15 in all). A model that reaches its cap stops
# with part of the set done; its answers are cached, so a re-run pays only for the rest.
# Results go to validation/pre2023/runs/anthropic__<model>/.
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ "${1:-}" != "--yes" ]]; then
  echo "Not started. This spends up to \$15 on the Claude API. Re-run with --yes." >&2
  exit 1
fi
if [[ -z "${ANTHROPIC_API_KEY:-}" ]]; then
  echo "Set ANTHROPIC_API_KEY in this terminal first." >&2
  exit 1
fi

BIN=.venv/bin/10b5
# model:cap in USD, cheapest first, so a problem shows up before the dear models run
for pair in claude-haiku-5-5:1 claude-sonnet-5-5:3 claude-opus-5-5:5 claude-fable-5-2:6; do
  model=${pair%%:*}; cap=${pair##*:}
  echo "== $model (cap \$$cap)"
  "$BIN" extract --provider anthropic --model "$model" --batch --max-usd "$cap" \
    --queue validation/pre2023/sample_queue.jsonl --out-dir validation/pre2023/runs
  out=validation/pre2023/runs/anthropic__$model
  .venv/bin/python validation/pre2023/score_periodic.py "$out" | tee "$out/score_periodic.txt"
  .venv/bin/python validation/pre2023/score_footnotes.py "$out" | tee "$out/score_footnotes.txt"
done
"$BIN" backfill spent

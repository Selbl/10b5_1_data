#!/bin/zsh
# Weekly, on the Mac: pull the batches GitHub Actions fetched, run the local model on their
# queues, push the results back. Run by launchd (scripts/launchd/), or by hand:
#   scripts/mac_weekly.sh                       # default model (Qwen 3.6 35B-A3B via Ollama)
#   scripts/mac_weekly.sh --week 2026-W51       # one batch
set -euo pipefail
cd "${0:A:h}/.."
source .venv/bin/activate
mkdir -p data/logs
exec >>data/logs/weekly.log 2>&1
echo "=== $(date '+%F %T') weekly drain"

git pull --rebase --quiet origin main

if ! curl -sf http://localhost:11434/api/tags >/dev/null; then
  open -a Ollama || true
  for i in {1..30}; do curl -sf http://localhost:11434/api/tags >/dev/null && break; sleep 2; done
fi

10b5 batch drain "$@"
10b5 batch status | tail -5

git add pipeline/batches
if git diff --cached --quiet; then
  echo "nothing to push"
  exit 0
fi
weeks=$(git diff --cached --name-only | sed -n 's#pipeline/batches/\([^/]*\)/results/.*#\1#p' | sort -u | tr '\n' ' ')
weeks=${weeks% }
git commit --quiet -m "Batches ${weeks:-updated}: tagged on the Mac"
for i in 1 2 3 4; do
  git pull --rebase --quiet origin main && git push --quiet origin main && exit 0
  sleep $((i * 15))
done
echo "push failed" && exit 1

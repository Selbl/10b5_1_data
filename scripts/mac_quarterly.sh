#!/bin/zsh
# On the Mac, once a quarter: bring the warehouse up to date and build the dataset in
# dist/releases/. Nothing is published: no GitHub release, no Zenodo, no website (docs/releasing.md).
# launchd starts it daily from the 15th to the 24th of Jan/Apr/Jul/Oct; once it has succeeded, the
# other days do nothing.
# Needs TENB51_USER_AGENT in the environment (set in the installed launchd plist, never in the repo).
#   scripts/mac_quarterly.sh              # version vYYYY.MM, the month it is built in
#   scripts/mac_quarterly.sh v2027.01.1   # a given version, even if this quarter has one
set -euo pipefail
cd "${0:A:h}/.."
source .venv/bin/activate
source scripts/mac_common.sh
quarter=$(date +%Y)q$(( (10#$(date +%m) - 1) / 3 + 1 ))
record=pipeline/status/quarterly-$quarter.json
version=${1:-v$(date +%Y.%m)}
start_job quarterly

git pull --rebase --quiet origin main
if [[ -z ${1:-} && -f $record ]]; then
  echo "$quarter is built already"
  exit 0
fi
if [[ -z ${TENB51_USER_AGENT:-} ]]; then
  echo "TENB51_USER_AGENT is not set: reinstall the jobs with scripts/launchd/install.sh"
  exit 1
fi
back_up
read_new
push_results "New filings read on the Mac" pipeline/batches pipeline/8k/results
# The SEC's bulk Form 4 data sets replace the weekly Form 4 rows of their quarter. This loads every
# ended quarter not loaded yet; one not posted yet keeps its weekly rows until next time.
10b5 fetch insider-datasets --pending
# Footnotes of the bulk data set. --unanswered leaves alone what Claude read in the backfill.
10b5 extract --provider ollama --unanswered --dated-footnotes-only --max-passages 15000
python scripts/recover_trust_plans.py --provider ollama
10b5 guard check

eightk=(--eightk $eightk_paid); trusts=(--trusts $trusts_paid)
[[ -d pipeline/8k/results/$local_slug ]] && eightk+=(--eightk pipeline/8k/results/$local_slug)
[[ -f pipeline/trusts/$local_slug.jsonl.gz ]] && trusts+=(--trusts pipeline/trusts/$local_slug.jsonl.gz)
10b5 release build --version $version $eightk $trusts

mkdir -p pipeline/status
print -r -- "{\"quarter\": \"$quarter\", \"version\": \"$version\", \"built_at\": \"$(date -u +%FT%TZ)\"}" >$record
push_results "Dataset $version built on the Mac (not published)" \
  pipeline/status pipeline/trusts
tell "Dataset $version is built and waiting for your review. Nothing was published."

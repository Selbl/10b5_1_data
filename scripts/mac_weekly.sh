#!/bin/zsh
# On the Mac, every day at 09:00: read what GitHub Actions fetched (weekly) with the free local
# model and push the answers back. A day with nothing new takes seconds; running daily means a
# late fetch, a Mac that was off or a failed run is caught up the next day.
# Run by launchd (scripts/launchd/), or by hand: scripts/mac_weekly.sh
set -euo pipefail
cd "${0:A:h}/.."
source .venv/bin/activate
source scripts/mac_common.sh
start_job weekly

git pull --rebase --quiet origin main
found=0; 10b5 batch pending || found=$?
((found == 3)) && exit 0 # nothing new
((found == 0)) || exit $found
back_up
read_new
10b5 guard check
10b5 batch status | tail -5
push_results "New filings read on the Mac" pipeline/batches pipeline/8k/results

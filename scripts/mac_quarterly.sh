#!/bin/zsh
# Quarterly, on the Mac: bring the warehouse up to date and build a release as a GitHub
# *draft*. Publishing it (and the Zenodo DOI, docs/releasing.md) stays a manual step.
# Needs TENB51_USER_AGENT in the environment (set in the installed launchd plist, never in the repo).
#   scripts/mac_quarterly.sh              # the quarter that just ended
#   scripts/mac_quarterly.sh v2027.03     # a given version
set -euo pipefail
cd "${0:A:h}/.."
source .venv/bin/activate
mkdir -p data/logs
exec >>data/logs/quarterly.log 2>&1
echo "=== $(date '+%F %T') quarterly release"
if [[ -z ${TENB51_USER_AGENT:-} ]]; then
  echo "TENB51_USER_AGENT is not set: reinstall the jobs with scripts/launchd/install.sh"
  exit 1
fi

# the quarter that just ended: release vYYYY.MM, named after its last month
y=$(date +%Y); m=$((10#$(date +%m)))
q_end=$(( ((m - 1) / 3) * 3 )); if (( q_end == 0 )); then q_end=12; y=$((y - 1)); fi
version=${1:-$(printf "v%d.%02d" $y $q_end)}

git pull --rebase --quiet origin main
10b5 batch drain
# The SEC's bulk Form 4 data sets replace the weekly Form 4 rows of their quarter. They come
# out months after the quarter ends, so this loads every ended quarter not loaded yet; one not
# posted yet keeps its weekly rows and is tried again next quarter.
10b5 fetch insider-datasets --pending
10b5 extract       # footnotes of the bulk data set and anything else still queued
10b5 review

if gh release view "$version" >/dev/null 2>&1; then
  echo "$version already exists on GitHub; nothing to do"
  exit 0
fi
# 8-K plans come from the checked answers in the repository (validation/8k/README.md)
10b5 release build --version "$version" --eightk pipeline/8k/results/anthropic__claude-haiku-5-5 \
  --trusts pipeline/trusts/anthropic__claude-haiku-5-5.jsonl.gz
gh release create "$version" dist/releases/"$version"/* --draft \
  --title "Release $version" --notes-file dist/releases/"$version"/RELEASE_NOTES.md
echo "draft release $version created: review it, add the Zenodo DOI line, then publish"

#!/bin/zsh
# Give the scheduled jobs' clone the warehouse of the clone you work in, with the paid answers.
# Run it from the scheduled clone, in Terminal, after any change made to the other warehouse by hand:
#   cd ~/10b5_1_automation && scripts/seed_automation.sh ~/Desktop/Github/10b5_1_data
# Nothing is lost here: weekly answers are in the repository and are loaded again, bulk Form 4
# quarters are fetched again, and the answer caches are merged. The old warehouse is kept as
# data/backup/warehouse.before_seed.duckdb.
set -euo pipefail
from=${1:?usage: scripts/seed_automation.sh <folder of the other clone>}
from=${from:A}
cd "${0:A:h}/.."
[[ $from != $PWD ]] || { echo "that is this clone" >&2; exit 2; }
source .venv/bin/activate
export TENB51_DATA_DIR=$PWD/data
[[ ! -d data/job.lock ]] || { echo "a scheduled job is running; try again later" >&2; exit 1; }
if [[ -e $from/data/warehouse.duckdb.wal ]] || lsof $from/data/warehouse.duckdb >/dev/null 2>&1; then
  echo "$from/data/warehouse.duckdb is in use; try again when that is done" >&2
  exit 1
fi
mkdir -p data/backup data/cache data/8k
cp -c $from/data/warehouse.duckdb data/warehouse.new.duckdb
[[ -f data/warehouse.duckdb ]] && mv data/warehouse.duckdb data/backup/warehouse.before_seed.duckdb
mv data/warehouse.new.duckdb data/warehouse.duckdb
chmod u+w data/warehouse.duckdb
for cache in cache/llm_cache.sqlite 8k/llm_cache.sqlite; do
  [[ -f $from/data/$cache ]] || continue
  if [[ -f data/$cache ]]; then
    sqlite3 data/$cache "ATTACH '$from/data/$cache' AS o; INSERT OR IGNORE INTO llm_cache SELECT * FROM o.llm_cache;"
  else
    cp -c $from/data/$cache data/$cache
  fi
done
10b5 guard save

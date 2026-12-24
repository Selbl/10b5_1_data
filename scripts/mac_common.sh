# Sourced by mac_weekly.sh and mac_quarterly.sh: log, lock, backup, alert, push.
setopt posix_traps # an EXIT trap set in a function runs when the script ends, not the function
# The scheduled jobs call no paid model: the key is dropped and the local model is named.
unset ANTHROPIC_API_KEY
export TENB51_DATA_DIR=$PWD/data
eightk_paid=pipeline/8k/results/anthropic__claude-haiku-5-5
trusts_paid=pipeline/trusts/anthropic__claude-haiku-5-5.jsonl.gz
local_slug=ollama__qwen3.6-35b-a3b-q8_0

tell() { # a macOS notification; the text is ours, never from a filing
  osascript -e "display notification \"$1\" with title \"10b5-1 dataset\"" >/dev/null 2>&1 || true
}

lock_is_live() { # the job that took the lock still runs; after a restart its pid may be another program's
  local pid=$(cat data/job.lock/pid 2>/dev/null)
  [[ -n $pid ]] && ps -o command= -p $pid 2>/dev/null | grep -q 'mac_[a-z]*\.sh'
}

start_job() { # start_job <name>: log, lock, keep the Mac awake, back the warehouse up
  job=$1
  mkdir -p data/logs data/backup
  exec >>data/logs/$job.log 2>&1
  echo "=== $(date '+%F %T') $job"
  trap 'end_job $?' EXIT
  # one job at a time: the warehouse takes one writer
  local waited=0
  until mkdir data/job.lock 2>/dev/null; do
    if ! lock_is_live; then
      sleep 5 # another job may be about to write its pid
      lock_is_live || rm -rf data/job.lock
      continue
    fi
    ((waited += 60)); ((waited > 43200)) && { echo "another job has run for 12 hours"; exit 1; }
    sleep 60
  done
  have_lock=1
  echo $$ >data/job.lock/pid
  caffeinate -i -w $$ &! # awake until this script ends
}

end_job() {
  local code=$1
  trap - EXIT
  if ((code)) && [[ -n ${backup:-} && -f $backup ]] && ! 10b5 guard check; then
    mv data/warehouse.duckdb data/backup/warehouse.failed.duckdb
    rm -f data/warehouse.duckdb.wal
    cp -c $backup data/warehouse.duckdb
    echo "the warehouse was put back as it was before this run"
  fi
  [[ -n ${have_lock:-} ]] && rm -rf data/job.lock
  if ((code)); then
    echo "FAILED ($code)"
    tell "The $job job failed. See data/logs/$job.log in ${PWD:t}."
  else
    echo "ok $(date '+%F %T')"
  fi
  exit $code
}

back_up() { # a copy-on-write clone: instant, and takes space only as the original changes
  10b5 guard check
  backup=data/backup/warehouse.before_$job.duckdb
  rm -f $backup
  cp -c data/warehouse.duckdb $backup
}

take_main() { # the newest main. What a run cut off half-way left behind must not block it.
  # The Mac was shut down during a run: the answers it saved but did not push are set aside. They
  # are also in the cache, so the week is saved again without asking the model twice.
  if [[ -n $(git status --porcelain -- pipeline) ]]; then
    echo "setting aside what an interrupted run left in pipeline/ (git stash list)"
    git stash push --quiet --include-untracked -m "interrupted run, found $(date '+%F %T')" -- pipeline
  fi
  git pull --rebase --quiet origin main && return 0
  # A push that failed last time, and GitHub has fetched the same week again since.
  [[ -d .git/rebase-merge || -d .git/rebase-apply ]] || return 1 # no network, say
  git rebase --abort
  if git diff --name-only origin/main...HEAD | grep -qv '^pipeline/'; then
    echo "conflict outside pipeline/"
    return 1
  fi
  git branch -f unpushed-answers
  git reset --quiet --hard origin/main
}

start_model() {
  curl -sf http://localhost:11434/api/tags >/dev/null && return 0
  open -a Ollama || true
  for i in {1..60}; do curl -sf http://localhost:11434/api/tags >/dev/null && return 0; sleep 2; done
  echo "Ollama does not answer"
  return 1
}

read_new() { # what GitHub Actions fetched and no model has read yet
  start_model
  10b5 batch drain --provider ollama
  10b5 eightk read-new
}

push_results() { # push_results <message> <path>...
  local message=$1; shift
  git add -- "$@"
  if git diff --cached --quiet; then echo "nothing to push"; return 0; fi
  git commit --quiet -m "$message"
  for i in 1 2 3 4; do
    if git pull --rebase --quiet origin main; then
      git push --quiet origin main && return 0
    elif [[ -d .git/rebase-merge || -d .git/rebase-apply ]]; then
      # GitHub fetched a week again while it was read here. Take its version and save the answers
      # once more: they are in the cache, so only passages new to the week are read.
      git rebase --abort
      git diff --name-only origin/main...HEAD | grep -qv '^pipeline/' && { echo "conflict outside pipeline/"; return 1; }
      git reset --quiet --hard origin/main
      read_new
      git add -- "$@"
      git diff --cached --quiet || git commit --quiet -m "$message"
    fi
    sleep $((i * 15))
  done
  echo "push failed"
  return 1
}

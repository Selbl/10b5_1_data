# Automation: weekly batches and quarterly releases

```
Mondays 07:00 UTC   GitHub Actions   10b5 batch fetch    last week's 10-K/10-Qs and Form 4s
                                                          -> pipeline/batches/<YYYY-Www>/ (committed)
Mondays 09:00       Mac (launchd)    scripts/mac_weekly.sh
                                       git pull, 10b5 batch drain (Qwen via Ollama), git push
15 Jan/Apr/Jul/Oct  Mac (launchd)    scripts/mac_quarterly.sh
                                       bulk Form 4 data set for the quarter, 10b5 release build,
                                       GitHub *draft* release; you publish it (docs/releasing.md)
```

## What a batch holds

`pipeline/batches/<week>/` has the week's filings, the plans read from Item 408 XBRL tags,
the Form 4 trades, and `queue.jsonl.gz`: the passages that need the LLM (untagged Item 408
sections, pre-Item 408 keyword windows, plan-related Form 4 footnotes). `manifest.json`
says what was fetched and its status: `queued` until the Mac has tagged every passage,
then `done`. The Mac writes the model's output to `results/<provider>__<model>/`, so the
repository holds every input and output a release is built from, and any machine can
rebuild the warehouse with `10b5 batch drain` (results already present are loaded, not
recomputed).

```bash
10b5 batch status                         # one line per week
10b5 batch fetch --week 2026-W51          # by hand (needs TENB51_USER_AGENT)
10b5 batch drain --week 2026-W51          # tag one week
10b5 batch drain --model qwen3.6:27b-q8_0 # second opinion on every batch
```

## One-time setup

1. **SEC user agent for Actions.** Repository secret `SEC_USER_AGENT`: run
   `gh secret set SEC_USER_AGENT` and paste "Name email@example.com". It is never written
   to the repository.
2. **First run.** Actions > Weekly batch > Run workflow (or `gh workflow run weekly-batch.yml`).
3. **Mac jobs.** macOS does not let launchd jobs read `~/Desktop`, `~/Documents` or
   `~/Downloads` (the job exits with "can't open input file"), so the jobs run from a
   clone of their own in the home folder. The installed plists live in
   `~/Library/LaunchAgents`, outside the repo:

```bash
git clone https://github.com/Selbl/10b5_1_data.git ~/10b5_1_automation
cd ~/10b5_1_automation && python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
REPO=$(pwd); UA="Name email@example.com"
for j in weekly quarterly; do
  sed -e "s#REPO#$REPO#g" -e "s#USER_AGENT#$UA#g" -e "s#HOMEDIR#$HOME#g" scripts/launchd/org.tenb51.$j.plist \
    > ~/Library/LaunchAgents/org.tenb51.$j.plist
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.tenb51.$j.plist
done
launchctl kickstart gui/$(id -u)/org.tenb51.weekly   # run once now; log in data/logs/weekly.log
```

   Errors from before the script opens its log go to `~/Library/Logs/tenb51-<job>.err`.
   Your working clone just needs `git pull` to see the results the jobs push.

launchd runs a missed job when the Mac wakes, so a Mac that sleeps on Monday morning
catches up later. To remove: `launchctl bootout gui/$(id -u)/org.tenb51.weekly` (and
`.quarterly`) and delete the two plists.

# Automation: weekly fetches and quarterly builds

```
Mondays 07:00 UTC   GitHub Actions   Weekly batch (weekly-batch.yml)
                                       10-K/10-Qs and Form 4s of every full week not fetched yet
                                       -> pipeline/batches/<YYYY-Www>/
                                       new 8-Ks that mention 10b5-1 -> pipeline/8k/<YYYYqN>/
Daily 09:00         Mac (launchd)    scripts/mac_weekly.sh
                                       reads what is new with the local model, pushes the answers;
                                       nothing new: ends in seconds
15-24 Jan/Apr/Jul/Oct, 10:00
                    Mac (launchd)    scripts/mac_quarterly.sh
                                       the SEC's bulk Form 4 data, plans held through trusts, and a
                                       dataset in dist/releases/; done once, the other days do nothing
Thursdays 17:00 UTC GitHub Actions   Schedule check (schedule-check.yml): fails if a step is late
```

GitHub often starts a scheduled run hours late. That is why the Mac looks every day and not only
on Monday, and why a week that was missed is fetched by the next run.

**No paid calls.** The Mac jobs drop `ANTHROPIC_API_KEY` and name the local model. **Nothing is
published:** a quarterly build stays in `dist/releases/` of the scheduled clone until you release it
(docs/releasing.md).

## If something fails

- A failed GitHub run, the Schedule check included, sends GitHub's own email.
- A failed Mac job shows a macOS notification and writes to `data/logs/weekly.log` or `quarterly.log`.
- If the Mac has been off or failing for nine days, the Schedule check fails and sends an email.

A run cut off half-way, because the Mac was shut down, is picked up by the next one: answers saved but not
pushed go to `git stash`, and the week is saved again from the answer cache.

A job that fails is tried again the next day. The Mac has to be switched on and logged in; if it
sleeps at 09:00, the job runs when it wakes, and the job keeps the Mac awake while it works.

## The two warehouses

The paid answers of the December 2026 backfill are only in a warehouse, not in the repository. The
scheduled clone has its own copy, so a job never writes to the one you work in.

- `10b5 guard check` runs before and after each job. It compares every paid row with a fingerprint
  taken when the copy was made (`data/guard.json`), and filings and trades may only grow in number.
- Each job first clones the warehouse to `data/backup/`. If the check fails afterwards, the copy is
  put back and the job reports a failure.
- One reading counts per passage. Where Claude has read it, the local model's answer is not loaded.
- A batch never replaces a 10-K/10-Q row that the warehouse already had, or a trade from the SEC's bulk data.

After changing the warehouse in your working clone by hand (a new backfill, a repaired tag), copy it over:

```bash
cd ~/10b5_1_automation && scripts/seed_automation.sh ~/Desktop/Github/10b5_1_data
```

To bring scheduled weeks into the working clone: `git pull`, then `10b5 batch drain`, which loads the
answers already in the repository.

## Weekly Form 4 rows and the bulk data sets

Each batch's Form 4 trades come from the filings' own XML. The SEC's quarterly Insider
Transactions Data Sets carry the same trades in a cleaner form, and when a quarter's data
set is loaded its rows replace the weekly rows of the same filings. The SEC posts a data
set some time after the quarter ends, so the quarterly job runs `10b5 fetch insider-datasets
--pending`: it loads every ended quarter, from the warehouse's first Form 4 row on, that is not
loaded yet. A quarter not posted yet keeps its weekly rows and is tried again next time. More than
four pending quarters means a backfill, and the command stops so you can run it on purpose.

Form 4 footnotes that the LLM reads do not become rows of `plans` (that table holds what
companies disclose). The adoption date the LLM reads fills the trade's
`footnote_plan_adoption_date` where the regular expression found none, and a trade where
the two disagree is flagged `needs_review`.

## What a batch holds

`pipeline/batches/<week>/` has the week's filings, the plans read from Item 408 XBRL tags,
the Form 4 trades, and `queue.jsonl.gz`: the passages for the LLM (Item 408 sections, tagged or
not, as in the backfill; pre-Item 408 keyword windows; plan-related Form 4 footnotes). `manifest.json`
says what was fetched and its status: `queued` until the Mac has read every passage, then `done`. The
Mac writes the model's output to `results/<provider>__<model>/`. A week with filings that failed to
download is fetched again for four weeks.

```bash
10b5 batch status                              # one line per week
10b5 batch fetch --week 2026-W51 --queue-tagged # by hand (needs TENB51_USER_AGENT)
10b5 batch drain --week 2026-W51               # read one week
10b5 eightk read-new                           # read new 8-Ks
10b5 guard schedule                            # is anything late?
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
scripts/seed_automation.sh ~/Desktop/Github/10b5_1_data   # the warehouse with the paid answers
scripts/launchd/install.sh "Name email@example.com"   # also reinstalls after a change
launchctl kickstart gui/$(id -u)/org.tenb51.weekly     # run once now; log in data/logs/weekly.log
```

   Errors from before the script opens its log go to `~/Library/Logs/tenb51-<job>.err`.
   Your working clone just needs `git pull` to see the results the jobs push.

To remove the jobs: `launchctl bootout gui/$(id -u)/org.tenb51.weekly` (and
`.quarterly`) and delete the two plists.

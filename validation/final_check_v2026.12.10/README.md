# Check of v2026.12.10

v2026.12.10 is v2026.12.9 with 464 corrections (C1808 to C2272) and three changes to the code. The error rate comes from a random sample in
`validation/error_sample_v2026.12.10/`, not from this page.

## Corrections

| Cause | Removed rows | Plan dates | End dates | Share counts | Names | Only intended | All |
|---|---:|---:|---:|---:|---:|---:|---:|
| The company's tags | 47 | 133 | 57 | 87 | | | 324 |
| The model misread the text | 108 | 1 | 1 | 1 | 9 | 9 | 129 |
| Our own rules | 11 | | | | | | 11 |

`causes.csv` gives the cause of each. "Plan dates" are `action_date`: the day of the adoption, termination or change the row
reports. These are counts of errors found, not rates.

## Code

- A job title or a second name inside a tagged name is taken off before names are matched.
- A corrected name now sets the insider's ID and title too. Before, a plan given to another person kept the first person's ID.
- `10b5 release build --like <earlier release>` keeps the earlier file of any table that did not change.

## Comparison with v2026.12.9

- 30,543 rows of `plans`, 169 fewer: 166 removed and 3 repeats merged. No `plan_event_id` is new.
- In four filings, rows were renumbered, so a `plan_event_id` there can mean another row than in v2026.12.9: 0000829224-26-000011,
  0001521332-24-000038, 0001521332-24-000059 and 0001772016-25-000127.
- Keys and links between tables have no breach in the [join checks](../joins_v2026.12.10/checks.json).
- Trades linked to more than one plan rose from 8,925 to 9,970. For 1,083 of them the cause is one Paycom filing, which describes a
  plan with two equal parts, one for the insider and one for an affiliated entity. The Form 4 does not say which part a
  trade belongs to, so both links are kept with half the confidence.

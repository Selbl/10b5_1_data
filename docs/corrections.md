# Corrections

Corrections are kept in the repository, separate from the extracted data, so
re-running extraction never loses them. Every release re-applies all accepted
corrections.

## Reporting

Open an issue with the **Data correction** form. Include the release, the row ID
(`plan_event_id`, `trade_id` or `accession`), the column, the correct value and a
link to the filing that shows it.

## Reviewing (maintainers)

1. Open the `source_url` of the row and the evidence link. Check the value against
   the filing text, not against another dataset.
2. Add a row to `data/corrections/corrections.csv`:

   | Column | Meaning |
   |---|---|
   | `correction_id` | Next free ID, `C0001`, `C0002`, ... Never reuse one. |
   | `status` | `accepted`, `pending` or `rejected`. Only `accepted` is applied. Keep rejected rows as a record. |
   | `table` | `plans`, `trades` (also for a row in `other_trades`), `filings`, `plan_trade_links`, `insiders`, `insider_companies` or `footnote_plans` |
   | `key` | The row's primary key. For `plan_trade_links`, `plan_id|trade_id`; for `insider_companies`, `insider_id|issuer_cik`; for `footnote_plans`, `insider_id|issuer_cik|adoption_date`. |
   | `field` | Column to change, or `__delete__` to remove the row |
   | `old_value` | The value in the release. If the data later change and no longer match, the correction is skipped and reported as stale instead of overwriting new data. |
   | `new_value` | The correct value (empty for missing) |
   | `reason`, `evidence_url` | Why, and where it is shown |
   | `reported_by` | How the reporter asked to be credited (may be empty) |
   | `issue` | Issue number |

3. For a missing row, add it to `data/corrections/additions/<table>.csv` with that
   table's columns (at least the primary key and required columns). It is released
   with `extraction_method = manual`.
4. Run `10b5 release build --allow-errors --version vYYYY.MM.99 --out /tmp/check`
   and look at the "Corrections" section of the release notes to confirm it applied.
5. Merge, close the issue with a link to the commit, and the fix ships in the next
   release.

Columns that are derived (`is_llm_extracted`, `corrected`, `correction_ids`, `plan_outcome`) and
primary keys cannot be corrected directly; delete the row and add a new one
instead.

A correction that reveals a systematic extraction error (for example a date format
the model misreads) should also become a gold-set case, so the fix reaches rows
nobody has reported yet.

# Data dictionary

Schema version 3.0.0. Generated from `src/tenb51/release/public_schema.py`; do not edit by hand.

Every table ships as Parquet (typed, recommended) and gzipped CSV (UTF-8, comma-separated, ISO dates, empty field for missing). `datapackage.json` holds the same schema in Frictionless form.

Join keys: `issuer_cik` (every table but plan_trade_links and insiders, which lists companies in issuer_ciks) to your own Compustat, CRSP or other data through a CIK link; it is a number with no leading zeros. `ticker` is provided for convenience but changes over time. `plans.plan_id` joins to `plan_trade_links.plan_id`, and `trade_id` joins links to `trades`. `insider_id` joins plans, trades, other_trades, insiders, insider_companies and footnote_plans.

Form 4 trades come in two files. **`trades` has the plan trades** and is the one most work needs. **`other_trades` has every other Form 4 trade** and is optional and much larger. They have the same columns and share no row, so stacking them gives all trades: `SELECT * FROM 'trades.parquet' UNION ALL SELECT * FROM 'other_trades.parquet'`.

## Tables

- [`filings`](#filings): One row per 10-K, 10-Q or amendment screened for trading-arrangement disclosures, plus the 8-Ks that report a plan in this release and the Form 4s that reflect one: linked to a plan, or with a footnote that gives a plan's adoption date. Other 8-Ks and Form 4s are not listed, so do not use this table to count them.
- [`plans`](#plans): One row per disclosed adoption, modification or termination of a Rule 10b5-1 plan, from 10-Ks and 10-Qs (since 2023 under Item 408(a) of Regulation S-K) and, where the release includes them, 8-Ks and their press releases. A plan disclosed again in later filings is one row. Trading arrangements that are not under Rule 10b5-1 are left out; the readings of them are in extraction_records.
- [`trades`](#trades): Plan trades only: Form 4 transactions that are linked to a plan (plan_trade_links), have a footnote that mentions a 10b5-1 plan, or are on a Form 4 with the 10b5-1 checkbox ticked. The checkbox covers a whole form, so grants (A), shares withheld for tax (F), returns to the company (D), inheritances (W) and voting-trust moves (Z) with neither a link nor such a footnote are in other_trades. All other Form 4 transactions are there too, with the same columns: stack the two files for every trade.
- [`other_trades`](#other_trades): Optional and large: every Form 4 transaction collected that is not in trades, so with no sign of a 10b5-1 plan. Same columns and trade_id as trades, and no row is in both. You need it only to compare plan trades with other insider trades. Before April 2023 Form 4s had no checkbox, so some of these may have been under a plan.
- [`plan_trade_links`](#plan_trade_links): Links between plans and the Form 4 trades executed under them. Links are inferred; see link_method.
- [`insiders`](#insiders): One row per insider appearing in plans, trades or other_trades.
- [`insider_companies`](#insider_companies): One row per insider and company, to follow people who change companies. The dates are those of the filings in this release that name the person there, not hiring or departure dates.
- [`footnote_plans`](#footnote_plans): One row per insider, company and plan adoption date given in a Form 4 footnote, with what was traded under it so far. Most of these plans were never disclosed in a 10-K, 10-Q or 8-K, so plans does not have them (plan_id is then empty). A footnote says when a plan was adopted, not its size or end. Form 4 rows replaced by a 4/A and copies for joint filers are not counted.

## filings

One row per 10-K, 10-Q or amendment screened for trading-arrangement disclosures, plus the 8-Ks that report a plan in this release and the Form 4s that reflect one: linked to a plan, or with a footnote that gives a plan's adoption date. Other 8-Ks and Form 4s are not listed, so do not use this table to count them.

Primary key: `accession`.

| Column | Type | Required | Description |
|---|---|---|---|
| `accession` | string | yes | EDGAR accession number, dashed form (0001234567-24-000123). |
| `issuer_cik` | integer | yes | Issuer CIK. |
| `issuer_name` | string |  | Issuer name as filed. |
| `ticker` | string |  | Ticker where known, from SEC company tickers. For merging only; may be stale. |
| `form` | string | yes | Form type: 10-K, 10-Q, 8-K or 4, with /A for an amendment. |
| `filing_date` | date | yes | Date filed with the SEC. |
| `period_of_report` | date |  | Fiscal period end the filing covers. 10-K and 10-Q only. |
| `is_amendment` | boolean |  | True for amendments (forms ending in /A). |
| `is_inline_xbrl` | boolean |  | True when the filing is Inline XBRL. |
| `has_ecd_xbrl` | boolean |  | True when the filing carries ECD Item 408 trading-arrangement tags. |
| `has_item408_passage` | boolean |  | True when an Item 408 passage was found in the text. |
| `n_plan_events` | integer |  | Rows of plans whose filing_accession is this filing. 0 when it reports none, when it only repeats a plan (see plans.repeat_accessions), and for every Form 4. |
| `superseded_by` | string |  | Accession of a later amendment whose Item 408 disclosure replaces this one. |
| `source_url` | string | yes | Link to the filing index on EDGAR. |

## plans

One row per disclosed adoption, modification or termination of a Rule 10b5-1 plan, from 10-Ks and 10-Qs (since 2023 under Item 408(a) of Regulation S-K) and, where the release includes them, 8-Ks and their press releases. A plan disclosed again in later filings is one row. Trading arrangements that are not under Rule 10b5-1 are left out; the readings of them are in extraction_records.

Primary key: `plan_event_id`.
References: `filing_accession` to `filings.accession`; `insider_id` to `insiders.insider_id`.

| Column | Type | Required | Description |
|---|---|---|---|
| `plan_event_id` | string | yes | Stable ID for this disclosure event: filing accession, a colon and a sequence number. |
| `plan_id` | string | yes | ID of the plan. An adoption and its later termination share a plan_id when they can be matched. |
| `issuer_cik` | integer | yes | Issuer CIK. |
| `issuer_name` | string |  | Issuer name as filed. |
| `ticker` | string |  | Ticker where known. For merging only. |
| `insider_id` | string | yes | Insider ID (see insiders): cik:<owner CIK> when matched to Form 4 filings, otherwise name:<issuer CIK>:<normalised name>. |
| `insider_cik` | integer |  | Reporting-owner CIK when the name was matched to Form 4 filings. |
| `insider_name` | string | yes | Insider name as disclosed. A bare surname ("Mr. Kimmel") is replaced by the full name when only one insider of the company has it; notes then gives the name as disclosed. |
| `insider_title` | string |  | Title or role as disclosed (for example Chief Financial Officer, Director). |
| `action` | string | yes | Disclosed action. Values: `adopt`, `terminate`, `modify`. |
| `intended_only` | boolean | yes | True when an 8-K says only that the insider intends to adopt the plan. action is then adopt, but no filing confirms that it was adopted. Leave these rows out to count adopted plans. |
| `arrangement_type` | string | yes | rule10b5_1 for a Rule 10b5-1(c) plan; unknown where the filing does not say whether the plan is under the Rule. Non-Rule 10b5-1 trading arrangements are not in this table. Values: `rule10b5_1`, `unknown`. |
| `action_date` | date |  | Date of adoption, modification or termination as disclosed. Empty when the text gives only another date, such as that of the announcement (see announced_date and notes). |
| `adoption_date` | date |  | Adoption date of the plan: equal to action_date for adoptions, taken from the matched adoption for terminations, or from the filing of the termination when the adoption is not in the data. |
| `announced_date` | date |  | Date on which the company announced the plan (on termination rows, the termination), when the filing states it ('On May 13, 2002, the Company announced...'). Not the adoption date, which is usually earlier or not given. Empty when the filing gives no such date; first_disclosed_date is then the first date the plan is known to be public. |
| `plan_end_date` | date |  | Scheduled expiry of the plan, if disclosed. For a plan that covers only options about to expire, it can be the day the options expire, when the filing gives no other end. |
| `duration_text` | string |  | Duration as written (for example 'until all shares are sold'). |
| `direction` | string |  | Whether the plan covers sales, purchases or both; unknown when the filing does not say or the plan covers only gifts. Values: `sale`, `purchase`, `both`, `unknown`. |
| `aggregate_shares` | number |  | Aggregate number of securities the plan covers, if disclosed as a number. Empty when the filing gives only a total for several people, an amount per week, month or quarter, a dollar amount, or shares already traded or left unsold. |
| `filing_accession` | string | yes | Accession of the 10-K, 10-Q or 8-K that disclosed the event. When both an 8-K and a 10-K or 10-Q did, and the latter gives the date, it is the latter. |
| `filing_form` | string |  | Form type of the disclosing filing. |
| `filing_date` | date | yes | Filing date of the disclosing filing. |
| `period_of_report` | date |  | Fiscal period end of the disclosing filing. |
| `notes` | string |  | What the text says about the plan that no other column holds, in fixed wording: when it was announced, when the company was told of it, the month or quarter of adoption when no day is given, when trading under it starts and by when it ends, a name given only as a surname, the trust or company whose name the plan is in, and what the filing's tag says where the text corrects it. Read by rules, not by a model. Empty when none was found. |
| `n_filings_disclosing` | integer |  | Number of filings that disclosed this event. |
| `first_disclosed_date` | date |  | Filing date of the first filing that disclosed this event. |
| `last_disclosed_date` | date |  | Filing date of the last filing that disclosed this event. |
| `repeat_accessions` | string |  | Semicolon-separated accessions of the other filings that disclosed this event. Empty when none. |
| `possible_repeat_of` | string |  | plan_event_id of an earlier event that may be the same one, when the filings do not say enough to be sure (usually no exact date). Rows where this is not empty can be left out, but many undated repeats are not marked: to count plans, also keep only adoptions with an action_date. |
| `xbrl_llm_agree` | boolean |  | For events read from both XBRL tags and text: True when they match on dates and share counts. Empty when only one source exists. |
| `review_reason` | string |  | Why needs_review is true, as one or more codes separated by semicolons. shares_differ, dates_differ, type_differs, other_field_differs: the filing's tags and its text say different things. not_in_text: tagged, but not found in the text. not_in_tags: found in the text of a filing whose tags lack it. shares_rescaled: the tag was 1,000 or 1,000,000 times too high. name_from_text: the tag names someone else. modification_from_text: tagged as an adoption or termination, called a modification in the text. termination_after_filing: dated after the filing. not_one_person: a group, a role, a trust or a company. surname_only: the filing gives no first name there. adopted_or_intended: the 8-K may speak of a plan still to come. quote_not_in_text, date_not_in_text, end_date_not_in_text: a check found the model's quote, or a date it gave, not word for word in the text; a date that fails is left empty. date_after_filing: the model's date is after the filing. In a filing with several plans these four may be about another of them. share_sum_unclear: aggregate_shares adds up several amounts in the text, and a reading of it does not settle the plan's total (monthly amounts, or several people's plans together). other_check: none of these; mostly rows that a first comparison flagged and on which tag and text now agree. |
| `n_trades_linked` | integer |  | Trades linked to this plan in plan_trade_links (on adoption rows). |
| `plan_outcome` | string |  | What the filings show happened to the plan; the same on every row of a plan_id. The first that applies: intended (intended_only is true), terminated (a termination dated no later than its filing was disclosed; n_trades_linked on the adoption row says whether it traded before), traded (at least one linked trade), unknown (no adoption date or end date, the insider was not matched to Form 4s, or Form 4s are not loaded for the whole period), still_open (the end date is later than the Form 4s loaded can show), possible_trades (the insider traded in the plan's direction between adoption and end date, but nothing ties the trades to the plan), no_trades_seen (the plan ended with no such trade). no_trades_seen is not proof of a cancellation: many plans trade only above a set price. Values: `intended`, `terminated`, `traded`, `possible_trades`, `no_trades_seen`, `still_open`, `unknown`. |
| `source_url` | string | yes | Link to the source filing on EDGAR (the 10-K, 10-Q or 8-K that disclosed the event). Every row has one. |
| `extraction_method` | string | yes | How the row was produced: xbrl (Item 408 Inline XBRL tags), form4_xml (Form 4 XML or the SEC Insider Transactions data sets), llm (read from filing text by a language model), manual (added or fixed by a reviewed correction). Values: `xbrl`, `form4_xml`, `llm`, `manual`. |
| `is_llm_extracted` | boolean | yes | True when the row itself was found by a language model (extraction_method = llm). Filter it out to keep only rows backed by structured SEC data. |
| `llm_filled_fields` | string |  | Semicolon-separated columns of a structured-data row whose values were filled from the LLM reading because the structured source does not carry them (for example direction). Empty when none. |
| `passage_sha256` | string |  | SHA-256 of the filing passage the values were read from, for reproducibility. |
| `llm_provider` | string |  | Extractor backend (for example ollama, mlx, anthropic). Empty when no LLM was used. |
| `llm_model` | string |  | Model identifier used for extraction. Empty when no LLM was used. |
| `llm_quantization` | string |  | Model quantization for local models (for example 8bit). |
| `llm_prompt_version` | string |  | Version of the extraction prompt. |
| `confidence` | number |  | Confidence between 0 and 1. 1.0 for structured-data rows. |
| `needs_review` | boolean | yes | True when the row failed a check: XBRL and LLM disagree, one source found the event and the other did not, or a validation rule failed. Flagged rows are released, not dropped. A reviewed correction clears the flag when it settles everything the row was flagged for. |
| `corrected` | boolean | yes | True when at least one value was changed by a reviewed user correction. |
| `correction_ids` | string |  | Semicolon-separated IDs of corrections applied to this row (see corrections_applied.csv). |

## trades

Plan trades only: Form 4 transactions that are linked to a plan (plan_trade_links), have a footnote that mentions a 10b5-1 plan, or are on a Form 4 with the 10b5-1 checkbox ticked. The checkbox covers a whole form, so grants (A), shares withheld for tax (F), returns to the company (D), inheritances (W) and voting-trust moves (Z) with neither a link nor such a footnote are in other_trades. All other Form 4 transactions are there too, with the same columns: stack the two files for every trade.

Primary key: `trade_id`.
References: `insider_id` to `insiders.insider_id`.

| Column | Type | Required | Description |
|---|---|---|---|
| `trade_id` | string | yes | Stable ID: Form 4 accession, a colon and the row key within the filing. |
| `accession` | string | yes | Form 4 accession number. |
| `form` | string |  | 4 or 4/A. |
| `issuer_cik` | integer | yes | Issuer CIK. |
| `ticker` | string |  | Issuer trading symbol as reported on the Form 4. |
| `insider_id` | string | yes | Insider ID (see insiders). |
| `insider_cik` | integer |  | Reporting-owner CIK. |
| `insider_name` | string |  | Reporting-owner name as filed. |
| `is_director` | boolean |  | Reporting owner is a director. |
| `is_officer` | boolean |  | Reporting owner is an officer. |
| `is_ten_percent_owner` | boolean |  | Reporting owner holds 10% or more. |
| `officer_title` | string |  | Officer title as reported. |
| `filing_date` | date |  | Form 4 filing date. |
| `transaction_date` | date |  | Transaction date. |
| `security_title` | string |  | Security title. |
| `is_derivative` | boolean |  | True for Table II (derivative) rows. |
| `transaction_code` | string |  | SEC transaction code (S, P, M, F, G and so on). |
| `shares` | number |  | Number of securities in the transaction. |
| `price` | number |  | Price per security, if reported. |
| `acquired_disposed` | string |  | A (acquired) or D (disposed). Values: `A`, `D`. |
| `shares_owned_after` | number |  | Securities owned following the transaction. |
| `direct_indirect` | string |  | D (direct) or I (indirect) ownership. Values: `D`, `I`. |
| `rule_10b5_1_checkbox` | boolean |  | The Form 4 Rule 10b5-1 checkbox (AFF10B5ONE), on Forms 4 filed from April 2023. |
| `superseded_by` | string |  | Accession of a later 4/A that reports this transaction again. Leave these rows out when counting or adding up trades. |
| `is_joint_filer_copy` | boolean |  | True on the second and later reporting owners' rows of a jointly filed Form 4. They repeat the first owner's transaction, so leave them out when adding up shares across insiders. |
| `price_check` | string | yes | Open-market prices (codes P and S, not derivative) against other Form 4s for the same security within 10 days, before and after the trade. unusual: more than 1.5 times above or below all of them. in_line: compared and not unusual, which does not prove the price right. not_checked: fewer than two other Form 4s to compare with, or they disagree with each other, or not an open-market trade with a price. The price itself is always as filed. Values: `unusual`, `in_line`, `not_checked`. |
| `price_check_reason` | string |  | For unusual prices, the likely cause from fixed rules, not from reading the filing. decimal_point: 10, 100 or more times off. share_count_or_total: the number of shares or the total value. option_exercise_price: the price of an option exercise in the same filing. direction_contradicts_code: a sale marked acquired, or a purchase marked disposed. transaction_year: fits other Form 4s if the trade was in the filing's year. unexplained: none of these; it can be right, such as an offering price. Values: `decimal_point`, `share_count_or_total`, `option_exercise_price`, `direction_contradicts_code`, `transaction_year`, `unexplained`. |
| `footnote_mentions_plan` | boolean |  | True when a footnote on this row refers to a 10b5-1 plan. |
| `footnote_plan_adoption_date` | date |  | Plan adoption date stated in a footnote, if any. |
| `source_url` | string | yes | Link to the source filing on EDGAR (the Form 4). Every row has one. |
| `extraction_method` | string | yes | How the row was produced: xbrl (Item 408 Inline XBRL tags), form4_xml (Form 4 XML or the SEC Insider Transactions data sets), llm (read from filing text by a language model), manual (added or fixed by a reviewed correction). Values: `xbrl`, `form4_xml`, `llm`, `manual`. |
| `is_llm_extracted` | boolean | yes | True when the row itself was found by a language model (extraction_method = llm). Filter it out to keep only rows backed by structured SEC data. |
| `llm_filled_fields` | string |  | Semicolon-separated columns of a structured-data row whose values were filled from the LLM reading because the structured source does not carry them (for example direction). Empty when none. |
| `passage_sha256` | string |  | SHA-256 of the filing passage the values were read from, for reproducibility. |
| `llm_provider` | string |  | Extractor backend (for example ollama, mlx, anthropic). Empty when no LLM was used. |
| `llm_model` | string |  | Model identifier used for extraction. Empty when no LLM was used. |
| `llm_quantization` | string |  | Model quantization for local models (for example 8bit). |
| `llm_prompt_version` | string |  | Version of the extraction prompt. |
| `confidence` | number |  | Confidence between 0 and 1. 1.0 for structured-data rows. |
| `needs_review` | boolean | yes | True when the row failed a check: XBRL and LLM disagree, one source found the event and the other did not, or a validation rule failed. Flagged rows are released, not dropped. A reviewed correction clears the flag when it settles everything the row was flagged for. |
| `corrected` | boolean | yes | True when at least one value was changed by a reviewed user correction. |
| `correction_ids` | string |  | Semicolon-separated IDs of corrections applied to this row (see corrections_applied.csv). |

## other_trades

Optional and large: every Form 4 transaction collected that is not in trades, so with no sign of a 10b5-1 plan. Same columns and trade_id as trades, and no row is in both. You need it only to compare plan trades with other insider trades. Before April 2023 Form 4s had no checkbox, so some of these may have been under a plan.

Primary key: `trade_id`.
References: `insider_id` to `insiders.insider_id`.

| Column | Type | Required | Description |
|---|---|---|---|
| `trade_id` | string | yes | Stable ID: Form 4 accession, a colon and the row key within the filing. |
| `accession` | string | yes | Form 4 accession number. |
| `form` | string |  | 4 or 4/A. |
| `issuer_cik` | integer | yes | Issuer CIK. |
| `ticker` | string |  | Issuer trading symbol as reported on the Form 4. |
| `insider_id` | string | yes | Insider ID (see insiders). |
| `insider_cik` | integer |  | Reporting-owner CIK. |
| `insider_name` | string |  | Reporting-owner name as filed. |
| `is_director` | boolean |  | Reporting owner is a director. |
| `is_officer` | boolean |  | Reporting owner is an officer. |
| `is_ten_percent_owner` | boolean |  | Reporting owner holds 10% or more. |
| `officer_title` | string |  | Officer title as reported. |
| `filing_date` | date |  | Form 4 filing date. |
| `transaction_date` | date |  | Transaction date. |
| `security_title` | string |  | Security title. |
| `is_derivative` | boolean |  | True for Table II (derivative) rows. |
| `transaction_code` | string |  | SEC transaction code (S, P, M, F, G and so on). |
| `shares` | number |  | Number of securities in the transaction. |
| `price` | number |  | Price per security, if reported. |
| `acquired_disposed` | string |  | A (acquired) or D (disposed). Values: `A`, `D`. |
| `shares_owned_after` | number |  | Securities owned following the transaction. |
| `direct_indirect` | string |  | D (direct) or I (indirect) ownership. Values: `D`, `I`. |
| `rule_10b5_1_checkbox` | boolean |  | The Form 4 Rule 10b5-1 checkbox (AFF10B5ONE), on Forms 4 filed from April 2023. |
| `superseded_by` | string |  | Accession of a later 4/A that reports this transaction again. Leave these rows out when counting or adding up trades. |
| `is_joint_filer_copy` | boolean |  | True on the second and later reporting owners' rows of a jointly filed Form 4. They repeat the first owner's transaction, so leave them out when adding up shares across insiders. |
| `price_check` | string | yes | Open-market prices (codes P and S, not derivative) against other Form 4s for the same security within 10 days, before and after the trade. unusual: more than 1.5 times above or below all of them. in_line: compared and not unusual, which does not prove the price right. not_checked: fewer than two other Form 4s to compare with, or they disagree with each other, or not an open-market trade with a price. The price itself is always as filed. Values: `unusual`, `in_line`, `not_checked`. |
| `price_check_reason` | string |  | For unusual prices, the likely cause from fixed rules, not from reading the filing. decimal_point: 10, 100 or more times off. share_count_or_total: the number of shares or the total value. option_exercise_price: the price of an option exercise in the same filing. direction_contradicts_code: a sale marked acquired, or a purchase marked disposed. transaction_year: fits other Form 4s if the trade was in the filing's year. unexplained: none of these; it can be right, such as an offering price. Values: `decimal_point`, `share_count_or_total`, `option_exercise_price`, `direction_contradicts_code`, `transaction_year`, `unexplained`. |
| `footnote_mentions_plan` | boolean |  | True when a footnote on this row refers to a 10b5-1 plan. |
| `footnote_plan_adoption_date` | date |  | Plan adoption date stated in a footnote, if any. |
| `source_url` | string | yes | Link to the source filing on EDGAR (the Form 4). Every row has one. |
| `extraction_method` | string | yes | How the row was produced: xbrl (Item 408 Inline XBRL tags), form4_xml (Form 4 XML or the SEC Insider Transactions data sets), llm (read from filing text by a language model), manual (added or fixed by a reviewed correction). Values: `xbrl`, `form4_xml`, `llm`, `manual`. |
| `is_llm_extracted` | boolean | yes | True when the row itself was found by a language model (extraction_method = llm). Filter it out to keep only rows backed by structured SEC data. |
| `llm_filled_fields` | string |  | Semicolon-separated columns of a structured-data row whose values were filled from the LLM reading because the structured source does not carry them (for example direction). Empty when none. |
| `passage_sha256` | string |  | SHA-256 of the filing passage the values were read from, for reproducibility. |
| `llm_provider` | string |  | Extractor backend (for example ollama, mlx, anthropic). Empty when no LLM was used. |
| `llm_model` | string |  | Model identifier used for extraction. Empty when no LLM was used. |
| `llm_quantization` | string |  | Model quantization for local models (for example 8bit). |
| `llm_prompt_version` | string |  | Version of the extraction prompt. |
| `confidence` | number |  | Confidence between 0 and 1. 1.0 for structured-data rows. |
| `needs_review` | boolean | yes | True when the row failed a check: XBRL and LLM disagree, one source found the event and the other did not, or a validation rule failed. Flagged rows are released, not dropped. A reviewed correction clears the flag when it settles everything the row was flagged for. |
| `corrected` | boolean | yes | True when at least one value was changed by a reviewed user correction. |
| `correction_ids` | string |  | Semicolon-separated IDs of corrections applied to this row (see corrections_applied.csv). |

## plan_trade_links

Links between plans and the Form 4 trades executed under them. Links are inferred; see link_method.

Primary key: `plan_id`, `trade_id`.
References: `trade_id` to `trades.trade_id`.

| Column | Type | Required | Description |
|---|---|---|---|
| `plan_id` | string | yes | Plan (see plans.plan_id). |
| `trade_id` | string | yes | Linked trade. |
| `link_method` | string | yes | footnote_date: a Form 4 footnote gives this plan's adoption date. checkbox_window: the Rule 10b5-1 checkbox is ticked and the trade falls between adoption and termination or expiry, unless its footnote dates another plan or it is in the first 90 days of a plan adopted after February 27, 2023. Grants and tax withholding are not linked. manual: added by a correction. Values: `footnote_date`, `checkbox_window`, `manual`. |
| `link_confidence` | number |  | Between 0 and 1. Lower when several plans of the same insider overlap the trade date. |

## insiders

One row per insider appearing in plans, trades or other_trades.

Primary key: `insider_id`.

| Column | Type | Required | Description |
|---|---|---|---|
| `insider_id` | string | yes | cik:<owner CIK> when known, otherwise name:<issuer CIK>:<normalised name>. |
| `insider_cik` | integer |  | Reporting-owner CIK, when known. |
| `insider_name` | string | yes | Name as most recently reported. |
| `normalized_name` | string |  | Lower-case name without titles or punctuation, used for matching. |
| `issuer_ciks` | string |  | Semicolon-separated CIKs of issuers this insider appears with. |
| `latest_title` | string |  | Most recent title disclosed in a plan event. |
| `n_plan_events` | integer |  | Plan events for this insider in the release. |
| `n_trades` | integer |  | Form 4 trades for this insider, in trades and other_trades together. |

## insider_companies

One row per insider and company, to follow people who change companies. The dates are those of the filings in this release that name the person there, not hiring or departure dates.

Primary key: `insider_id`, `issuer_cik`.
References: `insider_id` to `insiders.insider_id`.

| Column | Type | Required | Description |
|---|---|---|---|
| `insider_id` | string | yes | Insider ID (see insiders). cik: IDs follow a person between companies; name: IDs cannot, so someone never matched to a Form 4 has a different ID at each company. |
| `issuer_cik` | integer | yes | Issuer CIK. |
| `insider_cik` | integer |  | Reporting-owner CIK, when known. |
| `insider_name` | string | yes | Name as most recently reported at this company. |
| `issuer_name` | string |  | Issuer name as most recently filed, where known. |
| `ticker` | string |  | Ticker as most recently reported. For merging only. |
| `title` | string |  | Most recent title at this company, from a plan disclosure or a Form 4. Officer, Director or 10% owner when the Form 4 gives only the relationship. |
| `first_seen_date` | date |  | Filing date of the first filing that names them at this company. |
| `last_seen_date` | date |  | Filing date of the last filing that names them at this company. |
| `n_plan_events` | integer |  | Plan events for this insider at this company. |
| `n_trades` | integer |  | Form 4 trades for this insider at this company, in trades and other_trades together. |

## footnote_plans

One row per insider, company and plan adoption date given in a Form 4 footnote, with what was traded under it so far. Most of these plans were never disclosed in a 10-K, 10-Q or 8-K, so plans does not have them (plan_id is then empty). A footnote says when a plan was adopted, not its size or end. Form 4 rows replaced by a 4/A and copies for joint filers are not counted.

Primary key: `insider_id`, `issuer_cik`, `adoption_date`.
References: `insider_id` to `insiders.insider_id`.

| Column | Type | Required | Description |
|---|---|---|---|
| `insider_id` | string | yes | Insider ID (see insiders). |
| `issuer_cik` | integer | yes | Issuer CIK. |
| `adoption_date` | date | yes | Plan adoption date given in the footnote. |
| `insider_cik` | integer |  | Reporting-owner CIK. |
| `insider_name` | string |  | Reporting-owner name on the latest of these Form 4s. |
| `insider_title` | string |  | Title on the latest of these Form 4s. Officer, Director or 10% owner when it gives only the relationship. |
| `issuer_name` | string |  | Issuer name as most recently filed, where known. |
| `ticker` | string |  | Ticker on the latest of these Form 4s. For merging only. |
| `plan_id` | string |  | The plan in plans that this insider adopted at this company on this date. Empty when there is none; the first when there are several. |
| `n_matching_plans` | integer | yes | Plans in plans adopted by this insider on this date. |
| `first_trade_date` | date |  | Date of the first transaction whose footnote gives this adoption date. |
| `last_trade_date` | date |  | Date of the last such transaction. |
| `n_trades` | integer | yes | Form 4 transactions whose footnote gives this adoption date, of every kind, including option exercises. |
| `security_title` | string |  | The non-derivative security with the most shares sold or bought under the plan. The next four columns are about this security only. Empty when there was no open-market sale or purchase. |
| `n_sales` | integer | yes | Sales (transaction code S) of security_title. |
| `shares_sold` | number |  | Shares of security_title sold. Empty when none. |
| `n_purchases` | integer | yes | Purchases (transaction code P) of security_title. |
| `shares_purchased` | number |  | Shares of security_title bought. Empty when none. |
| `other_securities` | string |  | Other non-derivative securities sold or bought under the plan, not added in (see trades). |
| `n_form4s` | integer | yes | Form 4 filings with these transactions. |
| `date_from_llm` | boolean | yes | True when a language model read the date in at least one footnote; False when a regular expression read them all. |
| `needs_review` | boolean | yes | True when one of the transactions needs review, or the adoption date is after the first transaction. |

# Methodology

This document describes how each release of the dataset is built. It is meant to
be read alongside the data dictionary (`DATA_DICTIONARY.md`) and the release notes
that ship with every release. Where a release departs from this description, its
release notes say so.

## 1. What the dataset covers

Since April 2023, Item 408(a) of Regulation S-K requires companies to disclose,
in each 10-Q (Part II, Item 5) and 10-K (Item 9B), whether any director or officer
adopted, modified or terminated a Rule 10b5-1 trading plan or a non-Rule 10b5-1
trading arrangement during the quarter, with the person's name and title, the date,
the plan's duration and the aggregate number of securities covered. Some companies
made similar disclosures voluntarily before then.

The dataset is about Rule 10b5-1 plans, so `plans` leaves out trading arrangements that are not under the
Rule (section 4 says how the type is settled).

The dataset has eight tables. Most work needs only plan trades, so Form 4 trades are split in two:
**`trades` has the plan trades, `other_trades` has all the rest and is optional.**

| Table | One row per |
|---|---|
| `plans` | disclosed adoption, modification or termination |
| `filings` | 10-K, 10-Q or amendment screened, and each 8-K or Form 4 that reflects a plan |
| `trades` | Form 4 transaction with a sign of a 10b5-1 plan: a link, a footnote or the checkbox |
| `other_trades` | every other Form 4 transaction collected, with the same columns (large, optional) |
| `plan_trade_links` | inferred link between a plan and a trade executed under it |
| `insiders` | insider appearing in plans, trades or other_trades |
| `insider_companies` | insider and company, with title and first and last dates seen there |
| `footnote_plans` | insider, company and plan adoption date given in a Form 4 footnote, with what was traded so far |

Coverage starts in 2001, the first year of EDGAR full-text search. Disclosures from before
Item 408 took effect are voluntary and are read by the language model alone. The XBRL tags
start with filings made in 2023.

## 2. Sources

Only public SEC EDGAR data are used:

- **10-K and 10-Q filings** (and amendments). From July 2023 on, every one is found through the EDGAR
  full and daily indexes. Before that, those that mention the rule are found through EDGAR full-text search,
  which is asked for "10b5-1" and "10b-5-1" (the second also finds "10b-5(1)" and "10b(5)-1"). For each filing the pipeline extracts the Item 408 passage, and for Inline
  XBRL filings it reads the Executive Compensation Disclosure (ECD) taxonomy
  trading-arrangement tags (`Rule10b51ArrAdoptedFlag`, `Rule10b51ArrTrmntdFlag` and
  their non-Rule counterparts, `TrdArrIndName`, `TrdArrIndTitle`, `TrdArrAdoptionDate`,
  `TrdArrTerminationDate`, `TrdArrExpirationDate`, `TrdArrDuration`,
  `TrdArrSecuritiesAggAvailAmt`, with the individual and arrangement axes).
- **Form 4 filings**, from the SEC Insider Transactions Data Sets (quarterly bulk
  files, which include the Rule 10b5-1 checkbox `AFF10B5ONE` and footnotes) and,
  for quarters whose bulk file the SEC has not posted yet, the Form 4 XML itself.
  A quarter's bulk rows replace its XML rows once the file is out.
- **Form 8-Ks** and their press releases that mention the rule, found through EDGAR full-text
  search in both spellings ([eightk.md](eightk.md)). A release includes their plans when it is built with `--eightk`;
  plans someone only intends to adopt are marked `intended_only`.
- **SEC company tickers**, to attach a ticker for convenience. Tickers change; merge
  on `issuer_cik`.

No licensed data (WRDS, Compustat, CRSP, IBES, ISS, Capital IQ) are used or
redistributed. CIKs are provided so you can merge your own.

## 3. Extraction

### 3.1 Structured data (no model)

XBRL tags and Form 4 XML are parsed deterministically. These rows have
`extraction_method` `xbrl` or `form4_xml` and `confidence` 1.0.

### 3.2 Language model reading

A language model reads the Item 408 passage of **every** screened 10-K and 10-Q,
whether or not it is tagged, plus plan-related Form 4 footnotes. Tagged filings are
read too, because tags can be incomplete (in a sample of 2024 to 2026 filings, one
in 26 filings that reported a plan did so in text only) and because agreement with
the tags gives a free accuracy check.

- Only the passage is sent, not the whole filing.
- Output is constrained to a JSON schema at decoding time, then validated (dates
  valid and in order, a person's name, a known action and plan type).
- Temperature 0, a fixed seed, and a recorded model file hash, so a run can be
  repeated.
- The official release is built with a local open-weight model (the default is
  recorded in `llm_model` and `llm_quantization` on every row). Users can re-run
  extraction with other models; those results are their own, not the release.

Every row records `llm_provider`, `llm_model`, `llm_quantization`,
`llm_prompt_version` and the SHA-256 of the passage it was read from.

## 4. Reconciliation

Within each filing, each XBRL event is matched to the LLM's reading of the same
event (same action, matching person name allowing for order, titles and middle
initials).

| Case | Released row | `xbrl_llm_agree` | `needs_review` |
|---|---|---|---|
| Both found it, dates, share counts and plan type agree | XBRL values; LLM fills fields the tags lack, listed in `llm_filled_fields` | true | false |
| Both found it, values differ | XBRL values | false | true |
| Tags only, LLM read the passage and found nothing | XBRL values | false | true |
| Tags only, LLM did not run | XBRL values | empty | false |
| LLM only, filing has tags for other events | LLM values | false | true |
| LLM only, no tags in the filing | LLM values, `is_llm_extracted` true | empty | false |

Flagged rows are released, not dropped, so users can choose. The release notes
count each case.

Other reconciliation rules:

- **Tags the text corrects.** Some tags are wrong in ways the passage settles. Each such row has
  `needs_review` set where a value was replaced, and `notes` says what the tag had.

  | The tag | The released row |
  |---|---|
  | A share count 1,000 or more times too large (a scale mistake) | the count in the text |
  | A "termination" on the day the text gives as the plan's scheduled end | no termination; the day is the plan's `plan_end_date` |
  | A termination dated after its own filing that the text does not explain | kept, but the plan does not count as terminated |
  | An adoption, a termination or both, where the text says the plan was modified that day | one `modify` row |
  | One plan tagged as both Rule 10b5-1 and non-Rule 10b5-1 | one row, with the type read in the text |
  | Non-Rule 10b5-1, where the text says a Rule 10b5-1 plan | Rule 10b5-1, flagged `type_differs` |
  | A type other than the one marked in the text's table (a column for each type) | the type marked in the table |
  | Another person's name, with the date and share count of the text's plan | the name in the text |
  | A name and nothing else, when that person has a full row in the filing | dropped |
- **Arrangements that are not under Rule 10b5-1.** A row whose type is non-Rule once tags, text and
  corrections have settled it is left out of `plans`. This happens before plans get their IDs and trades are
  linked, so no link, outcome or `possible_repeat_of` points to one, and a trade with no other sign of a plan
  goes to `other_trades`. Rows of `unknown` type stay. The readings stay in `extraction_records`, with
  `arrangement_type` as tagged or read, and the release notes give the number left out. Every build does this,
  also those of the scheduled jobs.
- **Plans of an insider's trust or company.** The model's answers about "the Doe Family Trust" were
  first set aside, because a trust is not an insider. `scripts/recover_trust_plans.py` goes back to the saved
  answers (no model call) and keeps those where the passage ties the trust or company to one named
  director or officer (or, for a footnote, where the trust bears the name of the Form 4's owner).
  The insider is that person, and `notes` names the trust. Funds, the issuer, brokers, groups and entities
  with two controlling insiders are left out. The answers kept are in `pipeline/trusts/`.
- **Dates in footnotes that are not adoptions.** "Adopted prior to February 27, 2023", an option's
  expiry and a plan's end are not used as adoption dates.

- **Amendments.** A 10-K/A or 10-Q/A that restates the Item 408 passage replaces the
  original filing's events for the same period; the original is kept in `filings`
  with `superseded_by` set. Amendments that do not touch Item 408 (for example a
  10-K/A adding Part III) do not.
- **Repeated disclosures.** A plan adopted in the first quarter is often disclosed again
  in later filings. It is kept once, with `n_filings_disclosing`, `first_disclosed_date`,
  `last_disclosed_date` and the other filings in `repeat_accessions`. The row kept is the
  earliest one that gives an exact date, taking a 10-K or 10-Q before an 8-K because it says
  more and is often tagged; `first_disclosed_date` still counts the 8-K. For one insider, action and plan type:

  | The two disclosures | Result |
  |---|---|
  | Same date (shares or end date may differ, not both) | one plan |
  | Dates up to 3 days apart; shares or end date agree, and neither conflicts | one plan |
  | An exact date is missing; shares and end date both agree | one plan |
  | An exact date is missing; nothing conflicts, filings within 400 days | both kept, later one marked `possible_repeat_of` |
  | Dates up to 3 days apart with nothing else to compare; or different dates, same shares and end date; or same date, different shares and end date | both kept, later one marked `possible_repeat_of` |
  | Anything else | two plans |

  Rows listed side by side in one filing are separate plans unless they are identical, so
  two plans adopted by one person on one day are both kept. An 8-K often gives a plan twice, in
  the form and in its press release: its passages are one plan when nothing conflicts and one of
  them has no exact date. For a conservative count of
  plans, keep only rows where `possible_repeat_of` is empty.
- **Announcement dates and notes.** Filings before Item 408 often leave out the day a plan was
  adopted but give another date. Fixed rules (`release/context.py`, no model) read the passage
  sentence by sentence and fill `announced_date` and `notes`: when the company announced the plan
  or was told of it, the month or quarter of adoption, and when trading starts. A sentence counts
  only if it is about this insider's plan, and two different dates for one plan count as none.
  These dates never go into `action_date` or `adoption_date`. To check
  them, Claude (not a person) read 75 randomly drawn 8-K plans with a note, 73 of them right, and all
  28 announcements dated more than 12 days before the filing, where about 6 were wrong; the
  mistakes found are now ruled out.
  When the model gave the announcement date as the plan's date, and no sentence says the plan was
  adopted that day, `action_date` is emptied and the date stays in `announced_date`. Among the 8-K
  answers this applies to 127 dates. Claude, not a person, read 25 of them (24 right, one unclear) and
  the 15 kept (14 right; one is the first day of sales).
  An emptied date is given back when the insider's own Form 4 footnotes say the plan was adopted
  on that very day: `action_date` is then the announcement date, `announced_date` stays, and `notes`
  says the date is confirmed by Form 4 footnotes. Without such a footnote the date stays empty.
- **Plans only intended.** An 8-K may say that an insider "intends to adopt" a plan. The sentence the
  model quoted decides (`release/eightk_source.py`). These rows have `intended_only` set, a note that says
  so, and the outcome `intended`. No trade or termination is matched to them. If another filing reports
  the same plan as adopted, the row counts as adopted.
- **Plans dated only by a Form 4.** Form 4 footnotes often give the adoption date of a plan that no
  10-K, 10-Q or 8-K disclosed. `plans` leaves those out, because a footnote says nothing of the plan's size
  or end. `footnote_plans` has one row for each insider, company and date, with the insider's
  title, the trades so far, and the `plan_id` when `plans` has a plan of that exact date. Shares are
  added up for one security only (titles that differ just in par value or capitals are one), sales and
  purchases apart. Rows replaced by a 4/A and joint filers' copies are not counted. A date one filing
  mistypes gives a row of its own.
- **Insider identity.** Names are compared only within one issuer, first with its Form 4
  reporting owners, then with the other names in its filings. Word order, titles, middle
  names, initials, common nicknames (Bob and Robert) and one misspelled word are allowed
  for; a bare surname ("Mr. Houston") counts if only one insider has it, and is then replaced by the
  full name (`notes` keeps the short one). A reading about a relative ("Mr. Paradis' spouse") keeps
  its own words and is not given the insider's full name. A name that fits
  two people is assigned to neither, and trusts and funds are not matched to people. A
  match to a Form 4 owner gives `insider_cik` and an `insider_id` of `cik:<CIK>`; otherwise
  the ID is `name:<issuer CIK>:<normalised name>`, using the fullest name. As a check, none
  of the 9,147 pairs of different people who filed Form 4s for the same issuer in the
  2026-W51 batch match each other.
- **Plans across filings.** An adoption gets a `plan_id` from the issuer, insider,
  plan type and adoption date. For a termination, fixed rules in `release/context.py` first read when the
  filing says the ended plan was adopted ("terminated the plan originally adopted on June 3, 2024").
  That date chooses the plan (up to 14 days apart counts as a mistyped date), and if no such plan is in
  the data it fills `adoption_date`. Where the filing gives no date, the termination takes the `plan_id` of
  the same insider's latest earlier adoption of the same type that has not already ended, the one with the same
  share count or scheduled end first. These cannot be the plan ended: a plan whose scheduled end had passed, a plan
  first reported long after, and a plan in the same filing, adopted in the two weeks before, with another share
  count, which usually replaces the one ended. When none is left (usually a plan adopted before 2023), the
  termination gets its own `plan_id` and an empty `adoption_date`. On 882 terminations whose filing gives the
  date, the rules without that date chose the right plan for 687, none for 149 and a wrong one for 46.
- **When a terminated plan was scheduled to end.** `plan_end_date` is read by a fixed rule from the sentences or the table
  row on the termination, then from `duration_text`. If neither gives it, it is the end date of the plan's adoption,
  but only when the filing dates that plan, gives the same share count, or reports the adoption too, more than two weeks
  before the termination; `notes` says so. Other matches were wrong too often, so
  they stay empty. Where a tag gave the end of the plan that replaces the one ended, the text's date goes before it.
- **Plans that ran out.** A plan that expired, or ended because all its shares were sold, was not terminated by anyone.
  Where the filing says so in plain words the row is taken off the terminations and its day becomes the
  `plan_end_date` of the adoption, unless a scheduled end is known. A termination on the very day that an earlier
  filing gave as the plan's end is taken off too. Unusual wordings are still missed.
- **Amended Form 4s.** A 4/A repeats transactions already reported. Rows are paired by
  issuer, owner, transaction date, code and direction, plus shares or price, and the
  original gets the 4/A's accession in `superseded_by`. Rows the 4/A does not repeat stay.
  Where the 4/A may replace a row but neither shares nor price agrees, the original is only
  flagged `needs_review`. A 4/A that corrects the transaction date itself is not detected.
- **Footnote dates in odd spellings.** Dates that neither the loader nor the model gave, such as "adopted
  on August 26,2008" or "dated March 8th, 2021", are read by a fixed rule (`plan_made_date`). On footnotes
  whose date was already known, the rule gave the same date 10,442 times and another 15 times, mostly
  the adoption date where the data has the later effective or amendment date.
- **The company as "insider".** A reading whose insider is the company itself ("Websense", "the Company")
  is left out of `plans` when the passage is about buying back shares. It stays in `extraction_records`.
- **Why a row is flagged.** `plans.review_reason` gives the check that failed for every row with `needs_review`.
- **Share counts from tags.** When a filer tags one plan in parts, the parts are added up. A number tagged twice
  in one context counts once. If the same person ended one plan and adopted another, each amount goes to the
  plan whose date it follows in the text. Minus signs are dropped (filers use them for sales). Two parts with
  the same number in different contexts are still added, which can count shares twice.
- **Share counts added up from the text.** When a plan has no tags, the model lists the amounts in the text and the
  code adds them. That counts shares twice when one amount is part of another ("4,000 shares each month, at most
  40,000 in total"). All 824 such sums in v2026.12.6 were read again: 302 were corrected in `corrections.csv` and 88 whose
  text does not settle the total are flagged `share_sum_unclear`. Each share counts once: options exercised and the
  sale of the same shares are one amount. Sums in filings read later are not checked this way
  (`validation/text_double_counting`).
- **Unusual prices.** `trades.price_check` compares each open-market price with other Form 4s for the
  same security within 10 days. It is `unusual` when more than 1.5 times above or below all of them,
  `in_line` when not, and `not_checked` unless at least two other Form 4s, on both sides of the trade,
  agree with each other. `price_check_reason` gives a likely cause. No price is changed and no outside
  price is used, so a rebuild gives the same result. Splits and jumps are left out by looking at both
  sides, other share classes and preferred stock by comparing one security title only. A wrong ticker
  is not detected. `validation/prices/price_flag.py` tests it against closing prices.
- **Joint Form 4s.** A Form 4 filed by several owners gives one row per owner. All but the
  first have `is_joint_filer_copy` set; leave them out when adding up shares.
- **People who change companies.** Someone matched to a Form 4 keeps one `insider_id` (their SEC
  number) everywhere, and `insider_companies` has a row for each company, with the first and last
  filing dates that name them there. Those are not hiring or departure dates. Someone never
  matched to a Form 4 has a separate ID at each company.
- **Which filings are listed.** Every 10-K and 10-Q screened; an 8-K only if it reports a released
  plan, as its source or as a repeat; a Form 4 only if a trade in it is linked to a plan or its
  footnote gives a plan's adoption date. A Form 4 with the 10b5-1 box ticked but no plan to link it
  to is in `trades` only, and any other Form 4 in `other_trades` only.

## 5. Linking trades to plans

A trade is linked to a plan when either:

1. a Form 4 footnote on the trade states a plan adoption date equal to the plan's
   adoption date (`footnote_date`, confidence 1.0, divided by the number of the insider's
   plans adopted that day); or
2. the trade has the Rule 10b5-1 checkbox ticked and falls between the plan's
   adoption and its termination or scheduled end (`checkbox_window`, confidence
   0.8, divided by the number of the insider's plans that overlap the trade date). A trade whose own
   footnote gives an adoption date more than 3 days from the plan's is not linked this way. Nor is a trade without a date of its own when footnotes on other rows
   of the same Form 4 give adoption dates and none is within 20 days of the plan's. Nor is a trade in the first 90 days
   of a plan adopted after February 27, 2023, when the amended rule does not let an officer or
   director trade.

Superseded Form 4 rows are not linked, nor are grants (code A) and shares withheld for tax (F): the
checkbox covers the whole Form 4. Links are only made when the insider's plan disclosure was matched to a Form 4 CIK.
The checkbox exists only on Forms 4 filed from April 2023.

### Two files of trades

`trades` keeps a row if it is linked to a plan, if its own footnote mentions a 10b5-1 plan or gives a plan's
adoption date, or if its Form 4 has the 10b5-1 checkbox ticked. The checkbox covers the whole form, so with
nothing else it does not keep grants (code A), returns to the company (D), shares withheld for tax (F),
inheritances (W) and voting-trust moves (Z). Everything else goes to `other_trades`, with the same columns and
`trade_id`. No row is in both, and the two stacked are all the trades collected. A 4/A and the row it replaces
can be in different files.

The split is the last step of a build. Links, `plan_outcome`, `price_check`, `insiders`, `insider_companies` and
their `n_trades` are worked out from all trades. In particular, `possible_trades` rests on trades that are in
`other_trades`. A trade there can still have been under a plan: before April 2023 there was no checkbox,
and a footnote was voluntary.

### What happened to each plan

`plans.plan_outcome` has one value per plan, the first in this list that applies:

| Value | Meaning |
|---|---|
| `terminated` | A termination was disclosed, dated no later than the filing that reports it. The plan may have traded before: see `n_trades_linked` on its adoption row. |
| `traded` | At least one linked trade. |
| `unknown` | No exact adoption date or no end date; the insider was not matched to Form 4s; or Form 4s are not loaded for every month of the plan (the SEC's data sets start in 2006). |
| `still_open` | The end date is later than the Form 4s loaded can show: past the last filing date less four days, the time a Form 4 may take. |
| `possible_trades` | Between adoption and end date the insider sold (or bought, for a purchase plan) at that company, but nothing ties the trades to the plan. |
| `no_trades_seen` | The plan ended with no such trade. |

`terminated` is the strict measure of a cancelled plan; `no_trades_seen` adds plans that may have
been dropped silently. It is not proof: many plans trade only above a set price, and a trade
reported by a trust or fund under its own SEC number is not seen. Before the checkbox (April 2023)
a Form 4 did not have to say that a trade was under a plan, so `possible_trades` is common then.

Why the 8,329 plans of v2026.12.11 with an `unknown` outcome have it, by the first reason that applies:

| Reason | Plans | Share | Filed before April 2023 |
|---|---:|---:|---:|
| No adoption date and no end date | 4,863 | 58.4% | 4,717 |
| No adoption date | 917 | 11.0% | 844 |
| No end date | 1,710 | 20.5% | 1,318 |
| Both dates, but the insider was not matched to Form 4 | 686 | 8.2% | 146 |
| Form 4 data do not cover the whole plan | 153 | 1.8% | 152 |

So 90% lack a date, because the filing gives none or the reading missed it, and under 2% are a gap in Form 4 data. Of the 153,
150 were adopted before 2006, when the SEC's data sets start. Plans that end after the last Form 4 are `still_open`, not here.
Reasons overlap: 1,968 of the 8,329 insiders were not matched.

## 6. Validation

Each release reports field-level precision and recall of the extractor against a
hand-labelled gold set, stratified by year, form and company size, with deliberate
hard cases (several insiders in one paragraph, amendments, "no plans adopted"
statements). Part of the set is labelled twice to report inter-annotator
agreement. For tagged filings the XBRL-versus-LLM agreement rate is reported too.
These figures are in the release notes under "Extraction accuracy".

A release is blocked automatically if any of the following fails: unique primary
keys, required columns filled, allowed values only, every `source_url` on
www.sec.gov, every LLM row carrying a model and prompt version, references between
tables resolving, and no adoption whose scheduled end precedes its start.

## 7. Corrections

Users report errors through the "Data correction" issue form. Accepted corrections
are recorded in `data/corrections/corrections.csv` (and missing rows in
`data/corrections/additions/`) and re-applied to each new release after
extraction, so they persist when the data are rebuilt. Corrected rows have
`corrected = true` and list the correction IDs in `correction_ids`; each release
ships the corrections it applied in `corrections_applied.csv`. If a correction no
longer matches the data (the extracted value changed), it is not applied and is
listed in the release notes as stale. See `docs/corrections.md`.

Corrections of plan dates and share counts, and removals of plan rows, go in before plans get their IDs, so a corrected adoption date
also decides which plan a termination ends and which trades are linked. `plan_id` changes with the date.
A corrected row is no longer flagged for the difference it settles; `xbrl_llm_agree` still says that tag
and text differed. A corrected row that now repeats another filing's row gets `possible_repeat_of`.

## 8. Versions and citation

Releases are quarterly and named `vYYYY.MM` after the month they are built in (`vYYYY.MM.N` for a fix).
A release is immutable once published: its files, checksums (`manifest.json`) and
DOI never change. Each release is archived on Zenodo as a version of one record:
cite the version DOI for replication, or the concept DOI for the dataset in
general. The browse site shows the latest release; earlier ones stay on Zenodo and
GitHub.

The release schema has its own version (`schema_version` in `manifest.json`). New
columns bump the minor version; renamed or removed columns bump the major version
and are listed in the release notes.

## 9. Known limitations

- Disclosures name officers as defined in Rule 16a-1(f) and directors; other
  employees' plans are not covered by Item 408.
- Plans adopted before April 2023 appear only if they were voluntarily disclosed (also in 8-Ks),
  terminated later, or referenced in Form 4 footnotes.
- Language model readings can be wrong, especially for dates written in prose,
  several insiders in one sentence, and share amounts given as formulas. Use
  `is_llm_extracted`, `needs_review` and `confidence` to restrict or weight rows,
  and check `source_url` where it matters.
- Form 4s are loaded by quarter, months after it ends, so plans run later than trades. The release
  notes give the last Form 4 date. A plan that ends after it is `still_open`, never `no_trades_seen`,
  and later trades are missing from `n_trades_linked`.
- Trade-to-plan links are inferences. The checkbox does not say which plan a trade
  belongs to when an insider has several.
- Name matching between 10-K/10-Q text and Form 4 can fail for nicknames or name
  changes; those insiders keep a name-based `insider_id`.
- Not every plan is a purchase or a sale. Some move shares by transfer. In
  [SandRidge Energy's 10-K/A for 2011](https://www.sec.gov/Archives/edgar/data/1349436/000119312512123715/d318812d10ka.htm),
  a director, Mr. Serota, uses a Rule 10b5-1 plan to hand vested restricted stock to his
  employer, Ares Management, for which he holds it as a nominee. `direction` should be
  `unknown` in such cases, because the text reports neither a sale nor a purchase, but a
  model may read the transfer as a `sale`, as the local model did here. Check
  `source_url` before treating these rows as open-market sales.

- **The number of plans is an upper bound.** Many adoptions read from text have no date, because companies
  repeat the same plan in filing after filing. Each such row has its own `plan_id`. The release notes give a range.
  Use rows with an `action_date` to count adoptions.
- **Share counts from text.** Counts that were a group's total, an amount per period, dollars or shares already
  traded were searched for and emptied in v2026.12.9. Some are certainly left.
- **8-K adoption dates.** About 1 in 13 (range 3 to 20%) is really the start of trading or an "as of" date.
- **Plans held by trusts, funds and other entities** are sometimes missed, perhaps 100 in 8-Ks (range 12 to 340).
- **Checkbox links.** Before v2026.12.9 about 1.4% of those with `link_confidence` 0.8 or more, and 24% of those at 0.4,
  conflicted with a plan date in a footnote on another row of the same Form 4. Those links are gone, but half of the
  forms give no date to check against, so prefer 0.8 or more.
- **Wording that leaves a plan open.** "Has adopted or intends to adopt", said of several people together, is kept as adopted.
  A statement that insiders "have plans in place" counts as an adoption without a date. When a plan covers only options and the
  filing gives no other end, `plan_end_date` may be the day they expire.
- **Company tags can be wrong or incomplete**, so rows from tags are not free of errors either.
- **Error rates.** In a random sample of 500 plans of v2026.12.10, weighted to all plans, 13% (95% range 9 to 19) had some field wrong
  or missing and 9% (6 to 14) had one wrong. [The report](../validation/error_sample_v2026.12.10/README.md) gives each field on its own.
  Terminations are much less complete than adoptions.
- [Improving the data](improving.md) lists where the known errors come from and what would find more.

### Check of the December 2026 backfill (Claude Haiku 5.5)

Claude checked a random sample of Haiku's answers against their passages,
across 2004 to 2026: 20 Form 4 footnotes, 12 10-K/10-Q passages with a plan,
and 16 no-plan passages picked as the most likely misses. It also counted the
patterns below in the release built from the warehouse. All 20 footnotes had
the right name and adoption date, and none of the 16 no-plan passages was a
missed plan. 8 of the 12 10-K/10-Q passages were fully right; the others show
the patterns below. This check is not a substitute for the hand-labelled
check in `validation/manual_check/`.

- Groups and unnamed roles. About 200 events (199 in v2026.12) name a group or a role, such as
  "certain of our executive officers" or "one director", rather than one
  insider. They are kept and flagged `needs_review`; drop them for a count of
  insiders.
- Plans of people outside the company. A filing can mention someone else's
  plan, and the event is then filed under the filer. For example, 7 events
  belong to Canadian Solar's CEO, from boilerplate about a Deutsche Bank
  lawsuit in the 10-Ks and 10-Qs of PowerShares DB funds.
- Entities read as insiders. A holder without a word like LLC, LP or Trust in
  its name, such as "Time Poly", a 10% holder, can pass as a person.
- Expiries read as terminations. Some terminations are plans that ran out, not ones
  that were ended early. About 130 were taken off in v2026.12.11.
- Trades read as plans. A trade under a plan mentioned in passing, such as in
  a late Section 16 report, can appear as an adoption with no date.
- Transfers read as sales. Among distinct passages that mention a gift,
  donation or transfer and no sale or purchase, Haiku said `sale` for about 53
  and `unknown` for about 131. Serota's SandRidge plan above is one of the
  `sale` answers. All but about 5 of them are Form 4 footnotes, which do not
  create plan events.
- Dates after the filing. In v2026.12.3, 108 plan events have an
  `action_date` later than their filing date, 53 of them by more than 30
  days (513 and 450 in v2026.12.2, before scheduled ends tagged as
  terminations were moved to `plan_end_date`). A termination dated after its
  filing does not count as one in `plan_outcome`.
- Dates missing from a tag. When a tag has no plan date, `action_date` stays
  empty even if the text gives one (220 tagged events have none in v2026.12.3).
- New quarters. Trust and company plans come from a file made by
  `scripts/recover_trust_plans.py`; run it again after a new extraction.
- Typos in Form 4 dates. Filers mistype dates, so the raw ranges are wide:
  `trades.transaction_date` runs from year 12 to 2047, and `footnote_plans`
  adoption dates from 1010 to 2901. In v2026.12.2, 3,034 trades are dated
  before 2001 and 3,058 after their own filing date, and 13 footnote
  adoption dates fall outside 1999 to 2026. The 0.1% and 99.9% years are
  2004 and 2026 for trades and 2003 and 2025 for footnote dates. The values
  are released as filed; filter on a plausible range where it matters.
- Full names from Form 4. A bare surname completed from a Form 4 owner name
  can keep that filing's order or prefixes, such as "Phillip Md Et Al Frost"
  for Dr. Phillip Frost or "Mr. James C. Fish, Jr". The person is the right
  one; only the spelling of the name is off.

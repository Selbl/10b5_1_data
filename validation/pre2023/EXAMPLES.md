# Five random examples, 2020–2022 (Qwen 3.6 35B-A3B, prompt 2026-12-20.4)

Drawn at random (seed 5) from the validation run: three 10-K/10-Q passages and one Form 4
footnote where the model found plans, and one passage that mentions Rule 10b5-1 but reports
no insider plan. The passages are cut to the part that matters; the full text is in
`sample_queue.jsonl`.

---

## 1. Morningstar 10-Q, filed 2022-07-29 (table in MD&A, not Item 5)

[Filing](https://www.sec.gov/Archives/edgar/data/1289419/000128941922000014/morn-20220630.htm)

> The following table, which we are providing on a voluntary basis, shows the Rule 10b5-1 sales plans entered into by our directors and executive officers that were in effect as of July 15, 2022:
>
> | Name and Position | Date of Plan | Plan Termination Date | Number of Shares to be Sold under the Plan | … |
> |---|---|---|---|---|
> | Bevin Desmond, Chief Talent and Culture Officer (2) | 11/29/2021 | 10/31/2022 | 20,000 | … |
> | Joe Mansueto, Executive Chairman | 3/9/2022 | 11/2/2022 | 400,000 | … |
>
> During the second quarter of 2022, the previously disclosed Rule 10b5-1 plans for Jason Dubinsky and Caroline Tsay completed in accordance with their respective terms.
> (2) This plan is entered into by Bevin Desmond's spouse.

| Insider | Title | Action | Type | Direction | Plan date | End date | Shares |
|---|---|---|---|---|---|---|---|
| Bevin Desmond | Chief Talent and Culture Officer | adopt | Rule 10b5-1 | sale | 2021-11-29 | 2022-10-31 | 20,000 |
| Joe Mansueto | Executive Chairman | adopt | Rule 10b5-1 | sale | 2022-03-09 | 2022-11-02 | 400,000 |

The plans that "completed in accordance with their terms" are correctly not reported as
terminations. Before this round's fixes they were.

## 2. iRobot 10-K, filed 2021-02-16 (Item 9B, names but no dates)

[Filing](https://www.sec.gov/Archives/edgar/data/1159167/000115916721000008/irbt-20210102.htm)

> We have been advised that certain of our officers and directors (including Colin Angle, Chief Executive Officer, and Glen Weinstein, EVP and Chief Legal Officer, as well as Mohamad Ali, Elisha Finney, Rueybin Kao and Michelle Stacy, each a director of the Company) have entered into trading plans … covering periods after the date of this Annual Report on Form 10-K in accordance with Rule 10b5-l …

| Insider | Title | Action | Type | Direction | Plan date | End date | Shares |
|---|---|---|---|---|---|---|---|
| Colin Angle | Chief Executive Officer | adopt | Rule 10b5-1 | unknown | – | – | – |
| Glen Weinstein | EVP and Chief Legal Officer | adopt | Rule 10b5-1 | unknown | – | – | – |
| Mohamad Ali | Director | adopt | Rule 10b5-1 | unknown | – | – | – |
| Elisha Finney | Director | adopt | Rule 10b5-1 | unknown | – | – | – |
| Rueybin Kao | Director | adopt | Rule 10b5-1 | unknown | – | – | – |
| Michelle Stacy | Director | adopt | Rule 10b5-1 | unknown | – | – | – |

## 3. Coeur Mining 10-Q, filed 2020-04-22 (Part II Item 5)

[Filing](https://www.sec.gov/Archives/edgar/data/215466/000021546620000102/cde-03312010q.htm)

> In accordance with Rule 10b5-1 … Mitchell J. Krebs, the Company's President and Chief Executive Officer, entered into a selling plan effective March 4, 2020. Under the selling plan, between May 2020 and May 2022, Mr. Krebs will sell a total of 200,000 shares of the Company's common stock so long as the market price of the common stock is higher than the minimum threshold price specified in the plan.

| Insider | Title | Action | Type | Direction | Plan date | End date | Shares |
|---|---|---|---|---|---|---|---|
| Mitchell J. Krebs | President and Chief Executive Officer | adopt | Rule 10b5-1 | sale | 2020-03-04 | – (only "May 2022") | 200,000 |

## 4. Form 4 footnote, filed 2021-08-11 (Arista Networks, Jayshree Ullal)

[2021 Q3 insider data set](https://www.sec.gov/files/structureddata/data/insider-transactions-data-sets/2021q3_form345.zip), accession 0001596532-21-000266

> Reporting person: Ullal Jayshree
> Footnote: The sale of shares was effected pursuant to a Rule 10b5-1 trading plan entered into by the reporting person for the benefit of the reporting person's children on June 13, 2021.

| Insider | Action | Type | Direction | Plan date | Shares |
|---|---|---|---|---|---|
| Ullal Jayshree | adopt | Rule 10b5-1 | sale | 2021-06-13 | – |

## 5. No insider plan: First Eagle Alternative Capital BDC 10-Q, filed 2022-05-09

[Filing](https://www.sec.gov/Archives/edgar/data/1464963/000156459022018942/tcrd-10q_20220331.htm)

> Effective December 16, 2021, the Company adopted a stock trading plan in accordance with Rule 10b5-1 of the Exchange Act ("Rule 10b5-1") which expired on March 8, 2022. Effective March 16, 2022, the Company adopted a stock trading plan in accordance with Rule 10b5-1 with an expiration date of May 5, 2022. On May 5, 2022, or board of directors extended the expiration date of the stock repurchase program and stock trading plan to May 6, 2023.

Output: no plans. These are the company's own buyback plans, which are excluded.

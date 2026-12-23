# Form 8-K scope, measured 2026-12-22

Made by `10b5 eightk scope` from EDGAR, with no model calls.

- `scope_counts.json`: 8-K documents that mention "10b5-1", per quarter, 2001 to 2026: the form
  (`main`), press releases (Exhibit 99) and other exhibits (counted, not read).
- `sample_documents.jsonl`, `sample_queue.jsonl`: 150 random forms and 150 random press releases,
  and the 305 passages they give.
- `labels.jsonl`: what each passage says, labelled by Claude from the text around the first
  mention (the full passage where that was unclear). Not checked by a person.
- `scope_summary.json`: the sample scaled up to all documents, and the price per Claude model.

| | Documents | Passages | Sampled passages that report an insider's plan |
|---|---:|---:|---:|
| Form 8-K itself | 9,316 | 9,316 | 78 of 150 (52%) |
| Press releases | 7,717 | 7,974 | 10 of 155 (6%) |

Four more forms say an insider *intends* to adopt a plan (`insider_intends`). Nearly all the
rest are the company's own buybacks. A sample of 150 leaves about 8 points either way on the 52%.

## Claude Haiku 5.5's answers, checked 2026-12-23

All 17,428 passages were sent; 17,426 have an answer, with 8,071 plan readings in 4,874 filings.
Checked by Claude, not by a person.

| Labelled sample | Haiku agrees |
|---|---:|
| Forms that report an insider's plan | 78 of 78 |
| Press releases that report one | 9 of 10 (the other names nobody) |
| Passages that report none | 213 of 213 |
| Forms that only say an insider intends to adopt a plan | 0 of 4 (all given as adoptions) |

Haiku found two forms the first labels had missed (n = 29 and 66); on reading the full passages,
`labels.jsonl` was corrected, which also moved 76 to 78 above.

A second look, outside the labelled sample:

- 50 random passages with an answer: 45 right in names, action and adoption date. Two were plans
  only intended, one was the company's buyback credited to an officer, one took the first day of
  sales for the adoption date, and one folded a person's two plans into one undated row, which was
  marked for review.
- All 4,560 dated adoptions, by script: 54 (1%) rest on a date the text gives only as the start of
  sales, only in the form's header, or in a layout the script could not find.
- 45 random passages that mention a person near "10b5-1" but got no answer: none names an insider
  with a new plan in the text read around the mention.

What the release does about it, from the sentence Haiku quoted for each reading: undated plans
only intended (144 readings) are marked `intended_only`, 19 company buybacks are left out of `plans`, and 27
more unclear ones are marked `needs_review`. By that rule all 4 of the sample's intended plans are
marked. Share counts were
not checked one by one; a few are a monthly amount or one tranche rather than the plan's total.

## The local model's answers, 2026-12-23

New 8-Ks are read by Qwen 3.6 35B on the Mac (docs/automation.md). On the same 305 labelled passages,
with prompt 2026-12-22.1, it finds 87 of the 88 that report an insider's plan and one plan in the 213 that report none;
like Haiku, it gives the 4 plans only intended as adopted. The labels say only whether a passage reports a plan, so names, dates
and share counts are not scored here. `local_model/` has the answers and the score;
`score.py` scores any run.

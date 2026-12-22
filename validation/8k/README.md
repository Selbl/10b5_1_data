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
| Form 8-K itself | 9,316 | 9,316 | 76 of 150 (51%) |
| Press releases | 7,717 | 7,974 | 10 of 155 (6%) |

Four more forms say an insider *intends* to adopt a plan (`insider_intends`). Nearly all the
rest are the company's own buybacks. A sample of 150 leaves about 8 points either way on the 51%.

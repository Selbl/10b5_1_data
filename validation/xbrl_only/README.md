# Did Haiku miss the events that only the tags report?

In v2026.12.2, 1,528 rows come from a filing's XBRL tags with no matching reading by Haiku.
`causes.json` sorts them, `sample.jsonl` has 60 of them (15 each from a to d) with the passage and
Haiku's answers. Claude, not a person, read all 60. Cause e (125 rows) was not sampled.

| Cause | Rows | Real misses in 15 | What the others are |
|---|---:|---:|---|
| a. Haiku has the event, unpaired | 498 | 0 | Changes to a plan, which Haiku calls `modify` and the company tagged as an adoption or a termination; tags with the wrong name |
| b. Name not in the passage | 50 | 3 | Wrong or garbled names, tags with no values |
| c. Fewer readings than tags | 685 | 0 | One plan tagged twice: its scheduled end as a "termination", or as both a Rule 10b5-1 and a non-Rule arrangement |
| d. Name in the passage, no reading | 170 | 10 | Deferred pay, the company's own buyback, a plan that expired, a tag on an employment agreement |

- b, real misses: ids 18, 23, 24. The passage we cut from the filing holds only part of the section.
- d, real misses: ids 46, 48, 49, 50, 51, 52, 53, 55, 56, 58. All are plans of a trust or company held
  by a named director or officer.
- Not settled by the passage: id 17 (State Street) and id 22 (Great Lakes), tags with a name and no values.
- id 40: the tag repeats a plan Haiku read, but Haiku did leave out an adoption of May 14 that the
  same passage reports as ended on May 21.

Scaled up, that is roughly 125 real misses among a to d, under 1% of the 18,808 tagged events in filings
Haiku read. The sample is small, so this is an order of magnitude.

The trusts look like our own doing. The prompt tells Haiku that a trust's plan belongs to the insider,
but `extract/llm_schema.py` drops any answer whose name looks like a trust or company. In the 8-K run 104
answers were dropped that way. Some are groups or the company itself; others are plans of an insider's
trust (0000057139-04-000018, 0001121788-02-000014). The answers are still in the cache.

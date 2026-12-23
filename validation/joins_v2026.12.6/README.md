# Joins and consistency: v2026.12.6

`python scripts/join_checks.py dist/releases/v2026.12.6 validation/joins_v2026.12.6/checks.json`. What each check means is in
[the v2026.12.3 report](../joins_v2026.12.3/README.md).

| | v2026.12.5 | v2026.12.6 |
|---|---:|---:|
| Plan rows | 30,889 | 30,878 |
| Distinct plans | 28,887 | 28,883 |
| Plan rows flagged for review | 7,037 | 6,712 |
| Plan rows dated after their filing | 107 | 56 |
| Negative share counts | 44 | 0 |
| Terminations with no adoption date | 568 | 540 |
| Trades linked to a plan | 248,729 | 249,181 |
| Links by footnote date | 198,294 | 198,555 |
| Links by checkbox | 68,180 | 68,187 |
| Trades linked to more than one plan | 12,257 | 12,086 |
| Plans that traded over 1.01 / 2 / 10 times their shares | 900 / 250 / 30 | 874 / 236 / 28 |
| Plan IDs with two arrangement types | 32 | 33 |
| Footnote links dated after the plan's termination | 121 | 121 |
| First trade before day 90, plans before / after February 27, 2023 | 61.9% / 1.5% | 61.9% / 1.5% |

- **Corrections.** All 512 accepted corrections are in the data: 375 applied, 137 already matched (the tag fix gave the same share
  count, or an adoption date followed from its corrected action date). None was stale or pointed at a missing row. They go in before
  plans get their IDs. Of the 400 corrected rows still in the data, 396 needed review before and 85 do now, for other reasons.
- **Rows gone.** 10 removed by correction, and `0000950170-24-019118:03`, one plan tagged twice with opposite signs.
- **Not applied.** C0479 (now `rejected`) would remove a real plan: the filing lists Jeff Dossett's plan of October 28, 2022 (45,500 shares, ended
  October 27, 2023) beside the one of December 13, 2023 (12,000).
- **Doubtful.** C0491 dates the end of Robert Blum's plan November 14, 2024, because the filing prints 2025. Form 4s report sales under
  a plan on November 18 and December 2, 2024, so the real date may be later. Those 6 trade rows are now unlinked. C0514 and C0515, added after this build, flag the row for review in the next one.
- **Share counts from tags** (`fetch/xbrl408.py`). Besides corrected rows, the fix changed 16:

  | Row | Insider | Before | After |
  |---|---|---:|---:|
  | 0000914475-23-000057:02 | William H. Rastetter | 41,800 | 30,900 |
  | 0000920148-26-000139:02 | Kathryn W. Kyle | -1,633 | 1,633 |
  | 0000950170-24-019118:02 | Roger Jeffs | -32,323 | 32,323 |
  | 0001104659-25-106886:01 | John C. Malone | 560,000 | 280,000 |
  | 0001315098-25-000327:01 | David Baszucki | 1,347,262 | 1,075,006 |
  | 0001437749-23-030285:01 | Brian Archbold | 2,920 | 2,210 |
  | 0001616707-25-000127:03 | Jon Blotner (new plan) | 6,495,000 | 4,000,000 |
  | 0001616707-25-000127:04 | Jon Blotner (ended plan) | 6,495,000 | 2,495,000 |
  | 0001628280-23-028419:01 | Marcus Schhulz | -10,000 | 10,000 |
  | 0001628280-24-006354:01 | Brian Grassadonia | 1,476,526 | 1,064,404 |
  | 0001628280-26-054196:01 | Gary A. Ogilby | 8,233 | 4,460 |
  | 0001743907-26-000032:01 | John Gyurci | -120,000 | 120,000 |
  | 0001743907-26-000032:02 | John Gyurci | -35,000 | 35,000 |
  | 0001789940-24-000090:01 | Christoper A. Tomasso | 1,410,000 | 1,005,000 |
  | 0001866757-24-000040:06 | Just Rocks (new plan) | 6,100,000 | 700,000 |
  | 0001866757-24-000040:07 | Just Rocks (ended plan) | 6,100,000 | 4,700,000 |

- **Ended plans.** The reader now also takes a date after "intended to satisfy ..." and "The plan, which was adopted on ...", and a
  termination with no date can only end a plan adopted before its filing. With the corrections, 93 uncorrected terminations have
  another adoption date.
- **Links.** 479 trades gained a link (264 of them Scott Cook's) and 27 lost it, because their plan has no adoption row or had ended.
- No trade changed. The comparison with published figures (section 4) is the same as in v2026.12.5.
- Share counts read only from text still have some double counting: [estimate](../text_double_counting/README.md).

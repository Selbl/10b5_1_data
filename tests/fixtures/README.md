# Test fixtures

These are **hand-built** files that follow the real EDGAR formats (Inline XBRL with the
ECD taxonomy, master.idx, Form 4 ownershipDocument XML, the insider data set TSVs). They
were not downloaded, because the cloud build machines cannot reach sec.gov. Names and
companies are fictional.

To add recorded fixtures from real filings, run on a machine that can reach EDGAR:

```bash
TENB51_USER_AGENT="Name you@example.edu" python scripts/record_fixtures.py
```

which copies a few known filings from the local cache into `tests/fixtures/recorded/` as
`<accession>_<document>.gz`. Those are real public SEC filings (see the `CASES` list in the
script for why each one is there); `tests/test_recorded.py` runs the parsers against them.

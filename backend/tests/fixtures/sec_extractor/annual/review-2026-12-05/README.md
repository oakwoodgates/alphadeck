# Real annual statements behind the PR #767 review fixes (2026-12-05)

These back `backend/tests/ingest/test_annual_reader_review.py`: the annual cash and burn reader
([EXTRACTOR_ANNUAL](../../../../../../docs/EXTRACTOR_ANNUAL.md) "The annual-statements runway path") on the filings
where the review of PR #767 found cash offered wrong.

Each `<NAME>-20f-fin.txt` is the cleaned primary document of the cached filing (`clean_filing_text`), read
read-only from the dev stack's EDGAR cache and cut verbatim into windows joined by `[… trimmed …]`, the way the S37
fixtures were cut:

- from 400 characters before each balance-sheet or cash-flow heading that opens a located cash row through 2,000
  characters after the row;
- from 400 characters before each cash-flow heading that opens an operating-activities total through 1,600
  characters after it;
- 300 characters around each continuing- or discontinued-operations operating row, and around each
  presentation-currency phrase.

Each cut gives the same cash, flags and note as the full document (checked when it was cut).

| File | Company, form, accession | Cache key | What it pins |
|---|---|---|---|
| `SILYNXCOM-20f-fin.txt` | Silynxcom Ltd., 20-F for 2025, 0001213900-26-050328 | `forms/0001213900-26-050328/ea0288112-20f_silynxcom.htm` | "Non-current assets ... Long-term deposits 101 77" was read as "term deposits" and added to the 2,982 of cash (3,083); the cash is now 2,982 |

The convenience-column cases in the test file are contract inputs (stated there): no cached filing was found with a
dash-first deposits row beside a US$ convenience column.

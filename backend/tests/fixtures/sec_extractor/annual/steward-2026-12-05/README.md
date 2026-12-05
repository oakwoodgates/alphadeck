# Real filing fixtures: the count basis and ADS ratio read day (migration 0229)

These back the 0229 tests at the end of `backend/tests/ingest/test_annual_shares.py` and
`backend/tests/ingest/test_interim_6k.py`. Each document is the real filing, read on 2026-12-05 from the dev stack's
EDGAR cache (`/data/edgar_cache/forms/<accession>/`), read-only.

| File | Company, filing | What it pins |
|---|---|---|
| `SMX-20f-cover.txt` | SMX (Security Matters), 20-F for 2025, accession 0001493152-26-011985 | the cover's 2025-12-31 count of 1,795,943 is stated "(post-4.8828125:1 reverse stock split effective February 17, 2026)": `count_basis_date` 2026-02-17 |
| `TRIB-6k-0001554855-26-001851-main.htm` | Trinity Biotech, 6-K filed 2026-08-14, its 6-K document | 487,879,340 ordinary shares as of 2026-08-13, "each ADS represents 600 ordinary shares": the 6-K's own ratio, 600 |
| `TRIB-6k-0001554855-26-001607-ex99-1.htm` | Trinity Biotech, 6-K filed 2026-07-22, EX-99.1 | the planned ratio change from 20 to 600 per ADS, a sentence the reader cannot date: unread |
| `HSAI-6k-0001104659-26-082432.htm` | Hesai Group, 6-K filed 2026-07-10, its 6-K document | the 1-to-8 share subdivision and the ADS ratio change to eight Class B shares per ADS, effective together |

## How they were cut

- `SMX-20f-cover.txt`: the cleaned text (`ingest.edgar.converts.clean_filing_text`) of the full 20-F, cut to its
  first 2,000 characters and the window from 1,200 characters before the cover's share-count instruction to 1,400
  after it, joined by `[… trimmed …]`. The cut was checked to give the same candidate as the full document (value,
  date, flags, note, ADS status and `count_basis_date`).
- The 6-K documents: the document's text as served inside the accession's full submission, between `<TEXT>` and
  `</TEXT>`, uncut.

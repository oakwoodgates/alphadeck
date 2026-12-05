# Real annual statements behind the S37 reader fixes (2026-12-04)

These back `backend/tests/ingest/test_annual_reader_s37.py`: the annual cash and burn reader
([EXTRACTOR_ANNUAL](../../../../../../docs/EXTRACTOR_ANNUAL.md) "The annual-statements runway path") on the filings where the
steward review of 2026-12-04 found a wrong or uneven reading.

Each `<TICKER>-20f-fin.txt` (the name is kept for the 40-F filers too) is the statement text the statement-source
seam resolved for the cached filing (`ingest.edgar.statement_sources.resolve_statements`, the cleaned primary
document or, for a 40-F, its financial-statements exhibit), cut verbatim into windows joined by
`[… trimmed …]`:

- from 400 characters before each balance-sheet or cash-flow heading that opens a located cash row (not a flow
  line) through 2,000 characters after the row;
- from 400 characters before each cash-flow heading that opens an operating-activities total through 1,600
  characters after it;
- 300 characters around each continuing- or discontinued-operations operating row, and around each
  presentation-currency phrase.

Each `cf-<TICKER>.json` is the filer's cached companyfacts with only the concepts the reader reads, rows ending
in the two years before the period of report or later. Each cut gives the same cash, investments, burn,
currency and flags as the full document and the full companyfacts.

| Ticker | Form, accession | Ticker | Form, accession |
|---|---|---|---|
| CNCK | 20-F, 0001628280-26-046005 | BNTX | 20-F, 0001776985-26-000017 |
| BVN | 20-F, 0001104659-26-053101 | CPA | 20-F, 0001345105-26-000019 |
| NXE | 40-F, 0001193125-26-089376 | DLO | 20-F, 0002070979-26-000113 |
| GRFS | 20-F, 0001104659-26-044901 | EMBJ | 20-F, 0001628280-26-021824 |
| FMST | 20-F, 0001171843-26-004369 | HIMX | 20-F, 0001104659-26-035507 |
| ELVA | 40-F, 0001753926-25-001917 | API | 20-F, 0001193125-26-155920 |
| AERO | 20-F, 0001193125-26-197494 | CGEN | 20-F, 0001178913-26-000663 |
| INVZ | 20-F, 0001178913-26-000724 | INMD | 20-F, 0001178913-26-000377 |
| GDS | 20-F, 0001104659-26-051006 | SIMO | 20-F, 0001193125-26-197184 |
| TIGR | 20-F, 0001193125-26-174855 | NBIS | 20-F, 0001104659-26-052948 |
| LKFT | 20-F, 0001104659-26-035163 | GNS | 20-F, 0001493152-26-009371 |
| ZIM | 20-F, 0001178913-26-000784 | DNN | 40-F, 0001104659-26-036912 |
| EVGN | 20-F, 0001178913-26-001767 | DCX | 20-F, 0001493152-26-020595 |
| PHG | 20-F, 0001628280-26-009470 | | |

# Share-count provenance fixtures

Read by `backend/tests/share_provenance_cache.py` (for `tests/ingest/test_share_publication.py` and
`tests/platform_values/test_machine.py`), `tests/ingest/test_inline_xbrl.py` and `tests/ingest/test_cover_count_dates.py`.
Every file is cut from a cached copy of a SEC EDGAR document (the dev stack's EDGAR cache, read 2026-12-05). Nothing
in a kept part is edited, rounded or rescaled.

## Annual covers

`<TICKER>-40f-cover.txt` is the primary document's text after `converts.clean_filing_text`, from 300 characters before
the SEC cover instruction to 1,200 after it (the annual reader reads 900).

| Ticker | CIK | Accession | Document | Filed | What it pins |
|---|---|---|---|---|---|
| BTQ | 1821866 | 0001062993-26-001710 | form40f.htm | 2026-03-31 | no inline XBRL; "as of December 31, 2025: 140,400,930" |
| BMM | 1732379 | 0001554855-26-000717 | bmm40F-20251231.htm | 2026-04-24 | no inline XBRL; 80,867,521 "as of December 31, 2025" |
| AEC | 1519469 | 0001493152-26-014375 | form40-f.htm | 2026-03-31 | no inline XBRL; "As at December 31, 2025, 15,942,823" |
| DRUG | 1827401 | 0001437749-25-038729 | drug20250930_40f.htm | 2025-12-23 | a cover context its `ix:resources` does not define; 7,635,789 "as of September 30, 2025" |
| TAC | 1144800 | 0001144800-26-000015 | tac-20251231_d2.htm | 2026-02-27 | "At Dec. 31, 2025, 296,717,495" (a month's abbreviation) |

`SLMT-20f.htm` is SLMT's 20-F (CIK 1939965, 0001213900-26-057974, `ea0290046-20f_brerahold.htm`, filed 2026-05-15)
cut down: the document up to the table of contents; then its inline header (at the end of the document) holding only
`ix:references`, the two cover contexts (`c2`, `c3`, on `ifrs-full:ClassesOfShareCapitalAxis`) and the `shares` unit.
`ix:hidden` is dropped (it holds no cover fact). It pins the IFRS class axis and a class tagged at zero.

The acceptance times in `share_provenance_cache.py` are each filing's listed `acceptanceDateTime` from the company's
cached submissions JSON.

## 10-Q cover

`LEU-q3-10q-cover.txt` is LEU's Q3 10-Q (CIK 1065059, 0001628280-26-070557, `leu-20260930.htm`, filed 2026-11-05)
after `converts.clean_filing_text`, from the start through 400 characters after the first "PART I". It pins the
cover-text classes ("As of November 1, 2026, there were 19,899,250 shares of the registrant's Class A Common Stock
... and 719,200 shares of the registrant's Class B Common Stock").

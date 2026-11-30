# Share-count dates and freshness fixtures (steward W3)

Read by `backend/tests/ingest/test_cover_count_dates.py`, `test_visible_passage.py`, `test_share_age.py` and
`test_interim_6k.py`. Every file is cut from a cached copy of a SEC EDGAR document (the steward review's paced, cached
reader, 2026-11-30). Nothing in a kept part is edited, rounded or rescaled.

## `covers/`

`<TICKER>-20f-cover.txt` is the 20-F's text after `converts.clean_filing_text`, from 300 characters before the SEC
cover instruction to 1,200 after it (the annual reader reads 900). The SHMD copy was cached in its first 3 MiB, which
hold the cover.

| Ticker | Accession | Document | Filed | What it pins |
|---|---|---|---|---|
| SHMD | 0001104659-26-062643 | shmd-20251231x20f.htm | 2026-05-15 | a second sentence "As of the day of the filing of this annual report" (57,800,864) |
| BOSC | 0001213900-26-037333 | ea0283859-20f_bosbetter.htm | 2026-03-31 | two counts in one sentence, each before its own date (2025-12-31, 2026-03-15) |
| PRZO | 0001213900-26-034376 | ea0282637-20f_parazero.htm | 2026-03-26 | "as of December 31, 2025 and March 25, 2026: ... respectively" |
| SCAG | 0001213900-25-109190 | ea0264278-20f_scage.htm | 2025-11-12 | two sentences, 2025-06-30 and 2025-11-12 (companyfacts dates the June count November 12) |
| ATEYY | 0001193125-15-234186 | d838580d20f.htm | 2015-06-25 | an 11-year-old count (2015-03-31) |
| SGBAF | 0001193125-26-138166 | d33769d20f.htm | 2026-04-01 | "On 19 March 2026" (day, month, year) |
| XNDU | 0001213900-26-042080 | ea0285152-20f_xanadu.htm | 2026-04-09 | "1 common share" at 2025-12-31, the classes "As of April 2, 2026" |
| LAES | 0001104659-26-037706 | laes-20251231x20f.htm | 2026-03-31 | no date beside the counts |
| SRAD | 0001104659-26-035485 | srad-20251231x20f.htm | 2026-03-27 | no date beside the counts |
| GRFS | 0001104659-26-044901 | grfs-20251231x20f.htm | 2026-04-17 | no date beside the counts |
| TIGR | 0001193125-26-174855 | tigr-20251231.htm | 2026-04-24 | each row repeats one date |

`cf-ATEYY.json` is ATEYY's companyfacts (CIK 1158838), cut to the `dei` taxonomy.

`<TICKER>-10q.htm` is a 10-Q's inline-XBRL document cut down: the document up to `ix:header`; `ix:hidden` whole (the
hidden facts are what S12 is about); `ix:resources` holding only the contexts and units the kept facts cite; the page
from the end of `ix:header` to the first "PART I" after the cover's last `dei:EntityCommonStockSharesOutstanding` fact.

| Ticker | Accession | Document | Filed | What it pins |
|---|---|---|---|---|
| VPG | 0001437749-26-034772 | vpg20260805_10q.htm | not read | the hidden header lists the cover counts before the printed cover (S12) |
| JETMF | 0001193125-26-449445 | jetmf-20260930.htm | 2026-11-05 | tagged 2026-11-02, printed "as of November 3, 2026" (S10) |
| PIII | 0001832511-26-000046 | piii-20260930.htm | 2026-11-09 | tagged 2026-11-04, printed "As of November 3, 2026" (S10) |

## `interim/`

- `LAES-6k-ex99-1.htm`: Exhibit 99.1 (`ea030513901ex99-1.htm`) of LAES's half-year 6-K 0001213900-26-099476 (filed
  2026-09-14, period 2026-06-30), taken from the cached full submission (`0001213900-26-099476.txt`) without its SGML
  `<XBRL>` wrapper, then cut: the head through `<body>`; the three tables that hold the share counts (the balance
  sheet's "Issued and outstanding" lines, the share-capital table with the tagged per-class counts); the paragraphs on
  each class's rights (the F shares' "five times greater"); the hidden `dei:DocumentPeriodEndDate` and hidden
  share-count facts; only the contexts and units the kept facts cite.
- `LAES-6k-documents.txt`: the accession's SGML document list (each `<DOCUMENT>`'s TYPE, SEQUENCE and FILENAME), from
  the same full submission. EDGAR's `-index-headers.html` page lists the same blocks, HTML-escaped.
- `subs-LAES.json`, `subs-BOSC.json`, `subs-PRZO.json`: each company's submissions JSON (CIK 1951222, 1005516,
  1916241), cut to the 20-F, 40-F, 6-K and 6-K/A rows of `filings.recent` and the fields the reader uses.

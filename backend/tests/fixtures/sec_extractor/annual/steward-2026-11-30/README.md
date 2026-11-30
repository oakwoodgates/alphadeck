# Real annual covers with share-class terms (the steward review of 2026-11-30)

These back the annual tests in `backend/tests/ingest/test_class_economics.py`: each cover names two or more classes,
weighted by the filing's own words ([PLATFORM_VALUES](../../../../../../docs/PLATFORM_VALUES.md) "Which share classes
count"). Each file is the cleaned text (`ingest.edgar.converts.clean_filing_text`) of the cached primary document the
steward read, cut, every kept part verbatim:

- the cover: 60 characters before the form instruction through the extractor's cover segment
  (`ExtractorConfig.annual_cover_segment_chars`);
- every whole sentence the class-economics reader quotes, one per line.

`GLAS-40f-notes.txt` holds the quoted sentences of GLAS's 40-F financial-statements exhibit. Each cut gives the same
value and class flags as its full document.

| File | Company, filing | What it pins |
|---|---|---|
| `LAES-20f.txt` | SEALSQ, 20-F for 2025, accession 0001104659-26-037706 | Ordinary Shares and Class F Shares, each F "five times greater" in dividends: 199,024,129, `class-weighted` (the first class alone was offered) |
| `GRFS-20f.txt` | Grifols, 20-F for 2025, accession 0001104659-26-044901 | Class A and Class B share "pari passu": the issued sum 687,554,908 (its Class B is tagged as a preference member) |
| `XNDU-20f.txt` | Xanadu, 20-F, accession 0001213900-26-042080 | Class A multiple and Class B subordinate voting shares "have the same rights and privileges except" votes: 298,511,364 |
| `SGBAF-20f.txt` | SES S.A., 20-F for 2025, accession 0001193125-26-138166 | "Each B-share has 40% of the economic rights of an A-share": 445,749,120, `class-weighted` |
| `SRAD-20f.txt` | Sportradar, 20-F for 2025, accession 0001104659-26-035485 | ten Class B shares convert into one Class A: B at 0.1, `class-weighted` |
| `TIGR-20f.txt` | UP Fintech, 20-F for 2025, accession 0001193125-26-174855 | each Class B "is convertible into one Class A ordinary share": both at 1 |
| `GLAS-40f.txt`, `GLAS-40f-notes.txt` | Glass House, 40-F for 2025, accession 0001848731-26-000015 (primary and `glasf-20251231_d2.htm`) | the cover alone decides nothing; the exhibit's "not entitled to dividends and are not convertible" leaves the multiple voting shares out: 75,282,908 |
| `HSAI-20f.txt` | Hesai, 20-F for 2025, accession 0001104659-26-048025 | a printed total ("being the sum of") beside its Class A and Class B parts: 156,145,167, never 312,290,334 |
| `PRE-20f.txt` | Prenetics, 20-F for 2025, accession 0001628280-26-028623 | a printed total beside Class A, Class B and warrants: 16,874,089 |
| `FUFU-20f.txt` | BitFuFu, 20-F for 2025, accession 0001213900-26-048533 | a printed total beside Class A and Class B: 166,613,948 |

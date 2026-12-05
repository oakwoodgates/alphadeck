# Real 20-F fixtures: the cover checked against the statements (steward W2)

These back `backend/tests/ingest/test_cover_statements.py`. Each file is one real 20-F, read from the EDGAR cache
(`forms/<accession>/<document>`, copied by the orchestrator on 2026-11-30), cut down. XNDU's candidate is checked at
its period of report, 2025-12-31. Each cut was checked to give
the same result as its full document: cover classes, statement counts with their passages, outcome, net classes,
flags, offer, note, the cover segment and its wording hits, and the whole annual candidate
(`extract_annual_shares` with no companyfacts: value, flags, note, ADS ratio, every passage's kind, anchor and
excerpt).

| File | Company, 20-F for | Cache key | sha256 of the cached file (first 16) | What it pins |
|---|---|---|---|---|
| `GRFS-20f-shares.htm` | Grifols, 2025 | `forms/0001104659-26-044901/grfs-20251231x20f.htm` | `6d18e8e2abd7c505` | cover = issued per class; the equity note's outstanding counts offered: 680,575,312 |
| `BULL-20f-shares.htm` | Webull, 2025 | `forms/0001213900-26-041653/ea0283691-20f_webull.htm` | `bf971a140bd8aa17` | Class A cover = issued; the balance sheet's 439,591,704 offered: 523,450,709 with Class B |
| `TOYO-20f-shares.htm` | TOYO Co., 2025 | `forms/0001213900-26-037921/ea0283695-20f_toyo.htm` | `5e4aa7c1c3876e07` | "including 1,046,957 unvested restricted shares"; issued 37,758,997 = cover, 36,712,040 offered |
| `TIGR-20f-shares.htm` | UP Fintech, 2025 | `forms/0001193125-26-174855/tigr-20251231.htm` | `fae9b48046d562cc` | Class A cover 167,672,496 above a balance sheet whose issued and outstanding are equal: no value |
| `PRE-20f-shares.htm` | Prenetics, 2025 | `forms/0001628280-26-028623/pre-20251231.htm` | `2b30d9c63c6e2523` | the balance sheet tags last year's Class A count (11,403,872) at this year's date: never offered; the printed total beside its parts reads as three classes, which its own cover tag contradicts (`cover-tags-disagree`) |
| `XP-20f-shares.htm` | XP Inc., 2025 | `forms/0002070979-26-000182/xp-20251231.htm` | `24c2ff5a75858767` | the statements' "outstanding" tag is issued capital, above the net cover: no value |
| `TM-20f-shares.htm` | Toyota Motor, year to 2026-03-31 | `forms/0001193125-26-264811/d101983d20f.htm` | `e81629c19e404f9b` | a statement in thousands 547,974 shares from the cover: disagrees at printed precision |
| `VIK-20f-shares.htm` | Viking Holdings, 2025 | `forms/0001745201-26-000007/vik-20251231.htm` | `6db6bf1c337ad337` | statements in thousands that equal the cover at that precision: confirmed |
| `ZEPP-20f-shares.htm` | Zepp Health, 2025 | `forms/0001104659-26-048127/zepp-20251231x20f.htm` | `4c2cc280c4f10a3e` | "excluding ... treasury" on the cover: the net form, no wording flag; confirmed |
| `SRAD-20f-shares.htm` | Sportradar, 2025 | `forms/0001104659-26-035485/srad-20251231x20f.htm` | `93a3a614e5586c0a` | "inclusive of Class A and Class B shares held in treasury": flagged although the tags agree |
| `ASND-20f-shares.htm` | Ascendis Pharma, 2025 | `forms/0001193125-26-046590/asnd-20251231.htm` | `b228a473b014b1da` | "held by the registrant and its consolidated subsidiaries"; its 597,096 tagged outstanding is never paired with the cover |
| `LZM-20f-shares.htm` | Lifezone Metals, 2025 | `forms/0001958217-26-000009/lzm-20251231.htm` | `223e61b72bc5a61a` | "includes 1,725,000 ordinary shares issued and held in escrow" |
| `FUTU-20f-shares.htm` | Futu Holdings, 2025 | `forms/0001104659-26-043451/futu-20251231x20f.htm` | `e8c18f21ce1fb46d` | a net cover ("excluding treasury shares") against a balance sheet that tags issued as outstanding: a real gap, no value |
| `VNET-20f-shares.htm` | VNET Group, 2025 | `forms/0001104659-26-044361/vnet-20251231x20f.htm` | `6ecb0a47d133c5dd` | Class C tagged only in the hidden header: no passage, no figure |
| `DCX-20f-shares.htm` | Digital Currency X, 2025 | `forms/0001493152-26-020595/form20-f.htm` | `eddf2c54d185ac42` | a cover naming only Class A pairs with Class A (19,560,821 offered); the 1,334 Class B it omits is flagged |
| `WSHP-20f-shares.htm` | WeShop, 2025 | `forms/0002048271-26-000015/wshp-20251231.htm` | `454b77180b863349` | a trust-held Class B weighted 0 is not compared; Class A agrees |
| `XNDU-20f-shares.htm` | Xanadu Quantum, 2025 (shell report) | `forms/0001213900-26-042080/ea0285152-20f_xanadu.htm` | `e2d2e526e0cdca00` | cover classes tagged at 2026-04-02: the statements are read at that date, never the shell's year end |
| `FUFU-20f-shares.htm` | BitFuFu, 2025 | `forms/0001213900-26-048533/ea0286816-20f_bitfufu.htm` | `66442a4ccb5070a8` | W1's printed total beside its parts, confirmed by the statements' total |
| `ETOR-20f-shares.htm` | eToro, 2025 | `forms/0001213900-26-022034/ea0278371-20f_etoro.htm` | `7365c8dbffa6c939` | no statement outstanding count: the cover offered, unconfirmed |
| `AGMH-20f-shares.htm` | AGM Group, 2025 | `forms/0001185185-26-003323/agmh20f123125.htm` | `361ac67d7a9c94e2` | Class B weighted 0 by its Item 10 words ("shall not (a) receive the right to any dividend"): Class A alone, 2,547,191; the statements' Class B is not `statement-class-not-on-cover` (cut 2026-12-05 from the dev stack's cache; its inline header, at the end of the document, moved before the body) |

`cf-TOYO.json` is `companyfacts/CIK0001985273.json` from the same cache (sha256 first 16 in its `_fixture` key), cut
to the share-count concepts with every kept row verbatim: its `us-gaap:CommonStockSharesOutstanding` row from the
20-F's own accession (36,712,040) pins the companyfacts fallback, which confirms or contradicts and is never offered.

## How they were cut

- The period end is the latest instant of the document's `dei:EntityCommonStockSharesOutstanding` facts.
- Kept: every `xbrli:context` a kept fact cites; a raw window around each cover-count, outstanding-count and
  issued-count fact at the period end (25,000 characters before, 15,000 after); and a raw window around the cover
  instruction ("Indicate the number of outstanding shares", 4,000 before, 14,000 after); and 4,000 characters on
  each side of every place the full document prints a sentence the candidate cites outside the statements (the class
  terms W1 weighs by, the ADS ratio). Windows snap to tag boundaries, overlapping ones merge, and they are joined by
  `[… trimmed …]`.
- Plain HTML tags lose their attributes and runs of whitespace collapse; `ix:` and `xbrli:` tags are kept whole, and
  script and style blocks are dropped. The cleaned text the reader sees is unchanged by this.
- The cut script and its check output were kept in the build session's scratch directory (`cut_fixtures.py`,
  `cut_check.txt`); all 13 cuts reported the same result as the full document.

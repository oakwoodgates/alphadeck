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
| `XP-20f-shares.htm` | XP Inc., 2025 | `forms/0002070979-26-000182/xp-20251231.htm` | `24c2ff5a75858767` | the statements' "outstanding" tag is issued capital; the cover is it less the tagged treasury shares (88,650 A, 1,056,308 B) exactly: a tie-out, unconfirmed |
| `TM-20f-shares.htm` | Toyota Motor, year to 2026-03-31 | `forms/0001193125-26-264811/d101983d20f.htm` | `e81629c19e404f9b` | a statement in thousands 547,974 shares from the cover: disagrees at printed precision |
| `VIK-20f-shares.htm` | Viking Holdings, 2025 | `forms/0001745201-26-000007/vik-20251231.htm` | `6db6bf1c337ad337` | statements in thousands that equal the cover at that precision: confirmed |
| `ZEPP-20f-shares.htm` | Zepp Health, 2025 | `forms/0001104659-26-048127/zepp-20251231x20f.htm` | `4c2cc280c4f10a3e` | "excluding ... treasury" on the cover: the net form, no wording flag; confirmed |
| `SRAD-20f-shares.htm` | Sportradar, 2025 | `forms/0001104659-26-035485/srad-20251231x20f.htm` | `93a3a614e5586c0a` | "inclusive of Class A and Class B shares held in treasury": flagged although the tags agree |
| `ASND-20f-shares.htm` | Ascendis Pharma, 2025 | `forms/0001193125-26-046590/asnd-20251231.htm` | `b228a473b014b1da` | "held by the registrant and its consolidated subsidiaries"; its 597,096 tagged outstanding is never paired with the cover |
| `LZM-20f-shares.htm` | Lifezone Metals, 2025 | `forms/0001958217-26-000009/lzm-20251231.htm` | `223e61b72bc5a61a` | "includes 1,725,000 ordinary shares issued and held in escrow" |
| `FUTU-20f-shares.htm` | Futu Holdings, 2025 | `forms/0001104659-26-043451/futu-20251231x20f.htm` | `e8c18f21ce1fb46d` | a net cover ("excluding treasury shares") against a balance sheet that tags issued as outstanding; 910,287,362 less the tagged 144,498,392 treasury is the cover exactly: a tie-out, unconfirmed |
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

## Own-held shares (S38, S42, S43; added 2026-12-05)

Read from the dev stack's EDGAR cache (ASX from the host cache), read-only, cut the same way, with a raw window also
kept around each own-held share count (treasury, subsidiaries, trusts) and each equity-statement share count at the
cover's date. Every cut gives the same statements check as its full document (outcome, flags, offer, note, every
passage); PHG, ELVR, MOLN, MATH, STVN and MNSO also the same whole annual candidate. The other new cuts keep no ADS or
class-terms windows, so they are read at the statements check only.

| File | Company, report for | Cache key | sha256 of the cached file (first 16) | What it pins |
|---|---|---|---|---|
| `PHG-20f-shares.htm` | Philips, 2025 | `forms/0001628280-26-009470/phg-20251231.htm` | `19c081dd1e70f617` | sole class member outstanding 951,288,934; issued only on the equity statement, the gap tagged as 11,631,198 held: reconciled |
| `ELVR-20f-shares.htm` | Elevra Lithium, year to 2026-06-30 | `forms/0001140361-26-041590/ef20075177_20f.htm` | `bcb23e74e933fb93` | sole class member outstanding 193,020,849, issued 194,016,029 = cover: reconciled |
| `ELVR25-20f-shares.htm` | Elevra Lithium, year to 2025-06-30 | `forms/0001140361-25-040022/ef20057501_20f.htm` | `33c58c18dd90f561` | cover 11,543,296,014 = the sole class member's outstanding tag, 250,000,000 treasury tagged on the same member and no issued count (its table: 11,293,296,014 public + 250,000,000 treasury): `own-shares-held`, never `statements-agree` (cut 2026-12-05 from the dev stack's cache; contexts trimmed to the ones the kept facts cite, hidden facts dropped; same statements check and whole annual candidate as the full document) |
| `MOLN-20f-shares.htm` | Molecular Partners, 2025 | `forms/0001745114-26-000009/moln-20251231.htm` | `a81fa41b054a11d5` | an undimensioned outstanding tag that is the issued count, 2,962,973 treasury beside it: `own-shares-held`, no `statements-agree` |
| `RDY-20f-shares.htm` | Dr. Reddy's, year to 2026-03-31 | `forms/0001575872-26-000381/rdy0899_20f.htm` | `07e61ebeea0db12b` | the opening-of-year 832,003,105 tagged at the year end; the equity issued count alone explains nothing: `statements-disagree` |
| `MATH-20f-shares.htm` | Metalpha, year to 2026-03-31 | `forms/0001213900-26-086126/ea0299197-20f_metalpha.htm` | `b48d11184184fc73` | 454,283 "treasury shares" is money (and a negative share count): never read |
| `ASX-20f-shares.htm` | ASE Technology, 2025 | `forms/0001193125-26-135585/d50802d20f.htm` | `9854fe9194f5e94c` | `AmericanDepositorySharesMember` set aside; issued 4,447,977,000 and held 72,941,000 quoted, the cover equals neither |
| `STVN-20f-shares.htm` | Stevanato, 2025 | `forms/0001193125-26-091540/stvn-20251231.htm` | `208064c03f829b4d` | `stvn:NumberOfTreasuryShares` 29,838,842 beside an issued-and-fully-paid cover |
| `BTI-20f-shares.htm` | British American Tobacco, 2025 | `forms/0001303523-26-000017/bti-20251231.htm` | `220a5035e7101c0c` | `bti:` treasury 132,988,352 and trust 6,132,171 beside an allotted cover |
| `GSK-20f-shares.htm` | GSK, 2025 | `forms/0001131399-26-000004/gsk-20251231.htm` | `43facbbe9773e534` | the equity statement's treasury column 240,019,489 beside an issued cover |
| `MNSO-20f-shares.htm` | MINISO, 2025 | `forms/0001104659-26-048172/mnso-20251231x20f.htm` | `cd2bc056eb68ed15` | issued 1,237,564,177 = cover, 18,428,520 treasury on the equity statement |
| `HCM-20f-shares.htm` | HUTCHMED, 2025 | `forms/0001104659-26-023822/hcm-20251231x20f.htm` | `ea891f2db885c026` | outstanding on the equity statement only; trustee shares untagged: unconfirmed |
| `NVO-20f-shares.htm` | Novo Nordisk, 2025 | `forms/0000353278-26-000012/nvo-20251231.htm` | `f304fb160847ccf1` | no statement share count: unconfirmed |
| `TECK-20f-shares.htm` | Teck Resources, 2025 (40-F) | `forms/0000886986-26-000004/teck-20251231.htm` | `f16f1b5651475d60` | no statement count in the document: companyfacts decides |
| `cf-TECK.json` | Teck Resources | `companyfacts/CIK0000886986.json` | `444a52a39cf8fcbf` | its `NumberOfSharesOutstanding` row 488,500,000 matches the cover 488,476,203 only as rounded |
| `HLN-20f-cover.txt` | Haleon, 2025 | `forms/0001104659-26-027443/hln-20251231x20f.htm` | `4a599198b671568a` | the cleaned cover text: "8,952,353,648 ordinary shares ... as of 13 March, 2026" (the audit's `cover_prints`) |

TIGR, ASND, TM, FUTU and XP gained the own-held windows of their full documents (appended after a `[… trimmed …]`
marker, their contexts with them), so that they still give the full document's result; each still gives the same
whole annual candidate too.

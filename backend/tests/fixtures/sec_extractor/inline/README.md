# Inline-XBRL share-count fixtures (cut-down real 10-Q documents)

Read by `backend/tests/ingest/test_inline_xbrl.py`, `test_extract_inline_shares.py` (the first eleven, the
automatic-cover dial off), `test_extract_auto_cases.py` (the dial at its 2% default) and `test_class_economics.py`
(the SPIR to ARXS and ANIP to VPG rows through `extract_facts` with no companyfacts, FHI through the live wrapper;
each filing date from the company's cached submissions index). Each
`<TICKER>-10q.htm` is the cited primary document of a share-count candidate that waited for the steward on
2026-11-25, read from SEC EDGAR through the steward review's paced, cached reader and cut down. Nothing in a kept
part is edited, rounded or rescaled:

- the document head up to `ix:header` (the `html` root with its namespace declarations);
- `ix:resources` holding only the `xbrli:context` and `xbrli:unit` elements the kept facts cite (no `ix:hidden`);
- the cover page, from the end of `ix:header` through the block holding the last
  `dei:EntityCommonStockSharesOutstanding` fact and on until 300 characters of text follow it (the located cover
  passage's tail);
- every table row holding a `us-gaap:WeightedAverageNumberOfSharesOutstandingBasic` fact (the EPS share base),
  appended in document order;
- the share-class wording (added 2026-11-30, appended before `</body>`, the contexts and units they cite added to
  `ix:resources`): the block element (`p`, `div` or table row) of every sentence the class-economics reader quotes
  from the full document, and, where the per-class basic EPS is the weight-1 evidence, every table row holding an
  `us-gaap:EarningsPerShareBasic` fact of the EPS base's period. Each cut gives the same share-count candidate (tier,
  value, date, flags) as its full document on the class-economics code. The SPIR to ARXS rows are cut from the
  cached documents the same way.

`<TICKER>-cf.json` is the company's real companyfacts (data.sec.gov, read 2026-11-25/26), cut to the `dei` taxonomy.
Each reproduces the waiting candidate's tier, value, date and flags on the code before the inline reader, and the
cut-down document gives the same share-count candidate as the full one on the code before and after it (the located
passage of the old reader excepted: its first anchor hit sits in the notes the cut drops).

| Ticker | Accession | Filed | Period | What it pins |
|---|---|---|---|---|
| GOOGL | 0001652044-26-000084 | 2026-10-29 | 2026-09-30 | three classes in millions (`scale="6"`, "5,888 million"), as of 2026-10-21; per-class EPS facts under another class-C member name |
| HOOD | 0001783879-26-000167 | 2026-10-28 | 2026-09-30 | "were N and M": two classes after the class names |
| GEMI | 0002055592-26-000074 | 2026-11-13 | 2026-09-30 | "N and M shares of Class A and Class B, respectively" |
| META | 0001628280-26-066773 | 2026-10-22 | 2026-09-30 | a cover table |
| DELL | 0001571996-26-000046 | 2026-09-08 | 2026-07-31 | dated by the cover, 2026-09-01, not the period end; the classes "share equally in dividends": applied |
| CEG | 0001868275-26-000119 | 2026-11-09 | 2026-09-30 | one undimensioned count newer than companyfacts (whose newest row is the Q2 cover's) |
| EXC | 0001109357-26-000095 | 2026-10-30 | 2026-09-30 | a combined filing: the parent's undimensioned count, never a `dei:LegalEntityAxis` member |
| ENHA | 0001628280-26-073927 | 2026-11-13 | 2026-09-30 | Class B "does not participate in the economic rights": Class A alone, 13.8M against a base of 13.4M |
| GLXY | 0001859392-26-000112 | 2026-11-09 | 2026-09-30 | Up-C Class B "voting interests but not economic interests": Class A alone, against a base of 193.3M |
| ZLAB | 0001628280-26-070521 | 2026-11-05 | 2026-09-30 | an ADR line (`dei:AdrMember`, ordinary shares held as ADSs) beside the ordinary count: not summed |
| KNSA | 0001104659-26-119186 | 2026-10-27 | 2026-09-30 | a total (`us-gaap:CommonStockMember`) beside its four class parts: not added again |
| COIN | 0001679788-26-000122 | 2026-10-29 | 2026-09-30 | no companyfacts cover row; Class A + Class B within 0.4% of the EPS share base: applied |
| AMRC | 0001628280-26-072337 | 2026-11-09 | 2026-09-30 | no companyfacts cover row; the 10-Q states no class's economics: no value from it alone; with `AMRC-10k-classes.htm` applied |
| HIMS | 0001773751-26-000246 | 2026-11-09 | 2026-09-30 | Class A + Class V within 0.3% of the base: applied |
| CRWV | 0001769628-26-000465 | 2026-11-12 | 2026-09-30 | a cover 0.5% below the base: applied |
| DKNG | 0001883685-26-000041 | 2026-11-06 | 2026-09-30 | no sentence states a class's economics: no value (the base, 496.9M, is near Class A) |
| MSTR | 0001050446-26-000060 | 2026-11-02 | 2026-09-30 | a cover 5.5% above its per-class EPS facts (issuance after the period): stays FLAG |
| TEM | 0001193125-26-442624 | 2026-11-02 | 2026-09-30 | an EPS share base tagged unscaled (181,311): `eps-base-unscaled` |
| S | 0001583708-26-000055 | 2026-08-28 | 2026-07-31 | a cover 1.91% above the base: applied |
| REGN | 0000872589-26-000034 | 2026-10-30 | 2026-09-30 | `us-gaap:CommonStockMember` beside Class A (a total or a class, untold); no sentence states a class's economics: no value |
| SPIR | 0001628280-26-072823 | 2026-11-10 | 2026-09-30 | "Class B common stock has no economic rights": Class A alone, confirmed by the base: applied |
| STDN | 0001628280-26-073090 | 2026-11-12 | 2026-09-30 | Class A and B "share equally"; an IPO quarter's base: `eps-base-disagrees`, no class claimed outside |
| RSI | 0001793659-26-000053 | 2026-10-29 | 2026-09-30 | Class V outside earnings, but Class A and Class V are each within 2% of the base: `class-weight-unconfirmed` |
| GTBIF | 0001193125-26-447252 | 2026-11-04 | 2026-09-30 | multiple and super voting shares "exchangeable for 100 Subordinate Voting Shares": x100, `class-weighted` |
| TRLV | 0001754195-26-000089 | 2026-11-05 | 2026-09-30 | Class B "convertible to Class A shares on a 100:1 basis" (the cover): `class-weighted` |
| CHTR | 0001091667-26-000073 | 2026-11-06 | 2026-09-30 | Class A, B and C "identical except" voting: the single B and C shares count; the base is 2.13% away |
| FTRA | 0001213900-26-115647 | 2026-11-04 | 2026-09-30 | a SPAC's per-class EPS facts listed twice: counted once; equal per-class basic EPS: applied |
| SAAQ | 0001213900-26-119711 | 2026-11-13 | 2026-09-30 | the founder shares, "except as described below, are identical" to Class A, with economic exceptions: not read, no value (applied before 2026-12-05) |
| IPFX | 0001213900-26-119683 | 2026-11-13 | 2026-09-30 | a sentence on "Class B-1 common stock of New Quantum Space" (the combined company) never weights the SPAC's own Class B (block appended from the full document); no value |
| ARXS | 0001193125-26-437000 | 2026-10-29 | 2026-09-30 | a single convertible share entitled to dividends "on an as-converted basis": never a token; no value |
| ANIP | 0001023024-26-000078 | 2026-11-05 | 2026-09-30 | class C special stock "not entitled to receive dividends or to participate in the distribution of the Company's assets upon liquidation": x0 |
| ARES | 0001628280-26-071628 | 2026-11-06 | 2026-09-30 | "Class B ... and Class C common stock are non-economic": both x0; the cover's "Series B ... preferred stock" is no class |
| BCCQ | 0001213900-26-119130 | 2026-11-13 | 2026-09-30 | "except as described below, are identical" not read; the equal per-class basic EPS weighs the classes (EPS rows kept) |
| GPUS | 0001214659-26-014565 | 2026-11-18 | 2026-09-30 | the classes at 1 only by a one-for-one conversion: `class-weighted` |
| VPG | 0001437749-26-034772 | 2026-11-04 | 2026-10-03 | an EPS share base printed in thousands (13,320) beside 13,320,430: named as a scale; no value |
| FHI | 0001056288-26-000030 | 2026-10-30 | 2026-09-30 | the 10-Q states no class's economics; with `FHI-10k-classes.htm` both classes at 1 |

`AMRC-10k-classes.htm` is AMRC's 10-K (0001628280-26-013574, filed 2026-03-03) cut to the block elements of the two
sentences the class-economics reader quotes from it, verbatim, inside a bare `html` and `body`: the 10-K read as a
second source of class terms (`test_class_economics.py`). With the cut, the 10-Q gives the same candidate as with
the full 10-K.

The last six rows (the wording review of 2026-12-05) are cut from the dev stack's cached documents the same way; each
cut gives the same candidate as its full document on the code before and after that review. `FHI-10k-classes.htm` is
FHI's 10-K (0001056288-26-000007, filed 2026-02-27) cut like AMRC's: the block element of its "equal rights to
dividends and distributions" sentence.

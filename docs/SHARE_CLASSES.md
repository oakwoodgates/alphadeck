# Which share classes count

A company's share count is the classes that share in the listed company's earnings: the count behind market cap
and float. The machine applies this rule when it reads a multi-class cover; the steward enters the count when the
filing's words leave a class undecided; a plain user sees the result as the share count on any company. Read this
before you change how a class is weighted, `ingest/edgar/class_economics.py` or its flags. Where the count is stored
and who writes it: [PLATFORM_VALUES](PLATFORM_VALUES.md). How the cover is read: [EXTRACTOR](EXTRACTOR.md) "Shares on the periodic path".

## Code

| Piece | Module |
|---|---|
| The weighing, the wording it reads, how a statement finds its class | `ingest/edgar/class_economics.py` (module docstring) |
| Its callers: the periodic and annual cover readers | `ingest/edgar/extract.py`, `ingest/edgar/annual_shares.py` |
| The flags | `ingest/edgar/extract.py` (`CLASS_ECONOMICS_UNREAD` and beside it) |
| Tests | `tests/ingest/test_class_economics.py` |

## How it works

| A class | Counts |
|---|---|
| shares earnings equally with the others (identical dividend and liquidation rights, "share equally", "pari passu") | at 1 |
| voting only, or Up-C voting stock paired with partnership units ("no economic rights", "not participating securities") | never |
| a stated fraction of the economics (a B-share with 40% of an A-share's) | at that fraction |
| convertible at a ratio (a multiple voting share exchangeable for 100 subordinate voting shares) | as converted |
| a token class (at most `ExtractorConfig.token_class_max_shares` and under `token_class_max_fraction` of the total) whose economics the filing does not state | left out and named in the note |

- **The evidence is the filing's own words**: the EPS note, the share-capital note, the cover. The company's own
  per-class basic EPS counts as evidence of equal weights when every class has its own figure, equal as reported.
  **The equal guard is deliberately broad and fails closed.** Any negation word (not, n't, no, never, nor, neither,
  without, cannot, no longer) or carve-out word (until, unless, upon, when, provided, only, solely, after,
  following, except, save for, subject to, other than, so long as, in excess of) anywhere in an equal-looking
  sentence leaves the classes it names undecided, whatever another sentence says, even when the word governs
  something else. Why: an equal reading lets the machine sum the classes, and three rounds of narrowing each
  reopened a way for a negated sentence to read equal. The only exemptions are four whole phrases, each from a real
  filing and pinned by a test: an EPS table heading "(Amounts in thousands, except for share and per share
  amounts)", and TEM's "upon any liquidation, dissolution, or winding-up,", "remaining after the payment of any
  liabilities" and "unless a different treatment is approved by the affirmative vote of the holders of a majority
  of the outstanding shares of such affected class". An exception is set aside only when, read to the sentence's
  end, it names voting and no economic word (dividend, distribution, liquidation, earnings, redemption, assets and
  the like) and no other negation or carve-out word: "identical, except with respect to voting" keeps the classes
  equal. The held-back sentence is still quoted on each class.
  A 10-Q that leaves a class undecided is read beside the company's newest 10-K, which usually states the class
  rights a 10-Q does not repeat: one more document (cache-first, kept forever), only then; a weight from it quotes the
  10-K's sentence at the 10-K's link, and the note names its accession (`extract_for_security`).
- **A class the words do not decide gets no weight, and the candidate no value.** The note lists each class, its count
  and the raw sum, marked not offered; the steward enters the count with Fix. Why: a value marked correct that is
  wrong is the worst outcome, and a default weight of 1 was how voting-only stock got summed.
- **AUTO needs two readings to agree**: every class weighted 0 or 1 by the words, the weighted count within
  `cover_eps_tolerance` of the company's own EPS share base, and that base telling the weighting apart from every
  other choice of whole classes. A fraction or any conversion always waits for the steward. A zero that rests on a
  denial of dividends or liquidation rights alone is offered with its sentence, never applied by the machine; only a
  statement that the class has no economic rights applies, and a carve-out anywhere in the denial's sentence leaves
  the class undecided.
- **The flags**, beside `dual-class` or `multi-value-cover`: `class-economics-unread` (a class no sentence decides) and
  `class-economics-conflict` (two readings disagree), both with no value; `class-weighted` (a fraction or ratio
  applied); `class-zero-by-denial` (a class weighted 0 only because a sentence denies it dividends or
  liquidation rights: offered with the sentence quoted, never applied by the machine).
- **A class tagged at zero is dropped** from an inline cover, on either class axis (`inline_xbrl.read_cover`: the
  us-gaap `StatementClassOfStockAxis` or IFRS's `ClassesOfShareCapitalAxis`; SLMT's 0 Class A beside its Class B).

## Contracts

- A candidate with no value cannot be approved: the approve route refuses it (`no_value`,
  `tests/app/test_admin_platform_values_api.py`), the Admin page shows no Approve button, and the agent view carries
  `no_value_offered` (`agent_tools/views/admin/shared_facts.py`).
- The weighing reads only the filing's words and its EPS share base, never a model's reading (invariant 3).

## Who can do what

| Route, control or CLI | Who | Enforced by |
|---|---|---|
| The weighing during extraction | the machine | background extraction ([PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md)) |
| Fix, to enter a count the words leave undecided | the steward | `require_super_admin` ([PLATFORM_VALUES](PLATFORM_VALUES.md) "The steward") |

## Settings

| Knob | Owner | Passed by compose? |
|---|---|---|
| `token_class_max_shares`, `token_class_max_fraction`, `cover_eps_tolerance` | `ExtractorConfig` (`domain/config.py`) | no, a code default |

## Known limits

- The equal guard is broad on purpose, so ordinary dividend and liquidation boilerplate ("when and if declared",
  "upon liquidation", "after payment of liabilities", "subject to the preferential rights") leaves real equal
  classes undecided, and the steward enters the count. A sentence window that runs on from a cover check box ("Yes
  ☐ No ☒"), a contents header ("Page No.") or a table heading ("The following tables summarize") does the same.
  Over the 237 equal-rights sentences in the dev cache's annual reports, about 35 real equal stock-class sentences
  now read undecided. Two 10-Q covers the machine applied before (META, HOOD) now wait for the steward.
- Two classes with only a comma between them before a zero statement ("Unlike the Class A ..., the Class B ... has
  no economic rights") are not read: the steward enters the count.

- Exchangeable partnership units tagged on an inline cover (an Up-C) are set aside, never added, even when they
  share distributions one for one.

## Related

[PLATFORM_VALUES](PLATFORM_VALUES.md), [EXTRACTOR](EXTRACTOR.md), [PLATFORM_EXTRACTION](PLATFORM_EXTRACTION.md),
[ADMIN_FACTS](ADMIN_FACTS.md).

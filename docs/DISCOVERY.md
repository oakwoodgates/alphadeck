# Discovery

The shared layer under Build Studio's discovery: the term tiers, the EDGAR full-text enumerator keyed by CIK, the
canonical primary, the tail-sweep, the run report and issue log, the run log file, `surfaced_terms` and identity
enrichment. Build Studio's multi-net pipeline, its Inbox and its saved runs are [BUILD_STUDIO](BUILD_STUDIO.md). A
steward's run also stores each company's identity on the shared master; the nightly never runs discovery or identity
enrichment. Read this before you change the term tiers, the enumerator, the caps, the tail-sweep, the run log or
identity enrichment. The card rules are [WORKBENCH](WORKBENCH.md); the recall rules are
[invariant 9](INVARIANTS.md#9-recall-is-sacred).

## Code

| Piece | Module |
|---|---|
| Term store (`thesis_term`, kept in step with `thesis.term_set`) | `backend/repositories/term_repo.py` (`replace_terms`) |
| Tier guard for model-proposed terms | `backend/workbench/term_set.py` (`assign_tier`) |
| EFTS enumerator and its failure types | `backend/ingest/edgar/fulltext.py` (`discover`, `DiscoveryDegraded`) |
| Build Studio's pipeline | `backend/workbench/discovery_v2.py` (`run_multinet_discovery`) |
| Tail-sweep; its cache and guard | `backend/llm/chain_decomposition.py` (`research_tail_sweep`); `backend/workbench/research_runner.py` |
| Run report issues | `backend/workbench/discovery_issues.py` |
| Run log; saved runs | `backend/workbench/draft_run_log.py`, `run_loader.py` |
| Identity | `backend/ingest/edgar/submissions.py` (`parse_identity`), `backend/workbench/enrichment.py`, `securities/master.enrich` |
| Canonical primary | `backend/securities/sec_tickers.py`, `master.ids_for_ciks`, `master.canonicalize_ids` |

## How it works

### Why EDGAR, not model recall

A model asked to name companies from memory returned a different basket on each run, drifted off thesis, and named
renamed companies under dead identities. EDGAR full-text search returns the same CIKs every run, for free, and a CIK
survives renames and trade names. So the deterministic layer owns completeness, and a model only proposes terms,
sweeps for the foreign tail and writes why a name fits. There is no fallback to model recall: a discovery that
cannot enumerate the universe fails.

### The term set

| Tier | Source | What a hit does |
|---|---|---|
| SIGNAL | the user's own terms | a strong match on its own |
| BROAD | model proposals the guard kept | corroborates only |

- `assign_tier` never returns SIGNAL for a model proposal: it keeps it as BROAD or drops it as generic or a short
  collision token. Why: a live run once placed hundreds of junk names because the model put collision terms in
  SIGNAL; taking the tier off the model made the strong set the same on every run.
- `term_repo.replace_terms` is the one writer of a card's terms. It writes `thesis_term` and keeps `thesis.term_set`
  in step through `thesis_repo.set_term_set`; `upsert` never names `term_set`, so a basket write cannot blank it
  (`tests/repositories/test_thesis_repo.py::test_upsert_cannot_blank_a_persisted_term_set`). The radars, dashboards
  and the Gardener read `thesis.term_set`.
- Seed quality is a person's judgment, never a code filter. Demoting a widely cited seed to cut junk would have moved
  eleven real answer-key companies out of the strong set; the matched-term tags make the junk easy to cut.

### Enumeration (EFTS)

- `discover` queries EFTS per term and unions the distinct CIKs, each tagged with the terms that hit it. Pages fan
  out over a thread pool, but every fetch goes through the one shared `EdgarClient` and its rate limiter
  ([DATA_SOURCES](DATA_SOURCES.md) "EDGAR etiquette"), and the merge equals the sequential walk.
- Caps are per tier: SIGNAL terms enumerate deep (`discovery_hit_cap`), BROAD terms shallow
  (`discovery_broad_hit_cap`), and a term in both tiers enumerates deep. Why: a BROAD hit only corroborates and its
  deep pages are mostly unrelated filers, while a SIGNAL hit is a strong match, so a real company deep under a seed
  must not be cut. A term that reaches its cap lands in `capped_terms`. The caps are backstops; a normal run should
  not reach them.
- A failed page gets one more pass after the fan-out, through the same client; a recovered page 0 also fetches its
  deep pages. If the failed fraction still exceeds `discovery_degraded_ratio`, `discover` raises `DiscoveryDegraded`
  with the counts; below it, the gap rides the report's coverage.
- An error body is a failed page, never an empty one. EFTS sometimes answers success with an error body; every page
  is validated and a bad one raises `EftsErrorBody`, takes the retry, and lands in `failed_terms` if still bad.
  A page that states more hits than its offset and lists none is a failed page like any other: retried once, then named
  in `failed_terms` and counted toward the degraded ratio.
  `empty_terms` means a valid page 0 with zero hits, and the client never caches a bad body
  (`tests/ingest/test_fulltext.py::test_an_error_body_on_page0_is_RETRIED_and_recovered_never_reported_empty`).

### The canonical primary

A CIK resolves only to an exact master row (`master.ids_for_ciks`); a CIK with no row is dropped and counted on the
run report, never guessed. A CIK with several master rows (share classes, an ADR beside a foreign ordinary,
warrants) resolves to its `is_primary` row, ranked by instrument class, exchange, foreign-ordinary demotion, then SEC
file order. Why not SEC's first row: checked against every multi-row CIK, it picked OTC lines and warrants over the
listed share (`tests/securities/test_canonical_primary.py`). `pipeline.repoint_canonical` moves an older member on a
non-primary sibling to the primary.

### The tail-sweep

`research_tail_sweep`, a web-search model pass, gets the found list and is asked for what is missing: foreign, ADR
and newly listed names with no US filing. It is framed as a directed sweep, never a bare exclusion (which makes the
model re-list the core). It fails open and only adds context; its outcome is named on the report, so a lost or
cut-off sweep never reads as "no foreign names exist": `ran`; `truncated` (cut off at the token limit: the text
that arrived is used, never cached, and shown loud); `failed`; `busy` (another discovery for the card held the
sweep, shown loud); `skipped` (no key, or not asked for; quiet). Build Studio's parser of its lines is described in
[BUILD_STUDIO](BUILD_STUDIO.md) "Multi-net discovery and grounding". The client runs with `max_retries=0`;
`run_research` caches the result by thesis and narrative for `llm_research_cache_ttl_s` (zero: always fresh).

### The run report

A run with any gap is one event in the steward's issue log when its final state is stored
(`workbench/discovery_issues.py`, area `discovery`): failed search pages, capped terms, a tail-sweep cut off, failed
or busy, unread sweep lines, a failed net, an attached ETF not read, read from what may be an older
filing or whose ticker lookup failed, company details
not read, not stored or not looked up, names past the grounding limit, and a corpus hit or fund holding left out for having no id or no name. A name
left out for having no master row is not a gap of the run: it rides the run report
([BUILD_STUDIO](BUILD_STUDIO.md) "Multi-net discovery and grounding") and Admin's Skipped filings card. The job
writes those companies once, to one file per run under `data/discovery_skips/`, with no card, user or term; a write
that fails is a gap. A run that failed on too many pages
(`DiscoveryDegraded`) is its own kind. The event names the user's id, the run kind and the counts; never the card, a
term, a seed or a company. A clean run reports nothing.

### The run log

- Each completed Build Studio discovery writes one JSON file under `data/draft_runs/<thesis_id>/`
  (`write_build_discovery_run_log`): the terms as used, the dials (both caps, `dials.llm` with each seam's provider,
  model and prompt SHA-256 from `llm/provenance.py`, or `null` when they could not be worked out), the report and
  every row the run found. A failed write never fails the run: the run report says it was not saved, and it is a
  gap in the issue log. The files live on the `appdata:/data` volume. Why: once the Inbox is cut, what a run surfaced
  and under which dials is otherwise gone; the recall re-score reads this file.
- Files written by the retired Workbench draft stay on disk. Build Studio lists them as `v1` runs and can load one
  into the Inbox, but never serves one in full ([BUILD_STUDIO](BUILD_STUDIO.md) "Run history and loading past runs").

### `surfaced_terms`

`basket_member.surfaced_terms` freezes the matched terms that surfaced a company when it enters the basket: a
candidate's matched terms when Build Studio moves it to the basket, a radar match's terms on an attach. A write
keeps the stored value for a member already on the card. It decides nothing and never reaches the call; invariant 11
names it as the one provenance field allowed on a member. `repositories/mappers.py` must read it back, or the next
write wipes it. Members older than the column keep it blank.

### Identity enrichment

- `parse_identity` reads a CIK's submissions JSON: sector, exchange, a listing status, the filer category and the
  origin ingredients. Identity is never a fact, never a number, never placed on a member, never a call input.
- `master.enrich` fills the exchange only when it is null: submissions give a company-level exchange, the company list
  writes each instrument's own venue, and overwriting it once labeled a foreign ordinary line "Nasdaq".
- Status is a listing heuristic (a current ticker and exchange read `active`, else `inactive`), never a delisting
  verdict; the user sees a hedged guess.
- Only a genuine submissions document, one that echoes a top-level `cik`, enriches, so a bad fetch cannot harden into
  a false `inactive`. A fault skips that one name, never the run (`tests/workbench/test_enrichment.py`), and the
  run report names it.
- Writers: a steward's discovery run (`enrich_for_ciks`), `python -m pipeline.enrich_identity`, and the steward's
  successor-CIK adoption on Admin. A plain user's run reads the same submissions through `identities_for_ciks` and
  overlays them for that run only (`overlay_identity`), because the master is shared data only a steward writes.
- `pipeline.enrich_identity` re-enriches a whole scope every run (`--baskets` by default, `--thesis`, `--universe`;
  `--live` to fetch), with no `--missing-only`: a per-field "missing" test goes stale each time a field is added. To
  add a field, extend `parse_identity` and the `master.enrich` UPDATE, then re-run it.
- The nightly never enriches identity: the data barely changes, a failure there would sit on the call path, and a
  command with a receipt is safer than a side effect.
- The scored view reads identity and a derived origin through `master.identity_for`. Business type is derived from
  the sector by the maps in `backend/securities/business_type/` (its
  [README](../backend/securities/business_type/README.md)). `former_names` is parsed and unused.
- CIK keying absorbs renames and trade names, so there is no identity bridge: a redomicile that leaves two CIKs
  surfaces both, and merging them is bug-prone work for a cosmetic gain.

## Contracts

- Discovery writes no `basket_member` or `fact_*` row; its rows land in `thesis_candidate`. The basket is written
  only through `thesis_repo.upsert`, by Build Studio's commit, candidate transitions, manual add, link operations and
  spin-out, and by the Radar's attach.
- `term_repo.replace_terms` is the one writer of the term set.
- A file under `data/draft_runs/` or `data/discovery_skips/` is never a fact and never read on the call path.
- Every change to discovery, classification, caps, tiers or filters re-scores the recall answer key
  (`tests/fixtures/recall_answer_key.py`) with the `recall-rescore` skill before it merges.

## Who can do what

| Action | Who | Enforced by |
|---|---|---|
| Edit terms, run discovery, load a saved run | see [BUILD_STUDIO](BUILD_STUDIO.md) | |
| Store identity during a run | steward; a plain user's run only overlays it | `run_multinet_discovery(steward=...)` |
| `pipeline.enrich_identity`, `pipeline.repoint_canonical` | the operator, in the backend container | no route |

## Settings

A setting reaches the stack only when compose passes it; otherwise the default in `domain/settings.py` applies.

| Knob | Owner | Passed by compose? |
|---|---|---|
| `discovery_hit_cap`, `discovery_broad_hit_cap` | `domain/settings.py` | yes |
| `discovery_max_workers`, `discovery_degraded_ratio` | `domain/settings.py` | no |
| `llm_research_*` (model, max tokens, timeout, searches, cache TTL) | `domain/settings.py` | yes |
| `draft_job_running_ttl_s` | `domain/settings.py` | no |
| `draft_jobs_max_running` | `domain/settings.py` | yes |
| `allowance_chain_draft_per_day` | `domain/settings.py` ([AUTH](AUTH.md) "User-triggered fetches") | yes |
| `ANTHROPIC_API_KEY`, `ALPHADECK_USER_AGENT` | environment | yes |

## Known limits

- One transient fault loses the tail-sweep for that run (`max_retries=0`); the report shows `failed`.
- A cut-off reply is never continued: a sweep that hits the token limit (or Anthropic's `pause_turn`) is kept partial
  and marked `truncated`; the fix is raising that seam's `max_tokens` dial.
- The keyword, organizer and narrator seams (`llm/keyword_gen.py`, `decompose_narrative`, `narrate_placements`) are
  reached only by `python -m llm.qualify`; no product path calls them.

## Related

- [BUILD_STUDIO](BUILD_STUDIO.md): the pipeline, the Inbox and saved runs.
- [WORKBENCH](WORKBENCH.md): the card rules.
- [INVARIANTS](INVARIANTS.md) 3, 9, 10 and 11; [CALL_LOGIC](CALL_LOGIC.md) section 1 (the silent links).
- [DATA_SOURCES](DATA_SOURCES.md) (EDGAR etiquette); [AUTH](AUTH.md) (allowances and workspace caps).
- Skills: `recall-rescore` (the recall gate), `seed-thesis` (seed a card on dev).

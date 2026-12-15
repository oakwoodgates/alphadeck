"""The typed home for operational, env-overridable configuration.

This is the env-mutable sibling of ``CallConfig`` (``domain/config.py``), kept in a SEPARATE file on purpose:
``CallConfig`` holds the call-engine dials that must NEVER be silently env-overridden
(an env override of a dial would change the calls); ``Settings`` holds the operational knobs —
LLM model dials, base URLs, throttle — that an operator SHOULD be able to change with a ``.env`` / environment
edit, not a code edit. The file boundary IS the "don't env-override a call dial" boundary.

Access rule (LOAD-BEARING — D5 of the refactor plan):
- ``get_settings()`` is a cached singleton — use it for STABLE config (LLM dials, base URLs, throttle, the
  user-agent / OpenFIGI key). It reads the process env ONCE.
- The few env vars the test suite toggles AFTER import — ``DATABASE_URL`` and
  ``ANTHROPIC_API_KEY`` — are DECLARED here for the typed inventory but are still read LATE at their edge
  (``db.session`` / ``LLMClient``), NEVER off the cached instance. A module-level ``Settings()`` frozen at
  import would read env before a test's monkeypatch (the ``db`` fixture sets ``DATABASE_URL``; an LLM test
  ``delenv``s the key) — and a frozen ``DATABASE_URL`` could point a test at the demo DB the fixture
  truncates. So: cached for stable config, late at the edge for the toggled three.

Env names: generic fields read ``ALPHADECK_<FIELD>`` (``env_prefix``) so a stray ``MODEL`` / ``TZ`` / ``HOST``
in CI or Docker can't accidentally capture one. Two are deliberately READ from compose so a deploy knob and
the code that models it cannot drift: ``ALPHADECK_CRON_AT`` (``cron_run_at``'s alias — the admin schedule
read models the same RUN_AT the sidecar runs) and ``ALPHADECK_MARKET_TZ`` (``market_tz`` via the prefix —
now injected into BOTH services from the same host variable that pins their container ``TZ``, so the wall
clock and the trading-day clock cannot disagree; ``ALPHADECK_TZ`` / ``ALPHADECK_CRON_TZ`` are retired).
The legacy-named vars keep their EXACT current names via an explicit alias (CI + docker-compose inject
them under those names; the prefix would otherwise demand ``ALPHADECK_DATABASE_URL`` — a different,
wrong var). ``env_file`` is deliberately NOT enabled — nothing reads a ``.env`` at the Python layer today
(compose injects env); enabling it would be a silent behavior change.
"""

from __future__ import annotations

import ipaddress
import re
from datetime import time
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Operational, env-overridable config — see the module docstring for the access rule + env-name policy."""

    model_config = SettingsConfigDict(
        env_prefix="ALPHADECK_",
        case_sensitive=False,
        extra="ignore",  # the process env carries many unrelated ALPHADECK_* vars (RUN_AT, …) — ignore them
    )

    # --- LLM seam (M4b — the FLAG-explanation drafter, the FIRST LLM call) — operational dials only ---
    # The one LLM seam in an otherwise-deterministic system: a plain-English explanation of an extracted
    # FLAG candidate, grounded in its located passage, shown ALONGSIDE the raw text (an aid to the ratify,
    # never the ratify). The PROMPT + structured-output schema live with the module (llm/flag_explanation.py,
    # per CLAUDE.md); only these operational dials live here, under the same no-magic-number discipline.
    # There is deliberately NO `enabled` flag — the absence of ANTHROPIC_API_KEY is the off switch
    # (fail-open: no key -> no explanation, the facts panel works exactly as today).
    llm_model: str = (
        "claude-haiku-4-5-20251001"  # fast/cheap — a display aid, not a sourced number;
    )
    # the Sonnet bump (claude-sonnet-4-6) is the ADHERENCE lever if it ever states a final value (the one
    # part of the bound that rests on the prompt, not the rail — see docs / the slice plan).
    llm_max_tokens: int = 256  # <=2 sentences — an output ceiling and a cost guard
    llm_timeout_s: float = (
        10.0  # fail-open FAST if the API hangs (the panel must never block on it)
    )

    # --- LLM seam (S5 — the narrative→chain DECOMPOSE drafter, the SECOND LLM call) — operational dials ---
    # Decomposing a narrative into a value chain is reasoning-heavy and IS the product (a weak chain defeats
    # the name-selection flaw-patch), so this seam runs on SONNET, NOT the Haiku flag dials above — kept
    # separate so the flag drafter is undisturbed. Prompt + tool schema live with the module
    # (llm/chain_decomposition.py); only these operational dials live here. Fail-open like the flag seam (no
    # ANTHROPIC_API_KEY -> the draft endpoint is a no-op). Staged decomposition is the deferred fallback if a
    # single call underperforms (a logged trigger, not a default).
    llm_decompose_model: str = "claude-sonnet-4-6"  # reasoning-heavy; the chain IS the product
    llm_decompose_max_tokens: int = (
        # A whole value chain (segments + names + prose), not a sentence. 2000 TRUNCATED a rich, discovery-
        # grounded organize (memory thesis ~2700 out tokens; a BROAD nuclear thesis: 6 segments / ~79 names /
        # ~3700-4000 out tokens) — `stop_reason=max_tokens` cut the tool JSON off empty → 0 segments → EVERY
        # discovered name fell to the 'Discovered' catch-all. 8000 covers the broad case with headroom; the model
        # stops on its own (~3700) — a bigger ceiling costs nothing (you pay only for tokens generated). The
        # `draft_structured` max_tokens guard (llm/client.py) makes any remaining truncation LOUD, not silent.
        8000
    )
    llm_decompose_timeout_s: float = (
        # A broad organize is a LONG generation — measured ~70-80s for the nuclear thesis (6 segments / ~79
        # names). 60s TIMED OUT it (fail-open → empty draft → all-Discovered), so 180s gives real headroom for
        # the on-demand action. (The call now STREAMS — llm/client.py — so a long request isn't dropped
        # server-side; the timeout is the client-side ceiling, the rare slow wait beating a silently lost draft.)
        180.0
    )

    # --- LLM seam (research upgrade — the narrative→chain RESEARCH pass, Slice 1) — operational dials ---
    # BEFORE the decompose call, a web-search research pass finds the CURRENTLY-LISTED companies in the thesis
    # space (recall -> research): it kills the run-to-run instability + the off-thesis drift, and proposes
    # CURRENT identities (post-rename) so the resolver places them. Runs on OPUS — research-synthesis quality
    # IS the leverage of this slice; the budget has ~10x headroom and one bounded pass stays inside it; the
    # draft is an infrequent, explicit, high-value action where the best model earns its cost. Separate dials so
    # the Sonnet decompose + Haiku flag seams are undisturbed. Fail-open: research trouble degrades to the
    # recall-only decompose (today's behavior), NOT an empty draft.
    llm_research_model: str = "claude-opus-4-8"  # best synthesis for the highest-leverage step
    llm_research_max_tokens: int = 4000  # a synthesis of many names + roles, not a sentence
    # 300s, raised in concert with the nginx + vite proxy timeouts: at 120s a thorough Opus multi-search pass
    # NEVER completed — it timed out, retried, and fell through to the recall-only decompose, so the research
    # substance was never actually tested. The SDK call timeout is the INNER bound; nginx alone wouldn't help.
    llm_research_timeout_s: float = 300.0
    # 3 (trimmed from 8) so ONE pass reliably FINISHES inside the 300s window — fewer searches that complete beat
    # more that time out. A dial: widen once real timings + convergence are seen. Also the per-call cost ceiling
    # (= the web_search tool's max_uses; the search-result context is the dominant Opus input cost).
    llm_research_max_searches: int = 3
    # Cache TTL (seconds) for the research SYNTHESIS, keyed by thesis + narrative-hash (see workbench/research_runner).
    # Defaults to 21600s (6 hours) so re-drafts and Build Studio re-runs reuse recent web tail-sweeps without
    # re-spending while bounding staleness; set 0 to disable caching (always fresh). The cached text is discovery
    # CONTEXT, not a fact/signal — never the persisted-signal layer.
    llm_research_cache_ttl_s: float = 21600.0

    # The web_search tool VERSION is a CODE-COUPLED capability contract, NOT a free-tuning dial. It lives here
    # for visibility + single-source, but flipping it via env WITHOUT the matching code change BREAKS the call:
    # web_search_20250305 (the default — simpler, no extra deps) and web_search_20260209 (dynamic filtering)
    # are NOT interchangeable — 20260209 REQUIRES the code-execution tool wired in ALONGSIDE it. Moving to
    # 20260209 is a deliberate PR that changes the version AND wires code execution as ONE gated change — never
    # an env flip. (Same dial-vs-code distinction as the config refactor: looks like config, coupled to code.)
    research_web_search_tool: str = "web_search_20250305"

    # --- Async draft job (the kick-off → poll registry, workbench/draft_jobs) — operational dials ---
    # The draft runs as an in-memory job (a daemon thread) the FE polls, so a multi-minute draft is never a
    # held-open request. The reaper bounds the registry: a finished job is dropped after FINISHED_TTL; a
    # still-running job past RUNNING_TTL is flipped to failed (the abandoned-job backstop). RUNNING_TTL sits
    # ABOVE the FE poll-cap (~600s) so the operator sees "timed out, try again" BEFORE the reaper acts — the job
    # is never orphaned under an active poll. A real draft floor is the Opus tail-sweep (~300s) + EDGAR discovery
    # over a large universe + decompose + narrate, so both are generous. (The real cost bound is the Opus client's
    # max_retries=0 + 300s SDK timeout — one bounded pass per job; this TTL is only the leak/stuck-thread backstop.)
    draft_job_running_ttl_s: float = 900.0
    draft_job_finished_ttl_s: float = 1800.0

    # --- On-promote ingest job (workbench/ingest_jobs) — its OWN reaper TTLs ---
    # The promote-kicked back-half ingest for a promote's NEWLY-ADDED members. Deliberately NOT the
    # drafter's dials: a large starter basket's first ingest (full Form 4 history + EOD per name at
    # EDGAR-polite rates) can run well past the drafter's 900s, so RUNNING sits at an hour (the cron's
    # ~65-min ceiling is the whole-platform walk; one basket stays under it). FINISHED keeps the
    # summary pollable for half an hour (the facts in Postgres are the durable record regardless).
    ingest_job_running_ttl_s: float = 3600.0
    ingest_job_finished_ttl_s: float = 1800.0
    # --- The GLOBAL cap on those background jobs (security hardening PR 2, docs/OPERATIONS.md §Connections) ---
    # Each running draft or on-promote ingest holds its own database connection for its whole run, so at most this
    # many of each run at once ACROSS ALL THESES (the one-per-thesis rules stay). Beyond it a new draft answers 429
    # with a fixed sentence and a promote's new names go to the onboarding queue instead of a fast-lane ingest.
    # 0 = no cap. ALPHADECK_DRAFT_JOBS_MAX_RUNNING / ALPHADECK_INGEST_JOBS_MAX_RUNNING.
    draft_jobs_max_running: int = 4
    ingest_jobs_max_running: int = 4

    # --- W1 — the per-company write lock's bounded waits (db/write_lock.py) ---
    # Every fact writer serializes PER COMPANY (a Postgres advisory lock): the nightly, the Workbench on-promote
    # job and the CLI ingest. ``ingest_lock_wait_s`` is how long such a BATCH writer waits for a company another
    # writer holds — and only after every free company is done (``pipeline.ingest_thesis`` defers a held one to
    # the end of its walk). Sized off the longest single-company hold: the nightly holds a company for its
    # incremental legs (seconds); a Workbench FIRST ingest of a brand-new name walks its whole Form 4 history at
    # EDGAR's ~8 req/s (a deep insider tape ≈ 1,000 filings ≈ 2 min). Past it the company is NOT ingested by
    # that writer (a visible ``lock_busy`` note — never an error, never a dropped name, never a withheld call).
    # ALPHADECK_INGEST_LOCK_WAIT_S.
    ingest_lock_wait_s: float = 180.0
    # The INTERACTIVE twin: the Workbench per-name price pull is a request, so it waits briefly and answers 409
    # naming the holder instead of hanging. ALPHADECK_INGEST_LOCK_REQUEST_WAIT_S.
    ingest_lock_request_wait_s: float = 15.0
    # A fact REPAIR takes the fact-writer gate EXCLUSIVELY (``pipeline.run_lock.acquire_repair_lock``) after the
    # call-of-record lock; this is how long it waits for the company writers in flight to drain before it
    # refuses (exit 75, nothing written). ALPHADECK_REPAIR_LOCK_WAIT_S.
    repair_lock_wait_s: float = 60.0

    # --- X1 — the STAGED COLD-INGEST job (pipeline/onboarding.py) ---
    # A COLD name's first ingest (its whole Form 4 history, every 13D/G identity) costs 300-600 s against ~3.5 s warm
    # (MEASURED 2026-10-21: median 396 s, n=10; prod's X5 average was ~110 s), so a big onboarding inside the 22:30 pass would run the night past its 5,400 s bound. The
    # history load runs in its own resumable job, OUTSIDE the nightly window; these are its dials.
    # THE WINDOW: the job refuses to start, and stops between names / legs, from `onboard_window_before_min`
    # before RUN_AT (`cron_run_at`) until `onboard_window_after_min` after it, in market time — every day, so a
    # moved RUN_AT moves the window with it. 60/60 = 21:30-23:30 ET at the default RUN_AT: an hour of lead is
    # far more than one name's hold (the longest leg measured is ~2-3 min), and the job ALSO yields to any
    # running pass it sees holding the call-of-record lock (a long night, a retry, an Admin "Run daily now").
    # ALPHADECK_ONBOARD_WINDOW_BEFORE_MIN / _AFTER_MIN.
    onboard_window_before_min: int = 60
    onboard_window_after_min: int = 60
    # THE BATCH: at most this many names per run and this much wall time per run (the sidecar fires the job every
    # ONBOARD_EVERY_S, 30 min by default, so a 25-min budget keeps runs from queuing behind each other), and at
    # most `onboard_daily_max_names` names attempted per market day (the plan's ≤200/day: ~6 h of SEC load at
    # prod's ~110 s/name average — more for heavy filers, where the run's time budget binds first — leaving the rest of the day's SEC budget to the Workbench). 0 = no cap on that dial.
    # ALPHADECK_ONBOARD_BATCH_MAX_NAMES / _BATCH_BUDGET_S / _DAILY_MAX_NAMES.
    onboard_batch_max_names: int = 50
    onboard_batch_budget_s: float = 1500.0
    onboard_daily_max_names: int = 200
    # How many runs may FAIL a name's history legs before it is marked `failed` (loud on Admin, Retry re-queues
    # it). A yield to the nightly is never a failure. ALPHADECK_ONBOARD_MAX_ATTEMPTS.
    onboard_max_attempts: int = 3
    # THE NIGHTLY'S TREATMENT OF A NOT-YET-WARM NAME: the per-filing legs (Form 4, 13D/G) read only filings
    # FILED within this many calendar days of the pass's as-of (the 4/A leg waits for the full load: a 4/A links
    # to its original, which may be older than the window); the 8-K tape, prices and fundamentals run as for
    # any name (they cost the same cold or warm). The call row is stamped `ingest_fresh=false` and the name is
    # listed as onboarding — visible, never dropped (#9). 30 = the insider cluster window
    # (`CallConfig.insider_cluster_window_days`), which also covers a flip buy's 18-day liveness. 0 = only the
    # filings filed on the pass's own as-of. ALPHADECK_ONBOARD_NIGHTLY_WINDOW_DAYS.
    onboard_nightly_window_days: int = 30
    # THE PASS'S BOUND on that treatment: at most this many DISTINCT not-yet-warm names get the windowed walk in
    # one pass; past it, a name is listed as onboarding but NOT ingested tonight (no leg, no fetch — the job
    # loads it), so even a promote of thousands of names cannot run the night past its 5,400 s bound. 300 x the
    # MEASURED first-night windowed cost per cold name (docs/INGEST.md §Cold names) leaves the pass well
    # inside the bound at today's warm cost; the names past it are named in the report and on the artifact.
    # 0 = no cap. ALPHADECK_ONBOARD_NIGHTLY_MAX_NAMES.
    onboard_nightly_max_names: int = 300
    # THE FAST LANE: a Workbench promote that adds at most this many COLD names (no other live basket holds them)
    # ingests them at once, in the background, exactly as before X1; more than this are queued for the staged
    # job instead (the promote returns at once either way). MEASURED (docs/INGEST.md §Cold names): the worst
    # cold name took ~600 s (a heavy filer's whole Form 4 history), so 5 is the most whose worst case
    # (~50 min) stays inside the on-promote job's 3,600 s reaper TTL and the window's 60-min lead; at the
    # prod-measured ~110 s average it is ~9 min, and a 3-name promote stays exactly as instant as it was.
    # Inside the nightly window a promote always queues. ALPHADECK_ONBOARD_FAST_LANE_MAX.
    onboard_fast_lane_max: int = 5
    # Admin: a queue with pending names and no finished job run for this many hours reads as STALLED (loud).
    # ALPHADECK_ONBOARD_STALLED_AFTER_H.
    onboard_stalled_after_h: float = 6.0
    # The cron sidecar's onboarding interval (its ``ONBOARD_EVERY_S``, seconds after the previous run ends; 0 = the
    # job is off), mirrored to the backend under the name Settings reads so the Admin Issues tab judges the
    # onboarding step's status file on the interval the sidecar runs on (``pipeline.cron_steps.stale``).
    # ALPHADECK_ONBOARD_EVERY_S; docker-compose.yml passes it to both services from one host variable, with a
    # fallback equal to this default (pinned by test).
    onboard_every_s: int = 1800

    # --- Admin ops surface (Slice 1) — the "Run daily now" job registry + the schedule read ---
    # The daily-run job's OWN reaper TTLs (pipeline/daily_job.py — deliberately NOT the drafter's dials
    # above: a COLD daily pass measured ~65 min, so the drafter's 900s running TTL would flip a healthy
    # run to "failed" mid-pass). RUNNING sits well above the worst cold pass; FINISHED keeps the result
    # pollable for an hour after it lands (the run-log artifact is the durable record regardless).
    daily_job_running_ttl_s: float = 7200.0
    daily_job_finished_ttl_s: float = 3600.0
    # The cron sidecar's RUN_AT wall time ("HH:MM" in the container TZ), mirrored to the backend so the
    # admin staleness read (pipeline/schedule.py) models the SAME schedule the trigger runs — ONE host
    # var (ALPHADECK_CRON_AT) feeds both services via compose, so the two can't drift. The alias keeps
    # the sidecar's exact env name (the prefix would otherwise read ALPHADECK_CRON_RUN_AT — a different,
    # wrong var). Parsed at the edge by schedule.parse_run_at (a malformed value fails LOUD there).
    cron_run_at: str = Field(default="22:30", validation_alias=AliasChoices("ALPHADECK_CRON_AT"))
    # The hole-aware freshness read's window: how many SCHEDULED weekdays (ending at the last expected
    # run) `/admin/status` scans for nights with NO call-of-record. The edge check alone (MAX(asof)) read
    # "current" over 6 empty nights in 13 — a run that fired on the wrong day advances the edge right over
    # the night it skipped. 10 = two trading weeks, enough to see a laptop's suspend drift pattern without
    # dragging in old history; 0 disables the scan. Read via the env_prefix (ALPHADECK_ADMIN_MISSED_WINDOW).
    admin_missed_window: int = 10
    # THE FREEZE PAGE's RATIO FLOOR (operator decision 2026-10-21; ``pipeline/edgar_coverage.py``): a LIVE pass
    # pages FROZEN when FEWER than this fraction of the EDGAR-eligible companies it ingested (distinct CIKs whose
    # EDGAR legs ran, across the theses it processed) got >= 1 COMPLETED SEC fetch anywhere in the pass — beside
    # O5's zero rule, which missed the July shape: a stale cache served, nothing errored, almost nothing fetched.
    # MEASURED separation, on prod's 81 stored artifacts (read-only, 2026-10-21; no artifact yet carries
    # per-company completions, so the history is read through the proxy those artifacts hold — EDGAR fetch
    # ATTEMPTS over basket ROWS): every live pass since G1 (25 of them, from 2026-09-14) sat at >= 95.9%; the
    # starved passes sat at 0.2-1.6% (eleven, July-August) and 10.7% (2026-07-31 22:30 ET) — all twelve pre-G1,
    # on the 12h TTL. Per company (the rule as built), the 2026-10-20 22:30 ET pass re-pulled 686 of its 687
    # companies' indexes DURING the pass (the 687th was re-fetched since, so unknown), MEASURED from the cache's
    # file times — a healthy pass sits near 100%, so 50% leaves wide margin on both sides.
    # Exactly at the floor does not page. 0 disables the floor (the zero rule still pages); a value outside
    # [0, 1] is clamped. Recorded on each run artifact, so changing it never recolors a past night. Read via
    # the env_prefix (ALPHADECK_FREEZE_COMPLETED_FLOOR); NOT injected by docker-compose. Pinned equal to
    # ``edgar_coverage.DEFAULT_FREEZE_COMPLETED_FLOOR`` by a test.
    freeze_completed_floor: float = 0.5
    # G5a — the PRICE-TAPE RECENCY threshold: how many CALENDAR days a name's latest stored EOD bar may be
    # behind the run's as-of before the nightly pass calls that tape STALE (pipeline/tape_health.py). A tape
    # that silently ENDED — the vendor prices the name under a new symbol after a rename, or it delisted —
    # appends zero bars with NO error, which is byte-identical to a market holiday, so nothing noticed and
    # every price-driven detector for that name went dark. CALENDAR days because domain/market_time.py
    # deliberately has no trading calendar. A LIVE tape gets that session's bar appended nightly, so its edge
    # sits at 0-1 days and this number never comes near it — it only matters once bars STOP arriving: 5 means
    # a tape may lag up to FOUR calendar days (room for a vendor delay stretched across a weekend) before it
    # reads stale, while a genuinely dead tape surfaces within a week. Counted out: a Friday close is fresh
    # through Tuesday's pass (4 days) and stale on Wednesday's (5). The accepted edge is a rare TWO-session
    # closure beside a weekend, which trips it for one night.
    # 0 DISABLES the monitor. Read via the env_prefix (ALPHADECK_TAPE_STALE_DAYS);
    # deliberately NOT injected by docker-compose — one fewer always-present fallback to keep in step with
    # this default.
    tape_stale_days: int = 5
    # The Form 4/A REVIEW LINE: an amendment the system cannot resolve (an ambiguous link rule 2b does not settle,
    # an unresolved row match, a held void) is OWED the operator only when a buy/sell row it would change can be
    # read by a LIVE call or an EDITION page; otherwise it is listed quietly as "unresolved — historical" (the
    # originals stand; it never pages). UNSET (the default) = DERIVED (operator decision 2026-10-24): per code,
    # rows dated on/after (the earliest edition night − that code's read window) or inside today's window
    # (``domain.insider_amendments.review_line`` — P 210 / S 120 days, the detectors' own declarations), so a
    # widened detector or an earlier edition widens it with no edit here. A number pins a FLAT window instead —
    # every code, this many calendar days back from the read's asof (a negative one reads as 0). Read via the
    # env_prefix (ALPHADECK_INSIDER_AMENDMENT_REVIEW_HORIZON_DAYS); NOT injected by docker-compose.
    insider_amendment_review_horizon_days: int | None = None
    # W3-1 (decision W3-b): a HELD insider row of a ONE-ROW filing whose own date fits nothing the filing writes is
    # suggested at the filing's period of report (``domain.insider_holds.suggest``). False (the default) = that
    # suggestion does not AGREE: the steward reads it and sends the date; true = one click may ratify it. Display
    # and the steward's Accept only (the read and the placement rule never read it); the steward's queue reads it
    # (``repositories.insider_hold_repo``). ALPHADECK_INSIDER_HOLD_ONE_ROW_POR_AGREES; docker-compose.yml passes it to
    # the backend and the cron with the same default (tests/domain/test_settings.py).
    insider_hold_one_row_por_agrees: bool = False
    # T1 — the CLOSED-TAPE PROXIMITY window: a stopped price tape reads "closed — stopped trading" (quiet,
    # never pages) only when a SEC delisting form (25 / 25-NSE / 15-12B / 15-12G) was filed within this many
    # CALENDAR days BEFORE / AFTER its last bar (and EDGAR lists no different ticker for the company —
    # pipeline/tape_health.classify_stop). Any other stopped tape stays the loud stale-repair row. MEASURED
    # 2026-10-16 on prod: the 8 genuine closes each had their nearest form within [-7, +13] days, while VRME
    # was labeled closed off a WARRANT delisting filed 470 days before its common stock's tape stopped. 30
    # before (a Form 25 is filed ahead of the removal) and 45 after (the Form 15 deregistration follows,
    # sometimes weeks later) leave headroom on both sides without reaching a season away. A negative value
    # reads as 0. Read via the env_prefix (ALPHADECK_TAPE_CLOSED_BEFORE_DAYS / _AFTER_DAYS); NOT injected by
    # docker-compose. The defaults are pinned equal to tape_health's DEFAULT_CLOSED_* by a test.
    tape_closed_before_days: int = 30
    tape_closed_after_days: int = 45
    # W4-1 (decision W4-a) — ADOPTING A LISTING OF ANOTHER CLASS for a never-priced name: the nightly probe
    # fetches the other symbols EDGAR lists for an unpriceable member (pipeline/rename_probe.py) and marks
    # each one's class by convention (an EDGAR name ending "/ADR"; the OTC fifth letter, Y = ADR, F = foreign
    # ordinary). The measured shape is an ADR member whose EDGAR list also carries the company's ordinary
    # line: pricing the ADR card on the ordinary share puts its cap off by the ADS ratio once a share count
    # exists. "confirm" (the default) = the Admin Adopt accepts such a cross-class symbol only when the
    # request carries the steward's explicit confirm (``confirm_class``); "refuse" = never (409, use Set
    # price symbol after checking the price basis by hand). Read via the env_prefix
    # (ALPHADECK_PRICE_FEED_CROSS_CLASS_ADOPT); NOT injected by docker-compose (tests/domain/test_settings.py
    # pins the default and fails on a compose fallback that differs from it).
    price_feed_cross_class_adopt: Literal["confirm", "refuse"] = "confirm"
    # S31 relevance rule 1 — the PREDECESSOR-LINK RELEVANCE window (operator decision 2026-12-08): a predecessor-link
    # row is loud and owed only while its member's newest succession report was filed on or after (the pass's asof
    # minus this many CALENDAR days); the boundary day stays loud. An older one moves to the panel's quiet fold,
    # still linkable (``pipeline/successor_cik.py``). 1461 = four years: the longest live look-back of any lineage
    # reader (the fundamentals multiples card). 0 turns the window off (every row stays loud). The nightly scan
    # reads it, so it runs wherever the pass runs: ALPHADECK_PREDECESSOR_LINK_RELEVANCE_DAYS, passed by
    # docker-compose.yml to the cron and the backend (its Run now) with a fallback equal to this default
    # (tests/domain/test_settings.py).
    predecessor_link_relevance_days: int = 1461
    # F1 — the FUND-SHARES RECENCY threshold: the same rule for the OTHER per-name feed (an ETF sleeve's
    # shares-outstanding sample, which the flow read is built on), with its own number because the cadences
    # differ. MEASURED on dev 2026-09-13 from the stored samples: the primary source (Massive.com) states the
    # PULL date exactly — lag 0 across 28 post-backfill samples — while the aggregator fallback stated a
    # TWO-day-old date, so a healthy sleeve's edge sits 0-2 calendar days behind the pass that sampled it.
    # 7 therefore clears the two-day stated lag PLUS a long weekend PLUS two failed nights before it calls a
    # sampler dead, while a genuinely dead one (dev holds a sleeve whose samples stopped 46 days back)
    # surfaces inside a week. Deliberately NOT the price tape's 5: this feed's edge starts two days back on
    # a good night, where a live price tape's starts at 0-1. Chosen over a looser 10 on the operator's
    # standard — missed data is the costliest class and a false page costs one page.
    # 0 DISABLES it independently of the price monitor. Read via the env_prefix
    # (ALPHADECK_FUND_SHARES_STALE_DAYS); like its sibling, NOT injected by docker-compose.
    fund_shares_stale_days: int = 7
    # D2 — THE SETTLE TIME: the market-time wall clock (``market_tz``) after which a session's EOD bar counts
    # as a CLOSE. A bar dated ``d`` is stored only once ``now >= d at this time`` (``ingest/prices/settle.py``),
    # on every price write (thesis names, benchmarks, the Workbench pull), so an Admin "Run daily now" in
    # market hours or a daytime boot catch-up can never freeze an in-progress bar as a close. MEASURED on prod
    # 2026-10-16 (first versions recorded on the bar's own ET date, then compared with any later version
    # within 4 days): 1,835 of the 1,896 bars first stored 09:00-14:59 ET later moved their CLOSE (median
    # ~0.7-1.0% — in-progress values), while every hour measured AFTER the close sat at 3-12% (17:xx 73/632,
    # 18:xx 4/88, 20:xx 25/230, 21:xx 22/284, 22:xx 733/15,907, 23:xx 103/3,205) with no trend between 17:00
    # and midnight — that residual is vendor revision, which the restatement compare re-versions. So the
    # guard's job is to exclude the SESSION, and the data does not pick a finer hour: 18:00 is a 2 h margin
    # past the 16:00 close (5 h past a 13:00 half-day close) and 4.5 h before the 22:30 RUN_AT, so the
    # scheduled pass (and any evening re-run or post-midnight catch-up) always stores its night's bar. Calendar-free by
    # design: a holiday has no vendor bar to withhold, and a half-day bar is merely held until 18:00 too
    # (conservative — never a loss: the next pass appends it). "HH:MM", read via the env_prefix
    # (ALPHADECK_PRICE_SETTLE_TIME); a malformed value fails LOUD at settings load.
    price_settle_time: time = time(18, 0)
    # D1 — the BENCHMARK RESTATEMENT WINDOW: how many of the vendor's most recent (settled) SESSIONS the
    # SPY/IWM leg re-compares against the stored bars, appending a new version where the vendor revised one
    # (the thesis path's `_restated` compare, unchanged). Limited on purpose — the older stored bars that
    # differ (the 2026-08-25/08-27 intraday-frozen closes, and the nightly volumes the vendor revised after
    # 22:30) are never folded into a nightly pass; the two frozen days are the operator's Q3 repair
    # (`python -m pipeline.repair_benchmark_bars`, explicit dates only).
    # MEASURED on prod 2026-10-16: of the thesis tape's 14,341 re-versions recorded within 10 weekdays of
    # their bar date, 14,144 landed within 3 and only 24-36 at each weekday-lag from 4 to 10 (roughly half
    # of them split re-bases), so a window whose oldest compared bar sits 4 sessions behind the newest holds
    # the settle class. (Older re-versions — split re-bases, T6's jitter on old bars — are not its job.)
    # 0 disables. Read via the env_prefix (ALPHADECK_BENCHMARK_RESTATE_WINDOW).
    benchmark_restate_window: int = 5

    # --- The trading-day clock (domain/market_time.py) — the zone "today" is computed in ---
    # "Today" is a DOMAIN fact, not an environment fact (INVARIANTS.md §13): `date.today()` read the
    # process's AMBIENT timezone, so a UTC container after ~20:00 ET derived TOMORROW's trading day and
    # computed a materially different call (asof is a liveness PARAMETER, not a label). This field is the
    # explicit answer; `market_today()` / `market_now()` are its only readers. Read via the env_prefix
    # (ALPHADECK_MARKET_TZ) — deliberately NOT the bare `TZ` compose pins (which stays as defense-in-depth
    # for wall-clock consumers like the cron shell), so a stray TZ can't capture the domain clock.
    # SINCE F3 (2026-09-13) compose injects ALPHADECK_MARKET_TZ into the backend AND the cron service and
    # pins both containers' `TZ` from the SAME host variable, so the wall clock and this domain clock
    # cannot drift apart; the old ALPHADECK_TZ / ALPHADECK_CRON_TZ names are retired and read nowhere.
    # The compose fallback must therefore stay EQUAL to this default (compose always injects it now).
    # A bad zone fails LOUD in market_tz() — never a silent UTC fallback.
    market_tz: str = "America/New_York"

    # --- Admin ops surface (Slice 4) — the DB-snapshot job registry + retention ---
    # The snapshot job's OWN reaper TTLs (pipeline/backup_job.py — deliberately NOT the daily dials: a
    # pg_dump runs ~30-90s, far below the ~65-min daily pass, so it warrants a tighter running TTL). A
    # snapshot overrunning 10 min is stuck -> free the slot; the finished result stays pollable an hour
    # (the .sql on disk is the durable record regardless).
    backup_job_running_ttl_s: float = 600.0
    backup_job_finished_ttl_s: float = 3600.0
    # Retention: keep the newest N UNLABELED snapshots (a rolling week of nightlies). Override with
    # ALPHADECK_BACKUP_KEEP (e.g. =5 for a button-only deploy).
    backup_keep: int = 7
    # Q16 — LABELED (named) dumps used to be kept forever (MEASURED 2026-10-17: 65 of them, 19.8 GB). One is
    # now deleted only when it is BOTH older than `backup_labeled_max_age_days` AND outside the newest
    # `backup_labeled_keep` labeled dumps: "90 days, or the last 20", whichever keeps more. Either value
    # <= 0 turns labeled pruning OFF (the old keep-forever), so a bad setting can only ever keep more,
    # never delete more. ALPHADECK_BACKUP_LABELED_KEEP / ALPHADECK_BACKUP_LABELED_MAX_AGE_DAYS.
    # `python -m pipeline.backup --prune-dry-run` lists what a prune would remove and removes nothing.
    backup_labeled_keep: int = 20
    backup_labeled_max_age_days: float = 90.0
    # pg_dump wall ceiling — a hang becomes a LOUD failed job rather than a held slot. MEASURED:
    # unloaded prod dumps take ~240-270 s (about 1.37 GB, 2026-10-30/31), and a 300 s ceiling failed a
    # pre-deploy backup under load on 2026-10-31, so the ceiling is 900 s.
    backup_timeout_s: float = 900.0
    # B4 — the BACKUP-AGE alarm (/admin/status): the newest UNLABELED dump may be at most this many hours
    # old, measured SCHEDULE-AWARE like the record edge — the nightly dump rides the weekday pass, so the
    # clock that matters is "since the last scheduled night's RUN_AT", never raw wall time (a Friday dump
    # read on Sunday is current, not 60 h stale). Concretely: the dump for the last expected night is due
    # by that night's RUN_AT + (this - 24) h, i.e. ~6 h after a 22:30 pass at the default — Monday's dump
    # missing reads as an alarm from Tuesday ~04:30 ET. 0 disables the alarm. ALPHADECK_BACKUP_STALE_HOURS.
    backup_stale_hours: float = 30.0

    # --- C2 — the DB statement ceiling for the daily pass's connections ---
    # A stuck statement (a lock wait, a runaway read) used to hang the whole pass with no artifact and no
    # page: the loop is sequential, so one blocked SELECT froze every thesis after it. Every connection
    # `run_daily_pass` opens (the per-thesis loop, the refresh/sweep/radar legs, the self-audit) sets this
    # as its session `statement_timeout`, so such a statement raises instead — inside the per-thesis /
    # per-leg isolation that already turns an exception into a captured, paged error. MEASURED headroom:
    # no per-statement timing exists in the cron logs or artifacts, so the ceiling is sized off the measured
    # board/cockpit profile (2026-09-02, before the read-path fixes: the slowest single read 151 ms, a
    # whole call assembly 0.55–8.3 s; both are lower now, so the margin only grew) — 300 s is ~2,000x
    # the slowest measured statement and ~36x the slowest whole call, yet well under the sidecar's
    # whole-pass ceiling, so a stuck statement fails
    # VISIBLY inside the pass before the pass itself is killed. 0 disables. ALPHADECK_CRON_STATEMENT_TIMEOUT_S.
    cron_statement_timeout_s: float = 300.0
    # M1 — the sidecar's whole-pass ceiling (C2: `timeout ${RUN_TIMEOUT_S}` around every `pipeline.daily`),
    # mirrored to the backend by compose from the SAME host var (ALPHADECK_CRON_RUN_TIMEOUT_S, read here via
    # the env_prefix) so the Admin page knows when a pass still marked `running` can no longer be alive: a
    # start artifact older than this reads "the last pass did not finish" (an alarm); younger, "running".
    # The default MUST equal the sidecar's (compose + daily_cron.sh both default 5400 s = 90 min).
    cron_run_timeout_s: float = 5400.0

    # --- L1 — the Scoreboard's LATE-NIGHT read policy (operator decision Q5 = A, 2026-10-16) ---
    # A LATE row = a non-reconstructed call-of-record recorded at/after the END of its night's on-time window,
    # the next weekday's 06:00 ET EDGAR open (`pipeline.night_coverage.is_late`, M1's shared helper): it can
    # have read a filing SEC accepted after the night (MEASURED: the 2026-10-12 boot catch-up recorded 9
    # theses ~18 h late, three citing Form 4s accepted on 10-13). True = the Scoreboard's record read drops
    # late rows BEFORE the per-as-of dedup (the reconstructed / annotated precedent): an on-time row for the
    # same night wins, and a late-only night reads like a cron gap; the banner names the nights. False = they
    # are scored again, exactly as before L1. A READ policy, never a write — flipping it re-scores and
    # deletes nothing. `GET /scoreboard?include_late=` overrides it per request (true = include, false =
    # exclude). Composes with the two other filters by AND (reconstructed always, annotated by its own
    # policy). ALPHADECK_SCOREBOARD_EXCLUDE_LATE.
    scoreboard_exclude_late: bool = True

    # --- Editions — which EDITION the Scoreboard shows when the request names none ---
    # None (the default) = the NEWEST published edition, so the default moves on its own when a new edition
    # is cut (operator decision 2026-10-23: "edition 1 is now kinda like main, so the menu should just link to
    # that by default"); with nothing published that is Edition 0, the original record (the calls log). An
    # integer is an OVERRIDE: 0 pins the record, N >= 1 pins the stored Edition N (`edition` / `edition_call`,
    # migration 0063). An override naming an edition this deployment has not published falls back to the
    # newest (the default view never 404s); an EXPLICIT `GET /scoreboard?edition=N` for a missing edition is a
    # 404. ALPHADECK_SCOREBOARD_DEFAULT_EDITION (unset = newest).
    scoreboard_default_edition: int | None = None

    # --- Run loader (the saved-draft-run picker, workbench/run_loader) — the modular off-switch ---
    # A dev/test cost-saver: load a saved draft-run artifact (data/draft_runs/) back into the editable workbench
    # instead of paying for a fresh Opus draft. OFF by default (a testing utility, absent in a normal deploy);
    # the operator flips ALPHADECK_RUN_LOADER_ENABLED=true (compose/.env) to turn it on. THE SINGLE FLAG: it
    # gates BOTH the two read-only /runs endpoints (404 when off) AND — transitively, via those 404s — the FE
    # picker (which self-hides on error/empty). Read-only + non-spine (promote stays the only spine writer);
    # see workbench/draft_run_log.py for the relaxed read bound.
    run_loader_enabled: bool = False

    # --- LLM seam (discovery Slice 2 — the thesis→keyword generator) — operational dials ---
    # The LLM's FIRST bounded job in the EDGAR-first discovery: narrative -> SIGNAL + BROAD search keywords for
    # the EFTS enumerator. Cheap + bounded (a structured keyword list, NO web search) -> the Haiku flag dials'
    # cost class, but its OWN dials so the seams stay independent. Fail-open: no key -> no EFTS keywords -> the
    # caller degrades to the LLM tail-sweep / hand-authoring.
    llm_keyword_model: str = "claude-haiku-4-5-20251001"  # cheap; a keyword list, not reasoning
    llm_keyword_max_tokens: int = 512  # two short keyword lists, not prose
    llm_keyword_timeout_s: float = 20.0

    # --- LLM seam (the tier RECOMMENDER, INVARIANT #10) — operational dials ---
    # Haiku recommends signal/broad + a one-line reason per term in the operator's term set — VISIBLE + PENDING,
    # the operator confirms via the existing tier toggle. Cheap + bounded (a tier label + a short reason per term,
    # NO web search), its OWN dials so the seams stay independent. Higher max_tokens than keyword-gen: the output
    # is a row PER term (reason included), not two short lists. Fail-open: no key -> [] -> chips render with no
    # recommendation. If a term set ever exceeds this budget, adopt narrate_placements's batch+parallel pattern.
    llm_tier_rec_model: str = (
        "claude-haiku-4-5-20251001"  # cheap; a tier label + a short reason, not reasoning
    )
    llm_tier_rec_max_tokens: int = (
        2048  # the whole bounded term set + one-line reasons in a single call
    )
    llm_tier_rec_timeout_s: float = 30.0

    # --- LLM seam (the PURITY-ESTIMATE drafter, SURFACE 1b) — operational dials ---
    # A grounded proposal of the on-thesis revenue % — reads the located segment-footnote passage + the thesis
    # narrative, proposes the segment + its % of total revenue (from figures IN the passage), fail-open to
    # today's HUMAN. Its OWN dials so the seams stay independent. Haiku by default (grounded extraction +
    # a ratio, not deep reasoning); Sonnet is the ADHERENCE LEVER (as with the flag drafter) if the live gate-2
    # shows the arithmetic / grounding slipping. One on-demand call per name; no web search.
    llm_purity_model: str = (
        "claude-haiku-4-5-20251001"  # grounded extraction + a ratio, not reasoning
    )
    llm_purity_max_tokens: int = 512  # a segment + a % + a one-line reason, not prose
    llm_purity_timeout_s: float = 30.0

    # --- EDGAR-first discovery (the EFTS enumerator) — operational dials ---
    # The per-keyword pagination caps, PER TIER (SIGNAL deep / BROAD shallow). NOT recall limiters — BACKSTOPS
    # against a pathological keyword: a low cap silently drops real on-thesis names that surface deep (the
    # Slice-1 gate measured 25 dropped at 200). Speed comes from CONCURRENCY (``discover`` fans the pages over
    # a thread pool under the shared rate limit), never from capping recall. BOTH defaults MUST equal the
    # docker-compose ``:-`` fallbacks: compose always injects the vars, so a drifted fallback would silently
    # override the code default.
    #
    # The SIGNAL-tier cap (and the cap for any untiered caller): DEEP. A SIGNAL term is a discriminating,
    # operator-specified compound and a hit on it PLACES a name, so a real name surfacing deep under a seed is
    # exactly what a low cap silently dropped. Keep it generous.
    discovery_hit_cap: int = 5000
    # The BROAD-tier cap: SHALLOW. A BROAD term is collision-prone (a short generic token hits thousands of
    # unrelated filers whose deep pages are nearly all noise) and a hit on it only corroborates (VERIFY, never
    # places). A measured large draft showed per-tier capping keeps the placed-recall of a high global cap
    # with far less verify noise. A term stored in BOTH tiers enumerates DEEP (``workbench.discovery``), and
    # hitting either cap flags the term (``capped_terms`` + the ``⚠ capped`` chip) — never silent (#9 rule 4).
    discovery_broad_hit_cap: int = 1000
    # The discovery thread-pool size: how many EFTS pages are in flight at once. Set a hair above
    # ``edgar_rate_per_sec`` so the SHARED RateLimiter (the global SEC budget) stays saturated despite
    # per-request latency, never to exceed it — the limiter, not the pool, is the throttle.
    discovery_max_workers: int = 10
    # COMPLETENESS-OR-FAIL: a run that fails to fetch more than this FRACTION of its EFTS pages (after
    # ``polite_get``'s retries) is DEGRADED — ``discover`` RAISES rather than return a partial universe as if
    # whole, and the draft surfaces "discovery unavailable" to the operator. A deterministic layer must FAIL
    # VISIBLY, never silently degrade to recall. Every skipped page is logged regardless; this only governs
    # when the residual is too large to call the universe complete. Small on purpose (retries heal transients,
    # so a post-retry failure is a real one).
    discovery_degraded_ratio: float = 0.05

    # Optional Anthropic base_url override (refactor D7): None => the SDK default (api.anthropic.com); passed
    # to the SDK by LLMClient ONLY when truthy (base_url="" is a broken URL). Buys a future proxy / self-host
    # + a test seam at zero cost today (nothing sets it). Read at the field name ALPHADECK_ANTHROPIC_BASE_URL.
    anthropic_base_url: str | None = None
    # The OpenAI-compatible provider (llm/providers/openai_compat.py, registered as ``openai``): the endpoint
    # family's base URL, without the ``/chat/completions`` path the provider appends. Any server that speaks the
    # OpenAI Chat Completions format can stand here. Read at ALPHADECK_OPENAI_BASE_URL.
    openai_base_url: str = "https://api.openai.com/v1"
    # Which request field carries the output ceiling on that endpoint. OpenAI's reference deprecates
    # ``max_tokens`` in favor of ``max_completion_tokens`` (and ``max_tokens`` does not work with its reasoning
    # models), while some OpenAI-compatible servers still read only ``max_tokens``. Read at
    # ALPHADECK_OPENAI_MAX_TOKENS_FIELD.
    openai_max_tokens_field: Literal["max_completion_tokens", "max_tokens"] = (
        "max_completion_tokens"
    )
    # The ``reasoning_effort`` field sent with every structured call on that endpoint, for a model that requires
    # one (e.g. "none" where function tools refuse a reasoning effort). Unset or empty = the field is NOT sent, so
    # the request is exactly what it was before this setting. OpenAI's Chat Completions reference (read
    # 2026-12-11) documents none, minimal, low, medium, high, xhigh and max, not every model taking every value;
    # a compatible server may accept others, so any short token passes (letters, digits, '-', '_') and anything
    # else fails at load. Read at ALPHADECK_OPENAI_REASONING_EFFORT; compose passes "" when .env does not set it.
    openai_reasoning_effort: str | None = None

    @field_validator("openai_reasoning_effort", mode="before")
    @classmethod
    def _reasoning_effort_is_a_token(cls, v: object) -> object:
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", v.strip()):
            raise ValueError(
                "ALPHADECK_OPENAI_REASONING_EFFORT must be a short token such as none, low or high "
                "(letters, digits, '-', '_'; at most 32), or empty for not sent"
            )
        return v.strip()

    # The LLM SYSTEM_PROMPTs live in files (backend/llm/prompts/*.md) so a prompt tweak is a one-file PR. The
    # loader caches after first read; set ALPHADECK_PROMPT_RELOAD=true to re-read per call (iterate the prose
    # without a restart). It works for a backend run on the host; no compose file passes it, so the Docker
    # stacks never see it. Prod leaves it off — load once.
    prompt_reload: bool = False

    # --- Base URLs (Slice 2): the host/prefix is config, the PATH is logic (the builders append it) ---
    # Three distinct SEC hosts modeled separately (data.sec.gov · www.sec.gov/Archives · www.sec.gov/files),
    # so a copy-paste can't point one builder at another's host. Bases carry NO trailing slash; the builders
    # join with an explicit "/" (the slash-join discipline — a trailing slash here would double it). Defaults
    # == the exact pre-refactor literals (byte-identity gated). Override per host with ALPHADECK_<FIELD>.
    sec_data_base: str = "https://data.sec.gov"  # submissions + companyfacts XBRL
    sec_archives_base: str = (
        "https://www.sec.gov/Archives/edgar/data"  # filing docs + the provenance index link
    )
    sec_daily_index_base: str = (
        # The daily filing index (one master.idx per trading day: CIK|Company|Form|Date|Filename) — the
        # SPAC Radar's enumeration spine (radar/spac.py). Deliberately NOT the EFTS search host: the radar
        # never touches discovery's full-text path, so it can't drift the recall-gated universe.
        "https://www.sec.gov/Archives/edgar/daily-index"
    )
    sec_company_tickers_url: str = (
        # The EXCHANGE variant ({fields, data} rows in the SEC's own order) — it carries a PER-INSTRUMENT
        # exchange for the whole universe (ASML=Nasdaq vs ASMLF=OTC), which the canonical-primary rank needs;
        # the plain company_tickers.json has no exchange. Same host, same one-GET etiquette.
        "https://www.sec.gov/files/company_tickers_exchange.json"
    )
    sec_company_tickers_mf_url: str = (
        # The MUTUAL-FUND/ETF sibling of the table above ({cik, seriesId, classId, symbol} rows): a fund
        # ticker -> its TRUST CIK + series/class ids — the fund-identity resolution the ETF sleeve's
        # holdings pull needs (a thematic ETF is a fund-trust SERIES; N-PORT files per series). Same host,
        # same one-GET etiquette (securities/fund_tickers.py mirrors sec_tickers.py).
        "https://www.sec.gov/files/company_tickers_mf.json"
    )
    sec_browse_edgar_url: str = (
        # The browse-edgar CGI endpoint — the ONE consumer is the N-PORT series locator
        # (ingest/edgar/nport.py): `?action=getcompany&CIK=<seriesId>&type=NPORT-P&output=atom` is the only
        # EDGAR surface that filters filings BY SERIES ID (the trust-level submissions JSON mixes every
        # series' ~100 N-PORTs together). A fourth SEC host path, modeled separately like the three above.
        "https://www.sec.gov/cgi-bin/browse-edgar"
    )
    stooq_base: str = "https://stooq.com"
    yahoo_chart_base: str = "https://query1.finance.yahoo.com"
    # The ETF net-flow sampler's two share-count pages (ingest/funds): the issuer first, the aggregator as
    # the fallback (operator decision, 2026-07-26). Bases only — the builders append the fund path.
    globalx_funds_base: str = "https://www.globalxetfs.com"
    stockanalysis_base: str = "https://stockanalysis.com"
    # Massive.com reference API — the PRIMARY fund shares-outstanding source when MASSIVE_API_KEY is set
    # (exact daily counts + real history for `pipeline.backfill_fund_shares`); the scraper pair above is
    # then the keyless fallback chain. Base only — the builder appends /v3/reference/tickers/{T}.
    # The adapters were measured against this legacy host. Verify live requests before repointing it here
    # or via ALPHADECK_POLYGON_BASE.
    polygon_base: str = "https://api.polygon.io"
    # W6-1 — the split reference's path (``ingest/polygon_splits.py``): ``/stocks/v1/splits`` (one page a night, each
    # row with Massive.com's label). ``/v3/reference/splits`` falls back to the deprecated endpoint while it lives
    # (no label). ALPHADECK_POLYGON_SPLITS_PATH; compose passes it to the backend and the cron at this default.
    polygon_splits_path: str = "/stocks/v1/splits"
    # W6-4 — at most this many Massive.com ticker-overview reads a night (``ingest/massive_reference.py``) for the
    # open stale price rows not read before (newest stale first; the rest wait for a later pass): evidence on Admin,
    # never a class. 0 = no reads (tonight's trade, off the grouped day, still shows). No MASSIVE_API_KEY = none.
    # ALPHADECK_MASSIVE_REFERENCE_MAX_NAMES, injected into the backend AND the cron by docker-compose at this
    # default (pinned by test).
    massive_reference_max_names: int = 5
    # The vendor share check (``platform_values/vendor_check.py``) — the percent gap between the share count shown
    # and Massive.com's ``weighted_shares_outstanding`` (both in the vendor's units) past which the two DIFFER; at
    # or under it they agree. 1.0 is PROPOSED from 25 measured rows (2026-12-06) and is settled after the first
    # full sweep. Steward evidence only: never a call input. ALPHADECK_VENDOR_SHARE_CHECK_THRESHOLD_PCT, injected
    # into the backend AND the cron by docker-compose at this default (pinned by test).
    vendor_share_check_threshold_pct: float = 1.0
    # The nightly read for the steward's share-count queue (``pipeline/vendor_share_evidence.py``): at most this many
    # Massive.com ticker-overview reads a night, for companies in that queue with no stored reading in the last
    # ``vendor_share_evidence_fresh_days`` days (never-read first, then the oldest reading). 0 = no reads. 20 reads
    # at the vendor's pace (>= 13 s apart) add about 4.3 minutes to a pass. No MASSIVE_API_KEY = none. Steward
    # evidence only: never a call input. ALPHADECK_VENDOR_SHARE_EVIDENCE_MAX_NAMES /
    # ALPHADECK_VENDOR_SHARE_EVIDENCE_FRESH_DAYS, injected into the backend AND the cron by docker-compose at these
    # defaults (pinned by test).
    vendor_share_evidence_max_names: int = 20
    vendor_share_evidence_fresh_days: int = 7
    # The vendor filing search (``pipeline/vendor_share_filing_search.py``): at most this many EDGAR full-text
    # searches a run (the weekly sweep, the nightly read, ``--filings-only``), one per company whose latest
    # Massive.com count differs from ours and was not searched yet; the steward's queue first, then the largest
    # gap. 0 = no search. One request each, on the shared SEC budget. Steward evidence only: never a call input.
    # ALPHADECK_VENDOR_SHARE_FILING_SEARCH_MAX_NAMES, injected into the backend AND the cron by docker-compose at
    # this default (pinned by test).
    vendor_share_filing_search_max_names: int = 150
    # W6-3a — THE TAPE CROSS-CHECK (``pipeline/tape_crosscheck.py``): one Massive.com grouped raw-bars read a night
    # (``ingest/massive_bars.py``) compared with the stored closes — a monitor (no tape write, never paged).
    # ``tape_crosscheck`` = False turns it off (so does no MASSIVE_API_KEY); ``tape_crosscheck_tolerance`` is the
    # log-ratio past which a stored close DISAGREES with Massive.com's raw close (and by more than a cent). MEASURED
    # 2026-11-25: 192 of 195 (name, session) pairs within 0.001%, the widest 0.098% (MARA: the official close vs
    # the last trade), so 0.02 (2%) flags only a real difference. ALPHADECK_TAPE_CROSSCHECK /
    # ALPHADECK_TAPE_CROSSCHECK_TOLERANCE, injected into the backend AND the cron by docker-compose at these
    # defaults (pinned by test).
    tape_crosscheck: bool = True
    tape_crosscheck_tolerance: float = 0.02
    # W6-3b — THE PRICE GAP FILL (``ingest/prices/gap_fill.py``, decision W6-b): a session the price vendor served NO
    # close for is filled from Massive.com's raw bar (only where it traded; never over a vendor or a stored bar;
    # never before the newest split in force's first session or on/after a pending split's). ``price_gap_fill``:
    # ``"split"`` (default) = within ``price_gap_fill_split_sessions`` sessions of a split in force's first session,
    # or any session while the vendor has served nothing since it (SNDK, SCNI); ``"all"`` = every traded gap (the
    # OTC late closes too); ``"off"``. The nightly looks back the same number of sessions; tonight's session reads
    # the grouped day (no request), an older one one range read per name, at most ``price_gap_fill_max_names`` a
    # night (past it: deferred, counted). No MASSIVE_API_KEY = off. ALPHADECK_PRICE_GAP_FILL /
    # ALPHADECK_PRICE_GAP_FILL_SPLIT_SESSIONS / ALPHADECK_PRICE_GAP_FILL_MAX_NAMES, injected into the backend AND
    # the cron by docker-compose at these defaults (pinned by test).
    price_gap_fill: Literal["off", "split", "all"] = "split"
    price_gap_fill_split_sessions: int = 20
    price_gap_fill_max_names: int = 10
    openfigi_url: str = "https://api.openfigi.com/v3/mapping"  # the fixed POST endpoint
    usaspending_api_base: str = "https://api.usaspending.gov/api/v2"
    usaspending_award_url_base: str = (
        "https://www.usaspending.gov/award"  # the human award link (a catalyst source_ref)
    )

    # --- Throttle (Slice 2): per-client rate limits + HTTP timeouts ---
    # Rate limits are per-client API etiquette (SEC 8/s, USASpending 5/s). Timeouts are shared at 30s for the
    # SEC / Stooq / FIGI GETs and 60s for the heavier USASpending POST — the pre-refactor values exactly.
    # polite_get's BACKOFF (retries/base/cap) stays an injectable function default (retry mechanics, not deploy
    # config) — see ingest/http.py.
    edgar_rate_per_sec: float = 8.0
    usaspending_rate_per_sec: float = 5.0
    http_timeout_s: float = 30.0  # EdgarClient + Stooq fetch + sec_tickers + FIGI
    usaspending_timeout_s: float = 60.0

    # --- X2 / X7 / the fetch-ahead (2026-10-21): the vendor budgets and the nightly's fetch concurrency ---
    # X2 — THE GLOBAL SEC BUDGET (``ingest/sec_budget.py``): ONE request budget across EVERY process that
    # talks to SEC (the cron's pass, the backend's Workbench / discovery / on-promote ingest, any CLI), held in
    # Postgres (``sec_request_budget``, migration 0058) as reserved request slots spaced 1/rate apart. SEC's
    # fair-access ceiling is 10 req/s per egress IP; 8.5 keeps headroom even at the window's edge (slot
    # spacing 0.118 s = at most 9 request starts in any closed one-second window). The per-client
    # ``edgar_rate_per_sec`` above stays as a second, process-local cap (one client never takes it all).
    # ALPHADECK_SEC_GLOBAL_RATE_PER_SEC.
    sec_global_rate_per_sec: float = 8.5
    # (The budget's FAIR SHARE between the nightly and the Workbench is not a dial: each (process, lane) may hold
    # at most ``ingest.sec_budget.LANE_DEPTH`` not-yet-due reservations, so busy lanes alternate.)
    # X7 — THE YAHOO GATE (``ingest.http.yahoo_limiter``): a process-wide token bucket in front of every Yahoo
    # chart / search request. Yahoo publishes no limit, so the default is set off what was MEASURED clean:
    # the serial price leg ran 740 requests a night at up to 3.3 req/s sustained (Modern Defense, 2026-10-20;
    # 196 pulls in 58.7 s) with ZERO 429s on every X5-instrumented pass. 4.0 is a modest step above that,
    # paired with a jittered 429 backoff that pauses the whole pool, and the 429s are counted in the run
    # artifact (``http_429:<host>``) so the dial moves on evidence, not guesswork. ALPHADECK_YAHOO_RATE_PER_SEC.
    yahoo_rate_per_sec: float = 4.0
    # THE FETCH-AHEAD (``pipeline/fetch_ahead.py``): how many of a thesis's companies have their vendor reads
    # (submissions index, new Form 4 / 4-A documents, the price pull) IN FLIGHT at once, ahead of the serial
    # writer. The pass was latency-bound (MEASURED 2026-10-20: 1,001 SEC requests at ~0.29 s each and 740
    # Yahoo requests, all serial — ~3.4 SEC req/s against a 10/s ceiling); the vendor budgets above, not this
    # pool, are the throttle. Sized so the pool can keep the SEC budget full at a slow round trip: MEASURED
    # 2026-10-21 from the dev host, a submissions fetch took ~1.0 s at p50 (8.5/s x 1.0 s = ~9 in flight);
    # the prod container measured ~0.29 s, where 8 is ample. WRITES stay serialized on the one writer
    # connection under the W1 company lock. 1 = the serial walk exactly as before (the kill switch).
    # ALPHADECK_INGEST_FETCH_CONCURRENCY.
    ingest_fetch_concurrency: int = 8
    # WALK ONCE PER PASS (``pipeline/walk_memo.py``): the nightly walks each company once, and a later thesis
    # holding a company an earlier thesis already walked CLEANLY this pass reuses that walk's state facts (its
    # Yahoo pull, SEC submissions read and Form 4 reads are not repeated). MEASURED on prod 2026-12: 67 theses,
    # 2,599 basket memberships, 1,768 distinct companies, so 831 company walks a night repeated one made minutes
    # earlier. False = every thesis walks its whole basket, the loop exactly as before (the kill switch).
    # ALPHADECK_NIGHTLY_WALK_ONCE.
    nightly_walk_once: bool = True
    # THE FUNDAMENTALS PREFETCH (``pipeline/ingest_fundamentals.py``, step 1b of the nightly): the companyfacts
    # documents the filing gate says are DUE are pulled on a pool of ``ingest_fetch_concurrency`` workers before
    # the serial parse and store, which then read the fresh copies from disk. MEASURED on prod 2026-12: 355 s a
    # night for the step, 692 live companyfacts requests made one after another. False = step 1b exactly as
    # before (the kill switch); ``ALPHADECK_INGEST_FETCH_CONCURRENCY=1`` turns it off too.
    # ALPHADECK_NIGHTLY_FUNDAMENTALS_PREFETCH.
    nightly_fundamentals_prefetch: bool = True
    # FETCH FUND SHARE COUNTS AHEAD (``pipeline/fund_shares_ahead.py``): on a live pass one background thread fetches
    # each ETF member's share count in walk order while the pass walks, instead of the writer sleeping on the
    # Massive.com free tier's one-request-per-13-s spacing (MEASURED on prod 2026-12: 154 s a night in the leg, 145 s
    # of it asleep for 34 requests). False = the leg fetches in line, exactly as before (the kill switch).
    # ALPHADECK_NIGHTLY_FUND_SHARES_AHEAD.
    nightly_fund_shares_ahead: bool = True

    # --- V2 W3a — BACKGROUND EXTRACTION of platform values (``platform_values/extraction.py``; docs/PLATFORM_EXTRACTION.md)
    # THE KILL SWITCH: ``platform_extraction_max_names = 0`` turns the nightly leg AND the onboarding step off (no
    # company is fetched, no attempt is written); the backfill CLI still runs by hand. Otherwise it is how many
    # companies one nightly leg may extract. ALPHADECK_PLATFORM_EXTRACTION_MAX_NAMES.
    platform_extraction_max_names: int = 300
    # The nightly leg's wall-time budget (seconds); the leg also stops before the pass's own timeout. It checks
    # between companies and never starts one it cannot afford. ALPHADECK_PLATFORM_EXTRACTION_BUDGET_S.
    platform_extraction_budget_s: float = 900.0
    # Never-extracted companies per onboarding batch. ALPHADECK_PLATFORM_EXTRACTION_ONBOARD_MAX_NAMES.
    platform_extraction_onboard_max_names: int = 25
    # Hours after a new periodic filing's SEC acceptance before it makes its company due: companyfacts lags
    # acceptance by ~5-6 h and is reliably re-pulled the following night, so extracting the same night risks a
    # spurious stale FLAG. ALPHADECK_PLATFORM_EXTRACTION_HOLD_H.
    platform_extraction_hold_h: float = 24.0
    # Failed attempts in a row on the same filings before a company waits for a new filing (or the steward).
    # ALPHADECK_PLATFORM_EXTRACTION_RETRY_MAX.
    platform_extraction_retry_max: int = 3

    # --- D2 (platform fixes W2-3, operator decision 2026-11-25): DISTRIBUTIONS on the split list ---
    # A forward "split" of new / old under ``split_distribution_max_factor`` that Massive.com alone lists, with no SEC
    # filing in its window stating it or mentioning a split, is set aside automatically (``rejected``, restorable to
    # review) instead of waiting in the steward's queue (``domain.splits.distribution_reason``; the backfill and the
    # nightly detector pass these, the pure rule reads none). MEASURED on prod's list 2026-11-25: every one of the 25
    # such rows the steward reviewed (17 open, 8 rejected 10-23/24) was a stock dividend or another distribution, at
    # x1.0062 .. x1.358; the forward splits that waited were x3 .. x5. False = off (every one waits for review, as
    # before). ALPHADECK_SPLIT_DISTRIBUTION_AUTO_SET_ASIDE / ALPHADECK_SPLIT_DISTRIBUTION_MAX_FACTOR, injected into
    # the backend AND the cron by docker-compose at these defaults (pinned by test).
    split_distribution_auto_set_aside: bool = True
    split_distribution_max_factor: float = 1.5
    # W6-2 (decision W6-a, 2026-11-25): such a row Massive.com LABELS a stock dividend (the v1 reader's
    # ``adjustment_type``) is set aside even when a filing in its window mentions a split but states no ratio (the
    # extractor abstained; GPUS 2024-12-13); a filing that states it still keeps it for review. False = W2-3's rule
    # exactly. ALPHADECK_SPLIT_DISTRIBUTION_LABEL_OVERRIDES_ABSTAIN, injected into both services like the two above.
    split_distribution_label_overrides_abstain: bool = True
    # F8-2 (decision D-F8b, framework completion 2026-11-27): a later SEC filing of the same exact ratio, filed within
    # this many days of an SEC-only candidate's newest filing, joins that candidate even when its date is more than
    # two sessions away, and the latest filing's date supersedes (``domain.splits.cluster_sec`` / ``decide_sec_only``;
    # the nightly detector reads it once a pass, the pure rule reads none). CHRN's 8-K moved its first session from
    # 05-27 to 06-02 a day later. Ships DARK: 0 = off (S4's clustering exactly); 30 is the operator's to turn on, from
    # the ON-vs-OFF evidence. ALPHADECK_SPLIT_SEC_RESTATE_DAYS, injected into both services like the three above.
    split_sec_restate_days: int = Field(default=0, ge=0)
    # F3b (framework completion 2026-11-27): an SEC-only split whose chosen filing states only a LEGAL effective date
    # that is no session (a weekend, an NYSE full-day closure) is planned on the NEXT session (key date and first
    # session; ``domain.splits.decide_sec_only``; the nightly detector reads it once a pass, the pure rule reads
    # none). SKYA's 8-K states Sunday 2025-04-27; it first traded Monday 04-28. A trading date is never moved. Ships
    # DARK: False = the date as stated; turning it on is the operator's. ALPHADECK_SPLIT_LEGAL_DATE_NEXT_SESSION,
    # injected into both services like the four above.
    split_legal_date_next_session: bool = False
    # F10 (framework completion 2026-11-28): a filing that CALLS OFF a listed split ("would not be effecting the
    # reverse stock split", a failed vote) is named beside it on the Admin list (``GET /admin/splits``'s
    # ``called_off``), matched when the list is read by the one matcher (``domain.split_calloffs``) under the rule
    # ``pipeline.detect_splits.calloff_rule`` builds from these (the pure matcher reads none). It counts when filed
    # on one of ``split_calloff_forms`` (comma-separated, exact form names) from the split's announcement to its
    # first session + ``split_calloff_after_days``, stating any ratio or none (``split_calloff_ratio`` ``any``, R1)
    # or exactly the listed one (``same``, R2). MEASURED over 37,812 cached split filings (2024-26): R1 on 8-K / 6-K
    # within 30 days flags AIRI's 1-for-5 (called off the day before its first session) and one false warning;
    # 10 of the 12 other real call-offs state no ratio. Display only. Ships ON; ``split_calloff_warn=false`` turns
    # it off. ALPHADECK_SPLIT_CALLOFF_WARN / _FORMS / _AFTER_DAYS / _RATIO, injected into both services like the
    # five above.
    split_calloff_warn: bool = True
    split_calloff_forms: str = "8-K,8-K/A,6-K,6-K/A"
    split_calloff_after_days: int = Field(default=30, ge=0)
    split_calloff_ratio: Literal["any", "same"] = "any"
    # F10 P9: THE DEMOTE. On, an announced or confirmed split a filing calls off by the demote's fixed rule (the same
    # stated ratio, filed from its announcement to its first session, on ``split_calloff_forms``:
    # ``domain.split_calloffs.demote_rule``) is decided ``needs_review`` instead, the note naming the filing, and one
    # needs-review version is appended over such a split the system listed live (never the steward's): the backfill,
    # the newcomer fill and the nightly detector read it once a run (``backfill_splits.calloff_demote_forms``). ON
    # since 2026-12-08 (the operator's ruling after AIRI's call-off was stored two nights before its split was
    # confirmed); the demote appends action ``demote`` and no system run touches a demoted split again, so turning it
    # off leaves the demoted ones with the steward. ALPHADECK_SPLIT_CALLOFF_DEMOTE, injected into both services beside
    # the four above.
    split_calloff_demote: bool = True

    @field_validator("split_calloff_forms", mode="before")
    @classmethod
    def _calloff_forms_are_named(cls, v: object) -> object:
        """Each form trimmed and upper-cased (EDGAR's names: ``8-K``, ``6-K/A``), blanks dropped; none at all fails at
        load (``split_calloff_warn=false`` is the off switch), never a silent default."""
        if not isinstance(v, str):
            return v
        forms = [f.strip().upper() for f in v.split(",") if f.strip()]
        if not forms:
            raise ValueError(
                "name at least one form (split_calloff_warn=false turns the warning off)"
            )
        return ",".join(forms)

    # --- Secrets / deploy values: DECLARED here as the typed inventory; READ LATE at the edge (D5) ---
    # These two are toggled by the test suite AFTER import (the `db` fixture sets DATABASE_URL; an LLM
    # test delenv's ANTHROPIC_API_KEY), so their RUNTIME read stays a fresh,
    # late os.environ.get at the edge (db.session / LLMClient) — NOT off the cached get_settings(). Declared
    # here only so the env inventory is single-source + typed; the explicit alias keeps each var's EXACT
    # legacy name (the env_prefix would otherwise read ALPHADECK_DATABASE_URL — a different, wrong var).
    database_url: str = (
        Field(  # mirrors db.session.DEFAULT_DATABASE_URL (that module remains the late reader)
            default="postgresql://alphadeck:alphadeck@localhost:5544/alphadeck",
            validation_alias=AliasChoices("DATABASE_URL"),
        )
    )
    anthropic_api_key: str | None = Field(
        default=None, validation_alias=AliasChoices("ANTHROPIC_API_KEY")
    )
    # The OpenAI-compatible LLM provider's key, declared for the inventory and read late at the edge
    # (llm/providers/openai_compat.py). Read at ALPHADECK_LLM_OPENAI_API_KEY, NOT the unprefixed OPENAI_API_KEY:
    # the corpus embedder (corpus/embedder.py) auto-detects on that name, so the two stay separate.
    llm_openai_api_key: str | None = None
    # Build Studio SEC business-description corpus embedder (corpus/embedder.py):
    # `embedding_provider` ("", "voyage", "openai", "none") — default "" auto-detects voyage -> openai -> none
    # (FTS-only fail-open). `voyage_api_key` is declared here for the typed inventory and read late at the edge
    # by `corpus.embedder.VoyageEmbedder` (unprefixed `VOYAGE_API_KEY`, matching the vendor convention).
    embedding_provider: str = ""
    voyage_api_key: str = Field(default="", validation_alias=AliasChoices("VOYAGE_API_KEY"))
    # Also secrets/deploy values, but NOT toggled by any test post-import (verified) — so these ride the
    # cached get_settings() at their edge (EdgarClient / UsaSpendingClient / sec_tickers / figi), unlike the
    # three above. user_agent maps to ALPHADECK_USER_AGENT via the prefix (alias for symmetry); openfigi_api_key
    # NEEDS the alias (its legacy name is unprefixed).
    user_agent: str | None = Field(
        default=None, validation_alias=AliasChoices("ALPHADECK_USER_AGENT")
    )
    # Boot-strictness for the SEC User-Agent (the boot-visibility guard, app/health.py). Default False =
    # fail-OPEN: a missing ``ALPHADECK_USER_AGENT`` logs a loud ERROR + flags ``/health`` degraded, but the
    # app still BOOTS (the live SEC pull is skipped, everything else works — the fail-open config philosophy).
    # Set ``ALPHADECK_REQUIRE_UA=true`` for a prod-strict boot that REFUSES to start without a UA. Read via
    # the env_prefix (``ALPHADECK_REQUIRE_UA``); NOT wired into docker-compose.yml, so set it in the env file
    # only (and never to an EMPTY string — an empty value can't parse as a bool; use ``true``/``false``).
    require_ua: bool = False
    openfigi_api_key: str | None = Field(
        default=None, validation_alias=AliasChoices("OPENFIGI_API_KEY")
    )
    # Massive.com API key (unprefixed, the vendor's own convention — needs the alias like the FIGI key).
    # Its ABSENCE is the off switch: ingest/funds `default_fund_source()` composes Massive.com-primary only
    # when set; keyless deploys keep the scraper-pair behavior exactly. Free tier = 5 requests/min — the
    # adapter paces itself (ingest/funds/polygon.py). Read via the cached get_settings() at its edges
    # (adapter construction / the backfill CLI), the openfigi_api_key idiom.
    polygon_api_key: str | None = Field(
        default=None, validation_alias=AliasChoices("MASSIVE_API_KEY")
    )
    # The notify DELIVERY channel: the Slack incoming-webhook URL. Unprefixed (Slack's own convention), so it
    # needs the alias like openfigi_api_key. Its ABSENCE is the off switch — get_notifier() falls back to the
    # LogNotifier when this is unset (delivery is opt-in; the log record stays regardless).
    slack_webhook_url: str | None = Field(
        default=None, validation_alias=AliasChoices("SLACK_WEBHOOK_URL")
    )
    # The git SHA BAKED INTO THIS IMAGE at build time (F1): `docker build --build-arg GIT_SHA=$(git rev-parse
    # HEAD)` -> the Dockerfile's `ENV ALPHADECK_IMAGE_SHA` -> here -> stamped on every `calls` row it writes.
    # Read via the env_prefix (ALPHADECK_IMAGE_SHA), like the other deploy-time values.
    #
    # NAMED `image_sha`, NOT `code_sha`, and the name is load-bearing: on the BIND-MOUNTED tiers (dev / sig /
    # fork mount ./backend over the image's /app) the running code is the worktree's, so this value is the
    # IMAGE's and can lag it. Prod and the cron sidecar run the image as built, which is where the record's
    # legibility matters; dev rows are never the record. The honest name beats a precise-sounding wrong one
    # (operator decision Q19).
    #
    # BLANK -> None is LOAD-BEARING, not tidiness: the Dockerfile's ENV always SETS the variable (to "" when
    # GIT_SHA was not passed), so without this validator a rebuild that forgot the build arg would stamp an
    # empty string on every call row instead of NULL — a fabricated value by omission, exactly what the
    # "NULL when unknown, never fabricated" rule forbids.
    image_sha: str | None = None

    @field_validator("image_sha", mode="before")
    @classmethod
    def _blank_image_sha_is_unknown(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v

    # --- the login door (auth PR 1b, app/auth.py, docs/AUTH.md) ---
    # `Secure` on the session cookie (ALPHADECK_COOKIE_SECURE). Default true; the dev overlay sets false because
    # dev is plain http on localhost, where a Secure cookie would never be sent back.
    cookie_secure: bool = True
    # Idle expiry of a browser session, in days: it slides forward on use (at most once per 5 minutes), for the
    # server-side row and the browser's cookie alike.
    session_idle_days: int = 30
    # The SYSTEM token (ALPHADECK_SYSTEM_TOKEN): the cron's dashboard warm-up sends it as a bearer token. It can
    # only GET /dashboards/*, /clock and /health; unset = no system principal at all. Treat it as a secret.
    system_token: str | None = None
    # --- Request and job connection timeouts (security hardening PR 2, db.session.connect_request / connect_job,
    # docs/OPERATIONS.md §Connections) ---
    # Every API request's connection (app.db_conn.get_conn) and the OAuth provider's open with these as connection
    # options (nothing is executed or committed). 0 = off (the server default). The statement ceiling matches the
    # 300 s nginx already puts on every request, so it cancels nothing that is not already cut off; it only stops a
    # statement that would hang for ever (a clean 503). The idle-in-transaction timeout ends a session left inside
    # a transaction; no request route holds one across an outbound call (they end the read first).
    # ALPHADECK_DB_CONNECT_TIMEOUT_S / _STATEMENT_TIMEOUT_S / _LOCK_TIMEOUT_S / _IDLE_IN_TRANSACTION_TIMEOUT_S.
    db_connect_timeout_s: float = 5.0
    db_statement_timeout_s: float = 300.0
    db_lock_timeout_s: float = 5.0
    db_idle_in_transaction_timeout_s: float = 120.0
    # The background jobs' own connections (the chain-draft job, the on-promote ingest job): a lock timeout and a
    # longer statement ceiling; no idle timeout (a job may read, call SEC, then write). The nightly and the CLIs
    # keep their own settings (cron_statement_timeout_s). ALPHADECK_JOB_STATEMENT_TIMEOUT_S / _LOCK_TIMEOUT_S.
    job_statement_timeout_s: float = 900.0
    job_lock_timeout_s: float = 30.0
    # The login throttle (app/auth.py), per CLIENT ADDRESS (app/client_address.py; an IPv6 caller by its /64),
    # whatever email is typed (security PR 5, D3), in-process: this many failed sign-ins inside the window pause that
    # address (429) for the lockout. A success does not reset the count; it ages out.
    login_max_failures: int = 5
    login_window_s: float = 60
    login_lockout_s: float = 60

    # --- the sign-in surface (security PR 5, docs/AUTH.md, docs/CONNECTORS.md) ---
    # OAuth dynamic client registration (`POST /register`, RFC 7591). OFF by default: the route does not exist and
    # the metadata document names no registration endpoint. A steward adds a client with `python -m pipeline.users
    # oauth-client add`; claude.ai connects with the client ID `alphadeck-claude`. Clients that registered while it
    # was on keep working. ALPHADECK_OAUTH_DYNAMIC_REGISTRATION.
    oauth_dynamic_registration: bool = False
    # `/authorize` writes one pending sign-in request (`oauth_consent`) before anyone signs in, so it is bounded:
    # new requests one client address may start per hour (in-process), and new requests in total per hour, counted
    # from the table (a restart or a new address cannot dodge it). 0 = no limit.
    oauth_authorize_per_address_hour: int = 30
    oauth_authorize_per_hour: int = 300
    # Password checks (argon2, ~64 MB each) that may run at once: sign-in and change-password (D7). A check that
    # finds no slot within the wait answers 503 "Sign-in is busy". 0 = no cap.
    password_check_concurrency: int = 4
    password_check_wait_s: float = 10
    # The nightly prune of expired sign-in rows (`python -m db.housekeeping --prune`, the cron sidecar), in days
    # past the row's expiry or revocation (D5): browser sessions; OAuth codes, access and refresh tokens and
    # undecided sign-in requests; unused self-registered clients (by age); daily-allowance counts (by market day).
    prune_session_days: int = 7
    prune_oauth_days: int = 1
    prune_dcr_client_days: int = 7
    prune_allowance_days: int = 7

    # --- the per-user DAILY ALLOWANCE on user-triggered fetches (security hardening PR 1b, app/allowance.py,
    # docs/AUTH.md §User-triggered fetches) ---
    # How many of each action ONE plain user may trigger per market day (midnight to midnight in market_tz); over it
    # the route answers 429 naming the reset. A ceiling on what one person's real day needs (the platform pays for
    # every fetch). 0 = no limit on that action. A steward is never limited. ALPHADECK_ALLOWANCE_<ACTION>_PER_DAY.
    # V2 W7b reviewed the defaults down to one person's real day (docker-compose.yml passes each with the SAME
    # fallback: tests/domain/test_settings.py checks they agree).
    allowance_extract_per_day: int = (
        300  # GET /workbench/securities/{id}/extract (purity only for a user, W7a)
    )
    # each new name a promote's or a fund/SPAC attach's fast lane loads at once ("new names loaded at once"; when
    # spent, the new names go to the onboarding queue instead). The key keeps its name; no user route pulls prices.
    allowance_price_pull_per_day: int = 200
    allowance_holdings_per_day: int = 200  # GET /workbench/securities/{id}/etf-holdings
    allowance_chain_draft_per_day: int = 20  # POST /workbench/theses/{id}/draft-chain
    # POST /workbench/theses/{id}/terms, .../recommend-tiers and POST /build/blueprint, one shared count
    allowance_term_run_per_day: int = 50
    # V2 W5b: POST /value-flags, a user's flag on a share count or cash/burn (each flag sends the steward one Slack
    # message). A withdrawal never refunds; a flag raised again spends a unit. ALPHADECK_ALLOWANCE_FLAG_PER_DAY.
    allowance_flag_per_day: int = 50

    # --- V2 W7c: the WORKSPACE CAPS a NEW workspace gets (app/workspace_caps.py, docs/AUTH.md §Workspace caps) ---
    # Written into ``tenant.cap_*`` (migration 0203) when ``python -m pipeline.users create`` makes a workspace; an
    # existing workspace keeps its own caps (NULL = no cap), changed per workspace by ``python -m pipeline.users
    # caps``. 0 here = the new workspace gets NO cap (NULL). docker-compose.yml passes each with the SAME fallback
    # (tests/domain/test_settings.py checks they agree). ALPHADECK_WORKSPACE_CAP_<CAP>_DEFAULT.
    workspace_cap_live_cards_default: int = Field(default=25, ge=0)  # live (non-archived) cards
    workspace_cap_companies_default: int = Field(
        default=500, ge=0
    )  # distinct companies on live cards
    workspace_cap_terms_per_card_default: int = Field(default=200, ge=0)  # search terms on one card

    # V2 W5b (decision W-c): the steward's Slack incoming webhook for users' flags
    # (ALPHADECK_STEWARD_SLACK_WEBHOOK_URL). Unset or blank = the env webhook (SLACK_WEBHOOK_URL); neither = one log
    # line per flag. A flag's note is private to its user and the steward, so every reader of this channel must be
    # a steward. A webhook URL is a credential: it is never logged.
    steward_slack_webhook_url: str | None = None

    @field_validator("steward_slack_webhook_url", mode="before")
    @classmethod
    def _blank_steward_webhook_is_unset(cls, v: object) -> object:
        # compose passes `${ALPHADECK_STEWARD_SLACK_WEBHOOK_URL:-}` = "" when unset: that is "no steward webhook"
        return None if isinstance(v, str) and not v.strip() else v

    # The app's PUBLIC origin (ALPHADECK_PUBLIC_ORIGIN), e.g. https://deck.example.com. Set = the agent tools server
    # is mounted in this API at /mcp and the connector URL is advertised; UNSET (the default) = no /mcp, no
    # well-known document, nothing changes. https is required unless the host is loopback (dev:
    # http://localhost:8081). See docs/AGENT_TOOLS.md §Hosted endpoint.
    public_origin: str | None = None

    @field_validator("system_token", mode="before")
    @classmethod
    def _blank_system_token_is_unset(cls, v: object) -> object:
        # compose passes `${ALPHADECK_SYSTEM_TOKEN:-}` = "" when .env does not set it: that is "no system token",
        # never a token that matches an empty bearer.
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("public_origin", mode="before")
    @classmethod
    def _check_public_origin(cls, v: object) -> object:
        # compose passes `${ALPHADECK_PUBLIC_ORIGIN:-}` = "" when unset: that is "not hosted". Anything else must be
        # a bare origin (scheme + host [+ port]); a bad value fails boot loudly rather than mounting a wrong URL.
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError(
                "ALPHADECK_PUBLIC_ORIGIN must be a URL origin such as https://deck.example.com"
            )
        return check_public_origin(v)


def _is_loopback_host(host: str) -> bool:
    """``localhost`` or a loopback IP (the rule of ``agent_tools.client.loopback_base``, without its port rule)."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_public_origin(value: str) -> str | None:
    """``ALPHADECK_PUBLIC_ORIGIN``, normalized: blank -> None; whitespace and ONE trailing slash stripped; it must be
    a scheme + host (+ port) with no path, query, fragment or credentials; https, or http only on a loopback host.
    Raises ``ValueError`` otherwise."""
    value = value.strip()
    if not value:
        return None
    if value.endswith("/"):
        value = value[:-1]
    bad = ValueError(
        "ALPHADECK_PUBLIC_ORIGIN must be an origin such as https://deck.example.com "
        "(no path, query or fragment; http only on localhost)"
    )
    parsed = urlsplit(value)
    try:
        port = parsed.port  # an out-of-range or non-numeric port raises here
    except ValueError:
        raise bad from None
    del port
    if not parsed.scheme or not parsed.hostname or parsed.username or parsed.password:
        raise bad
    if parsed.path or parsed.query or parsed.fragment or "?" in value or "#" in value:
        raise bad
    if parsed.scheme == "https":
        return value
    if parsed.scheme == "http" and _is_loopback_host(parsed.hostname):
        return value
    raise bad


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """The cached ``Settings`` singleton for STABLE config (the LLM dials, base URLs, throttle, and the
    user-agent / OpenFIGI key). Reads the process env ONCE.

    Do NOT use this for ``DATABASE_URL`` / ``ANTHROPIC_API_KEY`` — those are read
    late at the edge (see the module docstring). A test that overrides an ``ALPHADECK_*`` field must call
    ``get_settings.cache_clear()`` after monkeypatching the env.
    """
    return Settings()

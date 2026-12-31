---
name: recall-rescore
description: >-
  Use when a change touches discovery, classification, filters, caps or term tiers, or when asked to re-score
  recall or run the answer key. Runs Build Studio discovery on dev and scores the saved run at CIK level.
---

<!-- Generated from .agents/skills/recall-rescore/SKILL.md by scripts/sync_agents.py; do not edit by hand. -->

# Recall re-score

Invariant 9 forbids a silently dropped name. This is its gate: a live Build Studio discovery run scored against the
committed answer key, `backend/tests/fixtures/recall_answer_key.py`. Read the fixture's header first: it carries the
bar and the operator's rulings. This is a live procedure, not a pytest.

## Guardrails

- Dev only, never prod. The run spends the model and EDGAR budget, and a steward's run writes company identity onto
  the shared master.
- Full recall, never trimmed: never cap, sample or shorten the run. A capped run cannot prove invariant 9.
- Never edit the fixture to make a score pass. It changes only when the ground truth does, an operator ruling
  recorded in its header.
- Score the run's own saved file, never the Inbox: the Inbox holds earlier runs' rows and keeps a decided name in
  its decided state, so it proves nothing about this run.
- A degraded run is not a score: retry until it is clean (Checks).
- A miss is investigated, never waved through as "probably noise".

## Steps

1. Bring up dev (the `dev-stack` skill) with `ALPHADECK_USER_AGENT` and `ANTHROPIC_API_KEY` in `.env.dev` (without
   the key the model steps fail open and the run under-counts). The card is the fixture's `PSYCHEDELIC_THESIS_ID`;
   find its owner.
2. Mint `$TOKEN` for that owner (another workspace's card answers 404) inside the dev backend container, never on
   the host (its default database URL is prod), and keep it out of the transcript:
   ```
   TOKEN=$(docker compose -f docker-compose.yml -f docker-compose.dev.yml -p alphadeck_dev --env-file .env.dev exec -T backend python -m pipeline.users token create --email <owner> --name rescore --write | sed -n 's/^token (shown once): //p' | tr -d '\r')
   ```
3. Note the card's terms, `GET /build/theses/<id>/terms` (count, SIGNAL/BROAD split): the run searches these rows.
4. Start the run, whole card, with a fresh tail sweep (a cached one repeats an earlier run's answer):
   ```
   curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"scope_segment": null, "include_tail_sweep": true, "force_fresh_sweep": true}' \
     http://localhost:8001/build/theses/<id>/discover
   ```
   It answers 202 with a `job_id`; a plain user spends one `chain_draft` allowance (429 when spent or at the global
   cap, 409 while the card has a run going). Poll `GET /build/theses/<id>/jobs/<job_id>` until `status` is `done`
   (`failed` carries an `error`).
5. `GET /build/theses/<id>/runs` names the run's file (the entry with this `job_id`). Copy it out of the container
   into a scratch directory outside the repo (it holds a user's card):
   ```
   docker compose -f docker-compose.yml -f docker-compose.dev.yml -p alphadeck_dev --env-file .env.dev exec -T backend cat /data/draft_runs/<id>/<run_id>.json > <scratch>/run.json
   ```
   Its `report` is the run's report; its `candidates` are every row the run found, each with `security_id`, `cik`
   (`null` when unresolved), `ticker`, `company_name` and `state`.
6. Score at CIK level with a scratch scorer outside the repo that imports `ANSWER` and `SURFACED_ONLY_CANARY`. Every
   candidate counts as surfaced, any state or tier. Fetch every ticker of the surfaced CIKs read-only,
   `bash scripts/prod-sql.sh --stack=dev "SELECT cik, ticker FROM security_master WHERE cik IN (...)"`: one CIK
   carries several ticker rows, so ticker-string equality miscounts. A company is recalled when any ticker in its
   group matches a ticker of a surfaced CIK or of an unresolved row.
7. Canaries are not counted: report whether each appears in the file, any state. One with no master row reaches a
   run only through the tail sweep, as an unresolved row (match its `ticker` or `company_name`); one that keeps its
   master row binds by CIK, and an inactive or ticker-less listing sorts to Inbox sub-tier 3b. A tail sweep that is
   not `ran` makes this report unreliable: say so.
8. Verdict: every `ANSWER` name surfaced. On a miss, name the company and the investigation before the change lands.

## Checks

- Clean run, from `report`: `efts_pages_ok` equals `efts_pages_attempted`; `efts_failed_terms`, `failed_nets`,
  `etf_unread` and `etf_lookup_failed` are empty; `tail_sweep_status` is `ran`; the file's `scope_segment` is `null`.
- `capped_terms` do not void a run (the fixture's capped-terms ruling): list them with the score. A miss on a run
  with capped terms is investigated against those terms first.
- Reported, not retried (a retry does not change them): `corpus_hits` (0 while the business corpus is empty), the
  `*_unbound_count`s, `fund_no_symbol_count`, `grounding_skipped_count`, `corpus_no_id_count`,
  `etf_nameless_count`, `tail_unparsed_count`, `enrich_skipped_count`, `enrich_fetched` of `enrich_attempted` and `grounded_count` of `grounding_attempted`. Rule each out on a miss.
- The report states the `job_id`, pages ok of attempted, `capped_terms`, `failed_nets`, `tail_sweep_status`, the count
  recalled of `ANSWER` and the canary result, all from the file.
- The diff leaves the fixture alone unless the operator ruled the ground truth changed.

## Stop and ask when

- Dev is down, or it lacks the key or the User-Agent.
- A clean run cannot be had after retries, or any name in `ANSWER` is missing.
- The operator has not said the fixture's ground truth changed.

## Model

[INVARIANTS], 9 "Recall is sacred". The run and its file: [BUILD_STUDIO].

[INVARIANTS]: ../../../docs/INVARIANTS.md
[BUILD_STUDIO]: ../../../docs/BUILD_STUDIO.md

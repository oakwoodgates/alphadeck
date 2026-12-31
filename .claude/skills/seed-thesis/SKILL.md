---
name: seed-thesis
description: >-
  Use when seeding a thesis card on the dev stack from a spec: create it with its terms, run Build Studio discovery
  and grade the result through the app's routes with a dev token. Prod needs the operator's go.
---

<!-- Generated from .agents/skills/seed-thesis/SKILL.md by scripts/sync_agents.py; do not edit by hand. -->

# Seed a thesis on dev

## Guardrails

- Dev (`:8001`) unless the operator says prod (`:8000`). Creating a card is a write, and a discovery run spends model
  calls.
- Every route except `/health` needs a token: send `-H "Authorization: Bearer $TOKEN"` on every call. The card is
  created in the token user's workspace, taken from the token and never from the body; another workspace's card
  answers 404.
- Mint the token inside the dev backend container, never on the host (the host's default database URL is prod), and
  keep it out of the transcript.
- A plain user's calls spend daily allowances: `term_run` (a drafted Blueprint), `chain_draft` (each discovery run)
  and `price_pull` (each new company a save loads at once). A steward is not counted, and a steward's discovery run
  also writes identity to the shared master.
- Workspace caps (live cards, companies, terms per card) refuse a save or term edit that would rise past them: 409,
  nothing written.
- Never seed a floodgate term as SIGNAL: a bare generic word (`bitcoin`, `crypto`), a two-to-four-character ticker or
  unit, any term near EFTS's result ceiling. A SIGNAL hit counts for much more in the Inbox tiers; collision-prone
  terms are BROAD.
- Recall over speed (invariant 9): never trim terms or caps to save cost. Caps are per tier and a capped term is
  flagged, never silently cut.
- Run stack commands from the main checkout, never a worktree. Copying a card to prod has no skill: stop and ask.

## Steps

1. Mint the token (`python -m pipeline.users list` in the same container names the users):

   ```bash
   TOKEN=$(docker compose -f docker-compose.yml -f docker-compose.dev.yml -p alphadeck_dev --env-file .env.dev exec -T backend python -m pipeline.users token create --email <dev user> --name seed --write | sed -n 's/^token (shown once): //p' | tr -d '\r')
   ```

2. Create the card and its terms in one call, `POST /build/commit-blueprint`, body
   `{"mode": "single_card", "name": "...", "narrative": "...", "umbrella_terms": [{"term": "...", "tier": "signal"},
   {"term": "...", "tier": "broad"}]}`. Card-wide terms go in `umbrella_terms`; a value-chain link and its own terms
   go in `links` (`{"label": "...", "descriptor": "...", "role": "direct", "terms": [...]}`). Optional:
   `anchor_tickers` and `anchor_etfs` (each must already be in the master; a new one spends `price_pull`),
   `draft_catalysts`, `draft_kill_criteria`. No model call and no allowance of its own. Keep `cards[0].thesis_id`.
   To have the model propose links and terms first, `POST /build/blueprint` with the name and narrative (spends
   `term_run`) and send back what you keep.

   ```bash
   curl -s -X POST http://localhost:8001/build/commit-blueprint -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d @card.json
   ```

3. Read the terms back with `GET /build/theses/{id}/terms` and confirm the count and the SIGNAL/BROAD split. Replace
   them with `PUT /build/theses/{id}/terms`, body `{"terms": [{"term": "...", "tier": "signal", "scope_segment":
   null}]}` (no model call, no allowance). `POST /build/theses/{id}/terms/probe` with `{"terms": [], "persist":
   true}` checks each term's EFTS hit count (uncounted).
4. Optional lists: `PUT /theses/{id}/catalysts`, `PUT /theses/{id}/kill-criteria`, `PUT /theses/{id}/exclusions`.
5. Start discovery with `POST /build/theses/{id}/discover`, body
   `{"scope_segment": null, "include_tail_sweep": true, "force_fresh_sweep": false}` (a link's label in
   `scope_segment` searches that link's terms only). It answers 202 with a `job_id`. Poll
   `GET /build/theses/{id}/jobs/{job_id}` every few seconds until `done` or `failed`; a full run takes minutes. The
   run adds its names to the card's Inbox, never its basket, and its saved file is written under
   `data/draft_runs/<id>/`.

   ```bash
   curl -s -X POST http://localhost:8001/build/theses/$ID/discover -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d '{"include_tail_sweep": true}'
   curl -s http://localhost:8001/build/theses/$ID/jobs/$JOB -H "Authorization: Bearer $TOKEN"
   ```

6. Grade the run (see Checks). The user triages the Inbox and builds the basket in Build Studio.

## Checks

- Counts, from the job's `result_json`: `tier1_count`, `tier2_count`, `tier3_count` and `unresolved_count`. The
  Inbox itself: `GET /build/theses/{id}/studio`.
- The report: `efts_pages_ok` of `efts_pages_attempted`, `efts_failed_terms`, `capped_terms`, `empty_terms`,
  `failed_nets`, `etf_unread`, `tail_sweep_status` and `grounded_count` of `grounding_attempted`. Re-run a degraded
  run before trusting it: a gap graded as truth is a silent drop.
- Recall floor: did the expected core companies reach Tier 1 or 2? Tail: names beyond your key. Flood: funds and
  other exchange-traded products should be a minority.
- With a committed answer key, run the `recall-rescore` skill.
- No fit summary states a number.

## Stop and ask when

- The target is prod, or the token's workspace is not the one you expected.
- A call answers 429 (an allowance or the discovery capacity) or 409 (a workspace cap or a running discovery); do
  not loop.
- The run fails twice ("Discovery could not complete"), or failed pages remain after a re-run.
- A SIGNAL term reaches its cap.
- You want to raise a discovery cap or a model dial (`llm_decompose_max_tokens`, `draft_job_running_ttl_s`). Compose
  does not pass the model dials.

## Model

[docs/BUILD_STUDIO.md](../../../docs/BUILD_STUDIO.md): the card, its terms, discovery and the Inbox.
[docs/DISCOVERY.md](../../../docs/DISCOVERY.md): the term tiers and the search.

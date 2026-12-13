-- Alpha Deck — the steward's model routing (docs/DATA_FLOW.md, "Switching a seam's provider or model"): one
-- APPEND-ONLY table of which provider and model each LLM seam runs on.
--
-- WHY. Each seam (llm/seams.py SEAMS: flag, decompose, research, keyword, tier_rec, purity) reads its model and
-- max-tokens dials from the env at process start, so switching one (for example while a provider's API is down)
-- needed an .env edit and a backend recreate. The Admin page's Model routing tab now appends a row here instead.
--
-- RESOLUTION. The route in force for a seam is its NEWEST row (recorded_at, then id). A row with `model_setting`
-- overrides the seam's env model dial (always stored as `provider:model`); its `max_tokens`, when set, overrides
-- the max-tokens dial. A row with `model_setting` NULL clears the override: the env dials apply again. Precedence:
-- this table's row in force, then the env dial, then the Settings default. The lookup runs each time a seam client
-- is built (app/llm_routing.py), outside backend/llm, which imports no database module.
--
-- ATTRIBUTION. `set_by` is the steward's user id (app_user.id), with no foreign key, so a TRUNCATE of app_user in a
-- test never cascades into, or locks, this table; the readout joins app_user for the email when the row exists.
--
-- Nothing updates or deletes a row: a change or a clear is a new row (`no_update`, 0001's raise_no_update()).
-- Platform-wide, not a fact and not a workspace's: no tenant_id; domain/scopes.py names it `platform` in
-- UNSCOPED_TABLES, like sec_request_budget. No automatic failover writes here: only a steward's action does.
--
-- Depends on 0001 (raise_no_update). Additive + idempotent (CREATE ... IF NOT EXISTS; triggers DROP-then-CREATE).

CREATE TABLE IF NOT EXISTS llm_seam_route (
    id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    seam           text        NOT NULL CHECK (length(btrim(seam)) > 0 AND length(seam) <= 40),
    model_setting  text        NULL CHECK (model_setting IS NULL OR (length(btrim(model_setting)) > 0
                                                                     AND length(model_setting) <= 200)),
    max_tokens     integer     NULL CHECK (max_tokens IS NULL OR max_tokens BETWEEN 1 AND 64000),
    set_by         uuid        NOT NULL,
    note           text        NULL CHECK (note IS NULL OR length(note) <= 500),
    recorded_at    timestamptz NOT NULL DEFAULT now(),
    -- a clearing row carries no ceiling of its own: the env dial applies again
    CONSTRAINT llm_seam_route_clear_has_no_ceiling CHECK (model_setting IS NOT NULL OR max_tokens IS NULL)
);

-- the route in force per seam: one index scan for the newest row
CREATE INDEX IF NOT EXISTS ix_llm_seam_route_seam_recorded
    ON llm_seam_route (seam, recorded_at DESC, id DESC);
-- the recent history, all seams
CREATE INDEX IF NOT EXISTS ix_llm_seam_route_recorded ON llm_seam_route (recorded_at DESC);

DROP TRIGGER IF EXISTS no_update ON llm_seam_route;
CREATE TRIGGER no_update BEFORE UPDATE ON llm_seam_route
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

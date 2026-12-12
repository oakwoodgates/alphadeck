-- Alpha Deck — the model check on a routing row (docs/DATA_FLOW.md, "Switching a seam's provider or model").
--
-- WHY. The Model routing tab accepted `anthropic:gpt-6.3-astra`, a model id that provider does not have, and every
-- call on that route would have failed open, quietly. A save now asks the provider's models listing whether the id
-- exists (one GET, never a model call; llm/providers check_model). A "not found" answer refuses the save, so it is
-- never stored. A check that could not be completed (no key, a timeout, an auth error, no models route) still
-- saves, because a switch is often made during an incident, and the row says so instead of passing it off as good.
--
-- WHAT. Two columns on llm_seam_route (0237), written on the row at insert and never updated (the table's
-- `no_update` trigger stands): `model_check` is 'found' or 'unverified'; `model_check_detail` is the one plain
-- sentence the check gave (never a key, never a provider's response body). A clearing row has both NULL, and so
-- does every row written before this migration (shown as "not checked").
--
-- Additive + idempotent (ADD COLUMN IF NOT EXISTS; constraints DROP-then-ADD).

ALTER TABLE llm_seam_route ADD COLUMN IF NOT EXISTS model_check text NULL;
ALTER TABLE llm_seam_route ADD COLUMN IF NOT EXISTS model_check_detail text NULL;

ALTER TABLE llm_seam_route DROP CONSTRAINT IF EXISTS llm_seam_route_model_check_status;
ALTER TABLE llm_seam_route ADD CONSTRAINT llm_seam_route_model_check_status
    CHECK (model_check IS NULL OR model_check IN ('found', 'unverified'));

ALTER TABLE llm_seam_route DROP CONSTRAINT IF EXISTS llm_seam_route_model_check_detail_len;
ALTER TABLE llm_seam_route ADD CONSTRAINT llm_seam_route_model_check_detail_len
    CHECK (model_check_detail IS NULL OR length(model_check_detail) <= 400);

-- a clearing row carries no check; a detail never stands without its status
ALTER TABLE llm_seam_route DROP CONSTRAINT IF EXISTS llm_seam_route_model_check_shape;
ALTER TABLE llm_seam_route ADD CONSTRAINT llm_seam_route_model_check_shape
    CHECK ((model_setting IS NOT NULL OR model_check IS NULL)
           AND (model_check IS NOT NULL OR model_check_detail IS NULL));

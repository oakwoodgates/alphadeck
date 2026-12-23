-- 0244 — the nightly's retry of a first data load that failed or never finished
-- (`pipeline/onboard_retry.py`; docs/INGEST.md, "Cold names (onboarding)").
--
--   nightly_retries    — how many nights the nightly has tried this name's load again. At the bound the name is
--                        `failed` and is not tried again until the steward's Retry sets this back to 0.
--   last_retry_asof    — the as-of of the newest night that tried it: a second pass for one night does not try twice.
--
-- `security_onboarding` is operational state updated in place, never a fact. Additive and idempotent; every existing
-- row starts at 0 nights. The inverse, by hand, after a backup:
--   ALTER TABLE security_onboarding DROP COLUMN nightly_retries, DROP COLUMN last_retry_asof;
--   then remove the 0244_onboarding_nightly_retry.sql row from schema_migrations.

ALTER TABLE security_onboarding
    ADD COLUMN IF NOT EXISTS nightly_retries integer NOT NULL DEFAULT 0 CHECK (nightly_retries >= 0),
    ADD COLUMN IF NOT EXISTS last_retry_asof date;

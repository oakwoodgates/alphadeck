-- 0242 — the editions RESET: retire every stored edition of one workspace without deleting a row
-- (docs/EDITIONS.md, "Resetting a workspace to Edition 0").
--
-- WHY. The operator is still shaping the platform and wants a workspace's re-run editions out of sight and out of
-- the counts, more than once, with nothing deleted (the safety rule: nothing deletes from the editions store).
--
-- WHAT.
--   edition.generation  the workspace's reset count when the edition was published (0 before any reset). Written
--                       once at insert like every other column; existing rows take 0. An edition is RETIRED when its
--                       generation is below the workspace's current one; every read of the store
--                       (`repositories.editions_repo`) names the current generation, so a retired edition is never
--                       listed, defaulted to, paged, cut from or reachable by number.
--   edition_reset       one row per reset, APPEND-ONLY. `generation` is the generation the reset STARTS (1, 2, ...):
--                       the editions of generation `generation - 1` are the ones it retired, so each retired set is
--                       named by the reset that retired it. `at` the database instant, `detail` the retired editions
--                       (id, number, label) and the CLI's counts. The workspace's current generation is
--                       max(generation), or 0 with no row.
--   The number constraint widens from UNIQUE (tenant_id, number) to UNIQUE (tenant_id, generation, number), so the
--   first edition after a reset is Edition 1 again. Built before the old constraint is dropped, in the runner's one
--   transaction; every existing row has generation 0, so the new key cannot fail where the old one held.
--
-- Additive: no row is rewritten or deleted. Idempotent (IF NOT EXISTS; the constraint swap guarded; the trigger
-- DROP-then-CREATE).
--
-- The inverse, by hand, after a backup (it fails once a reset reused a number: that is the point of the reset):
--   ALTER TABLE edition ADD CONSTRAINT edition_number_per_tenant UNIQUE (tenant_id, number);
--   ALTER TABLE edition DROP CONSTRAINT edition_number_per_generation;
--   ALTER TABLE edition DROP COLUMN generation; DROP TABLE edition_reset;
--   DELETE FROM schema_migrations WHERE filename = '0242_edition_reset.sql';

ALTER TABLE edition ADD COLUMN IF NOT EXISTS generation int NOT NULL DEFAULT 0 CHECK (generation >= 0);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'edition_number_per_generation') THEN
        ALTER TABLE edition
            ADD CONSTRAINT edition_number_per_generation UNIQUE (tenant_id, generation, number);
    END IF;
END $$;
ALTER TABLE edition DROP CONSTRAINT IF EXISTS edition_number_per_tenant;

CREATE TABLE IF NOT EXISTS edition_reset (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid        NOT NULL REFERENCES tenant (id),
    generation  int         NOT NULL CHECK (generation >= 1),
    at          timestamptz NOT NULL DEFAULT now(),
    detail      jsonb       NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT edition_reset_one_per_generation UNIQUE (tenant_id, generation)
);

DROP TRIGGER IF EXISTS no_update ON edition_reset;
CREATE TRIGGER no_update BEFORE UPDATE ON edition_reset
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

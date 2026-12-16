-- 0243 — the editions PURGE: the one path allowed to delete from the editions store
-- (docs/EDITIONS.md, "Purging retired editions"; docs/INVARIANTS.md, invariant 12, "The one exception").
--
-- WHY. A reset (0242) retires a workspace's editions and deletes nothing, so the retired rows stay in the store.
-- At launch the operator wants a workspace at Edition 0 with no bloat. The operator approved one exception to the
-- no-delete rule: the operator's purge command, one named workspace at a time, retired editions only, after a
-- backup. No other path may delete from the store.
--
-- WHAT.
--   edition_purge   one row per purge, APPEND-ONLY and never deleted: the permanent record of what went and when.
--                   `generation` is the workspace's current generation at the purge (every edition below it went),
--                   `at` the database instant, `detail` the purged editions (id, generation, number, label, pages),
--                   the rows deleted per table and the counts before and after.
--   purge_only      a BEFORE DELETE guard on `edition`: a row is deleted only when the transaction names its
--                   workspace in `alphadeck.edition_purge` (set by `editions/purge.py` alone) AND the row is retired
--                   (its generation is below the workspace's current one). A current edition can never be deleted,
--                   by the purge or any other path. Its child rows (event, entry, page, ink, cause) cascade with it
--                   through the 0063/0064/0065 foreign keys. TRUNCATE (the test fixture's reset) fires no row trigger.
--
-- Additive: no row is rewritten or deleted here. Idempotent (IF NOT EXISTS; triggers DROP-then-CREATE).
--
-- The inverse, by hand, after a backup:
--   DROP TRIGGER purge_only ON edition; DROP FUNCTION edition_purge_only(); DROP TABLE edition_purge;
--   then remove the 0243_edition_purge.sql row from schema_migrations.

CREATE TABLE IF NOT EXISTS edition_purge (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   uuid        NOT NULL REFERENCES tenant (id),
    generation  int         NOT NULL CHECK (generation >= 1),
    at          timestamptz NOT NULL DEFAULT now(),
    detail      jsonb       NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS ix_edition_purge_tenant ON edition_purge (tenant_id, at);

DROP TRIGGER IF EXISTS no_update ON edition_purge;
CREATE TRIGGER no_update BEFORE UPDATE ON edition_purge
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();
DROP TRIGGER IF EXISTS no_delete ON edition_purge;
CREATE TRIGGER no_delete BEFORE DELETE ON edition_purge
    FOR EACH ROW EXECUTE FUNCTION raise_no_delete();

CREATE OR REPLACE FUNCTION edition_purge_only() RETURNS trigger AS $$
BEGIN
    IF coalesce(current_setting('alphadeck.edition_purge', true), '') <> OLD.tenant_id::text THEN
        RAISE EXCEPTION
            'edition % is deleted only by the operator''s purge of its own workspace (python -m editions.run purge)',
            OLD.id;
    END IF;
    IF OLD.generation >= (SELECT coalesce(max(r.generation), 0) FROM edition_reset r
                          WHERE r.tenant_id = OLD.tenant_id) THEN
        RAISE EXCEPTION
            'edition % is in its workspace''s current generation; only a retired edition is purged', OLD.id;
    END IF;
    RETURN OLD;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS purge_only ON edition;
CREATE TRIGGER purge_only BEFORE DELETE ON edition
    FOR EACH ROW EXECUTE FUNCTION edition_purge_only();

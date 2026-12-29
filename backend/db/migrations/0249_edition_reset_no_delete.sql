-- Alpha Deck: an ``edition_reset`` row can no longer be deleted.
--
-- WHY. The table (0242) refuses an UPDATE only. A workspace's current generation is the newest reset row's, so
-- deleting one would bring retired editions back and let the purge guard (0243) read the wrong generation. Its
-- sibling ``edition_purge`` already refuses both.
--
-- Additive: no row changes. Idempotent (DROP-then-CREATE). TRUNCATE (the test fixture's reset) fires no row trigger.
--
-- The inverse, by hand: DROP TRIGGER no_delete ON edition_reset;
--   then remove the 0249_edition_reset_no_delete.sql row from schema_migrations.

DROP TRIGGER IF EXISTS no_delete ON edition_reset;
CREATE TRIGGER no_delete BEFORE DELETE ON edition_reset
    FOR EACH ROW EXECUTE FUNCTION raise_no_delete();

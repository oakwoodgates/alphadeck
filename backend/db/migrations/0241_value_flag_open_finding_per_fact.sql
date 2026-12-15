-- 0241 — value_flag: one open AUDIT FINDING per share-count fact, not per value (docs/VALUE_FLAGS.md, "Audit findings").
--
-- WHY. 0202's `ux_value_flag_one_open` allowed ONE open row per (user_id, security_id, value_type, value_ref). An
-- audit finding is filed under the steward who ran the audit (0228), so a finding on a share count the machine has
-- since REPLACED (its `seen_fact_id` is no longer the fact shown) blocked that steward's finding on the count shown
-- now, and it could not be honestly closed as `fixed` (no steward decision replaced it). A finding is about one fact.
--
-- WHAT. The one index becomes two partial unique indexes:
--   ux_value_flag_one_open_user   — origin <> 'audit' (a user's flag): exactly 0202's rule, one open row per
--                                   (user_id, security_id, value_type, value_ref).
--   ux_value_flag_one_open_audit  — origin = 'audit': one open row per (user_id, security_id, value_type, value_ref,
--                                   seen_fact_id). A NULL `seen_fact_id` (a finding raised when no value was shown;
--                                   the audit never commits one, but a reopen copies what it saw) is COALESCEd to the
--                                   all-zero uuid, so at most ONE such open row per value, never one per NULL.
-- Created before the old index is dropped, in the runner's one transaction. A table that satisfies 0202's index
-- satisfies both (each is the old key, or the old key plus a column, over a subset of the rows), so the build cannot
-- fail on existing rows. No row is rewritten or deleted; the closed-once trigger (0202) is untouched.
--
-- Idempotent: CREATE UNIQUE INDEX IF NOT EXISTS; DROP INDEX IF EXISTS.
--
-- The inverse, by hand, after a backup (it fails while two open findings share a value: close one first):
--   CREATE UNIQUE INDEX ux_value_flag_one_open
--       ON value_flag (user_id, security_id, value_type, value_ref) WHERE closed_at IS NULL;
--   DROP INDEX ux_value_flag_one_open_user; DROP INDEX ux_value_flag_one_open_audit;
--   DELETE FROM schema_migrations WHERE filename = '0241_value_flag_open_finding_per_fact.sql';

CREATE UNIQUE INDEX IF NOT EXISTS ux_value_flag_one_open_user
    ON value_flag (user_id, security_id, value_type, value_ref)
    WHERE closed_at IS NULL AND origin <> 'audit';

CREATE UNIQUE INDEX IF NOT EXISTS ux_value_flag_one_open_audit
    ON value_flag (
        user_id,
        security_id,
        value_type,
        value_ref,
        COALESCE(seen_fact_id, '00000000-0000-0000-0000-000000000000'::uuid)
    )
    WHERE closed_at IS NULL AND origin = 'audit';

DROP INDEX IF EXISTS ux_value_flag_one_open;

-- 0228 — value_flag.origin: a user's flag or an audit finding (docs/VALUE_FLAGS.md, "Audit findings").
--
-- WHAT. One column on the flag table (0202, 0210, 0211):
--   * origin text NOT NULL, 'user' | 'audit'. 'user': a plain user's flag (POST /value-flags). 'audit': a finding the
--     share-count audit raised (`python -m pipeline.verify_values audit --apply --as <steward>`), filed under the
--     steward who ran it. NO DEFAULT after this file: every writer names the origin (platform_values/flags.py).
--   * 0210's reopen trigger now also refuses a reopen that changes the origin: a reopen copies it.
--
-- BACKFILL. Before this file the table had no origin, and every row read as a user's. A row is stamped 'audit' only
-- where two stored facts agree: its note starts with `Audit:` (the audit always writes it) AND its raiser's role is
-- `super_admin` (the user route refuses a steward; `--as` must be one). A row where only ONE of the two holds RAISEs
-- with both counts and the query that lists them, and nothing is stamped: a person decides each such row.
-- A closed row is never edited (0202's closed-once trigger). This one-time origin stamp is the exception, signed off
-- by the operator (2026-12-04): the trigger is disabled around ONE counted UPDATE and enabled again, and a count
-- that differs from the rows derived beforehand rolls everything back (the 0042 precedent).
--
-- DEPLOY. A RAISE here fails the backend's boot (the boot runs the migrations), so the backend stays down until the
-- rows are decided. Before deploying, run the read-only pre-check on prod and see 0 mismatched rows:
--   SELECT f.id, u.email, u.role, left(f.note, 40) AS note_start, f.closed_at
--     FROM value_flag f JOIN app_user u ON u.id = f.user_id
--    WHERE starts_with(coalesce(f.note, ''), 'Audit:') <> (u.role = 'super_admin');
--
-- Idempotent: ADD COLUMN IF NOT EXISTS; the check added only when absent; the stamp's predicate names
-- origin = 'user', so a re-run stamps 0 rows; the trigger function CREATE OR REPLACE.
--
-- The inverse, by hand, after a backup:
--   ALTER TABLE value_flag DROP CONSTRAINT value_flag_origin_known;
--   ALTER TABLE value_flag DROP COLUMN origin;
--   (then re-run 0210's CREATE OR REPLACE FUNCTION value_flag_reopen_shape)
--   DELETE FROM schema_migrations WHERE filename = '0228_value_flag_origin.sql';

ALTER TABLE value_flag ADD COLUMN IF NOT EXISTS origin text NOT NULL DEFAULT 'user';
ALTER TABLE value_flag ALTER COLUMN origin DROP DEFAULT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'value_flag_origin_known' AND conrelid = 'value_flag'::regclass
    ) THEN
        ALTER TABLE value_flag ADD CONSTRAINT value_flag_origin_known CHECK (origin IN ('user', 'audit'));
    END IF;
END
$$;

DO $$
DECLARE
    note_only    bigint;
    steward_only bigint;
    expected     bigint;
    stamped      bigint;
BEGIN
    SELECT count(*) FILTER (WHERE starts_with(coalesce(f.note, ''), 'Audit:') AND u.role <> 'super_admin'),
           count(*) FILTER (WHERE NOT starts_with(coalesce(f.note, ''), 'Audit:') AND u.role = 'super_admin'),
           count(*) FILTER (WHERE starts_with(coalesce(f.note, ''), 'Audit:') AND u.role = 'super_admin'
                              AND f.origin = 'user')
      INTO note_only, steward_only, expected
      FROM value_flag f JOIN app_user u ON u.id = f.user_id;

    IF note_only > 0 OR steward_only > 0 THEN
        RAISE EXCEPTION
            'value_flag.origin backfill: % row(s) carry an Audit: note from a non-steward raiser and % row(s) a '
            'steward raiser without an Audit: note; nothing stamped. List them (read-only): SELECT f.id, u.email, '
            'u.role, left(f.note, 40), f.closed_at FROM value_flag f JOIN app_user u ON u.id = f.user_id WHERE '
            'starts_with(coalesce(f.note, ''''), ''Audit:'') <> (u.role = ''super_admin'');',
            note_only, steward_only;
    END IF;

    ALTER TABLE value_flag DISABLE TRIGGER value_flag_closed_once;
    UPDATE value_flag f
       SET origin = 'audit'
      FROM app_user u
     WHERE u.id = f.user_id
       AND f.origin = 'user'
       AND starts_with(coalesce(f.note, ''), 'Audit:')
       AND u.role = 'super_admin';
    GET DIAGNOSTICS stamped = ROW_COUNT;
    ALTER TABLE value_flag ENABLE TRIGGER value_flag_closed_once;

    IF stamped <> expected THEN
        RAISE EXCEPTION
            'value_flag.origin backfill: derived % audit row(s) but stamped %; rolling back', expected, stamped;
    END IF;
    RAISE NOTICE 'value_flag.origin: stamped % audit finding(s)', stamped;
END
$$;

-- a reopen copies the reopened flag's identity, its origin included, and reopens only a steward's close
CREATE OR REPLACE FUNCTION value_flag_reopen_shape() RETURNS trigger AS $$
DECLARE
    t value_flag%ROWTYPE;
BEGIN
    IF NEW.reopens IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT * INTO t FROM value_flag WHERE id = NEW.reopens;
    IF NOT FOUND THEN
        RETURN NEW;  -- an unknown id: the foreign key refuses it
    END IF;
    IF t.closed_at IS NULL THEN
        RAISE EXCEPTION 'value_flag: % is open, so it cannot be reopened', NEW.reopens;
    END IF;
    IF t.outcome = 'withdrawn' THEN
        RAISE EXCEPTION 'value_flag: % was withdrawn by its user; only a steward''s close is reopened', NEW.reopens;
    END IF;
    IF t.user_id IS DISTINCT FROM NEW.user_id
       OR t.security_id IS DISTINCT FROM NEW.security_id
       OR t.value_type IS DISTINCT FROM NEW.value_type
       OR t.value_ref IS DISTINCT FROM NEW.value_ref
       OR t.origin IS DISTINCT FROM NEW.origin THEN
        RAISE EXCEPTION 'value_flag: a reopen must keep the user, company, value and origin of %', NEW.reopens;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

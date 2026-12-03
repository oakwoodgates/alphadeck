-- Alpha Deck — the INSIDER HISTORY data flag: an APPEND-ONLY log of the steward's statement that a security's
-- stored insider history, before a cutoff date, holds trades in OTHER securities of the same issuer.
--
-- WHY. Some issuers have one SEC CIK and several economically different listed stocks (tracking stocks: one
-- stock per business). The Form 4 leg stores every Form 4 of a CIK under each ingested security of that CIK, so
-- one tracker's insider history holds the other trackers' trades too. They are common stock, so the non-common
-- title screen (domain/insider_instrument.py) rightly keeps them. When the other trackers later split off into
-- their own companies, the history after that date is clean. The steward records the security, the cutoff and a
-- short note; the data flag reader (pipeline/data_flags.py) and the filings reader show it, grayed and labeled,
-- wherever that history is read. A flag, never a screen: nothing here changes a call, a detector or a stored fact.
--
-- Reversing is APPENDING an `undo` row that names the set row (WB#1); setting it again after an undo appends a
-- new `set` row. At most one set row stands per security (the one writer refuses a second under the master
-- row's lock). `set_by` holds the steward's email; only the steward's routes read it.
--
-- DATA scope (domain/scopes.py): `tenant_id` is copied from the master row by the one writer
-- (repositories/insider_history_data_flag_repo.py). ON DELETE CASCADE on security_id: a master row that goes
-- takes its flags with it; nothing else deletes.
--
-- Additive + idempotent (CREATE ... IF NOT EXISTS; triggers DROP-then-CREATE, functions OR REPLACE).

CREATE TABLE IF NOT EXISTS insider_history_data_flag (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid        NOT NULL REFERENCES tenant (id),
    security_id  uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    action       text        NOT NULL CHECK (action IN ('set', 'undo')),
    cutoff       date        NOT NULL,
    note         text        NOT NULL,
    set_by       text        NOT NULL,
    undoes       uuid        NULL REFERENCES insider_history_data_flag (id) ON DELETE CASCADE,
    recorded_at  timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT insider_history_data_flag_undo_pairing CHECK ((action = 'undo') = (undoes IS NOT NULL)),
    CONSTRAINT insider_history_data_flag_note CHECK (length(btrim(note)) > 0 AND length(note) <= 500)
);

CREATE INDEX IF NOT EXISTS ix_insider_history_data_flag_security
    ON insider_history_data_flag (security_id, recorded_at);
-- at most ONE undo per set row: "standing" stays a single NOT EXISTS
CREATE UNIQUE INDEX IF NOT EXISTS ux_insider_history_data_flag_one_undo
    ON insider_history_data_flag (undoes) WHERE undoes IS NOT NULL;

-- An undo reverses a set row of the SAME security — never another undo.
CREATE OR REPLACE FUNCTION insider_history_data_flag_check_undo() RETURNS trigger AS $$
DECLARE
    target_security uuid;
    target_action   text;
BEGIN
    IF NEW.undoes IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT security_id, action INTO target_security, target_action
      FROM insider_history_data_flag WHERE id = NEW.undoes;
    IF target_action = 'undo' THEN
        RAISE EXCEPTION 'insider_history_data_flag: an undo cannot undo another undo (%)', NEW.undoes;
    END IF;
    IF target_security IS DISTINCT FROM NEW.security_id THEN
        RAISE EXCEPTION 'insider_history_data_flag: an undo must name a set row of the same security (%)',
            NEW.undoes;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS check_undo ON insider_history_data_flag;
CREATE TRIGGER check_undo BEFORE INSERT ON insider_history_data_flag
    FOR EACH ROW EXECUTE FUNCTION insider_history_data_flag_check_undo();

-- Append-only, the same real DB guard as `calls` / `security_predecessor` (raise_no_update() from 0001)
DROP TRIGGER IF EXISTS no_update ON insider_history_data_flag;
CREATE TRIGGER no_update BEFORE UPDATE ON insider_history_data_flag
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

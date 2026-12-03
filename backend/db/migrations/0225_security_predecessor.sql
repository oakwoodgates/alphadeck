-- Alpha Deck — the PREDECESSOR-CIK link (S31): an APPEND-ONLY side table that links a security to the CIK of
-- the company it succeeded, so its filing legs read the predecessor's filings too.
--
-- WHY. A successor issuer (Exchange Act Rule 12g-3: a holding-company reorganization or a redomicile) files
-- under a NEW CIK and keeps the ticker; its first report is an 8-K12B / 8-K12G3, and the predecessor then
-- deregisters (a 15-12B / 15-12G / 15-15D). EDGAR keeps every filing the predecessor ever made under the OLD
-- CIK, so a security whose master row carries the new CIK reads a company born on the succession date: no
-- 10-K, no 10-Q, no Form 4 from before it. The T7 Adopt (0049) re-points ONE row in place and keeps the
-- facts it already held; this link covers the rest — a row the company list inserted for the new CIK beside
-- the old one, and a fresh ingest of a re-pointed row.
--
-- A link is the STEWARD's decision (invariant #10): the nightly detector (pipeline/successor_cik.py)
-- RECOMMENDS one from exact identifiers only (the security's own 8-K12B, a sibling master row on another
-- CIK holding the same ticker that SEC's ticker map no longer lists — invariant #11); nothing links until a
-- person confirms. A standing, un-undone T7 adopt already counts as a confirmed predecessor and needs no row
-- here (securities/cik_lineage.py reads both).
--
-- Reversing is APPENDING an `undo` row that names the link (WB#1); the filings a link brought in stay stored
-- (append-only facts) and the readers screen them out again through the lineage. `basis` names the author
-- (operator:link-predecessor / operator:link-typed / operator:undo); `detail` carries the evidence the link
-- rested on (the pass, the succession filing, the sibling row, the predecessor's Form 15).
--
-- DATA scope (domain/scopes.py), like security_cik_change: `tenant_id` is copied from the master row by the
-- one writer (repositories/predecessor_link_repo.py). ON DELETE CASCADE on security_id: a master row that goes
-- takes its links with it; nothing else deletes.
--
-- Additive + idempotent (CREATE ... IF NOT EXISTS; triggers DROP-then-CREATE, functions OR REPLACE).

CREATE TABLE IF NOT EXISTS security_predecessor (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        uuid        NOT NULL REFERENCES tenant (id),
    security_id      uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    action           text        NOT NULL CHECK (action IN ('link', 'undo')),
    predecessor_cik  text        NOT NULL CHECK (predecessor_cik ~ '^[0-9]{10}$'),
    successor_cik    text        NOT NULL CHECK (successor_cik ~ '^[0-9]{10}$'),
    basis            text        NOT NULL,
    detail           jsonb       NOT NULL DEFAULT '{}'::jsonb,
    undoes           uuid        NULL REFERENCES security_predecessor (id) ON DELETE CASCADE,
    created_at       timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT security_predecessor_undo_pairing CHECK ((action = 'undo') = (undoes IS NOT NULL)),
    CONSTRAINT security_predecessor_not_self CHECK (predecessor_cik <> successor_cik)
);

CREATE INDEX IF NOT EXISTS ix_security_predecessor_security
    ON security_predecessor (security_id, created_at);
-- at most ONE undo per link: "standing" stays a single NOT EXISTS
CREATE UNIQUE INDEX IF NOT EXISTS ux_security_predecessor_one_undo
    ON security_predecessor (undoes) WHERE undoes IS NOT NULL;

-- An undo reverses a link of the SAME security and the same predecessor — never another undo.
CREATE OR REPLACE FUNCTION security_predecessor_check_undo() RETURNS trigger AS $$
DECLARE
    target_security uuid;
    target_action   text;
    target_cik      text;
BEGIN
    IF NEW.undoes IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT security_id, action, predecessor_cik INTO target_security, target_action, target_cik
      FROM security_predecessor WHERE id = NEW.undoes;
    IF target_action = 'undo' THEN
        RAISE EXCEPTION 'security_predecessor: an undo cannot undo another undo (%)', NEW.undoes;
    END IF;
    IF target_security IS DISTINCT FROM NEW.security_id OR target_cik IS DISTINCT FROM NEW.predecessor_cik THEN
        RAISE EXCEPTION 'security_predecessor: an undo must name a link of the same security and predecessor (%)',
            NEW.undoes;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS check_undo ON security_predecessor;
CREATE TRIGGER check_undo BEFORE INSERT ON security_predecessor
    FOR EACH ROW EXECUTE FUNCTION security_predecessor_check_undo();

-- Append-only, the same real DB guard as `calls` / `security_cik_change` (raise_no_update() from 0001)
DROP TRIGGER IF EXISTS no_update ON security_predecessor;
CREATE TRIGGER no_update BEFORE UPDATE ON security_predecessor
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

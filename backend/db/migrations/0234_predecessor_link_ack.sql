-- Alpha Deck — the steward's "No link needed" on a predecessor-link row (S31 relevance): one APPEND-ONLY side table.
--
-- WHY. The nightly successor scan (pipeline/successor_cik.py) lists every basket member whose own submissions carry
-- a succession report (8-K12B / 8-K12G3 / 8-K15D5) and whose lineage names no predecessor. Many need no link: the
-- company kept its own CIK through the reorganization, or the report is old. The relevance rules quiet most of them
-- from data the pass already holds; this table is the steward's decision for the rest: "seen, no link needed",
-- with a REQUIRED reason. A FLAG, never a fix: nothing here writes the master, the lineage or a fact, and no call
-- input moves. The row moves to the panel's quiet fold, grayed, still listed and still linkable (WB#2).
--
-- KEY. (security_id, member_cik, succession_accession): the security, the CIK the pass saw on its master row, and
-- the accession of its NEWEST succession report. A new succession report is a new key, so the row reopens by
-- itself; a re-pointed CIK is a new key too.
--
-- Reversing is APPENDING a `revoke` row naming the acknowledgment (WB#1; the company_list_conflict_ack pattern,
-- 0227). `actor` is the steward's email; `basis` names the kind of author (steward:no-predecessor /
-- steward:revoke). `detail` keeps the row as the steward read it (the pass, its succession reports, its quiet
-- reason, its wrong-direction evidence).
--
-- DATA scope (domain/scopes.py), like security_predecessor: `tenant_id` is copied from the master row by the one
-- writer (repositories/predecessor_ack_repo.py). ON DELETE CASCADE on security_id: a master row that goes takes its
-- acknowledgments with it; nothing else deletes.
--
-- Numbered 0234, after 0231 on main and 0232 + 0233 on an unmerged branch: db/migrate.py applies every file whose
-- NAME is not yet recorded, in name order, so either landing first is safe. Depends only on 0001 (tenant,
-- security_master, raise_no_update()).
--
-- Additive + idempotent (CREATE ... IF NOT EXISTS; triggers DROP-then-CREATE, functions OR REPLACE).

CREATE TABLE IF NOT EXISTS predecessor_link_ack (
    id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             uuid        NOT NULL REFERENCES tenant (id),
    security_id           uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    action                text        NOT NULL CHECK (action IN ('acknowledge', 'revoke')),
    member_cik            text        NOT NULL CHECK (member_cik ~ '^[0-9]{10}$'),
    succession_accession  text        NOT NULL CHECK (length(succession_accession) BETWEEN 1 AND 40),
    reason                text        NOT NULL CHECK (length(btrim(reason)) > 0 AND length(reason) <= 500),
    basis                 text        NOT NULL,
    actor                 text        NOT NULL CHECK (length(btrim(actor)) > 0),
    detail                jsonb       NOT NULL DEFAULT '{}'::jsonb,
    revokes               uuid        NULL REFERENCES predecessor_link_ack (id) ON DELETE CASCADE,
    created_at            timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT predecessor_link_ack_revoke_pairing CHECK ((action = 'revoke') = (revokes IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS ix_predecessor_link_ack_key
    ON predecessor_link_ack (security_id, member_cik, succession_accession, created_at);
-- at most ONE revoke per acknowledgment: "active" stays a single NOT EXISTS
CREATE UNIQUE INDEX IF NOT EXISTS ux_predecessor_link_ack_one_revoke
    ON predecessor_link_ack (revokes) WHERE revokes IS NOT NULL;

-- A revoke names an acknowledgment of the SAME row (security, CIK, accession) — never another revoke.
CREATE OR REPLACE FUNCTION predecessor_link_ack_check_revoke() RETURNS trigger AS $$
DECLARE
    target_security  uuid;
    target_cik       text;
    target_accession text;
    target_action    text;
BEGIN
    IF NEW.revokes IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT security_id, member_cik, succession_accession, action
      INTO target_security, target_cik, target_accession, target_action
      FROM predecessor_link_ack WHERE id = NEW.revokes;
    IF target_action = 'revoke' THEN
        RAISE EXCEPTION 'predecessor_link_ack: a revoke cannot revoke another revoke (%)', NEW.revokes;
    END IF;
    IF target_security IS DISTINCT FROM NEW.security_id
       OR target_cik IS DISTINCT FROM NEW.member_cik
       OR target_accession IS DISTINCT FROM NEW.succession_accession THEN
        RAISE EXCEPTION 'predecessor_link_ack: a revoke must name an acknowledgment of the same row (%)',
            NEW.revokes;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS check_revoke ON predecessor_link_ack;
CREATE TRIGGER check_revoke BEFORE INSERT ON predecessor_link_ack
    FOR EACH ROW EXECUTE FUNCTION predecessor_link_ack_check_revoke();

-- Append-only, the same real DB guard as `calls` / `company_list_conflict_ack` (raise_no_update() from 0001)
DROP TRIGGER IF EXISTS no_update ON predecessor_link_ack;
CREATE TRIGGER no_update BEFORE UPDATE ON predecessor_link_ack
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

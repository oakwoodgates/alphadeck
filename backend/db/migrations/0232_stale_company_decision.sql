-- Alpha Deck — STALE COMPANIES: the steward's append-only record of WHY a company's share count is old (or missing)
-- and what to do about it (docs/STALE_COMPANIES.md).
--
-- WHY. A share count past the age limit (ExtractorConfig.shares_max_age_days) sat in the steward's queue forever
-- when the company had deregistered: no newer count can arrive. One reason per COMPANY explains both the share count
-- and the cash and burn. The machine PROPOSES a reason from the company's stored filing index (a Form 15 or a
-- Form 25); a proposal is computed on read and is never stored here. A row here is a person's act (invariant 10).
--
-- One row per steward act:
--   `reason`    records a reason only (a permanent one moves the company to the tab's "to decide" list; a
--               temporary one labels it in the share-count queue);
--   `keep`      keep the count shown as final (it leaves the queue);
--   `withhold`  no `meter_value` for the count (platform_values/state.py): the user-facing values block, the queue,
--               the vendor check and the split rescale drop it; Admin still shows it; the market caps, Build Studio
--               and the data flags still use it;
--   `successor` the line was replaced: names the successor (a marker only; nothing is re-pointed);
--   `reopen`    the inverse of the company's standing row (it names it in `revokes`); the row before it, when one
--               still stands, stands again.
-- The company's STANDING row is its newest row that is not a `reopen` and that no `reopen` names. It APPLIES only
-- while the share count it was made on (`count_fact_id`, NULL = no count shown) is still the one picked and no
-- share-count version of the company was written after it: a newer count ends it for good, even once undone.
--
-- DATA scope (domain/scopes.py): one value per company for everyone. Append-only (no_update); nothing deletes.
-- ON DELETE CASCADE on security_id, like 0218 and 0226: a master row that goes takes its rows with it.
--
-- Additive + idempotent (CREATE ... IF NOT EXISTS; triggers DROP-then-CREATE, functions OR REPLACE).

CREATE TABLE IF NOT EXISTS stale_company_decision (
    id                     uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id              uuid        NOT NULL REFERENCES tenant (id),
    security_id            uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    action                 text        NOT NULL
        CHECK (action IN ('reason', 'keep', 'withhold', 'successor', 'reopen')),
    reason                 text        NULL
        CHECK (reason IN ('deregistered', 'delisted', 'wound_down', 'succeeded', 'late_filer', 'rare_reporter')),
    -- the share count shown when the row was written (no foreign key: a fact version is never deleted)
    count_fact_id          uuid        NULL,
    count_valid_from       date        NULL,
    -- the machine's proposal the steward confirmed, when the reason matches it (else all NULL)
    evidence_form          text        NULL,
    evidence_filed         date        NULL,
    evidence_accession     text        NULL,
    evidence_url           text        NULL,
    -- `successor`: an exact security-master match, else the typed ticker and CIK kept as plain text (unresolved).
    -- No foreign key, like `count_fact_id` and like 0225's predecessor (kept as a CIK): an ON DELETE action would
    -- UPDATE or DELETE this append-only row when the OTHER company's master row goes.
    successor_security_id  uuid        NULL,
    successor_ticker       text        NULL,
    successor_cik          text        NULL,
    note                   text        NULL,
    decided_by             text        NOT NULL,
    revokes                uuid        NULL REFERENCES stale_company_decision (id) ON DELETE CASCADE,
    recorded_at            timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT stale_company_decision_reopen_pairing CHECK ((action = 'reopen') = (revokes IS NOT NULL)),
    CONSTRAINT stale_company_decision_reason_shape CHECK ((action = 'reopen') = (reason IS NULL)),
    CONSTRAINT stale_company_decision_count_shape CHECK ((count_fact_id IS NULL) = (count_valid_from IS NULL)),
    CONSTRAINT stale_company_decision_note CHECK (
        note IS NULL OR (length(btrim(note)) > 0 AND length(note) <= 2000)
    ),
    CONSTRAINT stale_company_decision_note_needed CHECK (
        action NOT IN ('keep', 'withhold', 'successor') OR note IS NOT NULL
    ),
    CONSTRAINT stale_company_decision_decision_reason CHECK (
        action NOT IN ('keep', 'withhold', 'successor')
        OR reason IN ('deregistered', 'delisted', 'wound_down', 'succeeded')
    ),
    CONSTRAINT stale_company_decision_successor_shape CHECK (
        (action = 'successor') = (
            successor_security_id IS NOT NULL OR successor_ticker IS NOT NULL OR successor_cik IS NOT NULL
        )
    ),
    CONSTRAINT stale_company_decision_successor_reason CHECK (action <> 'successor' OR reason = 'succeeded')
);

CREATE INDEX IF NOT EXISTS ix_stale_company_decision_security
    ON stale_company_decision (security_id, recorded_at);
-- at most ONE reopen per row: a row is reopened or not, so "standing" stays one read
CREATE UNIQUE INDEX IF NOT EXISTS ux_stale_company_decision_one_reopen
    ON stale_company_decision (revokes) WHERE revokes IS NOT NULL;

-- A reopen names a row of the SAME company that is not itself a reopen.
CREATE OR REPLACE FUNCTION stale_company_decision_check_reopen() RETURNS trigger AS $$
DECLARE
    target_security uuid;
    target_action   text;
BEGIN
    IF NEW.revokes IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT security_id, action INTO target_security, target_action
      FROM stale_company_decision WHERE id = NEW.revokes;
    IF target_action = 'reopen' THEN
        RAISE EXCEPTION 'stale_company_decision: a reopen cannot reopen another reopen (%)', NEW.revokes;
    END IF;
    IF target_security IS DISTINCT FROM NEW.security_id THEN
        RAISE EXCEPTION 'stale_company_decision: a reopen must name a row of the same company (%)', NEW.revokes;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS check_reopen ON stale_company_decision;
CREATE TRIGGER check_reopen BEFORE INSERT ON stale_company_decision
    FOR EACH ROW EXECUTE FUNCTION stale_company_decision_check_reopen();

-- Append-only, the same real DB guard as `calls` / `platform_value_decision` (raise_no_update() from 0001)
DROP TRIGGER IF EXISTS no_update ON stale_company_decision;
CREATE TRIGGER no_update BEFORE UPDATE ON stale_company_decision
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

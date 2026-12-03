-- Alpha Deck — the steward's ACTIONS on a company-list conflict (S28 PR 2): two APPEND-ONLY side tables.
--
-- WHY. The weekly company-list refresh (securities/master_refresh.py rule 4) leaves a change unapplied when SEC's
-- file gives a ticker to one company while another company's master row holds it. Admin > Prices & splits >
-- Company list conflicts lists them (app/company_list_conflicts.py). Each refresh plans from scratch, so a conflict
-- repeats every week while its cause stands; one whose holder is a row SEC no longer lists never clears by itself.
-- The steward gets two decisions, each with an exact inverse (WB#1):
--
--   company_list_conflict_ack — "seen, keep as is". An acknowledged conflict stops counting as owed and moves to
--     the card's quiet fold, grayed, still listed (WB#2). A FLAG, never a fix: nothing here writes the master. It
--     names the conflict by `conflict_key` (pipeline/populate_master.ack_key: kind, CIK, ticker, old ticker, our
--     row and every holder, from the run's own record), so a changed holder is a new key and reopens as owed.
--     A `revoke` row withdraws one acknowledgment (the price_feed_ack pattern, 0046).
--
--   security_ticker_change — the steward applied the refresh's OWN unapplied rename (our row moves from its old
--     ticker to the one SEC's file gives its CIK) where the holder is a row whose CIK SEC no longer lists, through
--     the refresh's own writers (master_refresh.write_rename / pin_rename). `security_master` is UPDATE-in-place
--     identity with no history of its own (0032), so this log carries the master's PRIOR and NEW values of every
--     column the rename touched (ticker, name, exchange, is_primary, price_symbol, price_symbol_basis) and the id
--     of the price pin it made, if any; an undo puts the prior values back verbatim (recorded_at is stamped now,
--     never backdated) and appends an `undo` row naming the rename. `security_ticker_history` (0066) keeps the
--     ticker pairs as it does for every rename.
--
-- `actor` is the steward's email; `basis` names the kind of author (steward:acknowledge / steward:revoke /
-- steward:apply-rename / steward:undo). `detail` keeps the conflict as the steward read it.
--
-- DATA scope (domain/scopes.py), like security_cik_change and price_feed_ack: written under the data tenant only,
-- by the one writer (repositories/company_list_repo.py), which copies `tenant_id` from the master row for a
-- rename. ON DELETE CASCADE on security_id: a master row that goes takes its rename history with it; nothing else
-- deletes.
--
-- Additive + idempotent (CREATE ... IF NOT EXISTS; triggers DROP-then-CREATE, functions OR REPLACE). Depends only
-- on 0001 (tenant, security_master, raise_no_update()) and 0046 (price_symbol_change).

CREATE TABLE IF NOT EXISTS company_list_conflict_ack (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     uuid        NOT NULL REFERENCES tenant (id),
    action        text        NOT NULL CHECK (action IN ('acknowledge', 'revoke')),
    conflict_key  text        NOT NULL CHECK (length(conflict_key) BETWEEN 1 AND 2000),
    kind          text        NOT NULL,
    cik           text        NOT NULL,
    ticker        text        NOT NULL,
    reason        text        NOT NULL CHECK (length(btrim(reason)) > 0 AND length(reason) <= 500),
    basis         text        NOT NULL,
    actor         text        NOT NULL,
    detail        jsonb       NOT NULL DEFAULT '{}'::jsonb,
    revokes       uuid        NULL REFERENCES company_list_conflict_ack (id) ON DELETE CASCADE,
    created_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT company_list_conflict_ack_revoke_pairing CHECK ((action = 'revoke') = (revokes IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS ix_company_list_conflict_ack_key
    ON company_list_conflict_ack (tenant_id, conflict_key, created_at);
-- at most ONE revoke per acknowledgment: "active" stays a single NOT EXISTS
CREATE UNIQUE INDEX IF NOT EXISTS ux_company_list_conflict_ack_one_revoke
    ON company_list_conflict_ack (revokes) WHERE revokes IS NOT NULL;

-- A revoke names an acknowledgment of the SAME conflict — never another revoke.
CREATE OR REPLACE FUNCTION company_list_conflict_ack_check_revoke() RETURNS trigger AS $$
DECLARE
    target_key    text;
    target_action text;
BEGIN
    IF NEW.revokes IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT conflict_key, action INTO target_key, target_action
      FROM company_list_conflict_ack WHERE id = NEW.revokes;
    IF target_action = 'revoke' THEN
        RAISE EXCEPTION 'company_list_conflict_ack: a revoke cannot revoke another revoke (%)', NEW.revokes;
    END IF;
    IF target_key IS DISTINCT FROM NEW.conflict_key THEN
        RAISE EXCEPTION 'company_list_conflict_ack: a revoke must name an acknowledgment of the same conflict (%)',
            NEW.revokes;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS check_revoke ON company_list_conflict_ack;
CREATE TRIGGER check_revoke BEFORE INSERT ON company_list_conflict_ack
    FOR EACH ROW EXECUTE FUNCTION company_list_conflict_ack_check_revoke();

-- Append-only, the same real DB guard as `calls` / `price_feed_ack` (raise_no_update() from 0001)
DROP TRIGGER IF EXISTS no_update ON company_list_conflict_ack;
CREATE TRIGGER no_update BEFORE UPDATE ON company_list_conflict_ack
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();


CREATE TABLE IF NOT EXISTS security_ticker_change (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid        NOT NULL REFERENCES tenant (id),
    security_id    uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    action         text        NOT NULL CHECK (action IN ('rename', 'undo')),
    old_ticker     text        NOT NULL,
    new_ticker     text        NOT NULL,
    -- the master's values BEFORE and AFTER this row's write, every column it touched: exactly what an undo
    -- restores (`prior_values`) and checks still stands (`new_values`)
    prior_values   jsonb       NOT NULL,
    new_values     jsonb       NOT NULL,
    -- the price pin the rename made (master_refresh.pin_rename), which the undo reverses through the repair log
    pin_change_id  uuid        NULL REFERENCES price_symbol_change (id) ON DELETE CASCADE,
    conflict_key   text        NOT NULL CHECK (length(conflict_key) BETWEEN 1 AND 2000),
    basis          text        NOT NULL,
    actor          text        NOT NULL,
    detail         jsonb       NOT NULL DEFAULT '{}'::jsonb,
    undoes         uuid        NULL REFERENCES security_ticker_change (id) ON DELETE CASCADE,
    created_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT security_ticker_change_undo_pairing CHECK ((action = 'undo') = (undoes IS NOT NULL)),
    CONSTRAINT security_ticker_change_moves CHECK (old_ticker <> new_ticker)
);

CREATE INDEX IF NOT EXISTS ix_security_ticker_change_security
    ON security_ticker_change (security_id, created_at);
-- at most ONE undo per rename: "standing" stays a single NOT EXISTS
CREATE UNIQUE INDEX IF NOT EXISTS ux_security_ticker_change_one_undo
    ON security_ticker_change (undoes) WHERE undoes IS NOT NULL;

-- An undo reverses a rename of the SAME security — never another undo (re-applying is a new rename).
CREATE OR REPLACE FUNCTION security_ticker_change_check_undo() RETURNS trigger AS $$
DECLARE
    target_security uuid;
    target_action   text;
BEGIN
    IF NEW.undoes IS NULL THEN
        RETURN NEW;
    END IF;
    SELECT security_id, action INTO target_security, target_action
      FROM security_ticker_change WHERE id = NEW.undoes;
    IF target_action = 'undo' THEN
        RAISE EXCEPTION 'security_ticker_change: an undo cannot undo another undo (%)', NEW.undoes;
    END IF;
    IF target_security IS DISTINCT FROM NEW.security_id THEN
        RAISE EXCEPTION 'security_ticker_change: an undo must name a rename of the same security (% vs %)',
            NEW.security_id, target_security;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS check_undo ON security_ticker_change;
CREATE TRIGGER check_undo BEFORE INSERT ON security_ticker_change
    FOR EACH ROW EXECUTE FUNCTION security_ticker_change_check_undo();

DROP TRIGGER IF EXISTS no_update ON security_ticker_change;
CREATE TRIGGER no_update BEFORE UPDATE ON security_ticker_change
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

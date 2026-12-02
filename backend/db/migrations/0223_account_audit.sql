-- 0223 — account_audit: who changed which account or workspace cap from the Admin page's Users tab, and from what
-- to what (app/routers/admin_users.py, docs/AUTH.md "The Users tab").
--
-- What: one row per account write a steward makes on the Users tab: 'create' (a new user), 'disable' and 'enable'
-- (its inverse), 'set_role', and 'set_caps' (one workspace's caps). `before` and `after` hold only the role, the
-- disabled stamp and the caps: never a password, a hash, a token or a webhook URL.
--
--   actor_user_id       — the steward who did it.
--   target_user_id      — the account acted on; NULL for a caps change (it acts on a workspace).
--   target_workspace_id — the workspace acted on ('set_caps'), or the one a created user joined; else NULL.
--
-- Why a table: until now an account changed only through `python -m pipeline.users`, in the operator's own shell.
-- A route makes the change a click, so the click has to leave a record of who and what.
--
-- Append-only: the `no_update` trigger (0001's `raise_no_update()`) refuses an UPDATE, and nothing deletes a row:
-- no route, no CLI and not the nightly prune (db/housekeeping.py). The foreign keys carry no ON DELETE action, so
-- an account or a workspace this table names cannot be hard-deleted either.
--
-- Operational record, not a fact: no tenant_id (keyed on the user, like user_action_count; domain/scopes.py names
-- it `user-keyed`) and no bitemporal columns. The CLI writes no row here: it runs in the operator's shell.
--
-- Depends on 0001 (raise_no_update, tenant) and 0077 (app_user). Additive + idempotent.

CREATE TABLE IF NOT EXISTS account_audit (
    id                  uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    actor_user_id       uuid        NOT NULL REFERENCES app_user (id),
    target_user_id      uuid        REFERENCES app_user (id),
    target_workspace_id uuid        REFERENCES tenant (id),
    action              text        NOT NULL
        CHECK (action IN ('create', 'disable', 'enable', 'set_role', 'set_caps')),
    before              jsonb,
    after               jsonb,
    recorded_at         timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_account_audit_recorded ON account_audit (recorded_at);

DROP TRIGGER IF EXISTS no_update ON account_audit;
CREATE TRIGGER no_update BEFORE UPDATE ON account_audit
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

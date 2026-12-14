-- 0240 — ops_issue: the steward's issue log, one counter per issue per hour (backend/db/ops_issue.py).
--
-- What: every issue the platform notices that would otherwise leave only a log line or a Slack line (a model call
-- that failed or was cut short, a failed operator Slack post, a scheduled job that failed, a change stamp that
-- failed) is counted here, so the steward can see it on an Admin page. One row per (kind, dedupe_key, hour):
--
--   kind          — the issue kind; the registry in db/ops_issue.py is the list (no CHECK, so a new kind needs
--                   no migration). An unknown kind is dropped by the writer, never stored.
--   area          — the Admin grouping: values, jobs, notify, access, model, discovery. A CHECK: a new area needs a
--                   migration (a new kind does not).
--   dedupe_key    — which issue of that kind (the writer builds it from the kind, subject, user and company).
--   bucket        — the hour (UTC) the reports fell in.
--   user_id       — the user the issue touched, if any.
--   security_id   — the company the issue touched, if any.
--   subject       — a short fixed label (at most 80 characters).
--   n             — how many reports this hour; first_at / last_at — the first and the newest of them.
--   last_message  — the newest report's message: one line, at most 200 characters.
--
-- PRIVACY: a row never carries a password, a hash, a token, a webhook URL, typed sign-in text, a card or thesis
-- name, or a discovery term. Callers pass an exception CLASS NAME or a fixed phrase, never `str(exc)` and never
-- free user text. A row never carries both user_id and security_id for a kind that comes from a user's
-- workspace (the writer strips a security_id for those kinds): a user beside a company would reveal a basket.
-- The read-only login refuses any query naming this table (`scripts/prod-sql.sh`): it names users beside failures.
--
-- Operational bookkeeping, not a fact with temporal meaning (like user_action_count and 0239's delivery
-- columns): a repeat report in the same hour UPDATEs its row's counter in place
-- (`INSERT ... ON CONFLICT ... DO UPDATE SET n = n + 1`), so the table is bounded at one row per issue per hour.
-- Not bitemporal and not append-only, by design. No tenant_id: one row set for the whole platform, read only by
-- the steward (domain/scopes.py names it `platform`). The nightly prune (db/housekeeping.py) deletes rows whose
-- last_at is older than the module's constant `ops_issue.DEFAULT_KEEP_DAYS` (30 days).
--
-- Foreign keys: user_id and security_id are ON DELETE SET NULL. This is a log: removing an account or a company
-- must not erase what happened, and an issue row never blocks the removal. A report naming an id the database
-- does not know is retried by the writer with both ids NULL, so it is kept.
--
-- Depends on 0001 (security_master) and 0077 (app_user). Additive + idempotent.
--
-- The inverse, by hand, after a backup:
--   DROP TABLE IF EXISTS ops_issue;
--   DELETE FROM schema_migrations WHERE filename = '0240_ops_issue.sql';

CREATE TABLE IF NOT EXISTS ops_issue (
    id            uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    kind          text        NOT NULL,
    area          text        NOT NULL
        CHECK (area IN ('values', 'jobs', 'notify', 'access', 'model', 'discovery')),
    dedupe_key    text        NOT NULL,
    bucket        timestamptz NOT NULL,
    user_id       uuid        NULL REFERENCES app_user (id) ON DELETE SET NULL,
    security_id   uuid        NULL REFERENCES security_master (id) ON DELETE SET NULL,
    subject       text        NULL,
    n             integer     NOT NULL DEFAULT 1 CHECK (n >= 1),
    first_at      timestamptz NOT NULL DEFAULT now(),
    last_at       timestamptz NOT NULL DEFAULT now(),
    last_message  text        NOT NULL DEFAULT '',
    CONSTRAINT ops_issue_kind_key_bucket UNIQUE (kind, dedupe_key, bucket)
);

-- the Admin read (newest first) and the prune's range delete
CREATE INDEX IF NOT EXISTS ix_ops_issue_last_at ON ops_issue (last_at);

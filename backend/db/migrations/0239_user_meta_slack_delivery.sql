-- 0239 — user_meta: the last Slack delivery to the user's own webhook (docs/AUTH.md §Settings page).
--
-- What: five NULL-able columns on the user's settings row (0079), the newest delivery attempt to
-- `slack_webhook_url` and the time of the last one Slack accepted:
--   slack_last_attempt_at   when the newest attempt's POST returned
--   slack_last_kind         what it was: 'armed_call' (a card's push), 'digest' (the nightly digest), 'test'
--   slack_last_delivered    true when Slack answered 2xx
--   slack_last_detail       a machine-safe class ONLY: 'http_<3 digits>', 'timeout', 'connection_failed' or
--                           'error'. Never the URL (a credential), never a word of Slack's response, never the
--                           message text: the CHECK below refuses anything else.
--   slack_last_success_at   when Slack last accepted a message on this webhook
-- All NULL = nothing sent to this webhook yet. Saving a different URL or removing it clears all five
-- (`repositories.user_meta_repo.set_slack_webhook`): the record describes the old webhook, never the new one.
--
-- Why: a revoked webhook used to fail as a log line only; the Settings page now says the last delivery failed.
--
-- Operational state about the newest attempt, not a fact with temporal meaning: no history is kept (the
-- operator's ruling: the newest attempt plus the last success), so each delivery UPDATEs the row in place, in its
-- own short transaction after the POST returned. Not bitemporal, by design. The table stays user-keyed in
-- `domain/scopes.py` (no tenant_id), and the read-only login already refuses any query naming `user_meta`
-- (`scripts/prod-sql.sh`).
--
-- Idempotent: ADD COLUMN IF NOT EXISTS; the CHECKs are added only when absent.
--
-- The inverse, by hand, after a backup:
--   ALTER TABLE user_meta DROP COLUMN IF EXISTS slack_last_attempt_at, DROP COLUMN IF EXISTS slack_last_kind,
--     DROP COLUMN IF EXISTS slack_last_delivered, DROP COLUMN IF EXISTS slack_last_detail,
--     DROP COLUMN IF EXISTS slack_last_success_at;
--   DELETE FROM schema_migrations WHERE filename = '0239_user_meta_slack_delivery.sql';
ALTER TABLE user_meta
    ADD COLUMN IF NOT EXISTS slack_last_attempt_at timestamptz NULL,
    ADD COLUMN IF NOT EXISTS slack_last_kind       text NULL,
    ADD COLUMN IF NOT EXISTS slack_last_delivered  boolean NULL,
    ADD COLUMN IF NOT EXISTS slack_last_detail     text NULL,
    ADD COLUMN IF NOT EXISTS slack_last_success_at timestamptz NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'user_meta_slack_last_kind_check' AND conrelid = 'user_meta'::regclass
    ) THEN
        ALTER TABLE user_meta ADD CONSTRAINT user_meta_slack_last_kind_check
            CHECK (slack_last_kind IN ('armed_call', 'digest', 'test'));
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'user_meta_slack_last_detail_check' AND conrelid = 'user_meta'::regclass
    ) THEN
        ALTER TABLE user_meta ADD CONSTRAINT user_meta_slack_last_detail_check
            CHECK (slack_last_detail ~ '^(http_[0-9]{3}|timeout|connection_failed|error)$');
    END IF;
END $$;

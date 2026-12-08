-- Alpha Deck — split confirmation guards (2026-12-08): the nightly's DEMOTE verb on the split list, and the record of
-- which Massive.com pulls listed each split (docs/FILINGS.md, "Split filings").
--
-- 1. `security_split.action` gains `demote`: the version the nightly detector appends over a split the SYSTEM listed
--    live (confirmed or announced) when the company files a call-off by its first session, or when Massive.com stops
--    listing it (2 below). The version carries the split's own content with status `needs_review`, so it is no longer
--    applied (domain.splits.is_applicable) until the steward decides. No column is added and no row changes: a
--    version is still never UPDATEd (0052). A demoted split is the steward's: no system run versions it again.
--
-- 2. `split_vendor_pull`: one row per (listed split, complete Massive.com pull that covered its first session): was
--    the split's Massive.com row in that pull (`present`)? Only a pull that finished whole writes rows (a failed, a
--    partial or a skipped-row pull writes none), so one bad night never reads as a withdrawal. A split absent from
--    its newest VENDOR_WITHDRAWN_PULLS rows in a row is withdrawn (pipeline.detect_splits). DATA scope
--    (domain/scopes.py). Append-only (no_update); a re-run on the same pull date inserts nothing (the unique key).
--
-- Additive + idempotent (the 0061 / 0219 constraint pattern; CREATE ... IF NOT EXISTS; triggers DROP-then-CREATE).

ALTER TABLE security_split DROP CONSTRAINT IF EXISTS security_split_action_check;
ALTER TABLE security_split ADD CONSTRAINT security_split_action_check
    CHECK (action IN ('backfill', 'detect', 'confirm', 'reject', 'revoke', 'restore', 'add', 'demote'));

CREATE TABLE IF NOT EXISTS split_vendor_pull (
    id           uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    uuid        NOT NULL REFERENCES tenant (id),
    security_id  uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    -- the listed split (security_split's logical key) and the Massive.com row it carried
    key_date     date        NOT NULL,
    polygon_id   text        NOT NULL,
    -- the pull: the pass's as-of and the first execution date it covered
    pull_asof    date        NOT NULL,
    pull_since   date        NOT NULL,
    present      boolean     NOT NULL,
    recorded_at  timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT split_vendor_pull_once UNIQUE (tenant_id, security_id, key_date, pull_asof)
);

CREATE INDEX IF NOT EXISTS ix_split_vendor_pull_split
    ON split_vendor_pull (tenant_id, security_id, key_date, pull_asof DESC);

DROP TRIGGER IF EXISTS no_update ON split_vendor_pull;
CREATE TRIGGER no_update BEFORE UPDATE ON split_vendor_pull
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

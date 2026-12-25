-- Alpha Deck: price_bar_vendor_read, what Yahoo answered for a session whose stored bar is Massive.com's and is
-- protected (Settings.price_protect_massive).
--
-- WHY. A protected bar is never replaced by Yahoo's later answer, so that answer has to be kept somewhere: the split
-- evidence reads Yahoo's own first print from here (pipeline/detect_splits.py), and the tape cross-check reads its
-- newest one (pipeline/tape_crosscheck.py). A fact_price_eod version would be read as the bar, so it cannot go there.
--
-- Append-only. A row is added the first time a live pull covers the session, and again only when Yahoo's close or
-- volume moved past the restatement compare's tolerance (ingest/prices/vendor_read.py, the one writer).
--
--   close / volume: Yahoo's values as served; a NULL close = the pull covered the session and had no close for it.
--   massive_close:  the stored Massive.com close they were read against. No verdict is stored: agree or disagree is
--                   worked out at read time with the tolerance then in force.
--   recorded_at:    when we read it; the first priced row is Yahoo's first print.
--
-- Additive and idempotent. ON DELETE CASCADE: evidence never blocks a security_master delete.

CREATE TABLE IF NOT EXISTS price_bar_vendor_read (
    id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid        NOT NULL REFERENCES tenant (id),
    security_id    uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    d              date        NOT NULL,
    close          numeric,
    volume         numeric,
    massive_close  numeric     NOT NULL,
    recorded_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (tenant_id, security_id, d, recorded_at)
);

DROP TRIGGER IF EXISTS no_update ON price_bar_vendor_read;
CREATE TRIGGER no_update BEFORE UPDATE ON price_bar_vendor_read
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

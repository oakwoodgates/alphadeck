-- 0230 — vendor_share_reading: a second source's share count for a company, stored as steward evidence
-- (the Massive.com share check, PR 1 "read and measure"; docs/VENDOR_SHARE_CHECK.md).
--
-- WHY. Every platform share count is read from SEC filings by one reader. Massive.com's ticker overview
-- (`ingest/massive_reference.py`, `weighted_shares_outstanding`) states a count of its own. MEASURED 2026-12-06 on
-- 25 tickers: it differed from the count shown for every one of six hand-checked errors and equaled it to the share
-- on the eight rows that were right. The sweep (`python -m pipeline.vendor_share_check --apply`) stores one reading
-- per company and market day here, and `platform_values/vendor_check.py` compares it with the count shown.
--
-- NOT A FACT. A reading has no as-of date of its own (the vendor states none), so it cannot sit on the public clock
-- (invariant 1): no as-of read, point-in-time view, mirror, replay or editions run reads this table, and nothing on
-- the call path does. It never writes, changes or approves a platform value. `read_on` is the market day of the
-- read and `recorded_at` when the row was written: bookkeeping, never a history gate.
--
--   vendor          — who was read: 'massive' (Massive.com) only, by CHECK.
--   symbol          — the symbol asked for: the security's own vendor price symbol, as Massive.com writes it.
--   read_on         — the market day of the read.
--   listed          — the vendor lists the symbol (false = its "not found" answer).
--   type / active   — the vendor's own instrument type code and active field (NULL = not stated, or not listed).
--   weighted_shares — the vendor's `weighted_shares_outstanding`, exact; NULL = no count stated (never zero).
--
-- APPEND-ONLY (`no_update`) and ONE reading per (company, vendor, read day): a second run on the same market day
-- adds no row (the writer's ON CONFLICT DO NOTHING). A later day's reading is a new row; the newest is the latest.
--
-- DATA scope (domain/scopes.py): the row carries the data tenant's id (`require_write_tenant` refuses any other).
-- ON DELETE CASCADE: evidence never blocks a security_master delete (the 0217 precedent).
-- Depends only on 0001 (tenant, security_master, raise_no_update()).
-- Additive + idempotent (CREATE ... IF NOT EXISTS; the trigger DROP-then-CREATE).
--
-- The inverse, by hand, after a backup:
--   DROP TABLE vendor_share_reading;
--   DELETE FROM schema_migrations WHERE filename = '0230_vendor_share_reading.sql';

CREATE TABLE IF NOT EXISTS vendor_share_reading (
    id              uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       uuid        NOT NULL REFERENCES tenant (id),            -- the data tenant
    security_id     uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    vendor          text        NOT NULL CHECK (vendor = 'massive'),
    symbol          text        NOT NULL CHECK (symbol <> ''),
    read_on         date        NOT NULL,
    listed          boolean     NOT NULL,
    type            text        NULL,
    active          boolean     NULL,
    weighted_shares numeric     NULL CHECK (weighted_shares IS NULL OR weighted_shares > 0),
    recorded_at     timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT vendor_share_reading_unlisted_is_empty
        CHECK (listed OR (type IS NULL AND active IS NULL AND weighted_shares IS NULL)),
    CONSTRAINT vendor_share_reading_one_per_day UNIQUE (tenant_id, security_id, vendor, read_on)
);

DROP TRIGGER IF EXISTS no_update ON vendor_share_reading;
CREATE TRIGGER no_update BEFORE UPDATE ON vendor_share_reading
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

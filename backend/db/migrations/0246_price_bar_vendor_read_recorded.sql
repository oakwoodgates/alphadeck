-- Alpha Deck: an index on price_bar_vendor_read by when each answer was recorded.
--
-- WHY. The nightly tape cross-check (pipeline/tape_crosscheck.read_beside) reads the answers recorded since the pass
-- before it, whatever session they are for. Without this index it scans every answer ever kept.
--
-- An index only: no row changes. Idempotent.

CREATE INDEX IF NOT EXISTS ix_price_bar_vendor_read_recorded
    ON price_bar_vendor_read (tenant_id, recorded_at);

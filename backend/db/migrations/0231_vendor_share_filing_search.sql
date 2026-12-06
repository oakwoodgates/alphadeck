-- 0231 — vendor_share_filing_search: where a vendor's share count appears in the company's own SEC filings, stored
-- as steward evidence (the vendor filing search; docs/VENDOR_SHARE_CHECK.md).
--
-- WHY. When Massive.com's share count (`vendor_share_reading`, 0230) differs from the platform's, the steward wants
-- to know where the vendor's number comes from. EDGAR full-text search answers that for free: the vendor's exact
-- number, as a quoted phrase with thousands commas, restricted to the company's CIK. MEASURED by hand on prod
-- 2026-12-06: the vendor's number appeared word for word in a filing for 34 of 56 disagreements. The unit
-- (`pipeline/vendor_share_filing_search.py`) runs one search per company, vendor and vendor count and stores the
-- answer here; the steward's screens link the filings.
--
-- NOT A FACT, AND NOT A SHARE COUNT. A hit proves the digits appear in a document, not what they are labeled
-- there. The row never writes, changes or approves a platform value; no as-of read, point-in-time view, mirror,
-- replay or editions run reads this table, and nothing on the call path does. `recorded_at` is when the search
-- was stored: bookkeeping, never a history gate.
--
--   vendor         — whose count was searched: 'massive' (Massive.com) only, by CHECK.
--   searched_count — the vendor's count as stored on the reading (its own units, unconverted), exact.
--   searched_text  — the text searched as an exact phrase: the count with thousands commas ("45,278,499").
--   cik            — the CIK the search was restricted to (the master's, at the time); NULL = the company had none.
--   status         — 'found' (the phrase appears in at least one filing), 'not_found' (a valid answer with no
--                    hit) or 'not_searched' (no request was made; `reason` says why).
--   reason         — one line, for 'not_searched' only.
--   total_hits     — the search's own total (a hit is one document); NULL when not searched.
--   hits           — the newest few hits kept: a JSON list of {accession, document, form, filed}.
--
-- A FAILED search (the network, an error reply) stores NO row, so the next run retries it; it never becomes
-- 'not_found'.
--
-- APPEND-ONLY (`no_update`) and ONE search per (company, vendor, vendor count): a second run for the same count
-- adds no row (the writer's ON CONFLICT DO NOTHING). A later reading with another count gets its own row.
--
-- DATA scope (domain/scopes.py): the row carries the data tenant's id (`require_write_tenant` refuses any other).
-- ON DELETE CASCADE: evidence never blocks a security_master delete (the 0230 precedent).
-- Depends only on 0001 (tenant, security_master, raise_no_update()).
-- Additive + idempotent (CREATE ... IF NOT EXISTS; the trigger DROP-then-CREATE).
--
-- The inverse, by hand, after a backup:
--   DROP TABLE vendor_share_filing_search;
--   DELETE FROM schema_migrations WHERE filename = '0231_vendor_share_filing_search.sql';

CREATE TABLE IF NOT EXISTS vendor_share_filing_search (
    id             uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      uuid        NOT NULL REFERENCES tenant (id),            -- the data tenant
    security_id    uuid        NOT NULL REFERENCES security_master (id) ON DELETE CASCADE,
    vendor         text        NOT NULL CHECK (vendor = 'massive'),
    searched_count numeric     NOT NULL CHECK (searched_count > 0),
    searched_text  text        NOT NULL CHECK (searched_text <> ''),
    cik            text        NULL,
    status         text        NOT NULL CHECK (status IN ('found', 'not_found', 'not_searched')),
    reason         text        NULL,
    total_hits     integer     NULL,
    hits           jsonb       NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(hits) = 'array'),
    recorded_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT vendor_share_filing_search_shape CHECK (
        (status = 'found' AND cik IS NOT NULL AND reason IS NULL
            AND total_hits IS NOT NULL AND total_hits > 0 AND jsonb_array_length(hits) > 0)
        OR (status = 'not_found' AND cik IS NOT NULL AND reason IS NULL
            AND total_hits IS NOT NULL AND total_hits = 0 AND jsonb_array_length(hits) = 0)
        OR (status = 'not_searched' AND reason IS NOT NULL AND reason <> ''
            AND total_hits IS NULL AND jsonb_array_length(hits) = 0)
    ),
    CONSTRAINT vendor_share_filing_search_one_per_count
        UNIQUE (tenant_id, security_id, vendor, searched_count)
);

DROP TRIGGER IF EXISTS no_update ON vendor_share_filing_search;
CREATE TRIGGER no_update BEFORE UPDATE ON vendor_share_filing_search
    FOR EACH ROW EXECUTE FUNCTION raise_no_update();

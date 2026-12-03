-- 0224 — capture the Form 4 filing's own `<issuer><issuerTradingSymbol>` on every insider row.
--
-- Why: the ingest stores every Form 4 of a CIK under each ingested security of that CIK, and nothing on a stored row
-- said which listed line the FILER named. A tracking-stock filing (a different listed line of the same CIK) looks
-- like plain common by its title alone; the filing's trading symbol is the tell. This change only records it: no
-- reader screens on it yet. The backfill's dry-run (`python -m pipeline.repair_insider_trading_symbol`) reports the
-- rows whose stored symbol differs from the security's ticker, so the operator can decide whether a ticker screen
-- is worth building.
--
-- Filing-level (one symbol per filing, stamped on every row of it), verbatim as filed (whitespace trimmed; an empty
-- element = NULL). Descriptive, not identity: it is not part of `fact_insider_txn_natural_key` (the 0041 shape, like
-- `security_title` and `issuer_foreign_symbol`). NULL on rows ingested before this column; the stored history is
-- filled by `pipeline.repair_insider_trading_symbol` (re-parse the cached XML, NULL-only, append-only re-version).
-- Additive and idempotent; the `no_update` trigger guards UPDATEs, not schema. Flows into replay via `SELECT *`.

ALTER TABLE fact_insider_txn ADD COLUMN IF NOT EXISTS issuer_trading_symbol text;  -- filing-level <issuerTradingSymbol>; NULL = pre-capture / none stated

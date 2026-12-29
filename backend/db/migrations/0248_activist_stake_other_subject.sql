-- Alpha Deck: ``fact_activist_stake`` gains ``other_subject_cik``, the company a stored 13D is really about.
--
-- WHY. A 13D whose filer could not be read is stored on the company whose SEC list carried it, before anyone knows
-- which company it is about. When a later read finds it is about another company, a new version is appended with that
-- company's CIK here, and every read skips the filing (``db/set_aside.py``). NULL on every other row.
--
-- Additive: no row changes. Idempotent.

ALTER TABLE fact_activist_stake ADD COLUMN IF NOT EXISTS other_subject_cik text;

-- the read's exclusion list: normally a handful of rows
CREATE INDEX IF NOT EXISTS ix_activist_stake_other_subject
    ON fact_activist_stake (tenant_id, security_id, accession, recorded_at)
    WHERE other_subject_cik IS NOT NULL;

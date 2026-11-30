-- Alpha Deck — the ADS ratio as an exact number, and the date a stated ratio change or ADR termination takes
-- effect (steward platform plan W4: S16, S17, S4).
--
-- WHY: 0025's `ads_ratio` is an integer >= 1 ("ordinary shares per ADS"). Genmab's ADS is one-tenth of one
-- ordinary share, so no integer prices it: the reader stored 1, a cap 10x too small. And the cap derivation
-- (count / ratio / split factor x close) needs the ratio IN FORCE ON THE COUNT'S DATE, with a later change carried
-- by the split list; BWAY's 20-F states a 2:1 -> 1:1 change effective 2026-03-03 after its 2025-12-31 count.
--
--   ads_shares_per_ads   — ordinary shares per ADS on the count's date, exact and > 0 (0.1 for Genmab). Written
--                          beside `ads_ratio`, which a writer still fills when the ratio is a whole number >= 1.
--   ads_ratio_changes_on — the effective date of a ratio change (status 'known') or an ADR termination (status
--                          'terminated') the filing states AFTER the count's date; NULL when none.
--
-- ADDITIVE, NO BACKFILL: both tables carry the `no_update` trigger, and every existing row keeps its values. A
-- reader takes `ads_shares_per_ads` and falls back to `ads_ratio` (`domain.ads.ratio_of`), so a row written
-- before this file reads exactly as it did. `ads_ratio_status` is free text (0025, 0200): 'terminated' needs no
-- constraint change. Idempotent.

ALTER TABLE fact_shares_outstanding ADD COLUMN IF NOT EXISTS ads_shares_per_ads   numeric;
ALTER TABLE fact_shares_outstanding ADD COLUMN IF NOT EXISTS ads_ratio_changes_on date;

ALTER TABLE extraction_candidate ADD COLUMN IF NOT EXISTS ads_shares_per_ads   numeric;
ALTER TABLE extraction_candidate ADD COLUMN IF NOT EXISTS ads_ratio_changes_on date;

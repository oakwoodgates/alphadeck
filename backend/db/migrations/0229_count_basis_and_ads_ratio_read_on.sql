-- Alpha Deck — the share basis a count is stated on, and the day its ADS ratio was read.
--
-- WHY: the market cap is count / ADS ratio / k x close, k the live splits with a first session after the count's
-- date (`domain.splits.scale_after`). Two ways that goes wrong:
--
--   (a) A filing made after a split often states a count DATED before the split but already on the post-split
--       basis (SMX's 20-F cover: the 2025-12-31 count "post-4.8828125:1 reverse stock split effective February
--       17, 2026"). Scaling from the count's date applies that split twice.
--   (b) The stored ADS ratio is the one in force on the count's date, read from the filing that stated it. A 6-K
--       count carries the annual report's ratio; a ratio change after that report (carried by the split list as
--       the ADS's own split) leaves the newer count priced at the old ratio.
--
--   count_basis_date  — the count is stated on the share basis of this day: a cap reader scales it from here,
--                       not from `valid_from`. NULL: the basis is the count's date (today's rule), and a live split
--                       between the count's date and its filing's acceptance withholds the cap until it is set.
--   ads_ratio_read_on — the filing date of the filing that stated the ADS ratio. A live split after this day and
--                       on or before the count's date withholds a `known` ratio. NULL: today's rule.
--
-- ADDITIVE, NO BACKFILL: both tables carry the `no_update` trigger, and every existing row keeps its values (NULL
-- reads exactly as before). Idempotent.

ALTER TABLE fact_shares_outstanding ADD COLUMN IF NOT EXISTS count_basis_date  date;
ALTER TABLE fact_shares_outstanding ADD COLUMN IF NOT EXISTS ads_ratio_read_on date;

ALTER TABLE extraction_candidate ADD COLUMN IF NOT EXISTS count_basis_date  date;
ALTER TABLE extraction_candidate ADD COLUMN IF NOT EXISTS ads_ratio_read_on date;

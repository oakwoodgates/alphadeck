-- Alpha Deck: ``confirmed_via`` gains ``auto:yahoo+price``: the nightly confirmed a listed split because Yahoo moved
-- its history by the listed ratio and Massive.com's price stepped by about it on the listed first session
-- (``domain/splits.with_rebase``). No column is added and no row changes.
--
-- Idempotent: the constraint is dropped if present and re-added with the wider set.

ALTER TABLE security_split DROP CONSTRAINT IF EXISTS security_split_confirmed_via_check;
ALTER TABLE security_split ADD CONSTRAINT security_split_confirmed_via_check
    CHECK (confirmed_via IN ('auto:sec+polygon', 'auto:sec+tape', 'auto:polygon+tape', 'auto:yahoo+price', 'operator'));

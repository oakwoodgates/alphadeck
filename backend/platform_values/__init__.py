"""Platform values (V2): a company's share count and cash/burn, one value per company for everyone.

- ``platform_values.state`` — the one reader: the value the meters show and its state (W2a).
- ``platform_values.machine`` — the machine writer: one extraction result in, values and candidates out (W2b).
- ``platform_values.steward`` — the steward writer: approve, correct, dismiss, undo, pin, unpin, and a stale
  company's decision and reopen (W2c).
- ``platform_values.extraction`` — background extraction: the attempt gate, one company, a run (W3a).
- ``platform_values.basis`` — the share-basis rules both writers apply to a count.
- ``platform_values.cards`` — the card count: how many live cards hold a company (the one cross-workspace read).
- ``platform_values.user_view`` and ``platform_values.words`` — what a plain user reads, and the words for it.
- ``platform_values.flags`` — a user's flag on a value, and an audit finding.
- ``platform_values.stale`` — why a share count is old or missing, and the steward's decision on it.
- ``platform_values.market_cap`` and ``platform_values.cap_cache`` — the approximate market cap on one rule, and the
  steward queue's event-cleared cache of it.
- ``platform_values.vendor_check`` and ``platform_values.vendor_evidence`` — the share count beside Massive.com's
  count: the pure comparison, and the stored evidence the steward reads.
- ``platform_values.audit`` and ``platform_values.verify`` — the audit of standing share counts, and the kit that
  proves an extractor change keeps rule zero.

The pure rules live in ``domain.platform_values``; the store in ``repositories.platform_value_repo``. Nothing on
the call path imports this package (``docs/PLATFORM_VALUES.md``).
"""

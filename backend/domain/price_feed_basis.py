"""The system authors of a price-symbol change (``security_master.price_symbol_basis`` and
``price_symbol_change.basis``), beside the operator's ``operator:*`` values. No I/O, so the pure
tape monitor can read them.

- ``BASIS_RENAME_PIN``: the company-list refresh renamed a row that already had price bars, so the
  price leg is pinned to the old ticker and the stored tape is never silently switched.
- ``BASIS_AUTO_ADOPT``: the nightly rename probe splice-verified the new ticker against a pinned
  name's tape (``pipeline/rename_probe.auto_adoptable``) and adopted it.
"""

from __future__ import annotations

BASIS_RENAME_PIN = "system:rename-pin"
BASIS_AUTO_ADOPT = "system:auto-adopt"


def is_rename_pin(basis: str | None) -> bool:
    """Is this price symbol the refresh's pin to a renamed company's OLD ticker?"""
    return basis == BASIS_RENAME_PIN

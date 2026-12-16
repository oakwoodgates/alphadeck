"""Foreign-filer coverage: whether a name is a Section 16-exempt foreign filer that files no Form 4,
derived on read from the master's stored ingredients.

A foreign private issuer (20-F) or a Canadian MJDS filer (40-F) files no Form 3/4/5, so its insider
flow is structurally unavailable, not quiet. The rule: a recent 20-F or 40-F is present and no
recent 10-K/10-Q is (the domestic veto). Pure; it explains, never filters, and is never a call
input."""

from __future__ import annotations


def foreign_filer_form(
    *,
    recent_foreign_form: str | None,
    files_domestic_forms: bool | None,
) -> str | None:
    """The recent foreign form ("20-F" / "40-F") when present and the issuer files no recent
    10-K/10-Q; else ``None``. ``files_domestic_forms`` vetoes only when truthy, so an un-enriched
    flag never suppresses a real foreign form."""
    if recent_foreign_form and not files_domestic_forms:
        return recent_foreign_form
    return None

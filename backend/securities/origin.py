"""Origin resolution: where a name is from, derived on read from the master's stored raw
ingredients.

``resolve_origin`` turns the SEC's own locator strings into one display string for the Workbench
origin chip, or ``None`` (no chip, never a guess). The ladder: the business-address country, then
the business city, then incorporation; a US state reads "US". An all-caps value is title-cased for
display. It tags, never filters, and is never a call input."""

from __future__ import annotations

# The 50 US states + DC + the inhabited territories, as the SEC's address/incorporation abbreviations.
# Deliberately EXCLUDES the military mail codes (AA/AE/AP): "AE" collides with a plausible country reading
# and a rare raw "AE" chip is honest, while a false "US" would mislead — abstain toward the raw string.
_US_STATE_ABBREVS = frozenset(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD "
    "MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC "
    "SD TN TX UT VT VA WA WV WI WY DC PR GU VI AS MP".split()
)

# Spelled-out US self-identifications (EDGAR's "X1" code describes as "UNITED STATES") — normalized to the
# same quiet "US" chip. Aliases only, never inference.
_US_ALIASES = frozenset(
    {"US", "USA", "U.S.", "U.S.A.", "UNITED STATES", "UNITED STATES OF AMERICA"}
)


def _is_us(value: str) -> bool:
    return value.upper() in _US_STATE_ABBREVS or value.upper() in _US_ALIASES


def _display(value: str) -> str:
    """Title-case an ALL-CAPS SEC string for the chip ("SHANGHAI" → "Shanghai"); keep mixed case verbatim
    ("Cayman Islands") and short all-caps tokens ("AE") as-is (a code shouldn't read "Ae"). Word-wise
    ``capitalize`` (not ``str.title``) so "ST. JOHN'S" → "St. John's"."""
    if value.isupper() and len(value) > 3:
        return " ".join(w.capitalize() for w in value.split())
    return value


def resolve_origin(
    *,
    business_country: str | None,
    business_city: str | None,
    incorporation: str | None,
) -> str | None:
    """The pure origin ladder: business country (US-state abbrev → "US") → business city → incorporation →
    ``None``. No I/O, no inference — display-normalizes the SEC's own strings, or abstains."""
    country = (business_country or "").strip()
    if country:
        return "US" if _is_us(country) else _display(country)
    city = (business_city or "").strip()
    if city:
        return _display(city)
    incorp = (incorporation or "").strip()
    if incorp:
        return "US" if _is_us(incorp) else _display(incorp)
    return None

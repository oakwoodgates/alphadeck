"""The one backend rule for the currency a stored cash/burn figure is printed in.

A cash/burn value's ``*_usd`` columns hold its statement's own currency; nothing is converted.
``currency_symbol`` is the rule every backend printer calls: a stored ISO code prints its symbol (or
the code itself, never a bare ``$``); no currency prints ``?`` for an annual-statements value and
``$`` otherwise. The front end's twin is ``frontend/src/components/currency.ts``. Display only:
never a call input.
"""

from __future__ import annotations

from collections.abc import Iterable

# The source the annual-statements runway path stamps on a value (``ingest.edgar.annual_runway``), and the flags an
# annual candidate carries (``domain.extraction.ExtractedFact.flags``).
ANNUAL_STATEMENTS = "annual-statements"
CURRENCY_UNREAD_FLAG = "currency-unread"
# What a figure whose currency was never established is labeled with (never "$").
UNREAD_SYMBOL = "?"

# ISO code -> the symbol a person reads. Currencies that share the "$" glyph carry their prefix (S$, HK$, A$, R$,
# C$, NT$): never a bare "$" for a non-USD value. A code not listed prints as itself.
_SYMBOL: dict[str, str] = {
    "USD": "$",
    "TWD": "NT$",
    "EUR": "€",
    "CAD": "C$",
    "CHF": "CHF",
    "GBP": "£",
    "INR": "₹",
    "CNY": "CN¥",
    "JPY": "¥",
    "SGD": "S$",
    "HKD": "HK$",
    "KRW": "₩",
    "AUD": "A$",
    "ZAR": "R",
    "BRL": "R$",
    "ILS": "₪",
}


def currency_symbol(
    currency: str | None,
    *,
    source: str | None = None,
    flags: Iterable[str] | None = None,
) -> str:
    """The label a stored cash/burn value's figures are printed with (the module docstring has the rule).

    ``currency`` is the fact's ``currency`` (or a candidate's ``statement_currency``); ``source`` the row's source;
    ``flags`` a candidate's flags. Never converts, never guesses ``$`` for an annual value without a currency.
    """
    if currency:
        return _SYMBOL.get(currency, currency)
    annual = source == ANNUAL_STATEMENTS or any(
        f in (ANNUAL_STATEMENTS, CURRENCY_UNREAD_FLAG) for f in (flags or ())
    )
    return UNREAD_SYMBOL if annual else "$"


__all__ = ["ANNUAL_STATEMENTS", "CURRENCY_UNREAD_FLAG", "UNREAD_SYMBOL", "currency_symbol"]

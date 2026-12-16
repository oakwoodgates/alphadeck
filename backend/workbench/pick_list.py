"""The chain drafter's pick list for a name whose exact matches are all lines of one company.

Such a name stays AMBIGUOUS: nothing here picks a line (invariant #10, invariant #11). This module
only orders the list and labels each line from the SEC ticker form
(``securities.sec_tickers.line_form``): ``preferred``, ``warrant``, ``unit``, ``right``,
``share_class``, ``common`` (the only plain line) or ``other`` (the data cannot tell). It never
adds, drops or caps a candidate (invariant #9). ``is_primary`` is not read. Pure."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal
from uuid import UUID

from domain.security import Security
from securities.sec_tickers import class_base, line_form

LineKind = Literal["common", "share_class", "other", "preferred", "unit", "warrant", "right"]

# The order inside the company's group: the common, then the other share lines (by ticker, none favored), then
# the preferred and derivative lines.
_KIND_ORDER: dict[str, int] = {
    "common": 0,
    "share_class": 1,
    "other": 1,
    "preferred": 2,
    "unit": 3,
    "warrant": 4,
    "right": 5,
}

_TAIL = "Pick the line the thesis means."


def one_company_cik(exact: Sequence[Security]) -> str | None:
    """The CIK every exact-name row shares, when there are at least two rows and they share one non-blank CIK;
    else ``None`` (a single row, a homonym across companies, or a row with no CIK: not one company).
    """
    if len(exact) < 2:
        return None
    ciks = {(s.cik or "").strip() for s in exact}
    if len(ciks) != 1:
        return None
    (cik,) = ciks
    return cik or None


def line_kinds(lines: Sequence[Security]) -> dict[UUID, LineKind]:
    """What each line of ONE company is, read sibling-relative over ``lines`` (see the module docstring). A line
    with no ticker reads ``other``: there is no form to read."""
    tickers = [s.ticker for s in lines if s.ticker]
    forms: dict[UUID, str] = {
        s.id: line_form(s.ticker, [t for t in tickers if t != s.ticker]) if s.ticker else "none"
        for s in lines
    }
    class_bases = {b for s in lines if forms[s.id] == "class" and (b := class_base(s.ticker or ""))}
    bare = [s for s in lines if forms[s.id] == "plain" and s.ticker not in class_bases]
    out: dict[UUID, LineKind] = {}
    for s in lines:
        f = forms[s.id]
        if f == "class" or (f == "plain" and s.ticker in class_bases):
            out[s.id] = "share_class"
        elif f == "plain":
            # the only plain line is the common, unless the company has share classes (then none is)
            out[s.id] = "common" if len(bare) == 1 and not class_bases else "other"
        elif f == "none":
            out[s.id] = "other"
        else:
            out[s.id] = f  # type: ignore[assignment]
    return out


def _note(cik: str, exact: Sequence[Security], kinds: dict[UUID, LineKind]) -> str:
    head = f"All {len(exact)} exact matches are lines of one company (CIK {cik})"
    group = [kinds[s.id] for s in exact]
    if "common" in group:
        return f"{head}; its common line is listed first. {_TAIL}"
    if "share_class" in group:
        return (
            f"{head}, and it has share classes, so no single line is its common and none is listed first. "
            f"{_TAIL}"
        )
    others = group.count("other")
    if others > 1:
        return (
            f"{head}. {others} of them read as plain shares: share classes, tracking stocks or other lines the "
            f"ticker file can't tell apart, so none is listed first as the common. {_TAIL}"
        )
    return f"{head}, and none of them reads as its common line. {_TAIL}"


def order_one_company(
    exact: Sequence[Security], net: Sequence[Security]
) -> tuple[list[Security], dict[UUID, LineKind], str | None]:
    """The pick list for a name: ``exact`` then ``net`` (already deduped), with each company line's
    kind and a one-line note. When ``exact`` holds two or more lines of one CIK, they sort stably by
    kind and every same-CIK candidate is labeled; otherwise the list comes back as given, unlabeled.
    Always a permutation of ``exact + net``."""
    cik = one_company_cik(exact)
    if cik is None:
        return [*exact, *net], {}, None
    lines = [s for s in (*exact, *net) if (s.cik or "").strip() == cik]
    kinds = line_kinds(lines)
    ordered = sorted(
        exact, key=lambda s: _KIND_ORDER[kinds[s.id]]
    )  # stable: ticker order within a kind
    return [*ordered, *net], kinds, _note(cik, exact, kinds)

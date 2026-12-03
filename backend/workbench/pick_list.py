"""The chain drafter's pick list for a name whose exact matches are all lines of ONE company (S32).

Warrants, preferreds, units, rights and share classes share their issuer's exact legal name, so a proposed name
for such a company that arrives without a usable ticker always lands AMBIGUOUS. It stays AMBIGUOUS: nothing here
picks a line, and the person still clicks (INVARIANT #10 and #11). This module only ORDERS the list it is given and
LABELS each line of that company with what it is; it never adds, drops or caps a candidate (INVARIANT #9).

What a line is comes from the SEC ticker file's own conventions (``securities.sec_tickers.line_form``), the only
instrument evidence the master holds (it stores no security title and no FIGI type). Each label needs a positive
reading; where the data can't tell, the label says so:

- ``preferred`` / ``warrant`` / ``unit`` / ``right``: the ticker form says so (XPRF-PA; QRYAW beside QRYA).
- ``share_class``: the SEC's dash-letter class form (XMPL-A, XMPL-B, KLMN-B), and the bare ticker it extends (KLMN
  beside KLMN-B). A company with share classes has no single common line, so none is called common.
- ``common``: the company's ONLY plain line, when no line is in the class form (every other line reads as one of
  the kinds above).
- ``other``: every plain line when there are several, or a plain line beside share classes it does not belong to.
  A dual-class Nasdaq issuer's lines, tracking stocks under one CIK, a foreign ordinary beside its ADR (XOPTF
  beside XOPT), a bankruptcy line and a plain-ticker preferred, warrant or note all read the same, so "other
  line" is the honest label, and the note says why none goes first.

``is_primary`` is deliberately not read: for a dual class it follows SEC file order, which would quietly put one
class or one tracker first. A flag beats a wrong value marked correct.

Pure: no database, no network, no clock.
"""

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
    """The pick list for a name: ``exact`` (the exact-name rows) then ``net`` (the ranked substring net, already
    deduped against ``exact``), as rows, with each company line's kind and a one-line note.

    When the exact-name rows are two or more lines of ONE CIK, they are stably sorted common first, then the other
    share lines (by ticker, as given), then preferred, unit, warrant and right, and every candidate with that CIK
    (a same-CIK net row included) is labeled; the net rows keep their order after them. Otherwise the list comes
    back exactly as given, unlabeled, with no note. Either way the result is a permutation of ``exact + net``:
    never a row added, dropped or cut.
    """
    cik = one_company_cik(exact)
    if cik is None:
        return [*exact, *net], {}, None
    lines = [s for s in (*exact, *net) if (s.cik or "").strip() == cik]
    kinds = line_kinds(lines)
    ordered = sorted(
        exact, key=lambda s: _KIND_ORDER[kinds[s.id]]
    )  # stable: ticker order within a kind
    return [*ordered, *net], kinds, _note(cik, exact, kinds)

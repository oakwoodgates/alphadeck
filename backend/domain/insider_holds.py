"""Held insider rows (``insider_txn_hold``): how the read counts them, the date suggested to the
steward, and the words they are reported in. Pure: no I/O, no clock.

The read (``resolve_holds``) runs after the 4/A resolution; ``hold_state`` is its one ladder: the
filer's withdrawal or correction, then a standing steward decision, then the placement rule (an
on-time filing counts from its filing night), else the row waits for the steward.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, NamedTuple

from domain.insider_amendments import (
    AMENDS_ACCESSION,
    INSIDER_TXN_COLUMNS,
    STATUS_APPLIED,
    Suppression,
    _as_date,
    _same_owner,
    _same_value,
    effective_states,
    is_other_issuer,
    latest_by_accession,
    norm_cik,
    row_key,
    suppression_of,
)
from domain.market_time import edgar_night, market_date_of

# --- the vocabulary of a returned held row ---------------------------------------------------------------

DATE_BASIS = "date_basis"  # how a returned held row is dated
TXN_DATE_AS_FILED = "txn_date_as_filed"  # the filing's own <transactionDate> text
HOLD_ID = "hold_id"  # the insider_txn_hold row it came from
BASIS_FILING_NIGHT = "filing_night"  # the placement rule: the night the filing became public
BASIS_RATIFIED = "ratified"  # a steward's approve: the date the steward ratified

HOLD_FORM_4 = "4"  # the read resolves Form 4 holds only (a held 4/A row is not applied)

ACTION_APPROVE = "approve"
ACTION_DISMISS = "dismiss"
ACTION_REVOKE = "revoke"

# the year conditions of the rule (``ingest.edgar.form4.implausible_txn_date_code`` states the whole rule; these
# are the pure pieces the read needs to judge a period of report, here so the domain never imports the ingest)
SECTION_16_EPOCH_YEAR = 1934
_SHARES_TOL = 1e-6  # the system's pick's tolerances (``domain.insider_amendments``)
_PRICE_TOL = 1e-4


_EDGAR_ACCESSION = re.compile(r"^\d{10}-(\d{2})-\d{6}$")


def accession_filing_year(accession: str) -> int | None:
    """The filing year encoded in an EDGAR accession (a two-digit ``93``–``99`` is the 1990s, else
    2000+), or ``None`` when ``accession`` is not EDGAR-shaped: the caller then skips the upper year
    bound (#9)."""
    m = _EDGAR_ACCESSION.match(accession.strip())
    if m is None:
        return None
    yy = int(m.group(1))
    return (1900 if 93 <= yy <= 99 else 2000) + yy


def year_is_possible(d: date, accession: str) -> bool:
    """The rule's two YEAR conditions, negated: not before 1934 and not after the accession's filing year."""
    if d.year < SECTION_16_EPOCH_YEAR:
        return False
    filing_year = accession_filing_year(accession)
    return filing_year is None or d.year <= filing_year


def is_filing_night(row: Mapping[str, Any]) -> bool:
    """A returned held row dated at its FILING NIGHT, not at a trade day: the "price below that day's low"
    screens must not judge it (the day is not its trade day) — they skip that one screen and keep it counted.
    """
    return row.get(DATE_BASIS) == BASIS_FILING_NIGHT


def held_detail(rows: Sequence[Mapping[str, Any]], accession: str) -> dict[str, Any]:
    """The held-row work for one cited filing (#6): how its held rows are dated (``date_basis``: 'filing_night'
    / 'ratified') and the dates the filing itself wrote (``txn_date_as_filed``), both sorted lists. Empty for a
    filing with no held row, so a card without one keeps its exact provenance (no record churn)."""
    held = [t for t in rows if str(t.get("accession")) == accession and t.get(DATE_BASIS)]
    if not held:
        return {}
    return {
        DATE_BASIS: sorted({str(t[DATE_BASIS]) for t in held}),
        TXN_DATE_AS_FILED: sorted({str(t.get(TXN_DATE_AS_FILED)) for t in held}),
    }


def filing_night_clause(rows: Sequence[Mapping[str, Any]]) -> str:
    """The label clause for the rows counted from their FILING NIGHT (#6), or ``""`` when there are none."""
    n = sum(1 for t in rows if is_filing_night(t))
    if not n:
        return ""
    return f"{n} row(s) counted from the filing night because the date in the filing cannot be true"


def _aware(at: Any) -> datetime | None:
    if not isinstance(at, datetime):
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)


def _readable_date(text: object) -> date | None:
    """A filed date text as a date (its leading ``YYYY-MM-DD``), or ``None`` when it is not readable."""
    if text is None:
        return None
    s = str(text).strip()
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None  # quiet: reads as unknown; the placement rule then tells the steward it cannot be read


def _placement(hold: Mapping[str, Any], on_time_days: int) -> tuple[date | None, str | None]:
    """THE PLACEMENT RULE's one set of checks: ``(filing night, None)`` for an ON-TIME held row, else
    ``(None, why)`` — the first check it fails, in plain words. ``placement_night`` and ``placement_problem``
    both read this, so the night and the reason can never disagree."""
    at = _aware(hold.get("accepted"))
    if at is None:
        return None, "no acceptance time is known for the filing"
    text = hold.get("period_of_report_as_filed")
    por = _readable_date(text)
    if por is None:
        if text is None or not str(text).strip():
            return None, "the filing gives no period of report"
        return None, f"the period of report as filed ({str(text).strip()}) cannot be read"
    if not year_is_possible(por, str(hold["accession"])):
        return None, (
            f"the period of report as filed ({por.isoformat()}) fails the year rule (before "
            f"{SECTION_16_EPOCH_YEAR}, or after the filing's year)"
        )
    filed_on = market_date_of(at)
    lag = (filed_on - por).days
    if lag < 0:
        return None, (
            f"the period of report ({por.isoformat()}) is after the filing ({filed_on.isoformat()})"
        )
    if lag > on_time_days:
        return None, (
            f"the filing is late: SEC accepted it {lag} days after its period of report ({por.isoformat()}, "
            f"the earliest trade it reports), past the {on_time_days}-day on-time window, so its filing night "
            "is no stand-in for this row's date"
        )
    return edgar_night(at), None


def placement_night(hold: Mapping[str, Any], on_time_days: int) -> date | None:
    """THE PLACEMENT RULE: the filing night an ON-TIME held row counts from, or ``None`` (a late filing, or one
    the rule cannot judge). On time = the hold has an acceptance and a readable period of report that is
    possible under the year rule, and the acceptance's market date is 0..``on_time_days`` days after it.
    """
    return _placement(hold, on_time_days)[0]


def placement_problem(hold: Mapping[str, Any], on_time_days: int) -> str | None:
    """Why the placement rule does not place the held row, in plain words, or ``None`` when it does
    (exactly when ``placement_night`` is not ``None``)."""
    return _placement(hold, on_time_days)[1]


def _ver(row: Mapping[str, Any]) -> tuple[Any, str]:
    return (row["recorded_at"], str(row["id"]))


def standing_hold_decisions(
    decisions: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, int], Mapping[str, Any]]:
    """``(accession, txn_seq) -> the newest STANDING approve / dismiss`` over the Form 4 decisions a read can
    see: a decision stands iff no visible ``revoke`` names it."""
    decisions = [d for d in decisions if str(d.get("form") or HOLD_FORM_4) == HOLD_FORM_4]
    revoked = {
        str(d["revokes"]) for d in decisions if d["action"] == ACTION_REVOKE and d.get("revokes")
    }
    out: dict[tuple[str, int], Mapping[str, Any]] = {}
    for d in sorted(decisions, key=_ver):
        if d["action"] == ACTION_REVOKE or str(d["id"]) in revoked:
            continue  # quiet: a revoke, or a decision one took back; the row returns to its own place in the queue
        if d["action"] in (ACTION_APPROVE, ACTION_DISMISS):
            out[(str(d["accession"]), int(d["txn_seq"]))] = d
    return out


def _row_of(hold: Mapping[str, Any]) -> Mapping[str, Any]:
    row = hold.get("row") or {}
    return row if isinstance(row, Mapping) else {}


def correcting_amendment(
    hold: Mapping[str, Any],
    states: Sequence[Any],
    amendments: Mapping[str, Mapping[str, Any]],
) -> str | None:
    """Rule 3's evidence: the accession of the first APPLIED amendment visible to the read, linked to the hold's
    filing (it emits for it), that carries a row with the same reporting person, transaction code, shares and
    price as the held row — ``None`` when there is none."""
    held = _row_of(hold)
    acc = str(hold["accession"])
    for st in states:
        if st.status != STATUS_APPLIED or acc not in st.emit_for:
            continue  # quiet: not applied, or it amends another filing
        am = amendments.get(st.accession)
        if am is None:
            continue  # quiet: a record this read cannot see yet is no evidence of a correction
        for r in am.get("rows") or ():
            if (
                _same_owner(r, held)
                and (r.get("txn_code") or None) == (held.get("txn_code") or None)
                and _same_value(r.get("shares"), held.get("shares"), _SHARES_TOL)
                and _same_value(r.get("price"), held.get("price"), _PRICE_TOL)
            ):
                return str(st.accession)
    return None


def filer_corrected(
    hold: Mapping[str, Any],
    states: Sequence[Any],
    amendments: Mapping[str, Mapping[str, Any]],
) -> bool:
    """Rule 3: an APPLIED amendment visible to the read, linked to the hold's filing (it emits for it), carries a
    row with the same reporting person, transaction code, shares and price as the held row."""
    return correcting_amendment(hold, states, amendments) is not None


# --- where a hold sits (the steward's queue) — ONE classification, shared with the read ----------------------

BUCKET_OWED = (
    "owed"  # no standing decision, not placed by the rule, not covered by the filer: the steward's
)
BUCKET_PLACED = "placed_by_rule"  # an on-time filing: counts from its filing night
BUCKET_FILER = "filer_corrected"  # the read's step 2 or 3: the filer's own amendment decides it
BUCKET_DECIDED = "decided"  # a standing steward approve: counts at the ratified date
BUCKET_DISMISSED = "dismissed"  # a standing steward dismiss: not counted
BUCKET_AMENDMENT_ROW = "amendment_row"  # a held Form 4/A row: listed, never applied (not built)
BUCKETS = (
    BUCKET_OWED,
    BUCKET_PLACED,
    BUCKET_FILER,
    BUCKET_DECIDED,
    BUCKET_DISMISSED,
    BUCKET_AMENDMENT_ROW,
)


def why_withdrawn(amendment: str | None) -> str:
    """``filer_corrected``'s ``why`` for rule 2, the filing withdrawn or a duplicate copy."""
    by = f" {amendment}" if amendment else ""
    return f"the filer's Form 4/A{by} withdraws this filing, or marks it a duplicate copy"


def why_row_replaced(amendment: str | None) -> str:
    """``filer_corrected``'s ``why`` for rule 2, the row replaced."""
    by = f" {amendment}" if amendment else ""
    return f"the filer's Form 4/A{by} replaces this row"


def _suppressor(states: Sequence[Any], accession: str, key: str) -> str | None:
    """The first visible amendment that suppresses the filing or replaces the row (the ``why``'s evidence)."""
    for st in states:
        if accession in st.suppress or key in st.suppress_rows:
            return str(st.accession)
    return None


def why_same_trade(amendment: str) -> str:
    """``filer_corrected``'s ``why`` for rule 3: the amendment that carries the same trade."""
    return f"the filer's Form 4/A {amendment} carries the same trade"


@dataclass(frozen=True)
class HoldState:
    """Where ONE held row sits as a read sees it: its ``bucket`` (``BUCKETS``), the date the read counts it from
    (``day`` — the filing night for ``placed_by_rule``, the ratified date for ``decided``, else ``None``) and how
    (``basis``: ``filing_night`` / ``ratified``), the standing steward ``decision`` it rests on (``decided`` /
    ``dismissed``), and a short ``why`` for ``filer_corrected``."""

    bucket: str
    day: date | None = None
    basis: str | None = None
    decision: Mapping[str, Any] | None = None
    why: str | None = None

    @property
    def counted(self) -> bool:
        """Does the read return the row (at ``day``, before its ``asof`` / floor gates)?"""
        return self.day is not None


def hold_state(
    hold: Mapping[str, Any],
    *,
    sup: Suppression,
    states: Sequence[Any],
    amendments: Mapping[str, Mapping[str, Any]],
    standing: Mapping[tuple[str, int], Mapping[str, Any]],
    on_time_days: int,
) -> HoldState:
    """The one decision ladder for one hold (the order in the module docstring), given what the read
    can see: ``sup`` / ``states`` / ``amendments`` from the 4/A resolution, ``standing`` the
    steward's standing decisions. ``resolve_holds`` and the steward's queue both call it, so they
    cannot disagree. A Form 4/A hold is ``amendment_row``.
    """
    if str(hold.get("form") or HOLD_FORM_4) != HOLD_FORM_4:
        return HoldState(BUCKET_AMENDMENT_ROW)
    acc, seq = str(hold["accession"]), int(hold["txn_seq"])
    # 2. the filing withdrawn / a duplicate copy, or the row replaced
    if acc in sup.withdrawn:
        return HoldState(BUCKET_FILER, why=why_withdrawn(_suppressor(states, acc, "")))
    rk = row_key({"accession": acc, "txn_seq": seq})
    if rk in sup.rows:
        return HoldState(BUCKET_FILER, why=why_row_replaced(_suppressor(states, acc, rk)))
    # 3. the filer's correction carries the same trade
    corrected_by = correcting_amendment(hold, states, amendments)
    if corrected_by is not None:
        return HoldState(BUCKET_FILER, why=why_same_trade(corrected_by))
    # 4. the steward's standing decision
    d = standing.get((acc, seq))
    if d is not None:
        if d["action"] != ACTION_APPROVE:
            return HoldState(BUCKET_DISMISSED, decision=d)
        return HoldState(
            BUCKET_DECIDED, day=_as_date(d.get("ratified_date")), basis=BASIS_RATIFIED, decision=d
        )
    # 5. the placement rule (6: else it waits for the steward)
    night = placement_night(hold, on_time_days)
    if night is not None:
        return HoldState(BUCKET_PLACED, day=night, basis=BASIS_FILING_NIGHT)
    return HoldState(BUCKET_OWED)


def hold_states(
    holds: Iterable[Mapping[str, Any]],
    *,
    hold_decisions: Iterable[Mapping[str, Any]],
    links: Iterable[Mapping[str, Any]],
    decisions: Iterable[Mapping[str, Any]],
    amendments: Iterable[Mapping[str, Any]],
    on_time_days: int,
) -> dict[tuple[str, int, str], HoldState]:
    """PURE — ``(accession, txn_seq, form) -> HoldState`` for ONE security's holds over the visible inputs (the
    same inputs ``resolve_holds`` takes)."""
    states = effective_states(links, decisions)
    sup = suppression_of(states)
    by_acc = latest_by_accession(amendments, "accession")
    standing = standing_hold_decisions(hold_decisions)
    return {
        (str(h["accession"]), int(h["txn_seq"]), str(h.get("form") or HOLD_FORM_4)): hold_state(
            h,
            sup=sup,
            states=states,
            amendments=by_acc,
            standing=standing,
            on_time_days=on_time_days,
        )
        for h in holds
    }


# --- the suggested date: the filing's own dates and arithmetic, never a model ---------------------
#
# A RECOMMENDATION for the steward's queue only: nothing the read calls reads it (``hold_state``,
# ``resolve_holds`` and the placement rule never do), and it is applied only when a steward approves it. In order:
#
# 1. the dates the filing itself WRITES with the held row's own month and day: in a footnote the row cites, as the
#    date of a stored row of the same filing (a SIBLING), or as the period of report, a ``00YY`` year read as
#    ``20YY`` (``suggestion_period_of_report``; the placement rule keeps reading the raw text);
# 2. the filing's BALANCE CHAIN: among the stored rows of the same ownership form (direct / indirect), the one
#    whose ``shares_owned_after`` is this row's opening balance (``_balance_chain``) dates the earliest the row can
#    be, the one whose balance opens from this row's the latest — table order is not evidence (the indirect rows
#    of a filing can follow its direct ones);
# 3. the month/day arithmetic (``_arithmetic_date``), unchanged.
#
# A candidate FITS when it is on or after the period of report (when readable) and inside the chain's window, which
# ends at the filing's market date. One fitting written date is suggested, else the arithmetic when it fits;
# ``agrees`` (one click may ratify it) also needs a readable period of report. A one-row filing whose row fits
# nothing suggests its period of report, agreeing only by the steward's setting. Anything else is WITHHELD: no
# date, the failed check and the filing's own window in words.
#
# 4. PEER FILINGS (``_with_peers``): the same trade in OTHER insiders' filings of the same issuer — a stored row
#    of another accession and another reporting owner, with the same transaction code and the same positive price,
#    whose filing SEC accepted within ``PEER_FILING_DAYS`` calendar days (market date) of this one and whose date
#    fits the window above (``peer_matches``). The peers are ONE source however many there are (one plan, one
#    administrator, often one filing agent). Peers whose dates differ are no basis. A single peer date that equals
#    the filing's own suggestion makes it agree (two sources); one the filing does not give is suggested without
#    agreeing; one that contradicts an agreeing suggestion takes the agreement away, both dates in the words.

_WRITTEN_DATE = re.compile(r"^\s*(\d{1,4})-(\d{1,2})-(\d{1,2})")

# where a suggestion comes from: the filing writes it (a footnote the row cites, a stored row of the same filing,
# its period of report with 00YY read as 20YY); the written month and day in the latest year on or before the
# filing; the period of report of a one-row filing whose row fits nothing
BASIS_FOOTNOTE = "footnote"
BASIS_SIBLING_ROW = "sibling_row"
BASIS_PERIOD_OF_REPORT = "period_of_report"
BASIS_ARITHMETIC = "arithmetic"
BASIS_ONE_ROW = "period_of_report_one_row"
# the same trade in other insiders' filings of the same issuer, agreeing with the filing's own date (or, without
# agreeing, the only date offered)
BASIS_PEER_FILINGS = "peer_filings"
SUGGESTION_BASES = (
    BASIS_FOOTNOTE,
    BASIS_SIBLING_ROW,
    BASIS_PERIOD_OF_REPORT,
    BASIS_ARITHMETIC,
    BASIS_ONE_ROW,
    BASIS_PEER_FILINGS,
)
# how near (calendar days, on the acceptance's market date) another insider's filing must be to count as a peer
PEER_FILING_DAYS = 3
# a date the filing writes in several places takes the first of these as its basis
_WRITTEN_BASES = (BASIS_FOOTNOTE, BASIS_SIBLING_ROW, BASIS_PERIOD_OF_REPORT)

_MONTHS = {
    name: i
    for i, names in enumerate(
        (
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sept", "sep"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ),
        start=1,
    )
    for name in names
}
_MONTH_NAMES = "|".join(sorted(_MONTHS, key=len, reverse=True))
# the three ways a footnote writes a date: a month name (or its abbreviation), m/d/yyyy, yyyy-mm-dd
_FOOTNOTE_DATE = re.compile(
    rf"\b(?P<mon>{_MONTH_NAMES})\.?\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y>\d{{4}})\b"
    r"|\b(?P<m2>\d{1,2})/(?P<d2>\d{1,2})/(?P<y2>\d{4})\b"
    r"|\b(?P<y3>\d{4})-(?P<m3>\d{1,2})-(?P<d3>\d{1,2})\b",
    re.IGNORECASE,
)


class Suggestion(NamedTuple):
    """The suggestion for one held row (``suggest``). ``date`` = the suggested date (``None`` =
    withheld or none); ``agrees`` = one click may ratify it; ``words`` = the reason in plain
    words; ``window_from`` /
    ``window_to`` = the filing's own range for the row; ``ambiguous`` = the filing writes more than
    one fitting date (the latest is shown).
    """

    date: date | None
    agrees: bool
    basis: str | None = None
    words: str | None = None
    window_from: date | None = None
    window_to: date | None = None
    ambiguous: bool = False


def filing_market_date(hold: Mapping[str, Any]) -> date | None:
    """The latest date a held row's trade can be: the market date of its filing's acceptance, else its filing
    date (``filed``), else ``None`` (neither known)."""
    at = _aware(hold.get("accepted"))
    if at is not None:
        return market_date_of(at)
    return _as_date(hold.get("filed"))


def _written_month_day(text: object) -> tuple[int, int] | None:
    if text is None:
        return None
    m = _WRITTEN_DATE.match(str(text))
    if m is None:
        return None
    month, day = int(m.group(2)), int(m.group(3))
    if not 1 <= month <= 12 or not 1 <= day <= 31:
        return None
    return month, day


def date_as_filed(hold: Mapping[str, Any]) -> str | None:
    """The text of the filing's own transaction date (the hold's ``row``)."""
    r = _row_of(hold)
    v = r.get(TXN_DATE_AS_FILED) or r.get("txn_date")
    return None if v is None else str(v)


def suggestion_period_of_report(hold: Mapping[str, Any]) -> date | None:
    """The period of report the suggestion reads: the filed text as a date, a year below 100 read as
    ``20YY`` only when that is the accession's filing year or the year before, and the result
    possible under the year rule; else ``None``. The placement rule never reads this."""
    por = _readable_date(hold.get("period_of_report_as_filed"))
    if por is None:
        return None
    acc = str(hold["accession"])
    if por.year < 100:
        filing_year = accession_filing_year(acc)
        if filing_year is None:
            return None
        year = next((y for y in (filing_year, filing_year - 1) if y % 100 == por.year), None)
        if year is None:
            return None
        try:
            por = por.replace(year=year)
        except ValueError:
            return None  # quiet: Feb 29 in a common year; the suggestion then says the period cannot be read
    return por if year_is_possible(por, acc) else None


def _footnote_dates(texts: object) -> list[date]:
    """Every date written in the footnotes a row cites (``row["txn_footnotes"]``), in reading order."""
    if not isinstance(texts, (list, tuple)):
        return []
    out: list[date] = []
    for text in texts:
        for m in _FOOTNOTE_DATE.finditer(str(text)):
            if m.group("mon"):
                ymd = (int(m.group("y")), _MONTHS[m.group("mon").lower()], int(m.group("d")))
            elif m.group("m2"):
                ymd = (int(m.group("y2")), int(m.group("m2")), int(m.group("d2")))
            else:
                ymd = (int(m.group("y3")), int(m.group("m3")), int(m.group("d3")))
            try:
                out.append(date(*ymd))
            except ValueError:
                continue  # quiet: an impossible footnote date cannot be the trade's; it only feeds a suggestion
    return out


def _number(v: object) -> float | None:
    """A share count or balance as a finite float, else ``None`` (missing or unreadable proves nothing)."""
    if v is None or v == "":
        return None
    try:
        x = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):  # quiet: an unreadable number proves nothing to the suggestion
        return None
    return x if math.isfinite(x) else None


def _same_shares(a: float, b: float) -> bool:
    return abs(a - b) <= _SHARES_TOL * max(1.0, abs(a), abs(b))


class _Chain(NamedTuple):
    """The stored rows the held row's balance proves: ``before`` = the row whose balance this row opens from,
    ``after`` = the row whose balance opens from this row's (each ``None`` when not proven)."""

    before: Mapping[str, Any] | None
    after: Mapping[str, Any] | None


def _balance_chain(hold: Mapping[str, Any], siblings: Sequence[Mapping[str, Any]]) -> _Chain:
    """The filing's balance chain around the held row, among siblings of its own ownership form that
    carry a date and a balance. Before: the one sibling whose ``shares_owned_after`` is the row's
    opening balance. After: the one other sibling whose balance differs from the row's by exactly
    that sibling's shares. A missing value or several matches proves nothing."""
    r = _row_of(hold)
    own_after, own_shares = _number(r.get("shares_owned_after")), _number(r.get("shares"))
    form = r.get("direct_indirect")
    if own_after is None or own_shares is None or form not in ("D", "I"):
        return _Chain(None, None)
    same = [
        s
        for s in siblings
        if s.get("direct_indirect") == form
        and _number(s.get("shares_owned_after")) is not None
        and _as_date(s.get("valid_from")) is not None
    ]
    code = str(r.get("acquired_disposed") or "").strip().upper()
    opening = {"A": (own_after - own_shares,), "D": (own_after + own_shares,)}.get(
        code, (own_after - own_shares, own_after + own_shares)
    )
    before = [
        s for s in same if any(_same_shares(_number(s["shares_owned_after"]), o) for o in opening)
    ]
    first = before[0] if len(before) == 1 else None
    after = []
    for s in same:
        shares = _number(s.get("shares"))
        if s is first or shares is None:
            continue  # quiet: the row already placed before this one, or one with no share count to prove a step
        if _same_shares(abs(_number(s["shares_owned_after"]) - own_after), shares):
            after.append(s)
    return _Chain(first, after[0] if len(after) == 1 else None)


def _arithmetic_date(month_day: tuple[int, int], ceiling: date) -> date | None:
    """The written month and day in the latest year that puts it on or before ``ceiling``, tried in that date's
    year and the year before (never more than a year before the filing); ``None`` when neither year has it.
    """
    month, day = month_day
    for year in (ceiling.year, ceiling.year - 1):
        try:
            cand = date(year, month, day)
        except ValueError:  # quiet: Feb 29 in a common year; with no date the words say so
            continue
        if cand <= ceiling:
            return cand
    return None


def _and(parts: Sequence[str]) -> str:
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def _balance(v: object) -> str:
    n = _number(v)
    if n is None:
        return "?"
    return f"{n:,.0f}" if n == int(n) else f"{n:,.4f}".rstrip("0").rstrip(".")


def suggest(
    hold: Mapping[str, Any],
    siblings: Iterable[Mapping[str, Any]] = (),
    *,
    peers: Iterable[Mapping[str, Any]] = (),
    row_count: int | None = None,
    one_row_por_agrees: bool = False,
) -> Suggestion:
    """The suggestion (the section comment states the rule), never applied by itself. ``siblings`` =
    stored rows of the hold's filing and security; ``peers`` = candidate stored rows of other
    filings (``peer_matches`` picks among them); ``row_count`` = the filing's rows for the security
    (``None`` = unknown, never read as one row); ``one_row_por_agrees`` = the steward's setting,
    read by the caller.
    """
    base = _filing_suggestion(
        hold, siblings, row_count=row_count, one_row_por_agrees=one_row_por_agrees
    )
    return _with_peers(hold, base, peer_matches(hold, peers, base))


def peer_matches(
    hold: Mapping[str, Any], candidates: Iterable[Mapping[str, Any]], base: Suggestion
) -> list[Mapping[str, Any]]:
    """The candidates that are the same trade in another insider's filing (the section comment, step
    4): another accession and owner, the same issuer, code and positive price, an acceptance within
    ``PEER_FILING_DAYS`` of the held row's filing, and a date inside the held row's window
    (``base``). No code, price, filing date or window: no peers."""
    r = _row_of(hold)
    code = (r.get("txn_code") or "").strip()
    price = _number(r.get("price"))
    ceiling = filing_market_date(hold)
    high, low = base.window_to, base.window_from
    if not code or price is None or price <= 0 or ceiling is None or high is None:
        return []
    acc = str(hold["accession"])
    out = []
    for c in candidates:
        at = _aware(c.get("accepted"))
        d = _as_date(c.get("valid_from"))
        c_price = _number(c.get("price"))
        if (
            at is None
            or d is None
            or c_price is None
            or c_price <= 0
            or str(c.get("accession")) == acc
            or (c.get("txn_code") or "").strip() != code
            or not _same_value(c_price, price, _PRICE_TOL)
            or _same_owner(c, r)
            or _other_issuer(c, r)
            or abs((market_date_of(at) - ceiling).days) > PEER_FILING_DAYS
            or d > high
            or (low is not None and d < low)
        ):
            continue  # quiet: not the same trade in another insider's filing, so not a peer
        out.append(c)
    return out


def _other_issuer(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """Two rows whose filings name DIFFERENT issuer CIKs (a row stored before the other-issuer screen); unknown on
    either side is not a difference."""
    ca, cb = norm_cik(a.get("issuer_cik")), norm_cik(b.get("issuer_cik"))
    return ca is not None and cb is not None and ca != cb


def _price(v: object) -> str:
    n = _number(v)
    return "?" if n is None else f"${n:,.4f}".rstrip("0").rstrip(".")


def _with_peers(
    hold: Mapping[str, Any], base: Suggestion, peers: Sequence[Mapping[str, Any]]
) -> Suggestion:
    """Step 4 of the section comment over the filing's own suggestion ``base``. No peer: ``base`` unchanged."""
    if not peers:
        return base
    r = _row_of(hold)
    accs = sorted({str(p["accession"]) for p in peers})
    dates = sorted({_as_date(p["valid_from"]) for p in peers})
    trade = f"{r.get('txn_code')}, {_price(r.get('price'))}"
    where = "another insider's filing" if len(accs) == 1 else "other insiders' filings"
    if len(dates) > 1:
        # peers that disagree with each other are no basis: the filing's own suggestion stands, said so
        tail = (
            f"; {where} with the same trade ({trade}: {_and(accs)}) give "
            f"{_and([d.isoformat() for d in dates])}, which disagree, so they are no basis"
        )
        return base._replace(words=f"{base.words}{tail}")
    d = dates[0]
    same = f"the same trade ({trade}) in {where} of the same issuer ({_and(accs)})"
    if base.date == d:
        if base.agrees:
            return base._replace(words=f"{base.words}; also {same}")
        if base.ambiguous:
            # the filing itself writes several dates: peers picking one are still a single source
            return base._replace(words=f"{base.words}; {same} is dated {d.isoformat()}")
        return base._replace(
            agrees=True,
            basis=BASIS_PEER_FILINGS,
            words=f"{base.words}; {same} is dated the same day, a second source, so it agrees",
        )
    if base.date is not None:
        # peers contradict the filing's own suggestion: never one click (rule zero), both dates in the words
        verdict = "so it does not agree" if base.agrees else "so neither agrees on its own"
        return base._replace(
            agrees=False,
            words=f"{base.words}; but {same} is dated {d.isoformat()}, {verdict}",
        )
    # the filing gives no date (withheld): the peers' date is offered, one source, never agreeing
    return base._replace(
        date=d,
        agrees=False,
        basis=BASIS_PEER_FILINGS,
        words=(
            f"{d.isoformat()}: the date of {same}; the filing's own dates give none ({base.words}), "
            "so it does not agree on its own"
        ),
    )


def _filing_suggestion(
    hold: Mapping[str, Any],
    siblings: Iterable[Mapping[str, Any]] = (),
    *,
    row_count: int | None = None,
    one_row_por_agrees: bool = False,
) -> Suggestion:
    """Steps 1–3 of the section comment: the suggestion from the hold's own filing alone (``suggest``'s
    arguments, no peers)."""
    text = date_as_filed(hold)
    ceiling = filing_market_date(hold)
    if ceiling is None:
        return Suggestion(
            None,
            False,
            words="no acceptance and no filing date are known, so no date can be checked",
        )
    month_day = _written_month_day(text)
    if month_day is None:
        return Suggestion(None, False, words=f"the row's written date ({text}) cannot be read")
    acc, seq = str(hold["accession"]), hold.get("txn_seq")
    sibs = [s for s in siblings if seq is None or int(s["txn_seq"]) != int(seq)]
    por = suggestion_period_of_report(hold)
    chain = _balance_chain(hold, sibs)
    first = _as_date(chain.before["valid_from"]) if chain.before is not None else None
    last = _as_date(chain.after["valid_from"]) if chain.after is not None else None
    low = max((d for d in (por, first) if d is not None), default=None)
    high = min(d for d in (last, ceiling) if d is not None)

    def fits(d: date) -> bool:
        return (low is None or d >= low) and d <= high

    def window(date_: date | None, agrees: bool, basis: str | None, words: str) -> Suggestion:
        return Suggestion(date_, agrees, basis, words, low, high)

    # 1. the dates the filing writes with this row's month and day (on or before the filing, the year rule)
    written: dict[date, dict[str, list[int]]] = {}

    def add(d: date | None, basis: str, row: int | None = None) -> None:
        if (
            d is None
            or (d.month, d.day) != month_day
            or d > ceiling
            or not year_is_possible(d, acc)
        ):
            return
        rows = written.setdefault(d, {}).setdefault(basis, [])
        if row is not None and row not in rows:
            rows.append(row)

    for d in _footnote_dates(_row_of(hold).get("txn_footnotes")):
        add(d, BASIS_FOOTNOTE)
    for s in sibs:
        add(_as_date(s.get("valid_from")), BASIS_SIBLING_ROW, int(s["txn_seq"]))
    add(por, BASIS_PERIOD_OF_REPORT)
    no_por = (
        ""
        if por is not None
        else "; the period of report cannot be read, so it does not agree on its own"
    )

    fitting = sorted(d for d in written if fits(d))
    if len(fitting) == 1:
        d = fitting[0]
        sources = written[d]
        basis = next(b for b in _WRITTEN_BASES if b in sources)
        parts = []
        if BASIS_FOOTNOTE in sources:
            parts.append("written in a footnote this row cites")
        if BASIS_SIBLING_ROW in sources:
            rows = sorted(sources[BASIS_SIBLING_ROW])
            label = "row" if len(rows) == 1 else "rows"
            parts.append(f"the date of {label} {_and([str(n) for n in rows])} of the same filing")
        if BASIS_PERIOD_OF_REPORT in sources:
            as_filed = str(hold.get("period_of_report_as_filed") or "").strip()
            filed_as = f" (written {as_filed})" if as_filed[:10] != d.isoformat() else ""
            parts.append(f"the filing's period of report{filed_as}")
        return window(d, por is not None, basis, f"{d.isoformat()}: {_and(parts)}{no_por}")
    if len(fitting) > 1:
        d = fitting[-1]
        return window(
            d,
            False,
            next(b for b in _WRITTEN_BASES if b in written[d]),
            f"the filing writes {_and([x.isoformat() for x in fitting])} with this row's month and day; "
            f"the latest is shown, and it does not agree on its own",
        )._replace(ambiguous=True)

    # 2. the month/day arithmetic, when it fits
    arith = _arithmetic_date(month_day, ceiling)
    if arith is not None and fits(arith):
        return window(
            arith,
            por is not None,
            BASIS_ARITHMETIC,
            f"{arith.isoformat()}: the written month and day ({text}) in the latest year on or before the "
            f"filing's market date ({ceiling.isoformat()}){no_por}",
        )

    # 3. a one-row filing: its period of report (the filing's earliest trade is its only one)
    if row_count == 1 and not sibs and por is not None and por <= ceiling:
        agrees = bool(one_row_por_agrees)
        tail = "" if agrees else ", so it does not agree on its own"
        return window(
            por,
            agrees,
            BASIS_ONE_ROW,
            f"{por.isoformat()}: the period of report of a one-row filing; the row's written date ({text}) "
            f"fits neither it nor the filing{tail}",
        )

    # 4. WITHHELD: the failed check, and the filing's own window
    if arith is None:
        why = f"the written month and day ({text}) exist in neither {ceiling.year} nor {ceiling.year - 1}"
    elif por is not None and arith < por:
        why = f"{arith.isoformat()} is before the period of report ({por.isoformat()})"
    elif first is not None and arith < first:
        why = (
            f"{arith.isoformat()} is before the {first.isoformat()} row this one follows in the filing's "
            f"balances ({_balance(chain.before['shares_owned_after'])} -> "
            f"{_balance(_row_of(hold).get('shares_owned_after'))} shares)"
        )
    else:
        why = (
            f"{arith.isoformat()} is after the {high.isoformat()} row that follows this one in the filing's "
            f"balances ({_balance(_row_of(hold).get('shares_owned_after'))} -> "
            f"{_balance(chain.after['shares_owned_after'] if chain.after else None)} shares)"
        )
    if low is None:
        span = f"the filing puts it on or before {high.isoformat()}"
    elif low > high:
        span = f"the filing's own dates leave no window ({low.isoformat()} is after {high.isoformat()})"
    else:
        span = f"the filing puts it between {low.isoformat()} and {high.isoformat()}"
    return window(None, False, None, f"{why}; {span}")


def suggested_date(hold: Mapping[str, Any]) -> tuple[date | None, bool]:
    """``(date, agrees)`` of ``suggest`` for a hold read alone (no stored sibling rows, its row count unknown)."""
    s = suggest(hold)
    return s.date, s.agrees


def ratify_problem(hold: Mapping[str, Any], ratified: date) -> str | None:
    """Why a steward's ratified date cannot stand (``None`` = it can): it must pass the year rule (not before
    1934, not after the accession's filing year) and be on or before the filing's market date — which must be
    known."""
    if not year_is_possible(ratified, str(hold["accession"])):
        return (
            f"{ratified.isoformat()} fails the year rule (before {SECTION_16_EPOCH_YEAR}, or after the "
            "filing's year)"
        )
    ceiling = filing_market_date(hold)
    if ceiling is None:
        return "the filing has no acceptance and no filing date, so no ratified date can be checked"
    if ratified > ceiling:
        return f"{ratified.isoformat()} is after the filing's market date {ceiling.isoformat()}"
    return None


def held_fact_row(hold: Mapping[str, Any], valid_from: date, basis: str) -> dict[str, Any]:
    """One returned held row in ``fact_insider_txn``'s shape (built from the hold's parsed ``row``), dated
    ``valid_from``, plus ``date_basis`` / ``txn_date_as_filed`` / ``hold_id``."""
    r = _row_of(hold)
    out: dict[str, Any] = {c: None for c in INSIDER_TXN_COLUMNS}
    out.update({c: r.get(c) for c in INSIDER_TXN_COLUMNS if c in r})
    out.update(
        {
            "id": hold["id"],
            "tenant_id": hold["tenant_id"],
            "security_id": hold["security_id"],
            "accession": hold["accession"],
            "valid_from": valid_from,
            "valid_to": None,
            "recorded_at": hold["recorded_at"],
            "supersedes": None,
            "txn_seq": hold["txn_seq"],
            "accepted": hold.get("accepted"),
        }
    )
    out[DATE_BASIS] = basis
    out[TXN_DATE_AS_FILED] = r.get(TXN_DATE_AS_FILED) or r.get("txn_date")
    out[HOLD_ID] = hold["id"]
    return out


def resolve_holds(
    rows: Sequence[dict[str, Any]],
    *,
    holds: Iterable[Mapping[str, Any]],
    hold_decisions: Iterable[Mapping[str, Any]],
    amendments: Iterable[Mapping[str, Any]],
    links: Iterable[Mapping[str, Any]],
    decisions: Iterable[Mapping[str, Any]],
    own_ciks: Iterable[str] = (),
    asof: date,
    lower: date | None = None,
    on_time_days: int,
) -> list[dict[str, Any]]:
    """PURE — ONE security's resolved insider rows (``resolve_insider_rows``'s output) with its Form 4 holds
    resolved (the module docstring's six steps). ``holds`` / ``hold_decisions`` are every row the read can see
    (the caller's gate); ``amendments`` / ``links`` / ``decisions`` the 4/A inputs the read already resolved
    with. No Form 4 hold -> ``rows`` is returned unchanged (the same list)."""
    form4 = [h for h in holds if str(h.get("form") or HOLD_FORM_4) == HOLD_FORM_4]
    if not form4:
        return rows if isinstance(rows, list) else list(rows)
    keys = {(str(h["accession"]), int(h["txn_seq"])) for h in form4}
    # 1. a stored row with a hold is never returned at its written date (an emitted 4/A row is the 4/A's own)
    kept = [
        r
        for r in rows
        if AMENDS_ACCESSION in r or (str(r.get("accession")), r.get("txn_seq")) not in keys
    ]
    states = effective_states(links, decisions)
    sup = suppression_of(states)  # the SAME suppression the stored rows got (resolve_insider_rows)
    by_acc = latest_by_accession(amendments, "accession")
    standing = standing_hold_decisions(hold_decisions)
    own = frozenset(c for c in (norm_cik(x) for x in own_ciks) if c)
    emitted: list[dict[str, Any]] = []
    for h in sorted(form4, key=lambda x: (str(x["accession"]), int(x["txn_seq"]))):
        # steps 2-6: the ONE ladder (``hold_state``) the steward's queue also reads
        st = hold_state(
            h,
            sup=sup,
            states=states,
            amendments=by_acc,
            standing=standing,
            on_time_days=on_time_days,
        )
        day, basis = st.day, st.basis
        if day is None or basis is None or day > asof or (lower is not None and day < lower):
            continue  # quiet: not counted, or outside the read's dates; the steward's queue shows it
        out = held_fact_row(h, day, basis)
        if not is_other_issuer(out, own):
            emitted.append(out)
    if not emitted and len(kept) == len(rows):
        return rows if isinstance(rows, list) else list(rows)
    return kept + emitted


# --- the words --------------------------------------------------------------------------------------------

# the hold's ``reason`` code (``ingest.edgar.form4.HOLD_*``, the rule's own) in the operator's words
REASON_WORDS = {
    "year_before_1934": "the year is before 1934, when insider reporting began",
    "year_after_filing_year": "the year is after the year the filing was made",
    "after_filing": "the date is after SEC accepted the filing",
}

# each bucket as the panel and the run report name it
BUCKET_WORDS = {
    BUCKET_OWED: "owed your decision",
    BUCKET_PLACED: "placed by rule (counted from the filing night)",
    BUCKET_FILER: "corrected by the filer",
    BUCKET_DECIDED: "decided",
    BUCKET_DISMISSED: "dismissed",
    BUCKET_AMENDMENT_ROW: "held in a Form 4/A (cannot be applied yet)",
}


def reason_words(code: str | None) -> str:
    """A hold's reason code in the operator's words (the code itself when it is not one the rule writes)."""
    return REASON_WORDS.get(code or "", code or "unknown")


# The most held rows one page NAMES; the rest are counted (the Form 4/A page's cap, the same number).
PAGE_NAME_CAP = 8


def _shares(shares: float | int | None) -> str:
    if shares is None:
        return "? sh"
    try:
        n = float(shares)
    except (TypeError, ValueError):  # quiet: the text as filed is shown instead
        return f"{shares} sh"
    return f"{n:,.0f} sh" if n == int(n) else f"{n:,.4f}".rstrip("0").rstrip(".") + " sh"


def hold_label(
    *,
    ticker: str | None,
    security_id: str,
    accession: str,
    form: str,
    code: str | None,
    shares: float | int | None,
    bucket: str | None = None,
) -> str:
    """One held row as the page names it: the ticker (else the security id's first 8 characters), the
    accession, the transaction code and the shares — ``"ABCD 0000000000-24-000001 (A, 22,500 sh)"``; a row of an
    amendment says so (``"... 4/A (S, 100 sh)"``), and a row in bucket ``amendment_row`` adds its own words
    (``AMENDMENT_ROW_WORDS``)."""
    who = ticker or security_id[:8]
    amended = " 4/A" if form == "4/A" else ""
    label = f"{who} {accession}{amended} ({code or '?'}, {_shares(shares)})"
    if bucket == BUCKET_AMENDMENT_ROW:
        label += f" {AMENDMENT_ROW_WORDS}"
    return label


# what a held Form 4/A row means for the operator: nobody can act on it in the queue yet, so it is told once
AMENDMENT_ROW_WORDS = (
    "[held in a Form 4/A: it cannot be applied yet, so the amendment's trade is not counted]"
)

# the buckets whose NEW rows page once: a row nothing counts until someone acts (owed), and a row nothing can
# count yet (a held Form 4/A row); a row placed by the rule or corrected by the filer is counted — quiet
PAGED_BUCKETS = frozenset({BUCKET_OWED, BUCKET_AMENDMENT_ROW})


def page_names(named: Sequence[str], more: int) -> str:
    """The named rows, then the count of the rest — ``"A, B (+3 more in the run artifact)"``."""
    shown = ", ".join(named)
    if not more:
        return shown
    tail = f"+{more} more in the run artifact"
    return f"{shown} ({tail})" if shown else tail


def page_bit(named: Sequence[str], more: int) -> str:
    """The health line for new held rows that are not counted (``PAGED_BUCKETS``), without its
    closing note (each surface adds its own)."""
    n = len(named) + more
    return (
        f"{n} insider row(s) held because the filing's transaction date cannot be true, not counted: "
        f"{page_names(named, more)} — a Form 4 row is owed a steward decision on Admin (Held insider rows), "
        "and no date is invented"
    )


def quiet_new_line(by_bucket: Mapping[str, int]) -> str:
    """The printed report's ONE quiet line for NEW held rows that need no decision (placed by rule, corrected
    by the filer, a standing decision): counted, never paged. ``""`` when there are none."""
    quiet = {b: n for b, n in by_bucket.items() if n and b not in PAGED_BUCKETS}
    if not quiet:
        return ""
    parts = "; ".join(f"{n} {BUCKET_WORDS.get(b, b)}" for b, n in sorted(quiet.items()))
    return f"{sum(quiet.values())} new held insider row(s) that need no decision ({parts}) — quiet"


def owed_flag_reason(n: int, accessions: Sequence[str]) -> str:
    """The data flag's reason for a company with OWED held rows (``domain.data_flags.INSIDER_HOLD_OWED``)."""
    filings = ", ".join(accessions)
    return (
        f"{n} insider row(s) from filing {filings} are held: the filing's transaction date cannot be true, "
        "and no steward has ratified a date yet, so the insider counts leave them out."
    )


OWED_FLAG_CLEARS = (
    "Clears when a steward ratifies a date or dismisses the row on Admin (Held insider rows), or when the "
    "filer's own Form 4/A corrects it."
)

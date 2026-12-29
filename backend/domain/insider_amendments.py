"""Form 4/A amendments: the pure rules that link an amendment to its original (``link_amendment``),
classify what it changed (``classify``) and resolve a security's insider rows against the
amendments, links and decisions a read can see (``resolve_insider_rows``).

The system applies every amendment linked to a definite original; only what it cannot resolve is
owed to the operator (``review_bucket``). The Postgres as-of read and the replay export share this
resolver, so nothing here touches a database, a clock or the network.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any

from domain.config import DEFAULT_CONFIG
from domain.insider_internal_transfers import screen_internal_transfers
from domain.insider_joint_reports import collapse_joint_reports

# --- the vocabulary -----------------------------------------------------------------------------------

NO_ROWS = "no_rows"
CLERICAL = "clerical"
FIELD_CHANGE = "field_change"
UNLINKED = "unlinked"
CORRECTION = "correction"
VOID = "void"
DUPLICATES = "duplicates"
PARTIAL = "partial"
CONSOLIDATION = "consolidation"
ADDITION = "addition"
RESTATEMENT = "restatement"
AMBIGUOUS = "ambiguous"

DISPOSITIONS: tuple[str, ...] = (
    NO_ROWS,
    CLERICAL,
    FIELD_CHANGE,
    UNLINKED,
    CORRECTION,
    VOID,
    DUPLICATES,
    PARTIAL,
    CONSOLIDATION,
    ADDITION,
    RESTATEMENT,
    AMBIGUOUS,
)
# inert: nothing to apply and nothing to ratify (listed quietly)
INERT_DISPOSITIONS = frozenset({NO_ROWS, CLERICAL, UNLINKED})
# applied by the LINK itself — a clean 1:1 correction (the operator may still `keep` the original)
AUTO_DISPOSITIONS = frozenset({CORRECTION})
# applied by a decision; a cancellation suppresses its target while pending too
SUPPRESS_WHILE_PENDING = frozenset({VOID, DUPLICATES})
# applied by a decision; nothing changes while one is pending
ROUTED_NO_PROVISIONAL = frozenset({PARTIAL, CONSOLIDATION, ADDITION, RESTATEMENT, FIELD_CHANGE})
ROUTED_DISPOSITIONS = SUPPRESS_WHILE_PENDING | ROUTED_NO_PROVISIONAL
# every disposition the linker resolves to a definite original: the system applies each one
RESOLVED_DISPOSITIONS = AUTO_DISPOSITIONS | ROUTED_DISPOSITIONS
# the dispositions whose application replaces rows, by ``match_rows`` (a correction already pairs
# every changed row 1:1; a void / duplicates removes rows, it does not replace them)
MATCHED_DISPOSITIONS = ROUTED_NO_PROVISIONAL

# the bases of a system ``apply``: ``system:no-signal-effect`` when its effect changes no row a call
# signal reads; ``system:filer-correction`` for every other amendment resolved to a definite
# original
BASIS_NO_SIGNAL_EFFECT = "system:no-signal-effect"
BASIS_FILER_CORRECTION = "system:filer-correction"
# the SYSTEM's resolutions that KEEP the original (a ``keep`` decision) — a zero-row 4/A (a void) whose filer's
# text retracts nothing (``system:no-retraction``: it fixes holdings / Table II / a power of attorney — inert,
# quiet), or retracts but whose original holds several transactions (``system:held``: the text cannot say which
# one it retracts — the original stands, owed to the operator) — ``void_reading``
BASIS_NO_RETRACTION = "system:no-retraction"
BASIS_HELD = "system:held"
SYSTEM_BASES: tuple[str, ...] = (
    BASIS_FILER_CORRECTION,
    BASIS_NO_SIGNAL_EFFECT,
    BASIS_NO_RETRACTION,
    BASIS_HELD,
)
# the basis of the system's ``revoke`` of its own earlier decision when it re-links an amendment to
# another original (``relink_rule``); the decision against the new original is recorded beside it.
# Never written over anything the operator did.
BASIS_RELINK = "system:relink"
# the two re-link rules: the old link's original was SEC-accepted after the amendment; the old link was
# ambiguous and exactly one candidate holds a row the amendment accounts for
RELINK_ORDER = "made-public-after"
RELINK_TIE_BREAK = "row-tie-break"
# rule ``2026-11-amendment-linker-sees-held-rows`` — the third re-link rule: the old link was computed without the
# original's HELD rows (``insider_txn_hold``), and seeing them changes the link or the rows it replaces
RELINK_HELD = "sees-held-rows"
# the basis of the system's ``revoke`` of its own legacy ``apply`` (``replaced_rows`` NULL on a
# matched disposition), re-recorded with its row match when that changes the read
# (``rederive_scope``). Never written over anything the operator did.
BASIS_REDERIVE = "system:rederive"
# the basis of the system's ``link`` of an ambiguous amendment to the one candidate that matches
# every row it reports by shares + price, same owner (``sole_match``)
BASIS_SOLE_MATCH = "system:sole-match"
_SYSTEM_PREFIX = "system:"
# the operator's three verdicts on an owed amendment: Use the correction (``apply`` — the whole original replaced),
# Keep the original (``keep``), Add to the original (an ``apply`` that replaces nothing — ``replaced_rows = []``:
# every original row stands and the amendment's rows are added)
ACTION_ADD = "add"
BASIS_OPERATOR_ADD = "operator:add"

# where an amendment sits in the operator's review (``review_bucket``):
# owed       — only the operator can resolve it, and a call can read the rows it touches
# auto       — resolved automatically (a standing system apply or no-retraction keep, or a correction applied
#              by its link)
# decided    — a standing OPERATOR verdict (including one over a system decision)
# queued     — resolvable, no decision yet: the next pass's sweep resolves it
# historical — unresolvable (ambiguous, an unresolved row match, or a held void), but no call reads the rows it
#              touches: the originals stand
# inert      — nothing to apply
REVIEW_OWED = "owed"
REVIEW_AUTO = "auto"
REVIEW_DECIDED = "decided"
REVIEW_QUEUED = "queued"
REVIEW_HISTORICAL = "historical"
REVIEW_INERT = "inert"
REVIEWS: tuple[str, ...] = (
    REVIEW_OWED,
    REVIEW_AUTO,
    REVIEW_DECIDED,
    REVIEW_QUEUED,
    REVIEW_HISTORICAL,
    REVIEW_INERT,
)


def is_system_basis(basis: object) -> bool:
    """Was a decision written by the SYSTEM (``system:*``), not the operator (``operator:*``)?"""
    return str(basis or "").startswith(_SYSTEM_PREFIX)


def system_basis(disposition: str, signal_effect: bool) -> str | None:
    """The basis the system applies an amendment of ``disposition`` with, or ``None`` when it cannot
    (an ambiguous or inert one). ``signal_effect`` only picks the basis."""
    if disposition not in RESOLVED_DISPOSITIONS:
        return None
    return BASIS_FILER_CORRECTION if signal_effect else BASIS_NO_SIGNAL_EFFECT


# the link cascade's methods
METHOD_ORIG_DATE_OWNER = "orig_date_owner"  # issuer (the member) + owner + dateOfOriginalSubmission
METHOD_OWNER_TXN_DATE = "owner_txn_date"  # owner + transaction-date overlap (the fallback)
METHOD_NONE = "none"  # no candidate (unlinked / no rows)
METHODS: tuple[str, ...] = (METHOD_ORIG_DATE_OWNER, METHOD_OWNER_TXN_DATE, METHOD_NONE)

# a link's status as the system classified it (the EFFECTIVE status also reads the decisions)
STATUS_APPLIED = "applied"
STATUS_PENDING = "pending"
STATUS_INERT = "inert"
STATUSES: tuple[str, ...] = (STATUS_APPLIED, STATUS_PENDING, STATUS_INERT)

# the operator's decisions
ACTION_APPLY = "apply"
ACTION_KEEP = "keep"
ACTION_LINK = "link"
ACTION_REVOKE = "revoke"
ACTIONS: tuple[str, ...] = (ACTION_APPLY, ACTION_KEEP, ACTION_LINK, ACTION_REVOKE)
VERDICTS = frozenset({ACTION_APPLY, ACTION_KEEP})

# the key an EMITTED (amended) row carries: the original accession it supersedes (provenance, #6)
AMENDS_ACCESSION = "amends_accession"


def page_text(named: Sequence[str], more: int) -> str:
    """A page's list of NEW amendments owed a decision: the named ones (every in-window one — an item that can
    move tonight's call is never collapsed into a count — then the other owed ones up to the page's cap), the
    rest counted — ``(+N more in Admin)``."""
    if not named:
        return f"none inside tonight's signal windows (+{more} in Admin)" if more else ""
    shown = ", ".join(named)
    return f"{shown} (+{more} more in Admin)" if more else shown


# ``fact_insider_txn``'s columns, in table order — the shape every resolved row has, so an emitted row reads
# exactly like a stored one to every consumer. ``tests/db/test_insider_amendments.py`` pins this against the
# live table, so a new column fails there, never as a silently missing key.
INSIDER_TXN_COLUMNS: tuple[str, ...] = (
    "id",
    "tenant_id",
    "security_id",
    "insider_name",
    "insider_role",
    "txn_code",
    "shares",
    "price",
    "usd",
    "accession",
    "valid_from",
    "valid_to",
    "recorded_at",
    "supersedes",
    "txn_seq",
    "aff_10b5_1",
    "issuer_cik",
    "issuer_name",
    "rpt_owner_cik",
    "accepted",
    "security_title",
    "issuer_foreign_symbol",
    "direct_indirect",
    "shares_owned_after",
    "ownership_nature",
    "txn_footnotes",
    "filing_natures",
    "issuer_trading_symbol",
)


def status_for(disposition: str, signal_effect: bool = True) -> str:
    """The status the system gives a link of ``disposition`` before any decision: applied when
    resolved to a definite original, pending when ambiguous, else inert. ``signal_effect`` does not
    change it."""
    del signal_effect  # kept in the signature: callers pass it; the status does not depend on it
    if disposition in RESOLVED_DISPOSITIONS:
        return STATUS_APPLIED
    if disposition == AMBIGUOUS:
        return STATUS_PENDING
    return STATUS_INERT


def auto_resolves(disposition: str, signal_effect: bool) -> bool:
    """Does the system apply this amendment itself (every disposition resolved to a definite
    original)?"""
    return system_basis(disposition, signal_effect) is not None


def within_review_horizon(
    changed: Iterable[Mapping[str, Any]], asof: date, days: int | None
) -> bool:
    """Does any changed signal row sit inside a flat review horizon at ``asof`` (dated on/after
    ``asof - days``; ``None`` = unbounded)? A row dated after ``asof`` is inside; an empty
    ``changed`` is outside.
    """
    rows = [r for r in changed if _row_date(r) is not None]
    if not rows:
        return False
    if days is None:
        return True
    edge = asof - timedelta(days=days)
    return any(_row_date(r) >= edge for r in rows)  # type: ignore[operator]


@dataclass(frozen=True)
class ReviewLine:
    """Where an unresolvable Form 4/A stops being owed the operator: when no changed buy/sell row
    can be read by a live call or an edition page. ``edges`` = per signal code, the oldest row date
    a call reads (``None`` = unbounded); an undated row is inside (#9). ``pinned_days`` = one flat
    window for every code."""

    asof: date
    edges: Mapping[str, date | None] = field(default_factory=dict)
    anchor: date | None = None
    pinned_days: int | None = None
    unbounded: bool = False

    @classmethod
    def flat(cls, asof: date, days: int | None) -> ReviewLine:
        """The old flat horizon: every code ``asof - days`` (``None`` = unbounded)."""
        if days is None:
            return cls(asof=asof, unbounded=True)
        return cls(asof=asof, pinned_days=max(0, int(days)))

    def inside(self, rows: Iterable[Mapping[str, Any]]) -> bool:
        """Does any of ``rows`` (changed signal rows) sit where a live call or an edition page reads?"""
        for r in rows:
            d = _row_date(r)
            if d is None or self.unbounded:
                return True
            if self.pinned_days is not None:
                if d >= self.asof - timedelta(days=self.pinned_days):
                    return True
                continue  # quiet: older than the pinned review window; the next row may be inside
            code = r.get("txn_code")
            if code not in self.edges:
                return True
            edge = self.edges[code]
            if edge is None or d >= edge:
                return True
        return False


def review_line(
    asof: date,
    horizons: Mapping[str, int | None],
    *,
    first_edition_night: date | None,
    pinned_days: int | None = None,
) -> ReviewLine:
    """The review line in force at ``asof``. Per signal code ``c`` (``horizons`` = ``{code: read
    days}``) the edge is ``min(asof, first_edition_night) - horizons[c]``, or ``asof - horizons[c]``
    when no edition is published; a code read unbounded (``None``) has no edge. ``pinned_days`` pins
    a flat window for every code instead, a negative value reading as 0."""
    if pinned_days is not None:
        return ReviewLine.flat(asof, pinned_days)
    base = min(asof, first_edition_night) if first_edition_night is not None else asof
    edges = {
        str(c): (None if h is None else base - timedelta(days=int(h))) for c, h in horizons.items()
    }
    return ReviewLine(asof=asof, edges=edges, anchor=first_edition_night)


def review_bucket(
    eff: Effective,
    *,
    verdict_basis: object,
    ever_decided: bool,
    in_review: bool,
    unresolved: bool = False,
    system_link: bool = False,
) -> str:
    """Where one amendment sits in the operator's review (``REVIEWS``), from its effective state.

    These are ``owed`` when ``in_review``, else ``historical``: an ambiguous link with no link
    decision, an ``unresolved`` row match, a ``system:held`` keep. An operator link awaiting its
    verdict, or one ``ever_decided`` with nothing standing, is ``owed``. With ``system_link`` (the
    system's pick) an inert one reads ``auto``."""
    if eff.status == STATUS_INERT:
        return REVIEW_AUTO if system_link else REVIEW_INERT
    if eff.verdict is not None:
        if verdict_basis == BASIS_HELD:  # the system kept the original for the operator to decide
            return REVIEW_OWED if in_review else REVIEW_HISTORICAL
        return REVIEW_AUTO if is_system_basis(verdict_basis) else REVIEW_DECIDED
    if eff.status == STATUS_APPLIED:
        return REVIEW_AUTO
    if eff.disposition == AMBIGUOUS and eff.link_decision_id is None:
        return REVIEW_OWED if in_review else REVIEW_HISTORICAL
    if (eff.link_decision_id is not None and not system_link) or ever_decided:
        return REVIEW_OWED
    if unresolved:
        return REVIEW_OWED if in_review else REVIEW_HISTORICAL
    return REVIEW_QUEUED


@dataclass(frozen=True)
class SystemResolution:
    """What the SYSTEM records for one amendment: an ``apply`` (the filer's correction — with the row match it
    accounts for, ``replaced_rows``, for a matched disposition) or a ``keep`` (a void whose text retracts nothing
    — ``system:no-retraction`` — or retracts against several trades — ``system:held``)."""

    action: str
    basis: str
    replaced_rows: tuple[str, ...] | None = None


def system_resolution(
    disposition: str,
    *,
    signal_effect: bool,
    match: RowMatch | None = None,
    void: VoidReading | None = None,
) -> SystemResolution | None:
    """The system's resolution of one amendment, or ``None`` (ambiguous, inert, or an unresolved row
    match). A void follows ``void_reading``: a retraction applies, no retraction keeps
    (``system:no-retraction``), a retraction against several trades keeps (``system:held``). A
    matched disposition applies with its row match; every other resolved one applies."""
    if disposition not in RESOLVED_DISPOSITIONS:
        return None
    basis = system_basis(disposition, signal_effect) or BASIS_FILER_CORRECTION
    if disposition == VOID:
        kind = void.kind if void is not None else VOID_RETRACT
        if kind == VOID_NO_RETRACTION:
            return SystemResolution(ACTION_KEEP, BASIS_NO_RETRACTION)
        if kind == VOID_HELD:
            return SystemResolution(ACTION_KEEP, BASIS_HELD)
        return SystemResolution(ACTION_APPLY, basis)
    if disposition in MATCHED_DISPOSITIONS:
        if match is None:
            return SystemResolution(ACTION_APPLY, basis)
        if match.unresolved:
            return None
        return SystemResolution(ACTION_APPLY, basis, match.replaced)
    return SystemResolution(ACTION_APPLY, basis)


def sweep_resolution(
    eff: Effective, *, ever_decided: bool, resolution: SystemResolution | None
) -> SystemResolution | None:
    """What the nightly sweep records for one amendment, or ``None`` to leave it alone. It acts only
    on an amendment with no decision at all, so a re-run appends nothing."""
    if ever_decided or eff.verdict is not None or eff.link_decision_id is not None:
        return None
    return resolution


def norm_cik(raw: object) -> str | None:
    """'0001260221' -> '1260221'; blank/None -> None (identity comparison only)."""
    if raw is None:
        return None
    s = str(raw).strip().lstrip("0")
    return s or None


def _num(v: object) -> float | None:
    """A Table I number as float — Postgres numeric (Decimal), the mirror (float) and a parsed filing
    (float) compare equal for the same filed text (no tolerance: an exact decimal string survives the trip).
    """
    if v is None or v == "":
        return None
    return float(v)  # type: ignore[arg-type]


def _as_date(v: object) -> date | None:
    """A row date: a ``date`` passes, an ISO string (the stored JSON) parses; a datetime keeps its date."""
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    return date.fromisoformat(str(v)[:10])


def _row_date(row: Mapping[str, Any]) -> date | None:
    """A stored row's date is ``valid_from``; an amendment row (as filed) carries ``txn_date``."""
    return _as_date(row.get("valid_from", row.get("txn_date")))


def signature(row: Mapping[str, Any]) -> tuple[Any, ...]:
    """The Table I identity of one row on the fields the detectors read: (code, date, shares, price)."""
    return (row.get("txn_code"), _row_date(row), _num(row.get("shares")), _num(row.get("price")))


def _norm_text(v: object) -> str:
    """casefold + collapse whitespace — the seniority match is a casefolded keyword test, so a pure case or
    spacing difference in a role or name is not a change a signal can see."""
    return " ".join(str(v or "").casefold().split())


def signal_signature(row: Mapping[str, Any]) -> tuple[Any, ...]:
    """Everything a CALL signal reads on one row: the Table I identity, the 10b5-1 flag AS THE SCREENS READ IT
    (only an explicit ``True`` is planned — ``None`` and ``False`` read the same), and the reporting owner's
    role and name (seniority and the distinct-insider count read them)."""
    return (
        *signature(row),
        row.get("aff_10b5_1") is True,
        _norm_text(row.get("insider_role")),
        _norm_text(row.get("insider_name")),
    )


def signal_rows(
    rows: Iterable[Mapping[str, Any]], signal_codes: Collection[str]
) -> Counter[tuple[Any, ...]]:
    """The multiset of signal signatures of the rows a call signal reads (code in ``signal_codes``)."""
    return Counter(signal_signature(r) for r in rows if r.get("txn_code") in signal_codes)


def before_after(
    disposition: str,
    *,
    original_accessions: Sequence[str],
    voided_accessions: Sequence[str],
    candidate_accessions: Sequence[str],
    stored: Mapping[str, Sequence[Mapping[str, Any]]],
    amend_rows: Sequence[Mapping[str, Any]],
    replaced: Collection[str] | None = None,
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    """``(the stored rows the amendment acts on, the rows it would leave in their place)``. A void
    or duplicates removes its targets; an ambiguous one acts on every candidate; every other
    disposition replaces its originals with the amendment's rows, only the ``replaced`` row keys
    when a matched disposition carries them.
    """
    if disposition == DUPLICATES:
        return [r for a in voided_accessions for r in stored.get(a, ())], []
    if disposition == AMBIGUOUS:
        return [r for a in candidate_accessions for r in stored.get(a, ())], list(amend_rows)
    before = originals_rows(original_accessions, stored)
    if disposition == VOID:
        return before, []
    if replaced is not None and disposition in MATCHED_DISPOSITIONS:
        gone = set(replaced)
        return before, [r for r in before if row_key(r) not in gone] + list(amend_rows)
    return before, list(amend_rows)


def row_key(row: Mapping[str, Any]) -> str:
    """A STORED row's identity inside its filing: ``"<accession>#<txn_seq>"`` (one row per transaction — the
    filing's position — so the pair is unique within the security's tape). A HELD row of the linker's view
    (``with_held_rows``) has the same key: its filing's accession and its position in that filing.
    """
    return f"{row.get('accession')}#{row.get('txn_seq')}"


# --- the linker's view of an original: its stored rows AND its held rows -----------------------------------

# rule ``2026-11-amendment-linker-sees-held-rows``: the marker on a linker row that comes from a
# held Form 4 row (``insider_txn_hold``, form '4'). Its written date cannot be true, so it carries
# none (``valid_from`` None); the filing's own text rides in ``txn_date_as_filed`` (evidence, never
# compared).
HELD_ROW = "held"
_HOLD_FORM_4 = "4"
_LINKER_FIELDS = (
    "insider_name",
    "insider_role",
    "txn_code",
    "shares",
    "price",
    "usd",
    "aff_10b5_1",
    "rpt_owner_cik",
)


def is_held_row(row: Mapping[str, Any]) -> bool:
    """A row of the linker's view that is a HELD Form 4 row (``with_held_rows``)."""
    return bool(row.get(HELD_ROW))


def held_linker_row(hold: Mapping[str, Any]) -> dict[str, Any]:
    """One held Form 4 row (an ``insider_txn_hold`` row) as the linker reads an original's row: its
    parsed values, accession, position (``txn_seq``) and acceptance, no date (the written one cannot
    be true, so it never matches or ranks by date), the date as filed (``txn_date_as_filed``) and
    the ``held`` marker."""
    raw = hold.get("row") or {}
    r: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    out: dict[str, Any] = {k: r.get(k) for k in _LINKER_FIELDS}
    out.update(
        {
            "accession": str(hold["accession"]),
            "valid_from": None,
            "txn_seq": int(hold["txn_seq"]),
            "accepted": hold.get("accepted"),
            "txn_date_as_filed": r.get("txn_date_as_filed") or r.get("txn_date"),
            HELD_ROW: True,
        }
    )
    return out


def with_held_rows(
    stored: Mapping[str, Sequence[Mapping[str, Any]]], holds: Iterable[Mapping[str, Any]]
) -> dict[str, list[Mapping[str, Any]]]:
    """The linker's view of a security's Form 4 filings: ``stored`` (accession -> rows) with each
    held Form 4 row added to its filing (a Form 4/A hold is ignored). A stored row that also has a
    hold appears once, as the held one; a filing whose every row is held still appears."""
    by_acc: dict[str, dict[int, Mapping[str, Any]]] = {}
    for h in holds:
        if str(h.get("form") or _HOLD_FORM_4) != _HOLD_FORM_4:
            continue  # quiet: a held 4/A row is not an original; the steward's queue lists it as amendment_row
        by_acc.setdefault(str(h["accession"]), {})[int(h["txn_seq"])] = held_linker_row(h)
    out: dict[str, list[Mapping[str, Any]]] = {acc: list(rows) for acc, rows in stored.items()}
    for acc, held in by_acc.items():
        rows = [r for r in out.get(acc, []) if int(r.get("txn_seq") or 0) not in held]
        rows.extend(held.values())
        rows.sort(key=lambda r: int(r.get("txn_seq") or 0))
        out[acc] = rows
    return out


def _same_owner(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """One reporting owner on both rows: by CIK when both carry one, else by the casefolded name."""
    ca, cb = norm_cik(a.get("rpt_owner_cik")), norm_cik(b.get("rpt_owner_cik"))
    if ca and cb:
        return ca == cb
    return _norm_text(a.get("insider_name")) == _norm_text(b.get("insider_name"))


# --- what the filer's own words say (deterministic phrase lists: a located passage, never a model)
# Each is matched case-insensitively against the 4/A's remarks + footnotes (``filer_text``).
_TXN_NOUN = r"(?:sale|purchase|acquisition|disposition|transaction|grant)s?"
# "cancel" counts only beside a trade (the same sentence, within 60 characters, either order), never
# an option or share cancellation. ``\b`` after the noun, so "granted" is no "grant".
_CANCEL = r"\bcancel(?:l?ed|lation|l?ing)?\b"
_CANCEL_CONTEXT = rf"\b(?:{_TXN_NOUN}|trades?|orders?)\b"
# a zero-row 4/A retracts a trade only in these words (``void_reading``). Narrow on purpose, so
# ownership, joint-filer or option boilerplate never hides a real trade: "duplicate" only as a
# duplicate filing, "cancel" only beside a trade (above).
RETRACTION_PHRASES: tuple[str, ...] = (
    rf"{_CANCEL}[^.;]{{0,60}}?{_CANCEL_CONTEXT}",
    rf"{_CANCEL_CONTEXT}[^.;]{{0,60}}?{_CANCEL}",
    r"\bdid not (?:in fact )?occur\b",
    r"\bnever occurred\b",
    r"\bno transactions? occurred\b",
    r"\bnot (?:actually )?(?:executed|consummated|effected)\b",
    r"\bshould not have been (?:filed|reported|made)\b",
    r"\b(?:filed|submitted) in error\b",
    r"\berroneously (?:filed|submitted)\b",
    rf"\berroneously reported (?:a|an|the) {_TXN_NOUN}",
    r"\brescind(?:ed)?\b",
    r"\bduplicate (?:filings?|form 4s?|reports?|submissions?)\b",
    r"\bfiled in duplicate\b",
    r"\bduplicative (?:filings?|reports?)\b",
    r"\bvoid(?:ed)? ab initio\b",
    r"\bnever (?:held|owned|acquired|purchased|sold)\b",
    r"\bdoes not (?:hold|own) any\b",
    rf"\bmistakenly (?:filed|reported) (?:a|an|the) (?:\w+ )?{_TXN_NOUN}",
)
# the filer FIXES the trade it re-reports (a leftover original is replaced by the amendment's rows)
FIX_PHRASES: tuple[str, ...] = (
    r"\bcorrect(?:s|ed|ing)?\b[^.;]{0,120}?\b(?:dates?|prices?|number of shares (?:sold|purchased|acquired|"
    r"disposed)|amounts? of (?:shares|securities) (?:sold|purchased|acquired|disposed)|transaction codes?)\b",
    r"\bincorrectly reported\b[^.;]{0,60}?\b(?:dates?|prices?|details|transactions?|sales?|purchases?)\b",
    # a corrected miscalculation of the shares owned counts as a fix
    r"\bcorrect(?:s|ed|ing)?\s+(?:a|an|the)\s+miscalculation\b",
)
# the filer ADDS a trade it left out (every original is kept; the amendment's rows are additions)
ADD_PHRASES: tuple[str, ...] = (
    r"\binadvertent(?:ly)? (?:excluded|omitted|omission)\b",
    r"\bto include\b[^.;]{0,80}?\b(?:not (?:previously )?reported|additional|omitted|excluded)\b",
    r"\bto report an? (?:additional|omitted)\b",
    r"\badditional (?:shares|sales?|purchases?|transactions?)\b",
)
# the filer supersedes an earlier amendment of the same original (``compose_statements``): its rows
# replace that amendment's rows entirely. The object must be an amendment (a 4/A): "supersedes the
# previously filed Form 4" names the original, "superseded by this amendment" is passive, "does not
# replace" is a negation; none match.
_AMENDMENT_NOUN = (
    r"(?:amendments?|forms?\s+4\s*[/-]?\s*a|amended\s+forms?\s+4|form\s+4\s+amendments?)\b"
)
SUPERSEDE_PHRASES: tuple[str, ...] = (
    r"(?<!not )\b(?:supersed(?:e|es|ing)|replac(?:e|es|ing))\s+(?:and\s+\w+\s+)?"
    r"(?:the|any|all|each|such|its|his|her|their|that|those)\s+(?:[\w,-]+\s+){0,4}?"
    + _AMENDMENT_NOUN,
)
_RX_RETRACTION = tuple(re.compile(x, re.I) for x in RETRACTION_PHRASES)
_RX_FIX = tuple(re.compile(x, re.I) for x in FIX_PHRASES)
_RX_ADD = tuple(re.compile(x, re.I) for x in ADD_PHRASES)
_RX_SUPERSEDE = tuple(re.compile(x, re.I) for x in SUPERSEDE_PHRASES)
_MONTHS = {
    m: i + 1
    for i, m in enumerate(
        (
            "january",
            "february",
            "march",
            "april",
            "may",
            "june",
            "july",
            "august",
            "september",
            "october",
            "november",
            "december",
        )
    )
}
_RX_DATE = re.compile(
    r"\b(?:(?P<mon>january|february|march|april|may|june|july|august|september|october|november|december)"
    r"\.?\s+(?P<d1>\d{1,2}),?\s+(?P<y1>\d{4})|(?P<y2>\d{4})-(?P<m2>\d{2})-(?P<d2>\d{2})"
    r"|(?P<m3>\d{1,2})/(?P<d3>\d{1,2})/(?P<y3>\d{4}))\b",
    re.I,
)


def _dates_in(text: str) -> set[date]:
    """Every calendar date written in ``text`` (month-name, ISO or m/d/yyyy form); an impossible one
    is skipped."""
    out: set[date] = set()
    for m in _RX_DATE.finditer(text):
        try:
            if m.group("mon"):
                out.add(
                    date(int(m.group("y1")), _MONTHS[m.group("mon").lower()], int(m.group("d1")))
                )
            elif m.group("y2"):
                out.add(date(int(m.group("y2")), int(m.group("m2")), int(m.group("d2"))))
            else:
                out.add(date(int(m.group("y3")), int(m.group("m3")), int(m.group("d3"))))
        except ValueError:
            continue  # quiet: no such calendar date; supersede words left with none are reported
    return out


def supersede_dates(text: str) -> frozenset[date] | None:
    """The dates a 4/A's own words give for the earlier amendment they supersede
    (``SUPERSEDE_PHRASES``), read from the phrase to the next period; empty when the words supersede
    one and no date reads there; ``None`` when they supersede no amendment."""
    text = text or ""
    named: set[date] = set()
    hit = False
    for rx in _RX_SUPERSEDE:
        for m in rx.finditer(text):
            hit = True
            end = text.find(".", m.end())
            named |= _dates_in(text[m.end() : end if end != -1 else len(text)])
    return frozenset(named) if hit else None


def superseded_amendments(text: str, earlier: Iterable[Mapping[str, Any]]) -> frozenset[str]:
    """Which earlier amendments of the same original a 4/A's own words supersede: those filed or
    SEC-accepted on a date the sentence gives (``supersede_dates``). A sentence with no date read, or
    whose date matches none of them, supersedes nothing."""
    named = supersede_dates(text)
    if not named:
        return frozenset()
    out = set()
    for a in earlier:
        accepted = a.get("accepted")
        days = {_as_date(a.get("filed"))} | ({accepted.date()} if accepted is not None else set())
        if days & named:
            out.add(str(a["accession"]))
    return frozenset(out)


def filer_text(remarks: object, footnotes: Iterable[object] | None) -> str:
    """The filer's own words on a 4/A: its remarks plus every footnote (a stored footnote is ``{id, text}``)."""
    parts = [str(remarks or "")]
    for f in footnotes or ():
        parts.append(str(f.get("text") or "") if isinstance(f, Mapping) else str(f or ""))
    return " ".join(" ".join(x.split()) for x in parts if x)


def _passage(text: str, patterns: Sequence[re.Pattern[str]]) -> str | None:
    """The first phrase hit as a short located passage (shown on Admin as the evidence), or ``None``."""
    for rx in patterns:
        m = rx.search(text or "")
        if m:
            a, b = max(0, m.start() - 60), min(len(text), m.end() + 60)
            return ("…" if a else "") + text[a:b] + ("…" if b < len(text) else "")
    return None


# how ``match_rows`` and ``void_reading`` read an amendment
READ_EXACT = "exact"  # every leftover is accounted for by shape (or nothing conflicts)
READ_FIX = "fix"  # the filer's words FIX the trade: leftover originals replaced
READ_ADD = "add"  # the filer's words ADD a trade: every original kept, the amendment's rows added
READ_UNRESOLVED = "unresolved"  # neither (or a both-ways text the tie-break cannot settle): owed
VOID_RETRACT = "retract"  # retraction language + a single-trade original: the void applies (hidden)
VOID_NO_RETRACTION = "no_retraction"  # no retraction language: the original stands (inert)
VOID_HELD = "held"  # retraction language, several trades on the original: owed, the original stands


@dataclass(frozen=True)
class VoidReading:
    """A zero-row 4/A read by the filer's words and its original's shape (``void_reading``)."""

    kind: str
    passage: str | None = None


def void_reading(
    text: str, original_rows: Sequence[Mapping[str, Any]], signal_codes: Collection[str]
) -> VoidReading:
    """Does a zero-row amendment retract its original? Only when the filer's text carries retraction
    language (``RETRACTION_PHRASES``) and the original holds exactly one transaction, of a signal
    code; words are never mapped to codes. No retraction language: the original stands. Retraction
    against several trades: held for the operator.
    """
    passage = _passage(text, _RX_RETRACTION)
    if passage is None:
        return VoidReading(VOID_NO_RETRACTION)
    if len(original_rows) == 1 and original_rows[0].get("txn_code") in signal_codes:
        return VoidReading(VOID_RETRACT, passage)
    return VoidReading(VOID_HELD, passage)


@dataclass(frozen=True)
class RowMatch:
    """What an amendment accounts for among its originals' rows (``match_rows``). ``replaced`` /
    ``kept`` = the original row keys it replaces / leaves; ``added`` = amendment rows matching no
    original, ``paired`` = the ``txn_seq`` of the others; ``reading`` / ``passage`` = how leftovers
    were settled and the words; ``conflicts`` = an unresolved match's rows (owed)."""

    replaced: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()
    added: int = 0
    conflicts: tuple[Mapping[str, Any], ...] = ()
    reading: str = READ_EXACT
    passage: str | None = None
    paired: frozenset[Any] = frozenset()

    @property
    def unresolved(self) -> bool:
        return bool(self.conflicts)


_SUM_GROUP_CAP = (
    12  # the most rows one subset-sum search scans (2^12 subsets — a filing's lots, never more)
)


def _eq_shares(a: object, b: object) -> bool:
    x, y = _num(a), _num(b)
    return x is not None and y is not None and abs(x - y) <= 1e-6 * max(1.0, abs(y))


def _subset_summing(
    pool: Sequence[int], rows: Sequence[Mapping[str, Any]], target: object
) -> tuple[int, ...] | None:
    """The smallest subset (two or more, index order) of ``pool`` whose share counts sum to ``target``."""
    t = _num(target)
    if t is None or len(pool) < 2 or len(pool) > _SUM_GROUP_CAP:
        return None
    for size in range(2, len(pool) + 1):
        for combo in itertools.combinations(pool, size):
            total = sum(_num(rows[i].get("shares")) or 0.0 for i in combo)
            if abs(total - t) <= 1e-6 * max(1.0, abs(t)):
                return combo
    return None


def match_rows(
    amend_rows: Sequence[Mapping[str, Any]],
    original_rows: Sequence[Mapping[str, Any]],
    signal_codes: Collection[str],
    text: str = "",
) -> RowMatch:
    """Which of the originals' rows does the amendment account for (same owner always)? Held
    originals pair first; then exact shapes, sums of lots and a share fix. Leftovers of one owner
    and code are settled by the filer's words: FIX replaces, ADD keeps, both is FIX only when the
    amendment restates every row, neither is unresolved for a signal code.
    """

    def _key_order(r: Mapping[str, Any]) -> tuple[Any, ...]:
        return (_row_date(r) or date.min, int(r.get("txn_seq") or 0))

    origs = sorted(original_rows, key=_key_order)
    amends = sorted(amend_rows, key=_key_order)
    accounted: set[int] = set()
    used: set[int] = set()

    def same_date(o: Mapping[str, Any], a: Mapping[str, Any]) -> bool:
        # a HELD original has no date (its written one cannot be true): it never matches on date
        d = _row_date(o)
        return d is not None and d == _row_date(a)

    def held(o: Mapping[str, Any]) -> bool:
        return is_held_row(o)

    def same_code(o: Mapping[str, Any], a: Mapping[str, Any]) -> bool:
        return o.get("txn_code") == a.get("txn_code")

    def same_shares(o: Mapping[str, Any], a: Mapping[str, Any]) -> bool:
        return _eq_shares(o.get("shares"), a.get("shares"))

    def same_price(o: Mapping[str, Any], a: Mapping[str, Any]) -> bool:
        po, pa = _num(o.get("price")), _num(a.get("price"))
        return po is not None and pa is not None and po == pa

    def pair(rule: Any) -> None:  # one-to-one, both sides in date order
        for i, o in enumerate(origs):
            if i in accounted:
                continue  # quiet: already paired by an earlier, stricter rule
            for j, a in enumerate(amends):
                if j not in used and _same_owner(o, a) and rule(o, a):
                    accounted.add(i)
                    used.add(j)
                    break

    def sums() -> None:
        # an amendment row = the sum of several originals (a consolidation)
        for j, a in enumerate(amends):
            if j in used:
                continue  # quiet: this amendment row is already matched
            pool = [
                i
                for i, o in enumerate(origs)
                if i not in accounted and _same_owner(o, a) and same_date(o, a) and same_code(o, a)
            ]
            combo = _subset_summing(pool, origs, a.get("shares"))
            if combo:
                accounted.update(combo)
                used.add(j)
        # an original = the sum of several amendment rows (one trade split into lots)
        for i, o in enumerate(origs):
            if i in accounted:
                continue  # quiet: this original is already accounted for
            pool = [
                j
                for j, a in enumerate(amends)
                if j not in used and _same_owner(o, a) and same_date(o, a) and same_code(o, a)
            ]
            combo = _subset_summing(pool, amends, o.get("shares"))
            if combo:
                accounted.add(i)
                used.update(combo)

    # rule 2026-11-amendment-linker-sees-held-rows — a HELD original (its written date cannot be true, so it
    # carries none) is matched FIRST, on owner + code + shares + price, then on owner + code + shares: its date
    # never disqualifies it and never ranks it below a stored row, and when a held row and a stored row both
    # fit, replacing the held one keeps the real stored row in the read
    pair(lambda o, a: held(o) and same_code(o, a) and same_shares(o, a) and same_price(o, a))
    pair(lambda o, a: held(o) and same_code(o, a) and same_shares(o, a))
    # the exact shapes that keep the share count first, then the sums (exact arithmetic), then the share fix
    # (same date + code + price — last, so equal-priced lots consolidate by their sum, never pair one-to-one)
    pair(
        lambda o, a: same_date(o, a) and same_code(o, a) and same_shares(o, a) and same_price(o, a)
    )
    pair(lambda o, a: same_date(o, a) and same_code(o, a) and same_shares(o, a))
    pair(lambda o, a: same_date(o, a) and same_shares(o, a) and not same_code(o, a))
    pair(lambda o, a: same_code(o, a) and same_shares(o, a) and not same_date(o, a))
    sums()
    pair(lambda o, a: same_date(o, a) and same_code(o, a) and same_price(o, a))
    # the leftovers of one owner and one code on both sides — the filer's words settle them
    groups: list[tuple[list[int], list[int]]] = []
    for i, o in enumerate(origs):
        if i in accounted or any(i in g[0] for g in groups):
            continue  # quiet: accounted for, or already in a leftover group
        g_orig = [
            k
            for k, x in enumerate(origs)
            if k not in accounted and _same_owner(o, x) and same_code(o, x)
        ]
        g_amend = [
            j
            for j, a in enumerate(amends)
            if j not in used and _same_owner(o, a) and same_code(o, a)
        ]
        if g_amend:
            groups.append((g_orig, g_amend))
    reading, passage = READ_EXACT, None
    conflicts: list[Mapping[str, Any]] = []
    if groups:
        fix, add = _passage(text, _RX_FIX), _passage(text, _RX_ADD)
        if fix and add:
            restates = all(len(ga) >= len(go) for go, ga in groups)
            reading, passage = (READ_FIX, fix) if restates else (READ_UNRESOLVED, None)
        elif fix:
            reading, passage = READ_FIX, fix
        elif add:
            reading, passage = READ_ADD, add
        else:
            reading = READ_UNRESOLVED
        if reading == READ_FIX:
            for go, ga in groups:
                accounted.update(go)
                used.update(ga)
        elif reading == READ_UNRESOLVED:
            for go, ga in groups:
                if origs[go[0]].get("txn_code") in signal_codes:
                    conflicts.extend(origs[k] for k in go)
                    conflicts.extend(amends[j] for j in ga)
            if (
                not conflicts
            ):  # only non-signal leftovers: keep them beside the additions (nothing a call reads)
                reading = READ_ADD
    return RowMatch(
        replaced=tuple(sorted(row_key(o) for i, o in enumerate(origs) if i in accounted)),
        kept=tuple(sorted(row_key(o) for i, o in enumerate(origs) if i not in accounted)),
        added=sum(1 for j in range(len(amends)) if j not in used),
        conflicts=tuple(conflicts),
        reading=reading,
        passage=passage,
        paired=frozenset(amends[j].get("txn_seq") for j in used),
    )


# the fields that tell two trades apart when both rows fill them and they differ
_TRADE_EVIDENCE = ("acquired_disposed", "security_title", "direct_indirect", "ownership_nature")


def same_reported_trade(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    """Do two amendment rows report one trade by their numbers: the same owner, date, code, shares
    and price, with no tolerance, and no conflict in ``_TRADE_EVIDENCE``? A blank date, code,
    shares or price never matches; evidence blank on one side is no conflict."""
    sig = signature(a)
    if not _norm_text(sig[0]) or None in sig or sig != signature(b) or not _same_owner(a, b):
        return False
    said = ((_norm_text(a.get(f)), _norm_text(b.get(f))) for f in _TRADE_EVIDENCE)
    return all(x == y or not x or not y for x, y in said)


def changed_signal_rows(
    disposition: str,
    before: Sequence[Mapping[str, Any]],
    after: Sequence[Mapping[str, Any]],
    signal_codes: Collection[str],
) -> list[Mapping[str, Any]]:
    """The signal rows the amendment CHANGES: the rows on either side outside the common multiset (by
    ``signal_signature``). For an AMBIGUOUS link every signal row on either side (its target is unknown).
    Empty = no signal effect."""
    if disposition == AMBIGUOUS:
        return [r for r in (*before, *after) if r.get("txn_code") in signal_codes]
    common = signal_rows(before, signal_codes) & signal_rows(after, signal_codes)
    out: list[Mapping[str, Any]] = []
    for side in (before, after):
        left = Counter(common)
        for r in side:
            if r.get("txn_code") not in signal_codes:
                continue  # quiet: a code no call signal reads, so the change has no signal effect
            s = signal_signature(r)
            if left[s] > 0:
                left[s] -= 1
            else:
                out.append(r)
    return out


def in_window_codes(
    changed: Iterable[Mapping[str, Any]], asof: date, horizons: Mapping[str, int | None]
) -> tuple[str, ...]:
    """The signal codes whose CHANGED rows fall inside the live read horizon at ``asof`` — a row of code ``c``
    dated on/after ``asof - horizons[c]`` (``None`` = unbounded: any date). ``horizons`` is the detectors' own
    declaration (``signals.horizons.insider_signal_codes``). Empty = nothing that can move tonight's call.
    """
    out: set[str] = set()
    for r in changed:
        code = r.get("txn_code")
        d = _row_date(r)
        if code not in horizons or d is None or d > asof:
            continue  # quiet: another code, undated, or after the as-of date
        days = horizons[code]
        if days is None or d >= asof - timedelta(days=days):
            out.add(str(code))
    return tuple(sorted(out))


def _pairs_one_to_one(
    amend: Sequence[Mapping[str, Any]], orig: Sequence[Mapping[str, Any]]
) -> bool:
    """Do the rows that DIFFER pair 1:1 — each amended row to one original row, by same (date, code), else
    same date, else same (code, shares) — with none left over?
    """
    sa = Counter(signature(r) for r in amend)
    so = Counter(signature(r) for r in orig)
    only_a = list((sa - so).elements())
    only_o = list((so - sa).elements())
    if len(only_a) != len(only_o):
        return False
    used: set[int] = set()
    for a in only_a:
        match = None
        for rule in (
            lambda b: b[1] == a[1] and b[0] == a[0],  # same date + code
            lambda b: b[1] == a[1],  # same date
            lambda b: b[0] == a[0] and b[2] == a[2],  # same code + shares
        ):
            match = next((j for j, b in enumerate(only_o) if j not in used and rule(b)), None)
            if match is not None:
                break
        if match is None:
            return False
        used.add(match)
    return len(used) == len(only_o)


def classify(
    amend_rows: Sequence[Mapping[str, Any]],
    original_rows: Sequence[Mapping[str, Any]],
    signal_codes: Collection[str],
) -> str:
    """What one amendment changed against ONE linked original's stored rows (see the module table). With Table
    I identical it is CLERICAL only when no signal row changed in another field a signal reads (the owner's role
    or name, the 10b5-1 flag) — else FIELD_CHANGE, which routes (never "clerical / no change")."""
    if not amend_rows and not original_rows:
        return NO_ROWS
    if not amend_rows:
        return VOID
    if not original_rows:
        return ADDITION
    if Counter(signature(r) for r in amend_rows) == Counter(signature(r) for r in original_rows):
        if signal_rows(amend_rows, signal_codes) != signal_rows(original_rows, signal_codes):
            return FIELD_CHANGE
        return CLERICAL
    if len(amend_rows) == len(original_rows):
        return CORRECTION if _pairs_one_to_one(amend_rows, original_rows) else RESTATEMENT
    if len(amend_rows) > len(original_rows):
        return ADDITION
    keys_a = {(r.get("txn_code"), _row_date(r)) for r in amend_rows}
    keys_o = {(r.get("txn_code"), _row_date(r)) for r in original_rows}
    return CONSOLIDATION if keys_a == keys_o else PARTIAL


# --- the link cascade -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class AmendmentFacts:
    """What the linker needs from one 4/A (as filed). ``owners`` is every reporting owner ``(cik, name)``."""

    accession: str
    owners: tuple[tuple[str | None, str | None], ...]
    date_of_original_submission: date | None
    filed: date | None
    accepted: datetime | None
    rows: tuple[Mapping[str, Any], ...]
    # the filer's own words (remarks + footnotes, ``filer_text``): what settles a void and a
    # leftover
    text: str = ""


@dataclass(frozen=True)
class LinkResult:
    """One amendment's link: which original(s), how found, what it changed, and its system status."""

    method: str
    disposition: str
    status: str
    original_accessions: tuple[str, ...] = ()
    voided_accessions: tuple[str, ...] = ()
    candidate_accessions: tuple[str, ...] = ()
    owner_ciks: tuple[str, ...] = ()
    why: str = ""
    # the owner's stored Form 4s the cascade refused because SEC accepted them after the amendment
    # (``made_public_after``), and whether the row tie-break settled an ambiguous set
    # (``row_tie_break``)
    excluded_later: tuple[str, ...] = ()
    tie_break: bool = False
    # does its effect change a row a call signal reads; does the system apply it, and under which
    # basis (``system_basis``)
    signal_effect: bool = True
    auto_resolved: bool = False
    basis: str | None = None
    # a matched disposition's row match (``match_rows``): the original row keys it replaces when
    # applied (``None`` for a disposition that does not match rows); ``unresolved`` = owed to the
    # operator
    replaced_rows: tuple[str, ...] | None = None
    unresolved: bool = False
    # the system decision the ingest records (``apply`` / ``keep``; ``None`` = none), and a void's
    # reading (``void_reading``)
    system_action: str | None = None
    void_kind: str | None = None
    # an ambiguous link's system pick (``system_pick``); ``None`` = no pick. The link itself stays
    # ambiguous; the pick is recorded as decisions.
    pick: SystemPick | None = None


def originals_rows(
    accessions: Iterable[str], stored: Mapping[str, Sequence[Mapping[str, Any]]]
) -> list[Mapping[str, Any]]:
    """The stored rows of ``accessions``, each carrying its ``accession`` (the row key needs it)."""
    return [{**r, "accession": a} for a in accessions for r in stored.get(a, ())]


def match_for(
    disposition: str,
    original_accessions: Iterable[str],
    stored: Mapping[str, Sequence[Mapping[str, Any]]],
    amend_rows: Sequence[Mapping[str, Any]],
    signal_codes: Collection[str],
    text: str = "",
) -> RowMatch | None:
    """``match_rows`` for a MATCHED disposition against its originals' FULL stored rows and the filer's words;
    ``None`` for any other disposition (a correction pairs 1:1 by construction; a void / duplicates /
    ambiguous / inert one replaces nothing)."""
    if disposition not in MATCHED_DISPOSITIONS:
        return None
    return match_rows(amend_rows, originals_rows(original_accessions, stored), signal_codes, text)


def void_for(
    disposition: str,
    original_accessions: Iterable[str],
    stored: Mapping[str, Sequence[Mapping[str, Any]]],
    signal_codes: Collection[str],
    text: str = "",
) -> VoidReading | None:
    """``void_reading`` for a VOID against its original's FULL stored rows; ``None`` for any other disposition."""
    if disposition != VOID:
        return None
    return void_reading(text, originals_rows(original_accessions, stored), signal_codes)


def status_of(disposition: str, res: SystemResolution | None, *, unresolved: bool) -> str:
    """The status the system gives a link: applied when it applies it; inert when it keeps a void
    that retracts nothing; pending when it holds it, when the match is unresolved, or when the link
    is ambiguous; else the disposition's own."""
    if res is None:
        if unresolved or disposition == AMBIGUOUS:
            return STATUS_PENDING
        return status_for(disposition)
    if res.action == ACTION_APPLY:
        return STATUS_APPLIED
    return STATUS_INERT if res.basis == BASIS_NO_RETRACTION else STATUS_PENDING


def _owner_keys(owners: Iterable[tuple[str | None, str | None]]) -> tuple[set[str], set[str]]:
    ciks = {c for c in (norm_cik(o[0]) for o in owners) if c}
    names = {(o[1] or "").strip().casefold() for o in owners if (o[1] or "").strip()}
    return ciks, names


def _owned_by(rows: Sequence[Mapping[str, Any]], ciks: set[str], names: set[str]) -> bool:
    for r in rows:
        if norm_cik(r.get("rpt_owner_cik")) in ciks:
            return True
        if (r.get("insider_name") or "").strip().casefold() in names:
            return True
    return False


def _earliest(accessions: Iterable[str], stored: Mapping[str, Sequence[Mapping[str, Any]]]) -> str:
    """The earliest filing among duplicates: by its SEC acceptance (any row's), then the accession."""

    def key(acc: str) -> tuple[int, Any, str]:
        accepted = next((r.get("accepted") for r in stored[acc] if r.get("accepted")), None)
        return (0, accepted, acc) if accepted is not None else (1, None, acc)

    return sorted(accessions, key=key)[0]


def made_public_after(
    accession: str,
    amendment: AmendmentFacts,
    filed_by_accession: Mapping[str, date],
    accepted_by_accession: Mapping[str, datetime] | None = None,
) -> bool:
    """Was this stored Form 4 made public after the amendment? Then it cannot be the filing the
    amendment amends. Judged by SEC acceptance instants when both are known, else by EDGAR filing
    dates; unknown = not after (#9). The candidate's instant and date come from the same submissions
    index as the amendment's, never from the stored rows' ``accepted`` column.
    """
    cand = accepted_by_accession.get(accession) if accepted_by_accession else None
    if cand is not None and amendment.accepted is not None:
        try:
            return cand > amendment.accepted
        except TypeError:
            pass  # quiet: a naive and an aware instant cannot be ordered; the filing dates below decide
    filed = filed_by_accession.get(accession)
    return filed is not None and amendment.filed is not None and filed > amendment.filed


def row_tie_break(
    amend_rows: Sequence[Mapping[str, Any]],
    candidates: Sequence[str],
    stored: Mapping[str, Sequence[Mapping[str, Any]]],
    signal_codes: Collection[str],
) -> str | None:
    """The tie-break for an ambiguous candidate set: the one candidate holding a row the amendment
    accounts for by exact shape (``match_rows`` with no filer words) when every other holds none.
    ``None`` when none or several do, and always for a zero-row amendment."""
    if not amend_rows:
        return None
    hits = [
        acc
        for acc in candidates
        if match_rows(amend_rows, originals_rows([acc], stored), signal_codes).replaced
    ]
    return hits[0] if len(hits) == 1 else None


# ``sole_match``'s equality: shares within 1e-6, price within 1e-4 (absolute); a value missing on
# both sides is equal, missing on one side is not
_SOLE_SHARES_TOL = 1e-6
_SOLE_PRICE_TOL = 1e-4


def _same_value(a: object, b: object, tol: float) -> bool:
    try:
        x, y = _num(a), _num(b)
    except (TypeError, ValueError):
        return False  # quiet: stored as numbers; an unreadable one never counts as equal
    if x is None or y is None:
        return x is None and y is None
    return abs(x - y) <= tol


def sole_match_coverage(
    amend_rows: Sequence[Mapping[str, Any]], candidate_rows: Sequence[Mapping[str, Any]]
) -> int:
    """How many of the amendment's rows match a row of one candidate, one-to-one, by shares + price
    and the same reporting owner. Greedy in ``txn_seq`` order, each taking the candidate's first
    unused equal row."""
    pool = sorted(candidate_rows, key=lambda r: int(r.get("txn_seq") or 0))
    hit = 0
    for r in sorted(amend_rows, key=lambda r: int(r.get("txn_seq") or 0)):
        for k, c in enumerate(pool):
            if (
                _same_value(r.get("shares"), c.get("shares"), _SOLE_SHARES_TOL)
                and _same_value(r.get("price"), c.get("price"), _SOLE_PRICE_TOL)
                and _same_owner(r, c)
            ):
                hit += 1
                pool.pop(k)
                break
    return hit


def sole_match(
    amend_rows: Sequence[Mapping[str, Any]],
    candidates: Sequence[str],
    stored: Mapping[str, Sequence[Mapping[str, Any]]],
) -> str | None:
    """The one candidate that matches every row the amendment reports (shares + price, same owner:
    ``sole_match_coverage``); ``None`` when none or several do, and always for a zero-row amendment.
    Stricter than ``row_tie_break``, which fails when a losing candidate accounts for one row by
    coincidence."""
    if not amend_rows:
        return None
    n = len(amend_rows)
    full = [acc for acc in candidates if sole_match_coverage(amend_rows, stored.get(acc, ())) == n]
    return full[0] if len(full) == 1 else None


@dataclass(frozen=True)
class SystemPick:
    """The system's pick for one ambiguous amendment: the candidate it links to (``target``), the
    disposition against it, each candidate's coverage of the amendment's ``rows``, and the system's
    resolution against the target (``None`` when the row match is unresolved: the pick stands, the
    verdict is the operator's)."""

    target: str
    disposition: str
    rows: int
    coverage: Mapping[str, int]
    resolution: SystemResolution | None
    signal_effect: bool = True
    unresolved: bool = False

    @property
    def originals(self) -> tuple[str, ...]:
        return (self.target,)


def system_pick(
    amend_rows: Sequence[Mapping[str, Any]],
    candidates: Sequence[str],
    stored: Mapping[str, Sequence[Mapping[str, Any]]],
    signal_codes: Collection[str],
    text: str = "",
) -> SystemPick | None:
    """The system's pick for an ambiguous amendment (``sole_match``) and, against it, what the
    linker computes for a definite link: the disposition, the row match with the filer's words, the
    signal effect and the system's resolution. ``None`` when ``sole_match`` picks nothing.
    """
    pool = {acc: rows for acc, rows in stored.items() if rows}
    target = sole_match(amend_rows, candidates, pool)
    if target is None:
        return None
    disposition, originals = link_to_candidate(
        amend_rows, target, pool.get(target, []), signal_codes
    )
    match = match_for(disposition, originals, pool, list(amend_rows), signal_codes, text)
    void = void_for(disposition, originals, pool, signal_codes, text)
    before, after = before_after(
        disposition,
        original_accessions=originals,
        voided_accessions=(),
        candidate_accessions=originals,
        stored=pool,
        amend_rows=list(amend_rows),
        replaced=match.replaced if match is not None else None,
    )
    effect = bool(changed_signal_rows(disposition, before, after, signal_codes))
    return SystemPick(
        target=target,
        disposition=disposition,
        rows=len(amend_rows),
        coverage={acc: sole_match_coverage(amend_rows, pool.get(acc, ())) for acc in candidates},
        resolution=system_resolution(disposition, signal_effect=effect, match=match, void=void),
        signal_effect=effect,
        unresolved=match is not None and match.unresolved,
    )


def link_amendment(
    amendment: AmendmentFacts,
    stored: Mapping[str, Sequence[Mapping[str, Any]]],
    filed_by_accession: Mapping[str, date],
    signal_codes: Collection[str],
    accepted_by_accession: Mapping[str, datetime] | None = None,
) -> LinkResult:
    """Link the 4/A (``_cascade``), then judge it: a matched disposition's row match, the signal
    effect and the system's resolution. A disposition resolved to a definite original is applied by
    the system unless its row match is unresolved; an ambiguous one may carry the system's pick.
    ``accepted_by_accession`` = each stored Form 4's SEC acceptance (``made_public_after``)."""
    base = _cascade(amendment, stored, filed_by_accession, signal_codes, accepted_by_accession)
    pool = {acc: rows for acc, rows in stored.items() if acc != amendment.accession and rows}
    match = match_for(
        base.disposition,
        base.original_accessions,
        pool,
        list(amendment.rows),
        signal_codes,
        amendment.text,
    )
    void = void_for(base.disposition, base.original_accessions, pool, signal_codes, amendment.text)
    before, after = before_after(
        base.disposition,
        original_accessions=base.original_accessions,
        voided_accessions=base.voided_accessions,
        candidate_accessions=base.candidate_accessions,
        stored=pool,
        amend_rows=list(amendment.rows),
        replaced=match.replaced if match is not None else None,
    )
    effect = bool(changed_signal_rows(base.disposition, before, after, signal_codes))
    unresolved = match is not None and match.unresolved
    res = system_resolution(base.disposition, signal_effect=effect, match=match, void=void)
    pick = (
        system_pick(
            list(amendment.rows), base.candidate_accessions, pool, signal_codes, amendment.text
        )
        if base.disposition == AMBIGUOUS
        else None
    )
    return replace(
        base,
        signal_effect=effect,
        status=status_of(base.disposition, res, unresolved=unresolved),
        auto_resolved=res is not None and res.basis != BASIS_HELD,
        basis=res.basis if res is not None else None,
        replaced_rows=match.replaced if match is not None else None,
        unresolved=unresolved,
        system_action=res.action if res is not None else None,
        void_kind=void.kind if void is not None else None,
        pick=pick,
    )


def _cascade(
    amendment: AmendmentFacts,
    stored: Mapping[str, Sequence[Mapping[str, Any]]],
    filed_by_accession: Mapping[str, date],
    signal_codes: Collection[str],
    accepted_by_accession: Mapping[str, datetime] | None = None,
) -> LinkResult:
    """Find the 4/A's original among the security's stored Form 4 rows and classify the change.

    (1) The owner's Form 4s filed on ``dateOfOriginalSubmission``: one links, several identical are
    duplicates, several different are ambiguous. (2) Else the owner's Form 4 sharing the most
    transaction dates. (3) Else unlinked. A candidate made public after the amendment is refused."""
    ciks, names = _owner_keys(amendment.owners)
    owner_ciks = tuple(sorted(ciks))
    amend_rows = list(amendment.rows)
    pool = {acc: rows for acc, rows in stored.items() if acc != amendment.accession and rows}
    excluded: list[str] = []

    def later(acc: str) -> bool:
        return made_public_after(acc, amendment, filed_by_accession, accepted_by_accession)

    def refused() -> str:
        if not excluded:
            return ""
        return (
            f"; refused {len(excluded)} Form 4(s) made public AFTER this amendment "
            f"({', '.join(sorted(excluded))}) — an original always precedes its amendment"
        )

    def linked(
        method: str, original: str, why: str, *, candidates: Sequence[str] = (), tie: bool = False
    ) -> LinkResult:
        disp = classify(amend_rows, pool[original], signal_codes)
        return LinkResult(
            method=method,
            disposition=disp,
            status=status_for(disp),
            original_accessions=(original,),
            candidate_accessions=tuple(candidates) or (original,),
            owner_ciks=owner_ciks,
            why=why + refused(),
            excluded_later=tuple(sorted(excluded)),
            tie_break=tie,
        )

    def ambiguous(method: str, candidates: Sequence[str], why: str) -> LinkResult:
        pick = row_tie_break(amend_rows, candidates, pool, signal_codes)
        if pick is not None:
            return linked(
                method,
                pick,
                f"{why}; only {pick} holds a row this amendment accounts for (same owner, exact "
                "shape) — the others hold none",
                candidates=candidates,
                tie=True,
            )
        return LinkResult(
            method=method,
            disposition=AMBIGUOUS,
            status=status_for(AMBIGUOUS),
            candidate_accessions=tuple(candidates),
            owner_ciks=owner_ciks,
            why=why + " — which one this amends is the operator's call" + refused(),
            excluded_later=tuple(sorted(excluded)),
        )

    orig_date = amendment.date_of_original_submission
    if orig_date is not None:
        on_date = sorted(
            acc
            for acc, rows in pool.items()
            if filed_by_accession.get(acc) == orig_date and _owned_by(rows, ciks, names)
        )
        excluded.extend(acc for acc in on_date if later(acc))
        step1 = [acc for acc in on_date if acc not in excluded]
        if len(step1) == 1:
            return linked(
                METHOD_ORIG_DATE_OWNER,
                step1[0],
                f"the owner's only Form 4 filed {orig_date.isoformat()} (dateOfOriginalSubmission)",
            )
        if len(step1) > 1:
            sigs = {acc: Counter(signature(r) for r in pool[acc]) for acc in step1}
            first = sigs[step1[0]]
            if all(s == first for s in sigs.values()):
                keep = _earliest(step1, pool)
                voided = tuple(a for a in step1 if a != keep)
                return LinkResult(
                    method=METHOD_ORIG_DATE_OWNER,
                    disposition=DUPLICATES,
                    status=status_for(DUPLICATES),
                    original_accessions=(keep,),
                    voided_accessions=voided,
                    candidate_accessions=tuple(step1),
                    owner_ciks=owner_ciks,
                    why=(
                        f"{len(step1)} Form 4s by the owner filed {orig_date.isoformat()} carry IDENTICAL "
                        f"Table I rows — the earliest ({keep}) stands, {len(voided)} duplicate(s) voided"
                    )
                    + refused(),
                    excluded_later=tuple(sorted(excluded)),
                )
            return ambiguous(
                METHOD_ORIG_DATE_OWNER,
                step1,
                f"{len(step1)} different Form 4s by the owner were filed {orig_date.isoformat()}",
            )

    dates = {d for d in (_row_date(r) for r in amend_rows) if d is not None}
    if dates:
        overlap: dict[str, int] = {}
        for acc, rows in pool.items():
            if not _owned_by(rows, ciks, names):
                continue  # quiet: another owner's Form 4, which this amendment cannot amend
            n = sum(1 for r in rows if _row_date(r) in dates)
            if not n:
                continue  # quiet: shares no transaction date with the amendment
            if later(
                acc
            ):  # made public after the amendment — it cannot be what the amendment amends
                if acc not in excluded:
                    excluded.append(acc)
                continue  # quiet: refused as filed later; excluded_later and the link's why name it
            overlap[acc] = n
        if overlap:
            best = max(overlap.values())
            top = sorted(acc for acc, n in overlap.items() if n == best)
            if len(top) == 1:
                return linked(
                    METHOD_OWNER_TXN_DATE,
                    top[0],
                    f"no Form 4 of the owner on the original date; {best} of its rows share the "
                    "amendment's transaction dates",
                )
            return ambiguous(
                METHOD_OWNER_TXN_DATE,
                top,
                f"{len(top)} Form 4s of the owner tie on shared transaction dates ({best} rows each)",
            )

    disp = NO_ROWS if not amend_rows else UNLINKED
    return LinkResult(
        method=METHOD_NONE,
        disposition=disp,
        status=status_for(disp),
        owner_ciks=owner_ciks,
        why=(
            "no Table I rows — nothing to apply"
            if disp == NO_ROWS
            else "no stored Form 4 of the owner matches (its original predates the stored tape, or stored "
            "no Table I rows)"
        )
        + refused(),
        excluded_later=tuple(sorted(excluded)),
    )


def link_identity(link: Mapping[str, Any] | LinkResult) -> tuple[Any, ...]:
    """What a link SAYS (method, disposition, originals, voided, candidates) — a stored link row or a fresh
    ``LinkResult``, compared on the same terms (the re-link appends a version only when this changes).
    """

    def get(k: str) -> Any:
        return getattr(link, k) if isinstance(link, LinkResult) else link.get(k)

    return (
        str(get("method")),
        str(get("disposition")),
        tuple(sorted(_list(get("original_accessions")))),
        tuple(sorted(_list(get("voided_accessions")))),
        tuple(sorted(_list(get("candidate_accessions")))),
    )


def fresh_effect(link: LinkResult) -> tuple[Any, ...]:
    """What a fresh ``LinkResult`` would make the system record: the link (``link_identity``), the system's pick
    (rule 2b's target, else ``None``), and the system's decision against the original — its action and the rows
    an ``apply`` replaces (``None`` = the whole original / no row match)."""
    if link.pick is not None:
        res = link.pick.resolution
        return (
            link_identity(link),
            link.pick.target,
            res.action if res is not None else None,
            (
                tuple(sorted(res.replaced_rows))
                if res is not None and res.replaced_rows is not None
                else None
            ),
        )
    action = link.system_action if link.basis is not None else None
    replaced = link.replaced_rows if action == ACTION_APPLY else None
    return (
        link_identity(link),
        None,
        action,
        tuple(sorted(replaced)) if replaced is not None else None,
    )


def stored_effect(
    link: Mapping[str, Any],
    link_decision: Mapping[str, Any] | None,
    verdict: Mapping[str, Any] | None,
) -> tuple[Any, ...]:
    """``fresh_effect``'s terms for a STORED link and its standing decisions (the system's link pick and its
    verdict), so the two compare."""
    action = verdict.get("action") if verdict is not None else None
    rows = verdict.get("replaced_rows") if verdict is not None and action == ACTION_APPLY else None
    return (
        link_identity(link),
        link_decision.get("target_accession") if link_decision is not None else None,
        action,
        tuple(sorted(_list(rows))) if rows is not None else None,
    )


def relink_rule(
    stored: Mapping[str, Any],
    fresh: LinkResult,
    *,
    blind: LinkResult | None = None,
    standing: tuple[Mapping[str, Any] | None, Mapping[str, Any] | None] = (None, None),
) -> str | None:
    """Which rule re-links a stored link, or ``None``: ``RELINK_ORDER`` when the fresh cascade
    refuses a filing the stored link names as made public after the amendment; ``RELINK_TIE_BREAK``
    when the row tie-break settles a stored ambiguous link among its own candidates; ``RELINK_HELD``
    when ``blind`` (the cascade without held rows) agrees with the stored link but the held rows
    change its effect."""
    if link_identity(stored) != link_identity(fresh):
        named = (
            set(_list(stored.get("original_accessions")))
            | set(_list(stored.get("voided_accessions")))
            | set(_list(stored.get("candidate_accessions")))
        )
        if named & set(fresh.excluded_later):
            return RELINK_ORDER
        if fresh.tie_break and str(stored.get("disposition")) == AMBIGUOUS:
            # the pick is settled among the SAME candidates the stored link offered the operator
            if set(fresh.candidate_accessions) <= set(_list(stored.get("candidate_accessions"))):
                return RELINK_TIE_BREAK
    if (
        blind is not None
        and link_identity(stored) == link_identity(blind)
        and fresh_effect(blind) != fresh_effect(fresh)
        and stored_effect(stored, *standing) != fresh_effect(fresh)
    ):
        return RELINK_HELD
    return None


def link_to_candidate(
    amend_rows: Sequence[Mapping[str, Any]],
    target: str,
    target_rows: Sequence[Mapping[str, Any]],
    signal_codes: Collection[str],
) -> tuple[str, tuple[str, ...]]:
    """An ambiguous amendment linked to ``target`` (the operator's link or the system's pick):
    ``(disposition, originals)`` computed against the target's stored rows, stored on the decision
    so the read never recomputes it."""
    return classify(amend_rows, target_rows, signal_codes), (target,)


# --- the effective state at one read -------------------------------------------------------------------


def _ver(row: Mapping[str, Any]) -> tuple[Any, str]:
    """Version order: ``recorded_at`` then ``id`` as text (the mirror stores uuids as VARCHAR; canonical
    lowercase hex sorts like Postgres's uuid order — the ``first_knowable_versions`` tiebreak)."""
    return (row["recorded_at"], str(row["id"]))


def _list(v: object) -> tuple[str, ...]:
    if not v:
        return ()
    return tuple(str(x) for x in v)  # type: ignore[union-attr]


@dataclass(frozen=True)
class Effective:
    """One amendment's state at a read: the disposition and targets in force, the operator's verdict, and
    what it does to the rows. ``status`` is the EFFECTIVE status: ``applied`` / ``pending`` / ``kept`` /
    ``inert``."""

    accession: str
    disposition: str
    method: str
    original_accessions: tuple[str, ...]
    voided_accessions: tuple[str, ...]
    candidate_accessions: tuple[str, ...]
    status: str
    verdict: str | None = None
    verdict_id: Any = None
    link_decision_id: Any = None
    suppress: tuple[str, ...] = ()
    # the originals whose rows the amendment's rows replace (non-empty = emit)
    emit_for: tuple[str, ...] = ()
    # the individual original rows (``row_key``) an applied matched amendment replaces; the rest of
    # the original stands (``suppress`` stays empty for it)
    suppress_rows: tuple[str, ...] = ()


def standing_decisions(
    decisions: Iterable[Mapping[str, Any]],
) -> dict[str, tuple[Mapping[str, Any] | None, Mapping[str, Any] | None]]:
    """``amendment accession -> (standing link decision, standing verdict)`` over the decisions a read can
    see: a decision stands iff no visible ``revoke`` names it; the newest standing one of each kind wins.
    """
    decisions = list(decisions)
    revoked = {
        str(d["revokes"]) for d in decisions if d["action"] == ACTION_REVOKE and d.get("revokes")
    }
    out: dict[str, list[Mapping[str, Any] | None]] = {}
    for d in sorted(decisions, key=_ver):
        if d["action"] == ACTION_REVOKE or str(d["id"]) in revoked:
            continue  # quiet: a revoke, or a decision one took back; it stays in the decisions table
        slot = out.setdefault(str(d["amendment_accession"]), [None, None])
        if d["action"] == ACTION_LINK:
            slot[0] = d
        elif d["action"] in VERDICTS:
            slot[1] = d
    return {k: (v[0], v[1]) for k, v in out.items()}


def effect_of(
    link: Mapping[str, Any],
    link_decision: Mapping[str, Any] | None,
    verdict: Mapping[str, Any] | None,
) -> Effective:
    """The effective state of one amendment from its newest visible link, its standing link decision
    and its standing verdict. An applied matched disposition whose verdict carries ``replaced_rows``
    replaces exactly those rows; one with none replaces its whole original.
    """
    src = link_decision if link_decision is not None else link
    disp = str(src["disposition"])
    originals = _list(src.get("original_accessions"))
    voided = _list(src.get("voided_accessions"))
    v = verdict["action"] if verdict is not None else None
    suppress: tuple[str, ...] = ()
    emit_for: tuple[str, ...] = ()
    suppress_rows: tuple[str, ...] = ()
    if disp in INERT_DISPOSITIONS or (disp == AMBIGUOUS and link_decision is None):
        status = STATUS_INERT if disp != AMBIGUOUS else STATUS_PENDING
        v = None  # nothing to ratify: a stray verdict changes nothing
    elif disp in AUTO_DISPOSITIONS:
        if v == ACTION_KEEP:
            status = "kept"
        else:
            status = STATUS_APPLIED
            suppress, emit_for = originals, originals
    elif disp in SUPPRESS_WHILE_PENDING:
        targets = voided if disp == DUPLICATES else originals
        if v == ACTION_KEEP:
            status = "kept"
        else:
            status = STATUS_APPLIED if v == ACTION_APPLY else STATUS_PENDING
            suppress = targets  # pending OR ratified: the cancellation holds
    elif disp in ROUTED_NO_PROVISIONAL:
        if v == ACTION_APPLY:
            status = STATUS_APPLIED
            emit_for = originals
            rows = verdict.get("replaced_rows") if verdict is not None else None
            if rows is None:
                suppress = originals  # the whole original
            else:
                suppress_rows = _list(rows)
        else:
            status = "kept" if v == ACTION_KEEP else STATUS_PENDING
    else:  # an unknown disposition (a newer writer) — inert, never a guess
        status = STATUS_INERT
        v = None
    if link_decision is None:
        method = str(link["method"])
    else:  # a link DECISION: the operator's pick, or the system's (``system:sole-match``)
        method = "system" if is_system_basis(link_decision.get("basis")) else "operator"
    return Effective(
        accession=str(link["amendment_accession"]),
        disposition=disp,
        method=method,
        original_accessions=originals,
        voided_accessions=voided,
        candidate_accessions=_list(link.get("candidate_accessions")),
        status=status,
        verdict=v,
        verdict_id=verdict["id"] if verdict is not None and v is not None else None,
        link_decision_id=link_decision["id"] if link_decision is not None else None,
        suppress=suppress,
        emit_for=emit_for,
        suppress_rows=suppress_rows,
    )


def latest_by_accession(
    rows: Iterable[Mapping[str, Any]], key: str
) -> dict[str, Mapping[str, Any]]:
    """The newest version (``recorded_at``, ``id``) per ``row[key]`` — an append-only table's current row."""
    out: dict[str, Mapping[str, Any]] = {}
    for r in sorted(rows, key=_ver):
        out[str(r[key])] = r
    return out


def effective_states(
    links: Iterable[Mapping[str, Any]], decisions: Iterable[Mapping[str, Any]]
) -> list[Effective]:
    """Every linked amendment's effective state over the visible links + decisions (one security or many —
    the caller scopes). Ordered by amendment accession, so the output is deterministic on both engines.
    """
    latest = latest_by_accession(links, "amendment_accession")
    standing = standing_decisions(decisions)
    out = []
    for acc in sorted(latest):
        link_d, verdict = standing.get(acc, (None, None))
        out.append(effect_of(latest[acc], link_d, verdict))
    return out


# --- the resolver ----------------------------------------------------------------------------------------


_MIN_INSTANT = datetime.min.replace(tzinfo=timezone.utc)


def statement_order(amendment: Mapping[str, Any]) -> tuple[Any, ...]:
    """The order in which one original's applied amendments are composed (``compose_statements``):
    SEC acceptance, else EDGAR filing date, else accession. An unknown instant sorts after every
    known one.
    """
    accepted = amendment.get("accepted")
    filed = _as_date(amendment.get("filed"))
    return (
        accepted is None,
        accepted if accepted is not None else _MIN_INSTANT,
        filed is None,
        filed or date.min,
        str(amendment["accession"]),
    )


def compose_statements(
    chain: Sequence[tuple[Mapping[str, Any], frozenset[str] | None]],
) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    """The ``(amendment, row)`` pairs that stand for one original after every applied amendment.
    ``chain`` = ``(amendment record, replaced)`` in ``statement_order``; ``replaced`` None = the
    whole original and every earlier amendment. A row-level one drops the amendments its words and
    date supersede (when the date removes none, the rows it reports again) and the same-trade rows
    it accounts for (``match_rows``)."""
    return _compose(chain)[0]


def _compose(
    chain: Sequence[tuple[Mapping[str, Any], frozenset[str] | None]],
) -> tuple[list[tuple[Mapping[str, Any], Mapping[str, Any]]], dict[str, frozenset[str]]]:
    """``compose_statements``' pairs, and per amendment whose supersede sentence removed nothing by
    its date, every amendment before it in the chain."""
    idle: dict[str, frozenset[str]] = {}
    seen: list[str] = []
    live: list[tuple[Mapping[str, Any], Mapping[str, Any], frozenset[str] | None]] = []
    for am, replaced in chain:
        rows = sorted(am.get("rows") or [], key=lambda x: x.get("txn_seq") or 0)
        text = filer_text(am.get("remarks"), am.get("footnotes")) if seen else ""
        earlier = {str(a["accession"]): a for a, _, _ in live}
        dropped = superseded_amendments(text, earlier.values())
        undated = not dropped and supersede_dates(text) is not None
        if undated:
            idle[str(am["accession"])] = frozenset(seen)
        seen.append(str(am["accession"]))
        if replaced is None:
            live = []
        elif live:
            live = [x for x in live if str(x[0]["accession"]) not in dropped]
            same_trade = [
                {**r, "accession": str(a["accession"])}
                for a, r, rep in live
                if rep is None or rep & replaced
            ]
            match = match_rows(rows, same_trade, frozenset(), text) if same_trade else RowMatch()
            gone = set(match.replaced)
            live = [
                (a, r, rep)
                for a, r, rep in live
                if row_key({**r, "accession": str(a["accession"])}) not in gone
            ]
            if undated:
                live = _without_reported_again(
                    live, [r for r in rows if r.get("txn_seq") not in match.paired]
                )
        live.extend((am, r, replaced) for r in rows)
    return [(a, r) for a, r, _ in live], idle


def _without_reported_again(
    live: Sequence[tuple[Mapping[str, Any], Mapping[str, Any], frozenset[str] | None]],
    rows: Sequence[Mapping[str, Any]],
) -> list[tuple[Mapping[str, Any], Mapping[str, Any], frozenset[str] | None]]:
    """``live`` (oldest amendment first) less the rows ``rows`` report again, one for one, the newest
    amendment's first."""
    unused = list(rows)
    gone: set[int] = set()
    newest_first = sorted(
        range(len(live)), key=lambda i: statement_order(live[i][0]), reverse=True
    )  # stable: one filing's rows keep their order
    for i in newest_first:
        hit = next((k for k, r in enumerate(unused) if same_reported_trade(live[i][1], r)), None)
        if hit is not None:
            del unused[hit]
            gone.add(i)
    return [x for i, x in enumerate(live) if i not in gone]


def _chains(
    states: Iterable[Effective], by_acc: Mapping[str, Mapping[str, Any]]
) -> dict[str, list[tuple[Mapping[str, Any], frozenset[str] | None]]]:
    """Per original, its applied emitting amendments in ``statement_order``: ``(amendment record, the
    original rows it replaces)``, ``None`` = the whole original."""
    out: dict[str, list[tuple[Mapping[str, Any], frozenset[str] | None]]] = {}
    for st in states:
        am = by_acc.get(st.accession)
        if am is None or not st.emit_for:
            continue  # quiet: nothing to emit, or the record is not visible (never invent rows)
        for original in st.emit_for:
            replaced = (
                None
                if original in st.suppress
                else frozenset(k for k in st.suppress_rows if k.startswith(f"{original}#"))
            )
            out.setdefault(original, []).append((am, replaced))
    for chain in out.values():
        chain.sort(key=lambda c: statement_order(c[0]))
    return out


def unsettled_supersedes(
    states: Iterable[Effective],
    by_acc: Mapping[str, Mapping[str, Any]],
    own_ciks: Iterable[str] = (),
) -> dict[str, tuple[str, ...]]:
    """Per amendment that says it supersedes an earlier one while its date removed nothing, the
    earlier amendments of the same original with a trade that still counts through any original
    (steward display). ``by_acc`` = one security's amendment records, ``own_ciks`` its CIK lineage:
    an undated trade or another issuer's never counts, as in ``resolve_insider_rows``."""
    own = frozenset(c for c in (norm_cik(x) for x in own_ciks) if c)
    standing: set[str] = set()
    earlier: dict[str, set[str]] = {}
    for chain in _chains(states, by_acc).values():
        pairs, idle = _compose(chain)
        standing.update(
            str(a["accession"])
            for a, r in pairs
            if _row_date(r) is not None and not is_other_issuer(r, own)
        )
        for acc, before in idle.items():
            earlier.setdefault(acc, set()).update(before)
    left = {acc: tuple(sorted(e & standing)) for acc, e in earlier.items()}
    return {acc: e for acc, e in left.items() if e}


def emitted_row(
    amendment: Mapping[str, Any], row: Mapping[str, Any], original: str
) -> dict[str, Any]:
    """One amended row in ``fact_insider_txn``'s shape: the 4/A's own values and accession (the filing that
    states them — the provenance a trigger cites), its acceptance, the amendment record's ``recorded_at``
    (when THIS system held it), plus ``amends_accession`` = the original it supersedes."""
    out: dict[str, Any] = {c: None for c in INSIDER_TXN_COLUMNS}
    out.update(
        {
            "id": amendment["id"],
            "tenant_id": amendment["tenant_id"],
            "security_id": amendment["security_id"],
            "insider_name": row.get("insider_name"),
            "insider_role": row.get("insider_role"),
            "txn_code": row.get("txn_code"),
            "shares": row.get("shares"),
            "price": row.get("price"),
            "usd": row.get("usd"),
            "accession": amendment["accession"],
            "valid_from": _row_date(row),
            "recorded_at": amendment["recorded_at"],
            "txn_seq": row.get("txn_seq"),
            "aff_10b5_1": row.get("aff_10b5_1"),
            "issuer_cik": row.get("issuer_cik"),
            "issuer_name": row.get("issuer_name"),
            "rpt_owner_cik": row.get("rpt_owner_cik"),
            "accepted": amendment.get("accepted"),
            "security_title": row.get("security_title"),
            "issuer_foreign_symbol": row.get("issuer_foreign_symbol"),
            # the ownership evidence (0054) — absent on a 4/A record stored before it (-> None: never merges)
            "direct_indirect": row.get("direct_indirect"),
            "shares_owned_after": row.get("shares_owned_after"),
            # the filer's own words (0055) — absent on a 4/A record stored before it (-> None: links nothing)
            "ownership_nature": row.get("ownership_nature"),
            "txn_footnotes": row.get("txn_footnotes"),
            "filing_natures": row.get("filing_natures"),
            # the filing's issuerTradingSymbol (0224) — absent on a 4/A record stored before it (-> None)
            "issuer_trading_symbol": row.get("issuer_trading_symbol"),
        }
    )
    out[AMENDS_ACCESSION] = original
    return out


def is_other_issuer(row: Mapping[str, Any], own_ciks: frozenset[str]) -> bool:
    """A row whose ISSUER is not this security (the member was the reporting owner of another company's
    stock). Keep-when-unknown (#9): no own CIK on file, or no issuer CIK on the row, keeps it."""
    if not own_ciks:
        return False
    issuer = norm_cik(row.get("issuer_cik"))
    return issuer is not None and issuer not in own_ciks


@dataclass(frozen=True)
class Suppression:
    """What the visible amendment states take out of a read, shared by the stored rows
    (``resolve_insider_rows``) and the held rows (``domain.insider_holds.resolve_holds``).
    ``accessions`` = every suppressed accession; ``rows`` = single original rows an applied matched
    amendment replaces; ``withdrawn`` = suppressed accessions no state emits rows for (a void, a
    duplicate copy)."""

    accessions: frozenset[str]
    rows: frozenset[str]
    withdrawn: frozenset[str]


def suppression_of(states: Iterable[Effective]) -> Suppression:
    """``Suppression`` over the effective states a read can see (``effective_states``)."""
    accessions: set[str] = set()
    rows: set[str] = set()
    withdrawn: set[str] = set()
    for st in states:
        accessions.update(st.suppress)
        rows.update(st.suppress_rows)
        withdrawn.update(a for a in st.suppress if a not in st.emit_for)
    return Suppression(frozenset(accessions), frozenset(rows), frozenset(withdrawn))


def resolve_insider_rows(
    rows: Sequence[dict[str, Any]],
    *,
    amendments: Iterable[Mapping[str, Any]],
    links: Iterable[Mapping[str, Any]],
    decisions: Iterable[Mapping[str, Any]],
    own_ciks: Iterable[str] = (),
    asof: date,
    lower: date | None = None,
) -> list[dict[str, Any]]:
    """One security's as-of insider rows, resolved against what the read can see.

    ``rows`` come gated by the caller; ``amendments`` / ``links`` / ``decisions`` = every visible
    version; ``own_ciks`` = the security's CIK lineage; ``lower`` / ``asof`` bound the emitted rows
    too. Suppressed and replaced rows leave, applied amendments are composed and other-issuer rows
    drop. Nothing to resolve returns ``rows`` unchanged.
    """
    own = frozenset(c for c in (norm_cik(x) for x in own_ciks) if c)
    links = list(links)
    decisions = list(decisions)
    screen = bool(own) and any(is_other_issuer(r, own) for r in rows)
    if not links and not screen:
        return rows if isinstance(rows, list) else list(rows)
    states = effective_states(links, decisions)
    by_acc = latest_by_accession(amendments, "accession")
    sup = suppression_of(states)
    suppressed: set[str] = set(sup.accessions)
    suppressed_rows: set[str] = set(
        sup.rows
    )  # the single original rows that one matched amendment replaces
    chains = _chains(states, by_acc)
    if not suppressed and not suppressed_rows and not chains and not screen:
        return rows if isinstance(rows, list) else list(rows)
    kept = [
        r
        for r in rows
        if str(r.get("accession")) not in suppressed
        and row_key(r) not in suppressed_rows
        and not (screen and is_other_issuer(r, own))
    ]
    # every original's composed statement; one amendment that replaces TWO originals emits its row once
    standing: dict[tuple[str, Any], tuple[Mapping[str, Any], Mapping[str, Any], str]] = {}
    for original in sorted(chains):
        for am, x in compose_statements(chains[original]):
            standing.setdefault((str(am["accession"]), x.get("txn_seq")), (am, x, original))
    emitted: list[dict[str, Any]] = []
    for _, (am, x, original) in sorted(
        standing.items(), key=lambda kv: (kv[0][0], kv[0][1] or 0, kv[1][2])
    ):
        d = _row_date(x)
        if d is None or d > asof or (lower is not None and d < lower):
            continue  # quiet: dated outside this read's range (a 4/A record stores no undated row)
        out = emitted_row(am, x, original)
        if not is_other_issuer(out, own):
            emitted.append(out)
    return kept + emitted


@dataclass
class ResolutionInputs:
    """Every resolver input for a SET of securities, grouped per security id (as the engine renders it)."""

    amendments: dict[Any, list[Mapping[str, Any]]] = field(default_factory=dict)
    links: dict[Any, list[Mapping[str, Any]]] = field(default_factory=dict)
    decisions: dict[Any, list[Mapping[str, Any]]] = field(default_factory=dict)
    own_ciks: dict[Any, set[str]] = field(default_factory=dict)
    # rule 2026-11-insider-rows-dated-after-filing — the held rows (insider_txn_hold, 0082) and the steward's
    # decisions about them (insider_txn_hold_decision, 0083) the read can see, and the on-time dial
    holds: dict[Any, list[Mapping[str, Any]]] = field(default_factory=dict)
    hold_decisions: dict[Any, list[Mapping[str, Any]]] = field(default_factory=dict)
    on_time_days: int = DEFAULT_CONFIG.insider_hold_on_time_days

    def resolve(
        self, sid: Any, rows: Sequence[dict[str, Any]], *, asof: date, lower: date | None
    ) -> list[dict[str, Any]]:
        """The one seam every as-of read of ``fact_insider_txn`` passes through: the 4/A resolution,
        then the held rows (``resolve_holds``), then the joint-report collapse, then the
        internal-transfer screen (it tags a buy and a sale between linked filers, never drops them).
        Nothing to do -> unchanged.
        """
        from domain.insider_holds import resolve_holds  # it imports this module (no cycle at load)

        key = str(sid)
        resolved = resolve_insider_rows(
            rows,
            amendments=self.amendments.get(key, ()),
            links=self.links.get(key, ()),
            decisions=self.decisions.get(key, ()),
            own_ciks=self.own_ciks.get(key, ()),
            asof=asof,
            lower=lower,
        )
        resolved = resolve_holds(
            resolved,
            holds=self.holds.get(key, ()),
            hold_decisions=self.hold_decisions.get(key, ()),
            amendments=self.amendments.get(key, ()),
            links=self.links.get(key, ()),
            decisions=self.decisions.get(key, ()),
            own_ciks=self.own_ciks.get(key, ()),
            asof=asof,
            lower=lower,
            on_time_days=self.on_time_days,
        )
        return screen_internal_transfers(collapse_joint_reports(resolved), resolved)


def is_legacy_whole(eff: Effective, verdict: Mapping[str, Any] | None) -> bool:
    """A standing system ``apply`` on an applied matched disposition that carries no row match
    (``replaced_rows`` NULL: it replaces the whole original); the target of the re-derivation. Never
    an operator verdict, a correction, a void / duplicates set, or a keep."""
    return (
        verdict is not None
        and verdict.get("action") == ACTION_APPLY
        and is_system_basis(verdict.get("basis"))
        and verdict.get("replaced_rows") is None
        and eff.disposition in MATCHED_DISPOSITIONS
        and eff.status == STATUS_APPLIED
    )


def read_key(row: Mapping[str, Any]) -> tuple[Any, ...]:
    """One resolved row's identity in a read: a stored row by its natural key (accession, owner, date, seq); an
    EMITTED row (a 4/A's) additionally by the original it amends (``AMENDS_ACCESSION``)."""
    return (
        str(row.get("accession")),
        str(row.get("insider_name") or ""),
        _row_date(row),
        row.get("txn_seq"),
        row.get(AMENDS_ACCESSION),
    )


def with_replaced_rows(
    decisions: Iterable[Mapping[str, Any]], replaced: Mapping[str, Sequence[str]]
) -> list[Mapping[str, Any]]:
    """``decisions`` with the decision ids in ``replaced`` (``str(id) -> row keys``) carrying those
    ``replaced_rows`` instead — the re-derived state, in memory (the plan's reads; nothing is written here).
    """
    return [
        {**d, "replaced_rows": list(replaced[str(d["id"])])} if str(d["id"]) in replaced else d
        for d in decisions
    ]


_FAR_ASOF = date.max


def rederive_scope(
    rows: Sequence[dict[str, Any]],
    *,
    amendments: Sequence[Mapping[str, Any]],
    links: Sequence[Mapping[str, Any]],
    decisions: Sequence[Mapping[str, Any]],
    replaced: Mapping[str, Sequence[str]],
    originals_of: Mapping[str, Sequence[str]],
    own_ciks: Iterable[str] = (),
) -> tuple[frozenset[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """Which legacy whole-original decisions of one security to re-derive, and what that does to the
    read: ``(decision ids, rows the read gains, rows it loses)``, compared over the full 4/A
    resolution. Every legacy decision amending an original whose read changes is picked; if those
    alone do not reproduce the fully re-derived read, every one is.
    """
    own = tuple(own_ciks)

    def read(decs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        return resolve_insider_rows(
            rows, amendments=amendments, links=links, decisions=decs, own_ciks=own, asof=_FAR_ASOF
        )

    if not replaced:
        return frozenset(), [], []
    old = read(decisions)
    full = read(with_replaced_rows(decisions, replaced))
    k_old, k_full = Counter(map(read_key, old)), Counter(map(read_key, full))
    if k_old == k_full:
        return frozenset(), [], []
    by_key = {read_key(r): r for r in (*old, *full)}
    gained = [by_key[k] for k in sorted((k_full - k_old).elements(), key=str)]
    lost = [by_key[k] for k in sorted((k_old - k_full).elements(), key=str)]
    changed = {str(r.get(AMENDS_ACCESSION) or r.get("accession")) for r in (*gained, *lost)}
    picked = {i for i, origs in originals_of.items() if i in replaced and set(origs) & changed}
    some = read(with_replaced_rows(decisions, {i: replaced[i] for i in picked}))
    if Counter(map(read_key, some)) != k_full:
        picked = set(replaced)
    return frozenset(picked), gained, lost


def group_inputs(
    amendments: Iterable[Mapping[str, Any]],
    links: Iterable[Mapping[str, Any]],
    decisions: Iterable[Mapping[str, Any]],
    ciks: Iterable[tuple[Any, Any]],
    holds: Iterable[Mapping[str, Any]] = (),
    hold_decisions: Iterable[Mapping[str, Any]] = (),
) -> ResolutionInputs:
    """Group flat engine rows by ``str(security_id)`` (the one key both engines agree on)."""
    out = ResolutionInputs()
    for name, src in (
        ("amendments", amendments),
        ("links", links),
        ("decisions", decisions),
        ("holds", holds),
        ("hold_decisions", hold_decisions),
    ):
        bucket: dict[Any, list[Mapping[str, Any]]] = getattr(out, name)
        for r in src:
            bucket.setdefault(str(r["security_id"]), []).append(r)
    for sid, cik in ciks:
        c = norm_cik(cik)
        if c:
            out.own_ciks.setdefault(str(sid), set()).add(c)
    return out

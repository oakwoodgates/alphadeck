"""A user's flag on a platform value, or an audit finding filed in the same table with ``origin='audit'``.

A flag never changes a value; only its user and the steward see it, and no user reads a finding. A user's raise
checks for a duplicate, charges the allowance and inserts in the caller's one transaction, so a refusal rolls
both back; nothing commits here except ``steward_close``. A superseded finding stays open; nothing here closes or
deletes it."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg import errors as pg_errors
from psycopg.pq import TransactionStatus

from db.write_lock import acquire_company_lock
from domain.platform_values import DerivedState, FactType, ValueState, is_steward_email
from domain.text_types import DECISION_NOTE_MIN
from platform_values import state
from repositories import platform_value_repo as pv_repo
from repositories import value_flag_repo as repo

# The advisory-lock namespace of a flag (the two-int form's first key): "ADF", distinct from the other lock
# namespaces.
FLAG_LOCK_NAMESPACE = 0x414446
# How many closed flags the steward's company read shows by default (newest first; paged).
CLOSED_SHOWN = 20

Outcome = Literal["fixed", "kept"]
Origin = Literal["user", "audit"]
Seen = Literal["value", "withheld", "awaiting", "none"]


class FlagError(Exception):
    """A refused flag action. ``kind`` names the refusal."""

    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(detail or kind)
        self.kind = kind


class FlagNotFound(FlagError):
    """No such flag, or, for a user, not theirs: 404."""

    def __init__(self, detail: str = "") -> None:
        super().__init__("not_found", detail)


class FlagConflict(FlagError):
    """The flag's state refuses the action: 409."""


class FlagInvalid(FlagError):
    """The request cannot be stored: 422."""


class FlagAllowanceSpent(FlagError):
    """The user's daily flag allowance is spent: 429."""

    def __init__(self) -> None:
        super().__init__("allowance_spent")


@dataclass(frozen=True)
class RaisedFlag:
    """A new flag (the stored row) and the state it was raised against."""

    flag: dict
    state: DerivedState


@dataclass(frozen=True)
class FlagPage:
    items: list[dict]
    total: int


@dataclass(frozen=True)
class CompanyFlags:
    """A company's flags of one origin for the steward: every open one and one page of closed ones, each with the
    raiser's email. ``all_open`` is every open flag of the company, whatever its origin."""

    origin: Origin
    open: list[dict]
    closed: list[dict]
    closed_total: int
    # {closed flag id: the id of the row that reopened it}, for the closed flags on this page
    reopened_as: dict[UUID, UUID] = field(default_factory=dict)
    all_open: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class OpenFlags:
    """A company's open flags: how many, per value, and since when; a per-value oldest is None when that value has
    none."""

    count: int
    shares: int
    cash_burn: int
    oldest_opened_at: datetime
    oldest_shares: datetime | None = None
    oldest_cash_burn: datetime | None = None
    # over every value but cash and burn, so a flag on any other value type still lists somewhere
    oldest_not_cash: datetime | None = None

    @property
    def not_cash(self) -> int:
        """Open flags on any value but cash and burn."""
        return self.count - self.cash_burn


@dataclass(frozen=True)
class OpenByOrigin:
    """A company's open flags split by origin; None when there are none of that origin."""

    user: OpenFlags | None = None
    audit: OpenFlags | None = None

    @property
    def shares(self) -> int:
        """Open share-count rows of either origin."""
        return sum(o.shares for o in (self.user, self.audit) if o is not None)


@dataclass(frozen=True)
class SupersededFinding:
    """An open share-count audit finding whose ``seen_fact_id`` is not the fact the as-of read shows today
    (``is_replaced``). Read-side only: the row stays open and the steward can still close it. ``seen``: the stored
    version it was about, None if the row cannot be read."""

    id: UUID
    security_id: UUID
    opened_at: datetime
    seen_fact_id: UUID
    seen: Mapping[str, Any] | None = None
    shown: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class AuditFindings:
    """A company's open audit findings: ``current`` counts every one still about the value shown today (and any that
    nothing can replace), ``superseded`` the share-count findings on a value since replaced."""

    current: OpenFlags | None = None
    superseded: tuple[SupersededFinding, ...] = ()


def lock_key(user_id: UUID, security_id: UUID, value_type: str) -> int:
    """The second advisory key for (user, company, value): a stable signed int4 from a hash. Two flags sharing a key
    only wait for each other, never interfere."""
    digest = hashlib.sha256(f"{user_id}:{security_id}:{value_type}".encode()).digest()
    return int.from_bytes(digest[:4], "big", signed=True)


def lock_value(conn: psycopg.Connection, user_id: UUID, security_id: UUID, value_type: str) -> None:
    """Take the per-user-and-value advisory transaction lock, released by the commit or the rollback, so a second
    request for the same value waits and then sees the first one's row."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (FLAG_LOCK_NAMESPACE, lock_key(user_id, security_id, value_type)),
        )


def lock_audit_value(conn: psycopg.Connection, security_id: UUID, value_type: str) -> None:
    """Take the audit raise lock on one company's value, keyed with no user, so two stewards raising findings on the
    same value run one after the other."""
    digest = hashlib.sha256(f"audit:{security_id}:{value_type}".encode()).digest()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (FLAG_LOCK_NAMESPACE, int.from_bytes(digest[:4], "big", signed=True)),
        )


def seen_of(st: DerivedState) -> tuple[UUID | None, UUID | None]:
    """What a flag records as current: ``(seen_fact_id, seen_candidate_id)``. An applied value is the value, even with
    a newer candidate pending; a value awaiting the steward is its candidate; no value yet is neither.
    """
    if st.state in (ValueState.FROM_FILING, ValueState.VERIFIED) and st.value is not None:
        return st.value.get("id"), None
    if st.state is ValueState.AWAITING_STEWARD and st.awaiting is not None:
        return None, st.awaiting.get("id")
    return None, None


def seen_word(row: dict) -> Seen:
    """What was current when the flag was raised. ``withheld``: a share count was picked but the steward had withheld
    it, so the user saw no count."""
    if row.get("seen_fact_id") is not None and row.get("seen_withheld"):
        return "withheld"
    if row.get("seen_fact_id") is not None:
        return "value"
    if row.get("seen_candidate_id") is not None:
        return "awaiting"
    return "none"


def raise_flag(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    security_id: UUID,
    value_type: FactType,
    note: str | None,
    charge: Callable[[], bool],
) -> RaisedFlag:
    """Raise one user's flag. The caller checked the own-card rule first, commits on success and rolls back on any
    exception, so the allowance unit and the row go together. ``charge`` takes one unit in this transaction and
    answers whether it could."""
    return _raise(
        conn,
        user_id=user_id,
        security_id=security_id,
        value_type=value_type,
        origin="user",
        note=note,
        charge=charge,
    )


def raise_audit_finding(
    conn: psycopg.Connection,
    *,
    steward_user_id: UUID,
    security_id: UUID,
    value_type: FactType,
    note: str | None,
) -> RaisedFlag:
    """Raise one audit finding under the steward who runs the audit, with no allowance. Refused with
    ``already_open`` only when this steward already has an open finding on the fact shown now. No commit.
    """
    return _raise(
        conn,
        user_id=steward_user_id,
        security_id=security_id,
        value_type=value_type,
        origin="audit",
        note=note,
        charge=lambda: True,
    )


def _raise(
    conn: psycopg.Connection,
    *,
    user_id: UUID,
    security_id: UUID,
    value_type: FactType,
    origin: Origin,
    note: str | None,
    charge: Callable[[], bool],
) -> RaisedFlag:
    if origin == "audit":
        # the company-and-value lock, no user: two stewards at once raise one after the other
        lock_audit_value(conn, security_id, value_type)
    else:
        lock_value(conn, user_id, security_id, value_type)
    if origin == "audit":
        # one open finding per fact: refused only when one of this steward's open findings is on the fact shown now
        # (or, with no fact shown, on none); one on a fact since replaced does not stand in the way
        st = state.read_state(conn, security_id, value_type)
        seen_fact_id, seen_candidate_id = seen_of(st)
        if any(
            r.get("seen_fact_id") == seen_fact_id
            for r in repo.open_findings_of(conn, user_id, security_id, value_type)
        ):
            raise FlagConflict("already_open")
    else:
        if repo.open_flag(conn, user_id, security_id, value_type, origin=origin) is not None:
            raise FlagConflict("already_open")
        if not charge():
            raise FlagAllowanceSpent()
        st = state.read_state(conn, security_id, value_type)
        seen_fact_id, seen_candidate_id = seen_of(st)
    try:
        with conn.transaction():  # a savepoint: the index's refusal leaves the transaction usable
            row = repo.insert(
                conn,
                user_id=user_id,
                security_id=security_id,
                value_type=value_type,
                origin=origin,
                note=(note or None),
                seen_fact_id=seen_fact_id,
                seen_candidate_id=seen_candidate_id,
                # the count named above was withheld from users: the user saw none
                seen_withheld=seen_fact_id is not None and st.withheld,
            )
    except (
        pg_errors.UniqueViolation
    ) as exc:  # defensive: the lock makes this unreachable for one value
        raise FlagConflict("already_open") from exc
    return RaisedFlag(flag=row, state=st)


def withdraw(conn: psycopg.Connection, flag_id: UUID, *, user_id: UUID) -> dict:
    """Withdraw the user's own open flag and return it. ``FlagNotFound`` for an id that is not theirs or does not
    exist; ``FlagConflict('already_closed')`` for their closed one. Never refunds. No commit."""
    if repo.withdraw(conn, flag_id, user_id) is not None:
        row = repo.for_user(conn, flag_id, user_id)
        assert row is not None  # withdrawn above, in this transaction
        return row
    if repo.for_user(conn, flag_id, user_id) is None:
        raise FlagNotFound()
    raise FlagConflict("already_closed")


def mine(conn: psycopg.Connection, user_id: UUID, *, limit: int, offset: int) -> FlagPage:
    """The user's own flags, one page, and how many there are."""
    return FlagPage(
        items=repo.mine(conn, user_id, limit=limit, offset=offset),
        total=repo.count_mine(conn, user_id),
    )


# --- the steward's side -------------------------------------------------------------------------------------------


def _check_fixing_decision(conn: psycopg.Connection, flag: dict, decision_id: UUID) -> None:
    """The decision behind a ``fixed`` close must be a standing approve or correct of the flag's company and value
    type, recorded at or after the original flag in its reopen chain was opened, and not the decision of the fact
    the flag saw. Otherwise ``wrong_decision``."""
    d = pv_repo.decision(conn, decision_id)
    raised = repo.first_opened_at(conn, [flag["id"]]).get(flag["id"], flag["opened_at"])
    if (
        d is None
        or d["security_id"] != flag["security_id"]
        or d["fact_type"] != flag["value_type"]
        or d["action"] not in ("approve", "correct")
        or d["undone"]
        or d["recorded_at"] < raised
        or (flag.get("seen_fact_id") is not None and d["fact_id"] == flag["seen_fact_id"])
    ):
        raise FlagConflict("wrong_decision", f"decision {decision_id}")


def close(
    conn: psycopg.Connection,
    flag_id: UUID,
    *,
    outcome: Outcome,
    note: str | None,
    decision_id: UUID | None,
    closed_by: str,
) -> dict:
    """The steward closes an open flag as ``fixed`` (naming the decision) or ``kept``. A user's flag needs a note only
    when ``kept``; an audit finding needs one of at least ``DECISION_NOTE_MIN`` characters either way. The note is
    the close's ``outcome_note``; the finding's own note is never touched. No commit."""
    flag = repo.lock_row(conn, flag_id)
    if flag is None:
        raise FlagNotFound()
    if flag["closed_at"] is not None:
        raise FlagConflict("already_closed")
    text = (note or "").strip() or None
    finding = flag["origin"] == "audit"
    if outcome == "kept":
        if decision_id is not None:
            raise FlagInvalid("decision_on_kept")
        if text is None and not finding:
            raise FlagInvalid("blank_note")
        if finding and len(text or "") < DECISION_NOTE_MIN:
            raise FlagInvalid("finding_blank_note")
    elif outcome == "fixed":
        if decision_id is None:
            raise FlagInvalid("fixed_needs_decision")
        if finding and len(text or "") < DECISION_NOTE_MIN:
            raise FlagInvalid("finding_blank_note")
        _check_fixing_decision(conn, flag, decision_id)
    else:  # pragma: no cover - the route's Literal refuses it first
        raise FlagInvalid("bad_outcome")
    row = repo.close(
        conn,
        flag_id,
        outcome=outcome,
        closed_by=closed_by,
        outcome_note=text,
        fixed_decision_id=decision_id if outcome == "fixed" else None,
    )
    if row is None:  # pragma: no cover - the row lock above makes this unreachable
        raise FlagConflict("already_closed")
    return row


def steward_close(
    conn: psycopg.Connection,
    flag_id: UUID,
    *,
    outcome: Outcome,
    note: str | None,
    decision_id: UUID | None,
    by: str,
    wait_s: float,
) -> dict:
    """The steward's close under the company write lock, so an undo of the linked decision runs wholly before or wholly
    after it. Needs a connection with no open transaction; commits, or rolls back on any failure.
    ``CompanyLockBusy`` when the wait runs out, with nothing written."""
    if not is_steward_email(by):
        raise ValueError("a steward's close records the steward's email")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("a steward's close needs a connection with no open transaction")
    found = repo.flag(conn, flag_id)
    conn.rollback()  # end the read before the lock: the check runs again under it
    if found is None:
        raise FlagNotFound()
    with acquire_company_lock(conn, found["security_id"], wait_s=wait_s):
        try:
            row = close(
                conn, flag_id, outcome=outcome, note=note, decision_id=decision_id, closed_by=by
            )
            conn.commit()
            return row
        except BaseException:
            conn.rollback()
            raise


def reopen(conn: psycopg.Connection, flag_id: UUID, *, reopened_by: str) -> dict:
    """The inverse of the steward's close: a new open flag copied from the closed one, with ``reopened_by`` the only
    input. Refuses an open, already reopened or user-withdrawn flag, and one blocked by a newer open flag on the
    same value (for a finding: by the same steward on the same fact). No commit."""
    if not is_steward_email(reopened_by):
        raise ValueError("a reopen records the steward's email")
    original = repo.lock_row(conn, flag_id)
    if original is None:
        raise FlagNotFound()
    if original["closed_at"] is None:
        raise FlagConflict("not_closed")
    if original["outcome"] == "withdrawn":
        raise FlagConflict("withdrawn_by_user")
    if repo.is_reopened(conn, flag_id):
        raise FlagConflict("already_reopened")
    lock_value(conn, original["user_id"], original["security_id"], original["value_type"])
    if original["origin"] == "audit":
        # the raise's own lock too, so a reopen and a raise on one value run one after the other
        lock_audit_value(conn, original["security_id"], original["value_type"])
        # a finding is about one fact: refused only by an open finding of the same steward on the same fact, so a
        # finding on a value since replaced keeps its inverse while a finding on the new value is open
        blocked = any(
            r.get("seen_fact_id") == original["seen_fact_id"]
            for r in repo.open_findings_of(
                conn, original["user_id"], original["security_id"], original["value_type"]
            )
        )
    else:
        blocked = repo.any_open(
            conn,
            original["user_id"],
            original["security_id"],
            original["value_type"],
            original["value_ref"],
        )
    if blocked:
        raise FlagConflict(_newer_open_kind(original))
    try:
        with conn.transaction():
            return repo.insert(
                conn,
                user_id=original["user_id"],
                security_id=original["security_id"],
                value_type=original["value_type"],
                origin=original["origin"],
                note=original["note"],
                seen_fact_id=original["seen_fact_id"],
                seen_candidate_id=original["seen_candidate_id"],
                seen_withheld=bool(original.get("seen_withheld")),
                reopens=original["id"],
                reopened_by=reopened_by,
            )
    except pg_errors.UniqueViolation as exc:  # a racing reopen of the same flag
        raise FlagConflict("already_reopened") from exc


def _newer_open_kind(row: dict) -> str:
    """The refusal kind of a reopen over a newer open flag on the same value."""
    return "newer_finding_open" if row.get("origin") == "audit" else "user_has_open_flag"


def for_company(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    origin: Origin = "user",
    closed_limit: int = CLOSED_SHOWN,
    closed_offset: int = 0,
) -> CompanyFlags:
    """A company's flags of ``origin`` for the steward; steward routes only, since it names users."""
    closed = repo.company_closed(
        conn, security_id, origin=origin, limit=closed_limit, offset=closed_offset
    )
    every_open = repo.company_open(conn, security_id)
    return CompanyFlags(
        origin=origin,
        open=[r for r in every_open if r["origin"] == origin],
        closed=closed,
        closed_total=repo.company_closed_count(conn, security_id, origin=origin),
        reopened_as=repo.reopened_as(conn, [r["id"] for r in closed]),
        all_open=every_open,
    )


def reopen_refusal(row: dict, company: CompanyFlags) -> str | None:
    """Why the steward cannot reopen ``row``, as ``reopen``'s refusal kind, or None when it can, read from the lists
    already fetched."""
    if row["closed_at"] is None:
        return "not_closed"
    if row["outcome"] == "withdrawn":
        return "withdrawn_by_user"
    if row["id"] in company.reopened_as:
        return "already_reopened"

    value = (row["user_id"], row["value_type"], row["value_ref"])

    def blocks(o: dict) -> bool:
        if (o["user_id"], o["value_type"], o["value_ref"]) != value:
            return False
        if row.get("origin") == "audit":
            # an audit finding is about one fact: only an open finding on the same fact blocks it, as in ``reopen``
            return o.get("origin") == "audit" and o.get("seen_fact_id") == row.get("seen_fact_id")
        return True  # a user's flag: any open row on the value, whatever its origin, as ``reopen``'s ``any_open``

    if any(blocks(o) for o in company.all_open):
        return _newer_open_kind(row)
    return None


def open_by_company(
    conn: psycopg.Connection, security_ids: Iterable[UUID] | None = None
) -> dict[UUID, OpenByOrigin]:
    """``{security_id: OpenByOrigin}`` for every company with an open flag (or only the given ones), in one statement.
    A company with none is absent."""
    if security_ids is not None:
        security_ids = list(security_ids)
        if not security_ids:
            return {}
    parts: dict[UUID, dict[str, OpenFlags]] = {}
    for r in repo.open_counts(conn, security_ids):
        parts.setdefault(r["security_id"], {})[r["origin"]] = OpenFlags(
            count=int(r["n"]),
            shares=int(r["shares"]),
            cash_burn=int(r["cash_burn"]),
            oldest_opened_at=r["oldest"],
            oldest_shares=r.get("oldest_shares"),
            oldest_cash_burn=r.get("oldest_cash_burn"),
            oldest_not_cash=r.get("oldest_not_cash"),
        )
    return {sid: OpenByOrigin(**by) for sid, by in parts.items()}


def is_replaced(seen_fact_id: UUID | None, shown_fact_id: UUID | None) -> bool:
    """Whether a share-count finding is on a value since replaced: only when another fact is shown now. A finding that
    saw no fact, or a company that now shows no value, stays current."""
    return seen_fact_id is not None and shown_fact_id is not None and seen_fact_id != shown_fact_id


def _open_flags_of(rows: list[dict]) -> OpenFlags | None:
    """The ``OpenFlags`` counts of some open rows, None for none."""
    if not rows:
        return None

    def oldest(keep: Callable[[dict], bool]) -> datetime | None:
        return min((r["opened_at"] for r in rows if keep(r)), default=None)

    return OpenFlags(
        count=len(rows),
        shares=sum(1 for r in rows if r["value_type"] == "shares_outstanding"),
        cash_burn=sum(1 for r in rows if r["value_type"] == "cash_burn"),
        oldest_opened_at=min(r["opened_at"] for r in rows),
        oldest_shares=oldest(lambda r: r["value_type"] == "shares_outstanding"),
        oldest_cash_burn=oldest(lambda r: r["value_type"] == "cash_burn"),
        oldest_not_cash=oldest(lambda r: r["value_type"] != "cash_burn"),
    )


def audit_findings_by_company(
    conn: psycopg.Connection, security_ids: Iterable[UUID] | None = None
) -> dict[UUID, AuditFindings]:
    """``{security_id: AuditFindings}`` for every company with an open audit finding, or only the given ones. Replaced
    is judged through the as-of read, never raw rows, so an undo that brings the old fact back makes its finding
    current again. A fixed number of statements. Read-only."""
    if security_ids is not None:
        security_ids = list(security_ids)
        if not security_ids:
            return {}
    rows = repo.open_audit_rows(conn, security_ids)
    if not rows:
        return {}
    on_shares = [
        r
        for r in rows
        if r["value_type"] == "shares_outstanding" and r.get("seen_fact_id") is not None
    ]
    states = state.read_states(conn, [r["security_id"] for r in on_shares], "shares_outstanding")
    shown_id = {sid: seen_of(st)[0] for sid, st in states.items()}
    replaced = {
        r["id"] for r in on_shares if is_replaced(r["seen_fact_id"], shown_id.get(r["security_id"]))
    }
    seen = (
        pv_repo.facts_by_id(
            conn,
            "shares_outstanding",
            [r["seen_fact_id"] for r in on_shares if r["id"] in replaced],
        )
        if replaced
        else {}
    )
    by_company: dict[UUID, list[dict]] = {}
    for r in rows:
        by_company.setdefault(r["security_id"], []).append(r)
    out: dict[UUID, AuditFindings] = {}
    for sid, mine in by_company.items():
        st = states.get(sid)
        out[sid] = AuditFindings(
            current=_open_flags_of([r for r in mine if r["id"] not in replaced]),
            superseded=tuple(
                SupersededFinding(
                    id=r["id"],
                    security_id=sid,
                    opened_at=r["opened_at"],
                    seen_fact_id=r["seen_fact_id"],
                    seen=seen.get(r["seen_fact_id"]),
                    shown=st.value if st is not None else None,
                )
                for r in mine
                if r["id"] in replaced
            ),
        )
    return out


__all__ = [
    "AuditFindings",
    "CLOSED_SHOWN",
    "FLAG_LOCK_NAMESPACE",
    "CompanyFlags",
    "FlagAllowanceSpent",
    "FlagConflict",
    "FlagError",
    "FlagInvalid",
    "FlagNotFound",
    "FlagPage",
    "OpenByOrigin",
    "OpenFlags",
    "Origin",
    "RaisedFlag",
    "SupersededFinding",
    "audit_findings_by_company",
    "is_replaced",
    "close",
    "for_company",
    "lock_key",
    "lock_audit_value",
    "lock_value",
    "mine",
    "open_by_company",
    "raise_audit_finding",
    "raise_flag",
    "reopen",
    "reopen_refusal",
    "seen_of",
    "seen_word",
    "steward_close",
    "withdraw",
]

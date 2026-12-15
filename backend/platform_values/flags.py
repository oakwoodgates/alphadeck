"""A USER'S FLAG on a platform value (V2 W5b), or an AUDIT FINDING (0228; ``docs/VALUE_FLAGS.md``).

A plain user who thinks a company's share count or cash/burn is wrong, or missing, tells the steward. A flag never
changes a value; only its user and the steward ever see it. The share-count audit (``platform_values.audit``,
``--apply``) files its findings in the same table under the steward who ran it, with ``origin='audit'``: a finding
is not a user's flag, and no user reads it. Every row is written here, through ``repositories.value_flag_repo``
(the one place that queries the table).

- ``raise_flag``: the caller has already checked the company is on one of the user's own cards. Then, in the
  caller's ONE transaction: the per-user-and-value lock (``lock_value``, an advisory TRANSACTION lock, so two
  simultaneous requests run one after the other); the duplicate check (an open flag by this user on this value:
  ``FlagConflict``, before any charge); the allowance charge (the ``charge`` callable, which takes a unit inside the
  same transaction: ``FlagAllowanceSpent`` when none is left); the state read (``platform_values.state``: the
  server records what was current: the applied fact's id, the candidate awaiting the steward, or neither for "no
  value yet"; an applied value with a newer candidate pending is the applied value); the insert. Nothing commits
  here: the route commits the unit and the row together, so they cannot diverge, and a refusal rolls both back.
  The partial unique index still guards the row (a ``UniqueViolation`` becomes the same ``FlagConflict``).
- ``raise_audit_finding``: the audit's raise, under the steward's id: the company-and-value lock
  (``lock_audit_value``, no user, so two stewards raise one after the other), the state read and insert of
  ``raise_flag``, with ``origin='audit'`` and no allowance. Its duplicate check is per fact (0241: one open finding
  per steward, value and ``seen_fact_id``), so a finding on a fact since replaced never blocks one on the fact shown.
- ``withdraw``: the user's own OPEN flag only; another user's id is ``FlagNotFound`` exactly like an unknown id.
  Never refunds the allowance.
- ``mine``: the user's own flags (the user id in SQL), open first then the newest closed, one page.
- The steward's side (W5c's routes): ``steward_close`` (the route's entry: it takes the COMPANY WRITE LOCK, the
  one every steward decision takes, then runs ``close`` and commits, so an undo of the linked decision cannot land
  between the check and the close), ``close`` (``fixed`` names a standing approve or correct of the SAME company
  and value type made for this flag: recorded at or after the original flag (the root of its ``reopens`` chain) was
  opened, and not the decision of the value the
  flag saw (``seen_fact_id``), checked in this transaction; else ``wrong_decision``, and the honest close is
  ``kept``, which needs a note that is not blank after trimming; an audit finding's close, either outcome, needs a
  note of at least ``DECISION_NOTE_MIN`` characters), ``reopen``
  (a NEW open row copying the original's user, company, value and what it saw, stamped with the steward who
  reopened it; never an open, already reopened or user-withdrawn flag, nor over the user's newer open flag),
  ``reopen_refusal`` (why a listed flag cannot be reopened), ``for_company`` and ``open_by_company``.
- ``audit_findings_by_company``: the open audit findings split into those on the share count shown today and those
  SUPERSEDED (on a value since replaced, read through the as-of read). Read-side only: a superseded finding stays
  open, the steward's queue lists it in its own quiet group outside the owed count, and nothing closes it.

A ``fixed`` close whose decision is undone LATER is never rewritten (0202's closed-once trigger refuses it): the
link stays, the company read marks the decision undone, and the flag can be reopened.

Not on the call path: nothing under ``calls/`` or ``signals/`` imports this module.
"""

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

# The advisory-lock namespace of a flag (the two-int form's first key): "ADF" (Alpha Deck Flag). The company write
# lock is 0x414443 and the fact gate / run lock 0x41444B (db/write_lock.py, pipeline/run_lock.py).
FLAG_LOCK_NAMESPACE = 0x414446
# How many closed flags the steward's company read shows by default (newest first; paged).
CLOSED_SHOWN = 20

Outcome = Literal["fixed", "kept"]
Origin = Literal["user", "audit"]
Seen = Literal["value", "withheld", "awaiting", "none"]


class FlagError(Exception):
    """A refused flag action. ``kind`` names the refusal (``app.errors.VALUE_FLAG_SENTENCES``)."""

    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(detail or kind)
        self.kind = kind


class FlagNotFound(FlagError):
    """No such flag (or, for a user, not theirs): 404."""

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
    """A new flag (the stored row) and the state it was raised against (for the steward's message)."""

    flag: dict
    state: DerivedState


@dataclass(frozen=True)
class FlagPage:
    items: list[dict]
    total: int


@dataclass(frozen=True)
class CompanyFlags:
    """A company's flags of one origin for the steward: every open one (oldest first) and one page of closed ones
    (newest first), each with the raiser's email (decision B4 (a)). ``all_open`` is every open flag of the company,
    whatever its origin (what ``reopen`` checks)."""

    origin: Origin
    open: list[dict]
    closed: list[dict]
    closed_total: int
    # {closed flag id: the id of the row that reopened it}, for the closed flags on this page
    reopened_as: dict[UUID, UUID] = field(default_factory=dict)
    all_open: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class OpenFlags:
    """A company's open flags in the steward's queue: how many, per value, and since when (in all, and per value:
    None when that value has none)."""

    count: int
    shares: int
    cash_burn: int
    oldest_opened_at: datetime
    oldest_shares: datetime | None = None
    oldest_cash_burn: datetime | None = None
    # over every value but cash and burn: the share count and any other value type (a ``catalyst`` row, which
    # migration 0202 admits and no route raises today), so such a flag still lists somewhere
    oldest_not_cash: datetime | None = None

    @property
    def not_cash(self) -> int:
        """Open flags on any value but cash and burn."""
        return self.count - self.cash_burn


@dataclass(frozen=True)
class OpenByOrigin:
    """A company's open flags split by origin: ``user`` the users' flags, ``audit`` the audit's findings (None = none
    of that origin)."""

    user: OpenFlags | None = None
    audit: OpenFlags | None = None

    @property
    def shares(self) -> int:
        """Open share-count rows of either origin."""
        return sum(o.shares for o in (self.user, self.audit) if o is not None)


@dataclass(frozen=True)
class SupersededFinding:
    """An open share-count AUDIT FINDING on a value since replaced: the fact it was about (``seen_fact_id``) is not
    the fact the as-of read shows today (``shown``: the value ``state.read_states`` picks, exactly the fact a finding
    raised now would record). Only when another fact is shown (``is_replaced``): with no value shown it stays current. Read-side only: the row stays open in the table, the
    steward can still close it, and nothing closes or deletes it. ``seen``: the stored version it was about (with
    ``set_aside``), None if the row cannot be read."""

    id: UUID
    security_id: UUID
    opened_at: datetime
    seen_fact_id: UUID
    seen: Mapping[str, Any] | None = None
    shown: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class AuditFindings:
    """A company's open audit findings split by the value they are about: ``current`` (None = none) counts every one
    still about the value shown today (and every finding on another value type, or one that saw no fact: nothing
    replaces those), ``superseded`` the share-count findings on a value since replaced, oldest first.
    """

    current: OpenFlags | None = None
    superseded: tuple[SupersededFinding, ...] = ()


def lock_key(user_id: UUID, security_id: UUID, value_type: str) -> int:
    """The second advisory key for (user, company, value): a stable signed int4 from a hash of the three. Two
    different flags sharing a key would only wait for each other, never interfere."""
    digest = hashlib.sha256(f"{user_id}:{security_id}:{value_type}".encode()).digest()
    return int.from_bytes(digest[:4], "big", signed=True)


def lock_value(conn: psycopg.Connection, user_id: UUID, security_id: UUID, value_type: str) -> None:
    """Take the per-user-and-value advisory TRANSACTION lock (released by the commit or the rollback). A second
    request for the same user and value waits here (bounded by the connection's lock timeout) until the first one
    has committed, then sees its row."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (FLAG_LOCK_NAMESPACE, lock_key(user_id, security_id, value_type)),
        )


def lock_audit_value(conn: psycopg.Connection, security_id: UUID, value_type: str) -> None:
    """Take the AUDIT raise lock on one company's value, whoever raises (an advisory TRANSACTION lock keyed on the
    company and the value, no user): two stewards raising audit findings on the same value at once run one after
    the other, so the second sees the first's committed finding (``audit.raise_targets`` reads what blocks a finding
    again under it). A user's flag keeps its own per-user lock (``lock_value``)."""
    digest = hashlib.sha256(f"audit:{security_id}:{value_type}".encode()).digest()
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (FLAG_LOCK_NAMESPACE, int.from_bytes(digest[:4], "big", signed=True)),
        )


def seen_of(st: DerivedState) -> tuple[UUID | None, UUID | None]:
    """What a flag records as current: ``(seen_fact_id, seen_candidate_id)``. An applied value (from the filing or
    verified) is the value, even with a newer candidate pending; a value awaiting the steward is its candidate; no
    value yet is neither."""
    if st.state in (ValueState.FROM_FILING, ValueState.VERIFIED) and st.value is not None:
        return st.value.get("id"), None
    if st.state is ValueState.AWAITING_STEWARD and st.awaiting is not None:
        return None, st.awaiting.get("id")
    return None, None


def seen_word(row: dict) -> Seen:
    """``value`` / ``withheld`` / ``awaiting`` / ``none``: what was current when the flag was raised. ``withheld``
    (0233): a share count was picked (``seen_fact_id`` names it) but the steward had withheld it from users on the
    Stale companies tab, so the user saw no count."""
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
    """Raise one USER'S flag (see the module docstring for the order). The caller checked the own-card rule first
    and commits on success; on any exception the caller rolls back (the unit and the row go together). ``charge``
    takes one allowance unit in this transaction and answers whether it could."""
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
    """Raise one AUDIT FINDING (``origin='audit'``) under the steward who runs the audit: the company-and-value
    lock (``lock_audit_value``), then the state read and insert of a user's flag, no allowance and no Slack message. Its duplicate check is per FACT (0241):
    ``FlagConflict('already_open')`` only when this steward already has an open finding on the fact shown now; an
    open finding of theirs on a fact since replaced stays open beside the new one. No commit
    (``platform_values.audit.apply_flags`` commits each one)."""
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
        # one open finding per fact (0241): refused only when one of this steward's open findings is on the fact
        # shown now (or, with no fact shown, on none); one on a fact since replaced does not stand in the way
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
                # the count named above was withheld from users (the Stale companies tab): the user saw none
                seen_withheld=seen_fact_id is not None and st.withheld,
            )
    except (
        pg_errors.UniqueViolation
    ) as exc:  # defensive: the lock makes this unreachable for one value
        raise FlagConflict("already_open") from exc
    return RaisedFlag(flag=row, state=st)


def withdraw(conn: psycopg.Connection, flag_id: UUID, *, user_id: UUID) -> dict:
    """Withdraw the user's own open flag and return it (with its company's ticker and name). ``FlagNotFound`` for
    an id that is not theirs or does not exist (one answer for both); ``FlagConflict('already_closed')`` for their
    closed one. Never refunds. No commit."""
    if repo.withdraw(conn, flag_id, user_id) is not None:
        row = repo.for_user(conn, flag_id, user_id)
        assert row is not None  # withdrawn above, in this transaction
        return row
    if repo.for_user(conn, flag_id, user_id) is None:
        raise FlagNotFound()
    raise FlagConflict("already_closed")


def mine(conn: psycopg.Connection, user_id: UUID, *, limit: int, offset: int) -> FlagPage:
    """The user's own flags (open first, then the newest closed), one page, and how many there are."""
    return FlagPage(
        items=repo.mine(conn, user_id, limit=limit, offset=offset),
        total=repo.count_mine(conn, user_id),
    )


# --- the steward's side (W5c's routes) ------------------------------------------------------------------------------


def _check_fixing_decision(conn: psycopg.Connection, flag: dict, decision_id: UUID) -> None:
    """The decision behind a ``fixed`` close: a STANDING approve or correct (no undo names it) of the flag's own
    company and value type, in the data tenant, MADE FOR THIS FLAG: recorded at or after the ORIGINAL flag was opened
    (the root of its ``reopens`` chain: a reopen is the same report, so the fix it was first closed with still
    counts), and not the decision whose fact the flag saw (``seen_fact_id``: the value the reporter saw cannot be its
    own fix). Otherwise ``wrong_decision``; the honest close is ``kept``."""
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
    """The steward closes an open flag as ``fixed`` (naming the decision that fixed it) or ``kept`` (with a note:
    on a user's flag the user reads it; on an audit finding it is for the record, and the next audit lists it). An
    audit finding's close, ``kept`` or ``fixed``, needs a note of at least ``DECISION_NOTE_MIN`` characters (the
    filing, its deciding sentence, the second source): ``finding_blank_note``. A user's flag needs a note only when
    ``kept``, of any length (``blank_note``). The note is the close's ``outcome_note``; the finding's own keyed note,
    which ``audit.kept_match`` reads, is never touched. The flag row is locked first, then the decision checked, in
    this transaction. No commit.
    """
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
    """The steward's close, as the route runs it: on a connection with NO open transaction, read the flag's
    company, take that company's WRITE LOCK (``db.write_lock``, the lock every steward decision and undo takes,
    waiting up to ``wait_s``), then in ONE transaction lock the flag row, check it (and, for ``fixed``, that the
    decision still stands), close it and commit; release the lock after the commit. An undo of the linked decision
    therefore runs wholly before (the close is refused: ``wrong_decision``) or wholly after (the close stands; the
    read then marks the decision undone). ``CompanyLockBusy`` when the wait runs out, with nothing written. On any
    failure the transaction is rolled back."""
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
    """The inverse of the steward's close (decision B3 (a)): a NEW open flag naming the closed one. Its user,
    company, value, origin, what it saw and its note are COPIED from the original; nothing comes from the caller but
    ``reopened_by``, the steward's email (0211). Refuses an open flag, one already reopened, one its USER withdrew,
    and a value the user has since flagged again (for an audit finding: an open finding of the same steward on the
    same fact, 0241). No Slack message, no allowance. No commit."""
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
        # a finding is about one fact (0241): refused only by an open finding of the same steward on the SAME fact,
        # so closing a finding on a value since replaced keeps its inverse while a finding on the new value is open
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
    """The refusal kind of a reopen over a newer open flag on the same value: a finding's or a user's."""
    return "newer_finding_open" if row.get("origin") == "audit" else "user_has_open_flag"


def for_company(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    origin: Origin = "user",
    closed_limit: int = CLOSED_SHOWN,
    closed_offset: int = 0,
) -> CompanyFlags:
    """A company's flags of ``origin`` for the steward's company page (steward routes only: it names users)."""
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
    """Why the steward cannot reopen ``row`` (one of ``company``'s listed flags), as ``reopen``'s refusal kind
    (``not_closed``, ``withdrawn_by_user``, ``already_reopened``, ``user_has_open_flag`` / ``newer_finding_open``),
    or None when it can. Read from the lists already fetched: every open flag of the company is in
    ``company.all_open``."""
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
            # an audit finding is about one fact (0241): only an open finding on the same fact blocks it, as
            # ``reopen``'s ``open_findings_of`` check
            return o.get("origin") == "audit" and o.get("seen_fact_id") == row.get("seen_fact_id")
        return True  # a user's flag: any open row on the value, whatever its origin, as ``reopen``'s ``any_open``

    if any(blocks(o) for o in company.all_open):
        return _newer_open_kind(row)
    return None


def open_by_company(
    conn: psycopg.Connection, security_ids: Iterable[UUID] | None = None
) -> dict[UUID, OpenByOrigin]:
    """``{security_id: OpenByOrigin}`` for every company with an open flag of either origin (or only the given
    ones), in ONE statement (the steward's queue and the coverage read). A company with none is absent.
    """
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
    """Is a share-count finding that saw ``seen_fact_id`` on a value since replaced, now that the as-of read shows
    ``shown_fact_id`` (``seen_of``'s fact; None = no value shown)? Only when ANOTHER fact is shown now: a finding that
    saw no fact, or one on a company that now shows no value (dismissed, nothing found), stays current and owed.
    """
    return seen_fact_id is not None and shown_fact_id is not None and seen_fact_id != shown_fact_id


def _open_flags_of(rows: list[dict]) -> OpenFlags | None:
    """The ``OpenFlags`` counts of some open rows (``value_type``, ``opened_at``), None for none."""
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
    """``{security_id: AuditFindings}`` for every company with an open audit finding (or only the given ones): each
    split into the findings on the value shown today and those on a value since replaced (``SupersededFinding``).

    "Replaced" is read through the as-of read, never by comparing raw rows: a share-count finding is superseded when
    its ``seen_fact_id`` is not the fact ``state.read_states`` picks today (what ``seen_of`` records for a finding
    raised now) and some fact IS picked (``is_replaced``: no value shown keeps it current). An undo that sets the newer version aside brings the old fact back as the one shown, and the finding
    is current again. A company with none is absent. A fixed number of statements whatever the number of findings:
    the open rows, then (only when a share-count finding saw a fact) the states of those companies and the versions
    the superseded ones saw. Read-only."""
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

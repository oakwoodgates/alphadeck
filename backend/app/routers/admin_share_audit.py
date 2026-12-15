"""The steward's SHARE-COUNT AUDIT routes (``docs/VALUE_FLAGS.md``, "Audit findings"; Admin > Facts & flags > Audit
findings): what the scheduled audit found, read from its stored run, and the one button that raises it as findings.

- ``GET  /admin/share-audit`` — when the audit last ran and its counts in plain words, and three lists from the
  stored run (``platform_values.audit_artifact``): the values that MAY SHOW A WRONG NUMBER and have no open audit
  finding on the value shown now (owed: the queue's ``section_counts.audit_must_see`` counts them), the values that
  NEED A READER and the values that COULD NOT BE CHECKED (listed, never owed);
- ``POST /admin/share-audit/raise`` — "Raise as findings": one audit finding per listed must-see value, under the
  SIGNED-IN steward, from the stored rows (the multi-minute audit never runs in a request).

The audit runs in the cron sidecar (``python -m pipeline.share_audit``, the step ``share_audit``), never here. The
stored run is PLATFORM DATA only (a company's id, ticker and name, the value shown, who set it as a kind, the
reasons and the evidence): no user, no email, no workspace data. Steward only (mounted with ``require_super_admin`` in
``app/main.py``); it acts on the DATA tenant, never on the caller's workspace.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timezone
from typing import Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth import CurrentUser, require_super_admin
from app.deps import get_conn
from app.errors import SHARE_AUDIT_NO_RUN, SHARE_AUDIT_REFUSED, fail
from domain.market_time import market_tz
from platform_values import audit as au
from platform_values import audit_artifact as artifact

router = APIRouter(prefix="/admin/share-audit", tags=["admin"])


class ShareAuditCountsOut(BaseModel):
    """The stored run's counts: ``audited`` every share count shown that it checked; of the loud ones, ``must_see``
    (the number shown may be wrong), ``needs_reader`` (no machine evidence can confirm or contradict it) and ``quiet``
    (nothing that may mean a wrong number); ``unaudited`` could not be checked (a filing or companyfacts not in the
    cache, no CIK); ``kept`` kept by the steward after an earlier finding (not raised again unless something
    changed)."""

    audited: int = 0
    loud: int = 0
    must_see: int = 0
    needs_reader: int = 0
    quiet: int = 0
    unaudited: int = 0
    kept: int = 0


class ShareAuditRowOut(BaseModel):
    """One value of the stored run: the company, the share count shown when the audit read it (``value_text``,
    with its ADS ratio when it has one) and its date (``as_of``), who set it as a kind (``set_by``: ``machine``,
    ``steward`` or ``carried``). ``reason`` why the number may be wrong, in plain words (must-see rows);
    ``evidence`` the audit's findings (check: detail); ``needs_reader`` which of the reasons a person must read the
    filing applies; ``unaudited`` why it could not be checked. On a must-see row: ``changed`` the value shown is no
    longer the one the audit read (not owed, not raised: the next run judges the new value) and ``user_flag`` a
    user's flag is open on its share count (a finding is never raised over it)."""

    security_id: UUID
    ticker: str | None = None
    name: str | None = None
    value_text: str | None = None
    as_of: date | None = None
    set_by: str | None = None
    reason: str | None = None
    evidence: str | None = None
    needs_reader: list[str] = Field(default_factory=list)
    unaudited: list[str] = Field(default_factory=list)
    changed: bool = False
    user_flag: bool = False


class ShareAuditOut(BaseModel):
    """What the scheduled share-count audit found (``state``: ``ok``, ``missing`` no stored run, ``unreadable`` a
    stored run that cannot be read). ``ran_at`` when it last ran, ``market_day`` the market date it audited,
    ``code_sha`` the code it ran (None = unknown); ``stale`` it has not run in 3 days (or never); ``summary`` the
    header line in plain words. ``must_see``: the stored must-see values with no open audit finding on the value
    shown now, the owed ones first (``must_see_total`` counts them: a value whose number changed since the audit is
    listed, marked ``changed``, and not owed; ``must_see_changed`` counts those); ``must_see_with_finding`` the stored
    must-see values that already have an open finding (they wait in the Audit findings queue). ``needs_reader`` and
    ``unaudited``: listed, never owed."""

    state: Literal["ok", "missing", "unreadable"]
    ran_at: datetime | None = None
    market_day: date | None = None
    code_sha: str | None = None
    stale: bool = True
    summary: str
    counts: ShareAuditCountsOut | None = None
    must_see: list[ShareAuditRowOut] = Field(default_factory=list)
    must_see_total: int = 0
    must_see_changed: int = 0
    must_see_with_finding: int = 0
    needs_reader: list[ShareAuditRowOut] = Field(default_factory=list)
    unaudited: list[ShareAuditRowOut] = Field(default_factory=list)


class ShareAuditRaiseOut(BaseModel):
    """What "Raise as findings" did: ``raised`` findings opened under your account; skipped, each with why:
    ``skipped_user_flag`` a user's flag is open on the share count, ``skipped_finding`` an audit finding is already
    open on the value shown, ``skipped_changed`` the value changed since the audit read it; ``stopped`` the nightly
    window opened or a pass started part way (the findings already raised stand), else None. ``summary`` says it in
    plain words."""

    raised: int = 0
    skipped_user_flag: int = 0
    skipped_finding: int = 0
    skipped_changed: int = 0
    stopped: str | None = None
    summary: str


def _when(at: datetime) -> str:
    local = at.astimezone(market_tz())
    return f"{local:%Y-%m-%d %H:%M} {local.tzname() or ''}".rstrip()


def _n(n: int, one: str, many: str) -> str:
    return f"{n:,} {one if n == 1 else many}"


def _counts_words(c: ShareAuditCountsOut) -> str:
    return (
        f"{_n(c.audited, 'share count', 'share counts')} checked; {c.must_see:,} may show a wrong number, "
        f"{c.needs_reader:,} {'needs' if c.needs_reader == 1 else 'need'} a reader, {c.quiet:,} quiet, "
        f"{c.unaudited:,} could not be checked, {c.kept:,} kept after an audit"
    )


def summary(stored: artifact.Stored, counts: ShareAuditCountsOut | None, now: datetime) -> str:
    """The card's header line: when the audit last ran and its counts, or plainly that it has not run."""
    if stored.state == artifact.MISSING:
        return "The share-count audit has not run yet: no stored run was found."
    at = stored.ran_at
    if stored.state == artifact.UNREADABLE or at is None or counts is None:
        return (
            "The share-count audit's stored run cannot be read, so when it last ran is not known."
        )
    if stored.stale(now):
        return f"The share-count audit has not run since {_when(at)}. That run: {_counts_words(counts)}."
    return f"The share-count audit last ran {_when(at)}: {_counts_words(counts)}."


def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _strs(v: Any) -> list[str]:
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _day(v: Any) -> date | None:
    try:
        return date.fromisoformat(v) if isinstance(v, str) else None
    except ValueError:
        return None


def _row(
    r: Mapping[str, Any], *, changed: bool = False, user_flag: bool = False
) -> ShareAuditRowOut | None:
    try:
        sid = UUID(str(r.get("security_id")))
    except ValueError:
        return None

    def text(k: str) -> str | None:
        v = r.get(k)
        return v if isinstance(v, str) else None

    return ShareAuditRowOut(
        security_id=sid,
        ticker=text("ticker"),
        name=text("name"),
        value_text=text("value_text"),
        as_of=_day(r.get("as_of")),
        set_by=text("set_by"),
        reason=text("reason"),
        evidence=text("evidence"),
        needs_reader=_strs(r.get("needs_reader")),
        unaudited=_strs(r.get("unaudited")),
        changed=changed,
        user_flag=user_flag,
    )


def _rows(raw: list[dict[str, Any]]) -> list[ShareAuditRowOut]:
    return [x for x in (_row(r) for r in raw) if x is not None]


@router.get("", response_model=ShareAuditOut)
def get_share_audit(conn: psycopg.Connection = Depends(get_conn)) -> ShareAuditOut:
    """WHAT THE SHARE-COUNT AUDIT FOUND, from its stored run (the cron step ``share_audit`` writes it each night
    after the pass; nothing here runs the audit). ``summary``: when it last ran and its counts in plain words, or
    plainly that it has not run (none stored, unreadable, or older than 3 days: ``stale``). ``must_see``: the values
    whose shown number may be wrong and that have no open audit finding on the value shown now, the owed ones first
    (``must_see_total``), each with its company, the value and date the audit read, the reason and the evidence; a
    value whose number changed since the audit read it is listed with ``changed`` and is not owed. A must-see value
    leaves the list at once when a finding is raised on it, and by itself on the next run when its evidence no
    longer holds. ``needs_reader`` and ``unaudited``: the values a person must read and those the audit could not
    check, each with its reasons; listed, never owed. Platform data only. Read-only."""
    try:
        stored = artifact.read()
        now = datetime.now(timezone.utc)
        if stored.state != artifact.OK:
            return ShareAuditOut(state=stored.state, summary=summary(stored, None, now))
        c = stored.doc.get("counts") or {}
        counts = ShareAuditCountsOut(
            **{k: _int(c.get(k)) for k in ShareAuditCountsOut.model_fields}
        )
        stored_must = stored.rows("must_see")
        open_rows = artifact.open_must_see(conn, stored_must)
        must = [
            x
            for x in (
                _row(o.row, changed=o.changed, user_flag=o.user_flag)
                for o in sorted(open_rows, key=lambda o: o.changed)
            )
            if x is not None
        ]
        changed = sum(1 for o in open_rows if o.changed)
        return ShareAuditOut(
            state=artifact.OK,
            ran_at=stored.ran_at,
            market_day=artifact.as_of_day(stored),
            code_sha=(
                stored.doc.get("code_sha") if isinstance(stored.doc.get("code_sha"), str) else None
            ),
            stale=stored.stale(now),
            summary=summary(stored, counts, now),
            counts=counts,
            must_see=must,
            must_see_total=len(open_rows) - changed,
            must_see_changed=changed,
            must_see_with_finding=len(stored_must) - len(open_rows),
            needs_reader=_rows(stored.rows("needs_reader")),
            unaudited=_rows(stored.rows("unaudited")),
        )
    finally:
        conn.rollback()


def _raise_words(res: au.ApplyResult, stopped: str | None) -> tuple[int, int, str]:
    users = sum(1 for _label, why in res.skipped_open if why == au.SKIP_USER_FLAG)
    found = len(res.skipped_open) - users
    parts = [f"Raised {_n(len(res.raised), 'audit finding', 'audit findings')} under your account."]
    skipped = []
    if users:
        skipped.append(f"{users:,} with a user's flag open on the share count")
    if found:
        skipped.append(f"{found:,} with an audit finding already open on the value shown")
    if res.skipped_changed:
        skipped.append(f"{len(res.skipped_changed):,} whose value changed since the audit read it")
    if skipped:
        parts.append("Skipped " + "; ".join(skipped) + ".")
    if stopped is not None:
        parts.append(f"Stopped part way: {stopped}. The findings already raised stand.")
    return users, found, " ".join(parts)


@router.post("/raise", response_model=ShareAuditRaiseOut)
def raise_findings(
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> ShareAuditRaiseOut:
    """RAISE AS FINDINGS: one share-count audit finding (``origin='audit'``) per value of the ``must_see`` list,
    under YOUR account (never another's, never a system account), from the stored run's rows: the audit is not run
    again. Each finding's note is the stored one (``Audit: [key ...]`` and the findings), and each is recorded
    against the value shown now. A value is skipped, and counted with why, when a user's flag is open on its share
    count, when an audit finding is already open on the value shown, or when the value changed since the audit read
    it. One commit per finding, no allowance charged and no Slack message; it changes no value (a finding is a
    recommendation: you decide on the company page). A second click raises nothing. **409** inside the nightly
    window or while a pass holds the call-of-record lock (nothing raised), or with no stored run to raise from.
    """
    from pipeline.verify_values import _stop_reason

    conn.rollback()
    stop = _stop_reason(conn)
    conn.rollback()
    if stop is not None:
        raise fail(409, SHARE_AUDIT_REFUSED, RuntimeError(stop), user=user)
    stored = artifact.read()
    if stored.state != artifact.OK:
        raise fail(409, SHARE_AUDIT_NO_RUN, RuntimeError(f"stored run: {stored.state}"), user=user)
    try:
        targets = artifact.targets(artifact.open_must_see(conn, stored.rows("must_see")))
    finally:
        conn.rollback()

    def should_stop() -> str | None:
        return _stop_reason(conn)

    res, stopped = au.raise_targets(conn, targets, steward_user_id=user.id, should_stop=should_stop)
    users, found, words = _raise_words(res, stopped)
    return ShareAuditRaiseOut(
        raised=len(res.raised),
        skipped_user_flag=users,
        skipped_finding=found,
        skipped_changed=len(res.skipped_changed),
        stopped=stopped,
        summary=words,
    )

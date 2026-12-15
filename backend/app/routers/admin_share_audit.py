"""The steward's SHARE-COUNT AUDIT routes (``docs/VALUE_FLAGS.md``, "Audit findings"; Admin > Facts & flags > Audit
findings): what the scheduled audit found, read from its stored run, and the one button that raises it as findings.

- ``GET  /admin/share-audit`` — when the audit last ran and its counts in plain words, and the values that MAY SHOW A
  WRONG NUMBER with no open audit finding on the value shown now (``platform_values.audit_artifact.open_must_see``):
  the owed ones first (the queue's ``section_counts.audit_must_see`` counts them), then those listed but not owed
  (changed since the audit, kept since, a user's flag open, on no card or only in a Discovered pen). Capped at
  ``MUST_SEE_MAX`` rows (``must_see_more`` counts the rest). The values that NEED A READER and those that COULD NOT
  BE CHECKED are counted here, never owed;
- ``GET  /admin/share-audit/rows?list=needs_reader|unaudited`` — one of those two lists, paged (``offset`` /
  ``limit``), asked for when its fold opens;
- ``POST /admin/share-audit/raise`` — "Raise as findings": one audit finding per raisable must-see value, under the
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
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from app.auth import CurrentUser, require_super_admin
from app.deps import get_conn
from app.errors import (
    SHARE_AUDIT_NO_RUN,
    SHARE_AUDIT_OLD_CODE,
    SHARE_AUDIT_REFUSED,
    SHARE_AUDIT_STALE,
    fail,
)
from domain.market_time import market_tz
from domain.settings import get_settings
from platform_values import audit as au
from platform_values import audit_artifact as artifact

router = APIRouter(prefix="/admin/share-audit", tags=["admin"])

MUST_SEE_MAX = 200  # the most must-see rows one answer carries (``must_see_more`` counts the rest)
ROWS_LIMIT_DEFAULT = 50
ROWS_LIMIT_MAX = 200
ROWS_OFFSET_MAX = 100_000

CardState = Literal["on_card", "pen_only", "no_card"]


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
    filing applies; ``unaudited`` why it could not be checked. On a must-see row, why it is listed but not owed:
    ``changed`` the value shown is no longer the one the audit read (the next run judges the new value); ``kept`` a
    finding on that value was closed kept since, with the same key; ``user_flag`` a user's flag is open on its share
    count (owed under User flags; no finding is raised over it); ``card`` where the company sits (``on_card``,
    ``pen_only`` only in a Discovered pen, ``no_card``; only ``on_card`` is owed). ``owed`` none of those.
    """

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
    kept: bool = False
    user_flag: bool = False
    card: CardState = "on_card"
    owed: bool = False


class ShareAuditOut(BaseModel):
    """What the scheduled share-count audit found (``state``: ``ok``, ``missing`` no stored run, ``unreadable`` a
    stored run that cannot be read). ``ran_at`` when it last ran, ``market_day`` the market date it audited,
    ``code_sha`` the code it ran (None = unknown); ``stale`` it has not run in 4 days (or never); ``code_differs``
    this server runs other code than the run's; ``summary`` the header line in plain words. ``must_see``: the stored
    must-see values with no open audit finding on the value shown now, the owed ones first, then the other
    on-card ones, then those on no card (at most ``MUST_SEE_MAX``; ``must_see_more`` counts the rest).
    ``must_see_total`` the owed ones, ``must_see_listed`` every one listed, ``must_see_changed`` those changed since,
    ``must_see_with_finding`` the stored must-see values that already have an open finding (in the findings queue).
    ``raisable`` how many "Raise as findings" would raise; ``can_raise`` whether it may run now and, when not,
    ``raise_blocked`` why in plain words (a stale run, other code, nothing to raise). ``needs_reader_total`` and
    ``unaudited_total``: the two quiet lists' sizes (their rows: ``GET /admin/share-audit/rows``), never owed.
    """

    state: Literal["ok", "missing", "unreadable"]
    ran_at: datetime | None = None
    market_day: date | None = None
    code_sha: str | None = None
    stale: bool = True
    code_differs: bool = False
    summary: str
    counts: ShareAuditCountsOut | None = None
    must_see: list[ShareAuditRowOut] = Field(default_factory=list)
    must_see_total: int = 0
    must_see_listed: int = 0
    must_see_more: int = 0
    must_see_changed: int = 0
    must_see_with_finding: int = 0
    raisable: int = 0
    can_raise: bool = False
    raise_blocked: str | None = None
    needs_reader_total: int = 0
    unaudited_total: int = 0


class ShareAuditRowsOut(BaseModel):
    """One quiet list of the stored run, paged: ``list`` (``needs_reader`` or ``unaudited``), ``total`` its rows,
    ``rows`` those from ``offset``."""

    list: Literal["needs_reader", "unaudited"]
    total: int = 0
    offset: int = 0
    rows: list[ShareAuditRowOut] = Field(default_factory=list)


class ShareAuditRaiseOut(BaseModel):
    """What "Raise as findings" did: ``raised`` findings opened under your account (they are in the findings
    list); skipped, each with why: ``skipped_user_flag`` a user's flag is open on the share count,
    ``skipped_finding`` an audit finding is already open on the value shown, ``skipped_changed`` the value changed
    since the audit read it; ``not_on_card`` listed values never raised (on no card or only in a Discovered pen);
    ``stopped`` the nightly window opened or a pass started part way (the findings already raised stand), else
    None. ``summary`` says it in plain words."""

    raised: int = 0
    skipped_user_flag: int = 0
    skipped_finding: int = 0
    skipped_changed: int = 0
    not_on_card: int = 0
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


def _short(sha: str | None) -> str:
    return (sha or "unknown")[:12]


def summary(
    stored: artifact.Stored,
    counts: ShareAuditCountsOut | None,
    now: datetime,
    *,
    running_sha: str | None = None,
) -> str:
    """The card's header line: when the audit last ran and its counts, or plainly that it has not run; and when
    the run was made by other code than this server runs, that it was found by an earlier version.
    """
    if stored.state == artifact.MISSING:
        return "The share-count audit has not run yet: no stored run was found."
    at = stored.ran_at
    if stored.state == artifact.UNREADABLE or at is None or counts is None:
        return (
            "The share-count audit's stored run cannot be read, so when it last ran is not known."
        )
    if stored.stale(now):
        out = f"The share-count audit has not run since {_when(at)}. That run: {_counts_words(counts)}."
    else:
        out = f"The share-count audit last ran {_when(at)}: {_counts_words(counts)}."
    if artifact.code_differs(stored, running_sha):
        out += (
            f" Found by an earlier version of the audit (code {_short((stored.doc or {}).get('code_sha'))}; this "
            f"server runs {_short(running_sha)}): the next nightly run replaces it."
        )
    return out


def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def _strs(v: Any) -> list[str]:
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _day(v: Any) -> date | None:
    try:
        return date.fromisoformat(v) if isinstance(v, str) else None
    except ValueError:
        return None


def _row(r: Mapping[str, Any], o: artifact.OpenRow | None = None) -> ShareAuditRowOut | None:
    try:
        sid = UUID(str(r.get("security_id")))
    except ValueError:
        return None

    def text(k: str) -> str | None:
        v = r.get(k)
        return v if isinstance(v, str) else None

    marks: dict[str, Any] = (
        {
            "changed": o.changed,
            "kept": o.kept,
            "user_flag": o.user_flag,
            "card": o.card,
            "owed": o.owed,
        }
        if o is not None
        else {}
    )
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
        **marks,
    )


def _blocked(stored: artifact.Stored, now: datetime, running: str | None) -> tuple[str, str] | None:
    """Why no finding may be raised from the stored run: ``(the error sentence, plain words for the card)``."""
    if stored.state != artifact.OK:
        return SHARE_AUDIT_NO_RUN, "There is no stored run to raise findings from."
    if stored.stale(now):
        return (
            SHARE_AUDIT_STALE,
            f"The last run is more than {artifact.STALE_DAYS} days old, so nothing is raised from it: the next "
            "nightly run replaces it.",
        )
    if artifact.code_differs(stored, running):
        return (
            SHARE_AUDIT_OLD_CODE,
            "The last run was found by an earlier version of the audit, so nothing is raised from it: the next "
            "nightly run replaces it.",
        )
    return None


@router.get("", response_model=ShareAuditOut)
def get_share_audit(conn: psycopg.Connection = Depends(get_conn)) -> ShareAuditOut:
    """WHAT THE SHARE-COUNT AUDIT FOUND, from its stored run (the cron step ``share_audit`` writes it each night
    after the pass; nothing here runs the audit). ``summary``: when it last ran and its counts in plain words, or
    plainly that it has not run (none stored, unreadable, or older than 4 days: ``stale``), and when an earlier
    version of the audit made it (``code_differs``). ``must_see``: the values whose shown number may be wrong and
    that have no open audit finding on the value shown now, the owed ones first (``must_see_total``), then those
    listed but not owed, each marked why (changed since the audit, kept since, a user's flag open, on no card or only
    in a Discovered pen), at most 200 (``must_see_more`` counts the rest). A value leaves the list at once when a
    finding is raised on it, and by itself on the next run when its evidence no longer holds. ``can_raise`` and
    ``raise_blocked`` say whether "Raise as findings" may run. The values that need a reader and those the audit could
    not check are counted (``needs_reader_total``, ``unaudited_total``); their rows are ``GET
    /admin/share-audit/rows``. Platform data only. Read-only."""
    try:
        stored = artifact.read()
        now = datetime.now(timezone.utc)
        running = get_settings().image_sha
        if stored.state != artifact.OK:
            return ShareAuditOut(
                state=stored.state,
                summary=summary(stored, None, now),
                raise_blocked=(_blocked(stored, now, running) or ("", None))[1],
            )
        c = stored.doc.get("counts") or {}
        counts = ShareAuditCountsOut(
            **{k: _int(c.get(k)) for k in ShareAuditCountsOut.model_fields}
        )
        stored_must = stored.rows("must_see")
        open_rows = artifact.open_must_see(conn, stored_must)
        listed = [x for x in (_row(o.row, o) for o in open_rows) if x is not None]
        raisable = sum(1 for o in open_rows if o.raisable)
        blocked = _blocked(stored, now, running)
        why = blocked[1] if blocked is not None else None
        if why is None and raisable == 0:
            why = "Nothing listed can be raised now."
        return ShareAuditOut(
            state=artifact.OK,
            ran_at=stored.ran_at,
            market_day=artifact.as_of_day(stored),
            code_sha=(
                stored.doc.get("code_sha") if isinstance(stored.doc.get("code_sha"), str) else None
            ),
            stale=stored.stale(now),
            code_differs=artifact.code_differs(stored, running),
            summary=summary(stored, counts, now, running_sha=running),
            counts=counts,
            must_see=listed[:MUST_SEE_MAX],
            must_see_total=sum(1 for o in open_rows if o.owed),
            must_see_listed=len(listed),
            must_see_more=max(0, len(listed) - MUST_SEE_MAX),
            must_see_changed=sum(1 for o in open_rows if o.changed),
            must_see_with_finding=len(stored_must) - len(open_rows),
            raisable=raisable,
            can_raise=why is None,
            raise_blocked=why,
            needs_reader_total=len(stored.rows("needs_reader")),
            unaudited_total=len(stored.rows("unaudited")),
        )
    finally:
        conn.rollback()


@router.get("/rows", response_model=ShareAuditRowsOut)
def get_share_audit_rows(
    list_: Literal["needs_reader", "unaudited"] = Query(..., alias="list"),
    offset: int = Query(0, ge=0, le=ROWS_OFFSET_MAX),
    limit: int = Query(ROWS_LIMIT_DEFAULT, ge=1, le=ROWS_LIMIT_MAX),
) -> ShareAuditRowsOut:
    """ONE QUIET LIST of the share-count audit's stored run, asked for when its fold opens: ``list=needs_reader``
    (values no machine evidence can confirm or contradict, each with the reason that applies) or ``list=unaudited``
    (values the audit could not check, each with why). ``offset`` / ``limit`` page it (``limit`` 1-200); ``total``
    counts the list. Never owed. An absent or unreadable stored run is an empty list. **422** a parameter out of
    bounds. Read-only; reads no database."""
    stored = artifact.read()
    rows = stored.rows(list_) if stored.state == artifact.OK else []
    return ShareAuditRowsOut(
        list=list_,
        total=len(rows),
        offset=offset,
        rows=[x for x in (_row(r) for r in rows[offset : offset + limit]) if x is not None],
    )


def _raise_words(
    res: au.ApplyResult, stopped: str | None, not_on_card: int = 0
) -> tuple[int, int, str]:
    users = sum(1 for _label, why in res.skipped_open if why == au.SKIP_USER_FLAG)
    found = len(res.skipped_open) - users
    n = len(res.raised)
    parts = [
        (
            f"{n:,} raised under your account: they are in the findings below."
            if n
            else "Nothing raised."
        )
    ]
    skipped = []
    if users:
        skipped.append(f"{users:,} with a user's flag open on the share count")
    if found:
        skipped.append(f"{found:,} with an audit finding already open on the value shown")
    if res.skipped_changed:
        skipped.append(f"{len(res.skipped_changed):,} whose value changed since the audit read it")
    if skipped:
        parts.append("Skipped " + "; ".join(skipped) + ".")
    if not_on_card:
        parts.append(
            f"{_n(not_on_card, 'value', 'values')} on no card or only in a Discovered pen "
            f"{'stays' if not_on_card == 1 else 'stay'} listed and {'is' if not_on_card == 1 else 'are'} "
            "not raised."
        )
    if stopped is not None:
        parts.append(f"Stopped part way: {stopped}. The findings already raised stand.")
    return users, found, " ".join(parts)


@router.post("/raise", response_model=ShareAuditRaiseOut)
def raise_findings(
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> ShareAuditRaiseOut:
    """RAISE AS FINDINGS: one share-count audit finding (``origin='audit'``) per raisable value of the ``must_see``
    list (unchanged since the audit, not kept since, on a card), under YOUR account (never another's, never a system
    account), from the stored run's rows: the audit is not run again. Each finding's note is the stored one
    (``Audit: [key ...]`` and the findings), and each is recorded against the value shown now. A value is skipped,
    and counted with why, when a user's flag is open on its share count, when an audit finding is already open on
    the value shown (another steward's raise included: the raise takes one lock per company and value), or when the
    value changed since the audit read it. Values on no card or only in a Discovered pen are listed, never raised.
    One commit per finding, no allowance charged and no Slack message; it changes no value (a finding is a
    recommendation: you decide on the company page). A second click raises nothing. **409** inside the nightly
    window or while a pass holds the call-of-record lock, with no stored run, with a run older than 4 days, or with a
    run made by another version of the audit (nothing raised)."""
    from pipeline.verify_values import _stop_reason

    conn.rollback()
    stop = _stop_reason(conn)
    conn.rollback()
    if stop is not None:
        raise fail(409, SHARE_AUDIT_REFUSED, RuntimeError(stop), user=user)
    stored = artifact.read()
    blocked = _blocked(stored, datetime.now(timezone.utc), get_settings().image_sha)
    if blocked is not None:
        raise fail(409, blocked[0], RuntimeError(blocked[1]), user=user)
    try:
        open_rows = artifact.open_must_see(conn, stored.rows("must_see"))
    finally:
        conn.rollback()
    not_on_card = sum(
        1 for o in open_rows if o.card != artifact.ON_CARD and not o.changed and not o.kept
    )

    def should_stop() -> str | None:
        return _stop_reason(conn)

    res, stopped = au.raise_targets(
        conn, artifact.targets(open_rows), steward_user_id=user.id, should_stop=should_stop
    )
    users, found, words = _raise_words(res, stopped, not_on_card)
    return ShareAuditRaiseOut(
        raised=len(res.raised),
        skipped_user_flag=users,
        skipped_finding=found,
        skipped_changed=len(res.skipped_changed),
        not_on_card=not_on_card,
        stopped=stopped,
        summary=words,
    )

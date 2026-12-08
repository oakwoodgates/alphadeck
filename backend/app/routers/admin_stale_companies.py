"""The Admin "Stale companies" tab (migration 0232; ``docs/STALE_COMPANIES.md``): why a company's
share count is old or missing, and the steward's decision on it, every action with a visible inverse (WB#1).

- ``GET  /admin/stale-companies`` — every company whose share count is past the age limit, or that shows none while
  its newest candidate carries ``no-current-sec-count``, in three lists: ``to_decide`` (a permanent reason, proposed
  by the machine from a Form 15 or Form 25 on file, or recorded by the steward), ``decided`` (keep, withhold or
  successor, still applying: kept visible, never dropped, WB#2) and ``no_reason`` (none yet, or a temporary one).
- ``POST /admin/stale-companies/{security_id}/decide`` — record a reason, or decide: keep as final, withhold, or
  point to a successor (``platform_values.steward.stale_decide``).
- ``POST /admin/stale-companies/decisions/{decision_id}/reopen`` — the inverse of the company's standing row.

Each write answers the whole tab. Steward only (mounted with ``require_super_admin`` in ``app/main.py``). It acts on
the DATA tenant, never on the caller's workspace. A company is listed only while a live card holds it or a row of
its own stands (the queue's rule for an aged count), with how many live cards hold it (a number only). No action
removes a company from the platform or touches any card, basket or workspace.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field

from app.auth import CurrentUser, require_super_admin
from app.deps import get_conn
from app.errors import PLATFORM_VALUE_NOT_FOUND, PLATFORM_VALUE_SENTENCES, fail
from app.routers.workbench import COMPANY_BUSY
from db.write_lock import CompanyLockBusy
from domain.links import HttpUrlOut
from domain.market_time import market_today
from domain.text_types import CikIn, Prose, TickerIn
from platform_values import stale, steward
from platform_values.cards import CardCount, card_counts
from platform_values.steward import PlatformValueConflict, PlatformValueInvalid, StaleOutcome

router = APIRouter(prefix="/admin/stale-companies", tags=["admin"])

StaleReasonKey = Literal[
    "deregistered", "delisted", "wound_down", "succeeded", "late_filer", "rare_reporter"
]
StaleActionIn = Literal["reason", "keep", "withhold", "successor"]
NO_CARDS = CardCount(cards=0, pen_only=False)


class StaleProposalOut(BaseModel):
    """The machine's proposed reason and its evidence: the form, its filing date, accession and EDGAR index link."""

    reason: str
    form: str
    filed: date
    accession: str
    url: HttpUrlOut = None


class StaleRowOut(BaseModel):
    """One stale-company row: what the steward did, why, on which count, with what evidence, and who."""

    id: UUID
    action: str
    reason: str | None = None
    note: str | None = None
    decided_by: str
    recorded_at: datetime
    count_valid_from: date | None = None
    evidence_form: str | None = None
    evidence_filed: date | None = None
    evidence_accession: str | None = None
    evidence_url: HttpUrlOut = None
    successor_security_id: UUID | None = None
    successor_ticker: str | None = None
    successor_cik: str | None = None
    revokes: UUID | None = None


class StaleCompanyOut(BaseModel):
    """One company on the tab. ``shares`` / ``shares_date`` / ``age_days``: the share count picked (shown, or withheld
    when ``withheld``), its date and age; all None with ``no_count``. ``cash_date`` / ``cash_age_days``: the cash
    figure's date and age (None = none). ``standing``: the row that applies now; ``history`` every row, newest
    first. ``kind``: ``to_decide`` / ``decided`` / ``no_reason``."""

    security_id: UUID
    ticker: str | None = None
    name: str | None = None
    cards: int
    pen_only: bool
    kind: Literal["to_decide", "decided", "no_reason"]
    shares: float | None = None
    shares_date: date | None = None
    shares_source_ref: HttpUrlOut = None
    age_days: int | None = None
    limit_days: int
    no_count: bool
    withheld: bool
    cash_date: date | None = None
    cash_age_days: int | None = None
    proposal: StaleProposalOut | None = None
    standing: StaleRowOut | None = None
    history: list[StaleRowOut] = Field(default_factory=list)


class StaleCompaniesOut(BaseModel):
    """The tab: ``to_decide`` (most cards first), ``decided`` and ``no_reason`` (ticker order)."""

    to_decide: list[StaleCompanyOut] = Field(default_factory=list)
    decided: list[StaleCompanyOut] = Field(default_factory=list)
    no_reason: list[StaleCompanyOut] = Field(default_factory=list)


class StaleDecideIn(BaseModel):
    """A reason, or a decision. ``note`` is required for keep, withhold and successor; ``successor_ticker`` and/or
    ``successor_cik`` only with ``successor`` (reason ``succeeded``)."""

    action: StaleActionIn
    reason: StaleReasonKey
    note: Prose | None = None
    successor_ticker: TickerIn | None = None
    successor_cik: CikIn | None = None


class StaleReopenIn(BaseModel):
    note: Prose | None = None


def _row(r: Mapping[str, Any]) -> StaleRowOut:
    return StaleRowOut(**{k: r.get(k) for k in StaleRowOut.model_fields})


def _company(c: stale.StaleCompany, cards: CardCount, day: date) -> StaleCompanyOut:
    picked = c.shares.value
    cash = c.cash_burn.meter_value
    p = c.proposal
    return StaleCompanyOut(
        security_id=c.security_id,
        ticker=c.ticker,
        name=c.name,
        cards=cards.cards,
        pen_only=cards.pen_only,
        kind=c.kind,  # type: ignore[arg-type]
        shares=(
            float(picked["shares"])
            if picked is not None and picked.get("shares") is not None
            else None
        ),
        shares_date=picked["valid_from"] if picked is not None else None,
        shares_source_ref=picked.get("source_ref") if picked is not None else None,
        age_days=c.age_days,
        limit_days=c.limit_days,
        no_count=picked is None,
        withheld=c.shares.withheld,
        cash_date=cash["valid_from"] if cash is not None else None,
        cash_age_days=(day - cash["valid_from"]).days if cash is not None else None,
        proposal=(
            StaleProposalOut(
                reason=p.reason, form=p.form, filed=p.filed, accession=p.accession, url=p.url
            )
            if p is not None
            else None
        ),
        standing=_row(c.standing) if c.standing is not None else None,
        history=[_row(r) for r in c.history],
    )


def _sort_key(o: StaleCompanyOut) -> tuple:
    return ((o.ticker or "").upper() or "~", str(o.security_id))


def _tab(conn: psycopg.Connection) -> StaleCompaniesOut:
    try:
        day = market_today()
        companies = stale.stale_companies(conn, asof=day)
        counts = card_counts(conn, [c.security_id for c in companies])
        rows = [
            _company(c, counts.get(c.security_id, NO_CARDS), day)
            for c in companies
            if c.security_id in counts or c.standing is not None
        ]
        by_kind: dict[str, list[StaleCompanyOut]] = {
            "to_decide": [],
            "decided": [],
            "no_reason": [],
        }
        for r in rows:
            by_kind[r.kind].append(r)
        return StaleCompaniesOut(
            to_decide=sorted(
                by_kind["to_decide"], key=lambda o: (o.pen_only, -o.cards, *_sort_key(o))
            ),
            decided=sorted(by_kind["decided"], key=_sort_key),
            no_reason=sorted(by_kind["no_reason"], key=_sort_key),
        )
    finally:
        conn.rollback()  # a read: end the transaction, hold no snapshot


def _act(
    conn: psycopg.Connection, user: CurrentUser, fn: Callable[[], StaleOutcome]
) -> StaleCompaniesOut:
    """Run one action (it owns its transaction and the company lock), map its errors to the error contract, then
    answer the whole tab."""
    conn.rollback()
    try:
        fn()
    except LookupError as e:
        raise fail(404, PLATFORM_VALUE_NOT_FOUND, e, user=user) from e
    except PlatformValueConflict as e:
        raise fail(409, PLATFORM_VALUE_SENTENCES[e.kind], e, user=user) from e
    except PlatformValueInvalid as e:
        raise fail(422, PLATFORM_VALUE_SENTENCES[e.kind], e, user=user) from e
    except CompanyLockBusy as e:
        raise fail(409, COMPANY_BUSY, e, user=user) from e
    return _tab(conn)


@router.get("", response_model=StaleCompaniesOut)
def list_stale_companies(conn: psycopg.Connection = Depends(get_conn)) -> StaleCompaniesOut:
    """THE STALE COMPANIES TAB: every company on a live card whose share count is past the age limit, or that shows
    no count while its newest candidate carries ``no-current-sec-count``, plus every company with a stale-company row
    still applying. ``to_decide``: a permanent reason, proposed from a Form 15 or Form 25 in the company's stored
    filing index (the form, filing date and accession; a proposal changes nothing) or recorded by the steward.
    ``decided``: keep, withhold or successor applies to the count it was made on. ``no_reason``: none, or a
    temporary one (it stays in the share-count queue, labeled). A newer count ends any row by itself. Read-only.
    """
    return _tab(conn)


@router.post("/{security_id}/decide", response_model=StaleCompaniesOut)
def decide_stale_company(
    security_id: UUID,
    body: StaleDecideIn = Body(...),
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> StaleCompaniesOut:
    """RECORD a reason (``reason``) or DECIDE on the share count picked now: ``keep`` (it stays shown and leaves the
    share-count queue), ``withhold`` (the user-facing values block shows no count; the share-count queue,
    the vendor share check and the split rescale do not use it; the Admin company page and this tab still show it,
    labeled Withheld; on a live view the Workbench, the dashboards and Build Studio show no count and no market cap
    from it, and the card's data flags raise no market-cap flag) or ``successor`` (names the successor: an exact
    security-master match, else plain text; nothing is re-pointed). A decision needs a permanent reason and a note,
    and closes as kept each open audit finding on this count that names only ``stale-18m``. Answers the whole tab.
    **404** no such company; **409** the count is current, or a decision already stands (reopen it first); **422**
    the request does not fit the action (see the sentence)."""
    return _act(
        conn,
        user,
        lambda: steward.stale_decide(
            conn,
            security_id,
            action=body.action,
            reason=body.reason,
            note=body.note,
            successor_ticker=body.successor_ticker,
            successor_cik=body.successor_cik,
            by=user.email,
        ),
    )


@router.post("/decisions/{decision_id}/reopen", response_model=StaleCompaniesOut)
def reopen_stale_company(
    decision_id: UUID,
    body: StaleReopenIn = Body(default_factory=StaleReopenIn),
    conn: psycopg.Connection = Depends(get_conn),
    user: CurrentUser = Depends(require_super_admin),
) -> StaleCompaniesOut:
    """REOPEN the company's standing row: a ``reopen`` row names it, and the row before it, when one still stands,
    stands again (a reason recorded before a decision stays recorded). A reopened decision returns the company to the
    share-count queue, and a withheld count is no longer withheld. An audit finding the decision closed stays closed
    (reopen it on the company page). Answers the whole tab. **404** no such row; **409** not the company's
    standing row, or a reopen."""
    return _act(
        conn, user, lambda: steward.stale_reopen(conn, decision_id, by=user.email, note=body.note)
    )

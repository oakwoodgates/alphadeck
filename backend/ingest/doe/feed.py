"""The DOE / USASpending catalyst feed, deterministic end to end (invariant #3).

Discover by search, resolve exactly by curated ``recipient_id``, fetch the award detail, derive the
grade and liveness horizon from its structured terms, and emit a catalyst-conviction fact. The call
logic here is the grade rule (``_derive_grade``, threshold in ``CallConfig``) and the event-date
rule (``_event_date``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import psycopg

from db.bitemporal import fact_exists
from db.session import DEFAULT_TENANT_ID
from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import CatalystType, Grade
from domain.settings import get_settings
from ingest.catalyst import ingest_catalyst
from ingest.doe import entities
from ingest.doe.client import UsaSpendingClient

_SOURCE = "doe_usaspending"


def usaspending_award_url(generated_internal_id: str) -> str:
    """The human-facing USASpending award page (a catalyst's ``source_ref`` provenance link)."""
    return f"{get_settings().usaspending_award_url_base}/{generated_internal_id}"


# award_type_codes must be ONE group per call (USASpending rejects mixed groups). These four cover
# contracts, grants/cooperative agreements, direct payments and other financial assistance (OTAs).
_TYPE_GROUPS: tuple[tuple[str, ...], ...] = (
    ("A", "B", "C", "D"),  # contracts
    ("02", "03", "04", "05"),  # grants / cooperative agreements
    ("06", "10"),  # direct payments
    ("09", "11"),  # other financial assistance (incl. OTAs)
)
_SEARCH_FIELDS = ["Award ID", "Recipient Name", "Award Amount", "recipient_id"]
_DOE = {"type": "awarding", "tier": "toptier", "name": "Department of Energy"}


@dataclass(frozen=True)
class DoeCatalyst:
    """A resolved, graded DOE award — the deterministic parse, ready to become a catalyst fact.

    ``event_date`` is the date the catalyst counts from (``_event_date``: the date the award was recorded,
    else the work period's start). ``start_date`` and ``recorded_date`` are the two payload dates it was
    chosen from, kept so a reader (the label, ``pipeline.repair_catalyst_dates``) can show which one it is.
    """

    ticker: str
    generated_internal_id: str
    piid: str
    grade: Grade
    label: str
    source_ref: str
    event_date: date
    horizon_end: date | None
    obligation: float
    category: str
    start_date: date | None = None
    # the payload's ``date_signed``: the award's FIRST ACTION DATE in the federal record — the day it was
    # recorded, NOT the day the agreement was signed (an award can be executed, and announced, before it)
    recorded_date: date | None = None


def _to_date(value: object) -> date | None:
    """USASpending dates are ``YYYY-MM-DD`` (detail) sometimes with a trailing time — take the date."""
    if not value:
        return None
    return date.fromisoformat(str(value)[:10])


def _record_date(value: object) -> date | None:
    """The payload's ``date_signed`` (the award's first action date in the federal record), or
    ``None`` when missing or unreadable, so the record date never makes an award fail to parse."""
    try:
        return _to_date(value)
    except ValueError:
        return None  # quiet: the work period's start then dates the award


def _event_date(recorded_date: date | None, start_date: date | None) -> date | None:
    """The event-date rule, defined once (invariant #1): the record date, else the work period's
    start, else ``None`` (the caller skips the award).

    This date becomes ``fact_catalyst.valid_from``, which the public clock reads. The work period
    can start before the award is public; the record date errs late, since the source carries no
    announcement date.
    """
    return recorded_date or start_date


def _derive_grade(category: str, obligation: float, cfg: CallConfig) -> Grade:
    """Grade by whether DOE is a customer or a sponsor.

    A loan, or a contract at or above ``cfg.doe_core_min_obligation_usd``, is ``core``; assistance
    (grant, cooperative agreement, OTA) or a smaller contract is ``flip``, whatever its size. The
    loans award-type group is not queried by ``discover``.
    """
    if category == "loan":  # direct loan / loan guarantee = committed financing → build
        return Grade.CORE
    if category == "contract" and obligation >= cfg.doe_core_min_obligation_usd:
        return Grade.CORE
    return Grade.FLIP


def discover(
    client: UsaSpendingClient, *, search_terms: tuple[str, ...] = entities.SEARCH_TERMS
) -> dict[str, str]:
    """Search DOE awards and keep only those whose ``recipient_id`` resolves exactly
    (``entities.resolve``). Returns ``{generated_internal_id: ticker}``, deduped.
    """
    resolved: dict[str, str] = {}
    for term in search_terms:
        for codes in _TYPE_GROUPS:
            body = {
                "filters": {
                    "recipient_search_text": [term],
                    "agencies": [_DOE],
                    "award_type_codes": list(codes),
                },
                "fields": _SEARCH_FIELDS,
                "limit": 100,
                "sort": "Award Amount",
                "order": "desc",
            }
            for row in client.search_awards(body).get("results", []):
                awardee = entities.resolve(row.get("recipient_id"))
                gid = row.get("generated_internal_id")
                if awardee and gid:
                    resolved[gid] = awardee.ticker
    return resolved


def parse_award(
    client: UsaSpendingClient,
    generated_internal_id: str,
    ticker: str,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> DoeCatalyst | None:
    """Fetch an award's detail and parse it into a graded catalyst (``None`` to skip).

    ``horizon_end`` is the work period's end. When the record date and the work-period start differ,
    the label names both (invariant #6).
    """
    d = client.award_detail(generated_internal_id)
    po = d.get("period_of_performance") or {}
    start_date = _to_date(po.get("start_date"))
    recorded_date = _record_date(d.get("date_signed"))  # the source's own key name
    event_date = _event_date(recorded_date, start_date)
    if event_date is None:
        return None  # no action date → can't anchor liveness honestly; skip
    category = (d.get("category") or "").lower()
    obligation = float(d.get("total_obligation") or 0.0)
    piid = d.get("piid") or d.get("fain") or generated_internal_id
    horizon_end = _to_date(po.get("end_date"))
    desc = (d.get("description") or "").strip()
    grade = _derive_grade(category, obligation, cfg)
    label = (
        f"DOE {category or 'award'} ({piid})"
        + (f": {desc[:80]}" if desc else "")
        + f" — ${obligation:,.0f} obligated, term to {horizon_end or 'n/a'}"
    )
    if recorded_date is not None and start_date is not None and recorded_date != start_date:
        label += f" · recorded {recorded_date}, work period from {start_date}"
    return DoeCatalyst(
        ticker=ticker,
        generated_internal_id=generated_internal_id,
        piid=piid,
        grade=grade,
        label=label,
        source_ref=usaspending_award_url(generated_internal_id),
        event_date=event_date,
        horizon_end=horizon_end,
        obligation=obligation,
        category=category,
        start_date=start_date,
        recorded_date=recorded_date,
    )


def run_doe_feed(
    conn: psycopg.Connection,
    client: UsaSpendingClient,
    resolve_security: Callable[[str], UUID | None],
    *,
    cfg: CallConfig = DEFAULT_CONFIG,
    search_terms: tuple[str, ...] = entities.SEARCH_TERMS,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    skip_stored: bool = False,
) -> list[DoeCatalyst]:
    """Run the feed and return the parsed catalysts; the caller commits.

    ``resolve_security`` maps a ticker to its security id in the same tenant; None skips it.
    ``skip_stored`` skips the append when the ``source_ref`` is already stored, for a fixture replay
    at boot. A live caller leaves it off, so a restated award appends a new version.
    """
    emitted: list[DoeCatalyst] = []
    for gid, ticker in discover(client, search_terms=search_terms).items():
        sec = resolve_security(ticker)
        if sec is None:
            continue  # quiet: a committed seed award of a company not in this database
        catalyst = parse_award(client, gid, ticker, cfg)
        if catalyst is None:
            continue  # quiet: a committed seed award with no date; nothing pulls this feed live
        emitted.append(catalyst)
        if skip_stored and fact_exists(
            conn,
            "fact_catalyst",
            security_id=sec,
            tenant_id=tenant_id,
            source_ref=catalyst.source_ref,
        ):
            continue  # quiet: a fixture replay of a stored award, which is still in the returned list
        ingest_catalyst(
            conn,
            sec,
            catalyst_type=CatalystType.GOV_FUNDING,
            grade=catalyst.grade,
            label=catalyst.label,
            source=_SOURCE,
            source_ref=catalyst.source_ref,
            event_date=catalyst.event_date,
            horizon_end=catalyst.horizon_end,
            tenant_id=tenant_id,
        )
    return emitted

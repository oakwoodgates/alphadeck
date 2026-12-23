"""The share-basis rules both writers apply to a count before storing it, so the machine and the steward cannot
drift. The reader's rule is ``domain.ads.count_scale``.

Each rule names a live split (confirmed, announced or in review) that would leave a count's basis open, or have
its split applied twice once in force. Rejected and revoked splits are not splits. A split's date in these rules
is its listed first session. Display only: a share count is never a call input.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

import psycopg

from domain import ads
from domain.scopes import DATA_TENANT_ID
from domain.splits import (
    SESSION_TOLERANCE,
    STATUS_ANNOUNCED,
    STATUS_CONFIRMED,
    STATUS_NEEDS_REVIEW,
    ListedSplit,
    listed_from_row,
    session_distance,
)

# A count with no basis while a live split after its date leaves the basis open: a flag candidate, never a fact.
COUNT_BASIS_OPEN = "count-basis-open"
# A basis that could not be read, or a named date no live split matches.
COUNT_BASIS_UNREAD = "count-basis-unread"
# A candidate carrying one is never approved as it stands: stored with no basis, a post-split count would have its
# split applied again once in force.
BASIS_HOLDS = frozenset({COUNT_BASIS_OPEN, COUNT_BASIS_UNREAD})

_LIVE = (STATUS_CONFIRMED, STATUS_ANNOUNCED, STATUS_NEEDS_REVIEW)


def held_for_basis(flags: Sequence[str] | None) -> str | None:
    """The basis hold among a candidate's ``flags`` (``BASIS_HOLDS``), else None."""
    return next((f for f in flags or () if f in BASIS_HOLDS), None)


def live_splits_for(
    conn: psycopg.Connection, security_ids: Sequence[UUID]
) -> dict[UUID, list[ListedSplit]]:
    """Each company's live splits, oldest first, each with ``first_listed_at`` set, in two reads. A company with
    none maps to ``[]``."""
    from repositories import split_repo

    out: dict[UUID, list[ListedSplit]] = {sid: [] for sid in security_ids}
    if not security_ids:
        return out
    ids = list(security_ids)
    first = split_repo.first_listed(conn, tenant_id=DATA_TENANT_ID, security_ids=ids)
    for v in split_repo.latest_versions(conn, tenant_id=DATA_TENANT_ID, security_ids=ids):
        s = listed_from_row(v.model_dump())
        if s.status in _LIVE:
            s = replace(s, first_listed_at=first.get((v.security_id, v.key_date)))
            out.setdefault(v.security_id, []).append(s)
    for splits in out.values():
        splits.sort(key=lambda s: (s.effective_date, s.key_date))
    return out


def live_splits(conn: psycopg.Connection, security_id: UUID) -> list[ListedSplit]:
    return live_splits_for(conn, [security_id])[security_id]


def _own_change(values: Mapping[str, Any]) -> date | None:
    if values.get("ads_ratio_status") != ads.STATUS_KNOWN:
        return None
    return values.get("ads_ratio_changes_on")


def open_basis_split(
    values: Mapping[str, Any], event_date: date, splits: Sequence[ListedSplit], today: date
) -> ListedSplit | None:
    """The first live split with its first session after ``event_date`` and on or before ``today``, for a count
    with no basis. A split at the row's own stated ADS ratio change is exempt. None when the values carry a basis.
    The caller checks the acceptance."""
    if values.get("count_basis_date") is not None:
        return None
    own = _own_change(values)
    for s in splits:
        if not event_date < s.effective_date <= today:
            continue  # quiet: this split is not in force between the count's date and today
        if own is not None and abs(session_distance(s.effective_date, own)) <= SESSION_TOLERANCE:
            continue  # quiet: the count's own ADS ratio change, already in its stated ratio
        return s
    return None


def split_ahead(
    values: Mapping[str, Any], event_date: date, splits: Sequence[ListedSplit], today: date
) -> ListedSplit | None:
    """The first live split not yet in force (first session after both ``event_date`` and ``today``) that would
    land on a count with no basis. Once in force the read side cannot tell a post-split count from a pre-split one.
    A split at the row's own stated ADS ratio change is exempt. None when the values carry a basis.
    """
    if values.get("count_basis_date") is not None:
        return None
    own = _own_change(values)
    for s in splits:
        if s.effective_date <= max(event_date, today):
            continue  # quiet: already in force; open_basis_split judges it
        if own is not None and abs(session_distance(s.effective_date, own)) <= SESSION_TOLERANCE:
            continue  # quiet: the count's own ADS ratio change, already in its stated ratio
        return s
    return None


def _instant(accepted: datetime | str) -> datetime:
    if isinstance(accepted, str):
        accepted = datetime.fromisoformat(accepted)
    return accepted if accepted.tzinfo is not None else accepted.replace(tzinfo=timezone.utc)


def split_listed_at_acceptance(
    values: Mapping[str, Any],
    event_date: date,
    splits: Sequence[ListedSplit],
    accepted: datetime | str | None,
) -> ListedSplit | None:
    """The first live split, in force or not, with its first session after ``event_date`` and already listed when
    the filing was ``accepted`` (an unknown first listing counts as listed): such a filer may state the count on
    either basis. A split at the row's own ADS ratio change is exempt. None with a basis or no acceptance.
    """
    if values.get("count_basis_date") is not None or accepted is None:
        return None
    at = _instant(accepted)
    own = _own_change(values)
    for s in splits:
        if s.effective_date <= event_date:
            continue  # quiet: the count is dated on or after this split
        if own is not None and abs(session_distance(s.effective_date, own)) <= SESSION_TOLERANCE:
            continue  # quiet: the count's own ADS ratio change, already in its stated ratio
        if s.first_listed_at is None or s.first_listed_at <= at:
            return s
    return None


def split_after_basis(
    values: Mapping[str, Any], event_date: date, splits: Sequence[ListedSplit]
) -> ListedSplit | None:
    """``ads.basis_before_split`` for a count about to be stored, dated ``event_date``."""
    return ads.basis_before_split({**values, "valid_from": event_date}, splits)


def named_split(named: date, splits: Sequence[ListedSplit]) -> ListedSplit | None:
    """The nearest live split within ``ads.BASIS_WINDOW_SESSIONS`` sessions of ``named``, on either side, else
    None."""
    near = [
        s
        for s in splits
        if abs(session_distance(named, s.effective_date)) <= ads.BASIS_WINDOW_SESSIONS
    ]
    return min(near, key=lambda s: abs(session_distance(named, s.effective_date)), default=None)


__all__ = [
    "COUNT_BASIS_OPEN",
    "COUNT_BASIS_UNREAD",
    "live_splits",
    "live_splits_for",
    "named_split",
    "BASIS_HOLDS",
    "held_for_basis",
    "open_basis_split",
    "split_after_basis",
    "split_ahead",
    "split_listed_at_acceptance",
]

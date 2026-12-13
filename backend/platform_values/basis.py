"""THE SHARE-BASIS RULES BOTH WRITERS APPLY (0229; the reader's rule is ``domain.ads.count_scale``).

A share count's ``count_basis_date`` says which day's share basis it is stated on; ``count_scale`` applies every
listed split whose first session is after it. Both writers (``platform_values.machine`` and ``steward``) check a
count against the company's split list before storing it, with the functions here, so the two cannot drift:

- ``open_basis_split``: a count stored with NO filing acceptance and NO basis reads as a count on its own date's
  basis, so ``count_scale`` puts every later split on it, unwithheld. When a live split (in force, or in review:
  a split the steward has yet to settle is applied once confirmed) has its first session after the count's date and
  on or before today, nothing says the count is pre-split. The steward's write is refused until the Fix sets the
  basis; the machine stores no fact and records a flagged candidate (``count-basis-open``).
- ``split_after_basis``: a basis later than the count's own date sitting up to ``ads.BASIS_WINDOW_SESSIONS``
  sessions before a live split's listed first session names that split's legal date, not its first session; stored
  as is, ``count_scale`` would apply the split again (it withholds such a row on read). The steward's write is
  refused, naming the listed date; the machine stores the listed date instead and says so in the note.
- ``split_ahead``: a count with NO basis while a live split NOT YET IN FORCE falls after its date. Once in force the
  reader applies it, and a post-split count stated before the split's first session reads exactly like a pre-split
  one, so the read side cannot catch it: the steward's write is refused, whatever its acceptance, until the basis is
  named (the count's own date if pre-split; a post-split count waits for the first session). The machine holds
  such a count too (``count-basis-open``), whatever its acceptance.
- ``split_listed_at_acceptance``: a count WITH an acceptance and NO basis while a live split, in force or not, has
  its first session after the count's date and was already on the list when the filing was accepted (its first
  listing on or before the acceptance; unknown counts as listed). The filer knew of the split, so the count may be
  post-split, and ``count_scale`` withholds only a filing accepted after the first session. The steward's write is
  refused until the basis is named; the machine stores no fact and records a flagged candidate
  (``count-basis-open``). A split first listed after the acceptance leaves the count as it is.
- ``BASIS_HOLDS``: a candidate the machine (or the extractor) holds for its basis is never approved as it stands.
- ``named_split``: is there a live split within the window on either side of a date a reader named? The machine
  drops a reader's basis that matches none (``count-basis-unread``: the date is not a split the list knows).

The split list is read under the company lock the writer already holds (newest version of each split, the data
tenant). Rejected and revoked splits are not splits. Display only: a share count is never a call input.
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

# The machine's flag for a count it would store with no basis while a live split after its date leaves the basis
# open: a FLAG candidate, never a fact. Three rules raise it: no acceptance and the split in force
# (``open_basis_split``); a split already listed at the filing's acceptance (``split_listed_at_acceptance``); a split
# not yet in force, whatever the acceptance (``split_ahead``). The machine also raises it for a filing on file with no
# basis that a reading now names one for (``machine._on_file_without_basis``).
COUNT_BASIS_OPEN = "count-basis-open"
# The extractor's flag for a basis it could not read (``ingest.edgar.annual_shares.COUNT_BASIS_UNREAD``); the
# machine raises it too for a named date no live split matches.
COUNT_BASIS_UNREAD = "count-basis-unread"
# The flags that hold a count for its share basis: a candidate carrying one is never approved as it stands (stored
# with no basis, a post-split count would have its split applied again once in force); a Fix sets the basis.
BASIS_HOLDS = frozenset({COUNT_BASIS_OPEN, COUNT_BASIS_UNREAD})

_LIVE = (STATUS_CONFIRMED, STATUS_ANNOUNCED, STATUS_NEEDS_REVIEW)


def held_for_basis(flags: Sequence[str] | None) -> str | None:
    """The basis hold among a candidate's ``flags`` (``BASIS_HOLDS``), else None."""
    return next((f for f in flags or () if f in BASIS_HOLDS), None)


def live_splits_for(
    conn: psycopg.Connection, security_ids: Sequence[UUID]
) -> dict[UUID, list[ListedSplit]]:
    """Each company's live splits (confirmed, announced, in review), oldest first, in TWO reads: the list as the
    readers see it today, with the splits the steward has yet to settle, each carrying when the list first held it
    (``ListedSplit.first_listed_at``, for ``split_listed_at_acceptance``). A company with none maps to ``[]``.
    """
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
    """One company's live splits (``live_splits_for``)."""
    return live_splits_for(conn, [security_id])[security_id]


def _own_change(values: Mapping[str, Any]) -> date | None:
    if values.get("ads_ratio_status") != ads.STATUS_KNOWN:
        return None
    return values.get("ads_ratio_changes_on")


def open_basis_split(
    values: Mapping[str, Any], event_date: date, splits: Sequence[ListedSplit], today: date
) -> ListedSplit | None:
    """The first live split that leaves a count with no acceptance and no basis open: its first session after
    ``event_date`` and on or before ``today``. The row's own stated ADS ratio change is exempt (BWAY,
    ``ads.basis_splits``). None when the values carry a basis. The caller checks the acceptance."""
    if values.get("count_basis_date") is not None:
        return None
    own = _own_change(values)
    for s in splits:
        if not event_date < s.effective_date <= today:
            continue
        if own is not None and abs(session_distance(s.effective_date, own)) <= SESSION_TOLERANCE:
            continue
        return s
    return None


def split_ahead(
    values: Mapping[str, Any], event_date: date, splits: Sequence[ListedSplit], today: date
) -> ListedSplit | None:
    """The first live split NOT YET IN FORCE that would land on a count with no basis: its first session after
    ``event_date`` and after ``today``. Once in force, ``count_scale`` puts it on the count, and nothing on the read
    side tells a post-split count (a filing that states the count after the split's legal date, before its first
    session) from a pre-split one, whatever the count's filing acceptance. The steward's write is refused until it
    names the basis. The row's own stated ADS ratio change is exempt (as ``open_basis_split``). None when the values
    carry a basis."""
    if values.get("count_basis_date") is not None:
        return None
    own = _own_change(values)
    for s in splits:
        if s.effective_date <= max(event_date, today):
            continue
        if own is not None and abs(session_distance(s.effective_date, own)) <= SESSION_TOLERANCE:
            continue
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
    """The first live split, in force or not, that leaves a count WITH a filing acceptance and NO basis open: its
    first session after ``event_date``, and already on the list when the filing was accepted (its first listing,
    ``ListedSplit.first_listed_at``, on or before ``accepted``). Such a filer knew of the split and may state the count
    on either basis: ``count_scale`` withholds the cap only when the filing came after the split's first session, so a
    post-split count filed between the listing and that session would have the split applied again. A split whose
    first listing is unknown counts as listed (a hold, never an apply). The row's own stated ADS ratio change is
    exempt (as ``open_basis_split``). None when the values carry a basis or when there is no acceptance (that count
    is ``open_basis_split``'s)."""
    if values.get("count_basis_date") is not None or accepted is None:
        return None
    at = _instant(accepted)
    own = _own_change(values)
    for s in splits:
        if s.effective_date <= event_date:
            continue
        if own is not None and abs(session_distance(s.effective_date, own)) <= SESSION_TOLERANCE:
            continue
        if s.first_listed_at is None or s.first_listed_at <= at:
            return s
    return None


def split_after_basis(
    values: Mapping[str, Any], event_date: date, splits: Sequence[ListedSplit]
) -> ListedSplit | None:
    """``ads.basis_before_split`` for a count about to be stored: the live split whose listed first session sits just
    after the values' basis (a basis later than ``event_date``), else None."""
    return ads.basis_before_split({**values, "valid_from": event_date}, splits)


def named_split(named: date, splits: Sequence[ListedSplit]) -> ListedSplit | None:
    """The live split whose listed first session is within ``ads.BASIS_WINDOW_SESSIONS`` sessions of ``named``, on
    either side (the nearest), else None."""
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

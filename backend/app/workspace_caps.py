"""Workspace caps (docs/AUTH.md, Workspace caps): the one rule for "may this workspace add this?".

Three caps on ``tenant`` (NULL: no cap): live cards, distinct companies on them, and terms per card.
``refused`` refuses only a count ending above its cap and above where it was. ``check`` locks the
workspace before counting, so racing adds cannot both pass. A refusal is a 409 before any write, so
nothing is silently dropped (invariant 9). The steward is not exempt.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

import psycopg
from fastapi import HTTPException

# The advisory-lock namespace for the per-workspace caps lock ("ADW"); the second key is ``hashtext`` of the
# workspace id. Distinct from the company write lock, the run locks and the flag lock (db/write_lock.py,
# pipeline/run_lock.py, platform_values/flags.py).
CAPS_LOCK_NAMESPACE = 0x414457

# The status of every cap refusal: the request conflicts with the workspace's current state.
CAP_STATUS = 409


class Adding(StrEnum):
    """What the request adds, for the sentence the user reads."""

    SAVE = "save"  # a promote (the Workbench editor's save, or a new card)
    RESTORE = "restore"  # an unarchive
    FUND = "fund"  # POST /radar/funds/attach
    COMPANY = "company"  # POST /radar/spac/attach
    # the three term routes (workbench PUT .../terms/edit and POST .../terms, build PUT .../terms)
    TERMS = "terms"


@dataclass(frozen=True)
class Caps:
    live_cards: int | None
    companies: int | None
    terms_per_card: int | None


@dataclass(frozen=True)
class Usage:
    """A workspace's counts: live cards, and the distinct companies across them."""

    live_cards: int
    companies: int


def refused(*, cap: int | None, before: int, after: int) -> bool:
    """THE rule: refuse only a count that ends above its cap AND above where it was. NULL = no cap."""
    return cap is not None and after > cap and after > before


def read_caps(conn: psycopg.Connection, workspace: UUID) -> Caps:
    """The workspace's three caps (all NULL for an unknown tenant: nothing to enforce)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT cap_live_cards, cap_companies, cap_terms_per_card FROM tenant WHERE id = %s",
            (workspace,),
        )
        row = cur.fetchone()
    if row is None:
        return Caps(None, None, None)
    return Caps(row["cap_live_cards"], row["cap_companies"], row["cap_terms_per_card"])


def lock(conn: psycopg.Connection, workspace: UUID) -> None:
    """Take the workspace's caps lock for the rest of this transaction (waits, bounded by the lock timeout)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pg_advisory_xact_lock(%s, hashtext(%s::text))",
            (CAPS_LOCK_NAMESPACE, str(workspace)),
        )


def _live_cards(conn: psycopg.Connection, workspace: UUID) -> set[UUID]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM thesis WHERE tenant_id = %s AND archived_at IS NULL", (workspace,)
        )
        return {r["id"] for r in cur.fetchall()}


def _companies(
    conn: psycopg.Connection, workspace: UUID, *, excluding_thesis: UUID | None
) -> set[UUID]:
    """Distinct companies over the workspace's live cards' basket rows, optionally without one card."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT bm.security_id FROM basket_member bm JOIN thesis t ON t.id = bm.thesis_id "
            "WHERE t.tenant_id = %s AND t.archived_at IS NULL AND bm.security_id IS NOT NULL "
            "AND t.id IS DISTINCT FROM %s",
            (workspace, excluding_thesis),
        )
        return {r["security_id"] for r in cur.fetchall()}


def _card_companies(conn: psycopg.Connection, workspace: UUID, thesis_id: UUID) -> set[UUID]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT bm.security_id FROM basket_member bm JOIN thesis t ON t.id = bm.thesis_id "
            "WHERE t.id = %s AND t.tenant_id = %s AND bm.security_id IS NOT NULL",
            (thesis_id, workspace),
        )
        return {r["security_id"] for r in cur.fetchall()}


def _card_terms(conn: psycopg.Connection, workspace: UUID, thesis_id: UUID) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT coalesce(jsonb_array_length(term_set), 0) AS n FROM thesis "
            "WHERE id = %s AND tenant_id = %s",
            (thesis_id, workspace),
        )
        row = cur.fetchone()
    return row["n"] if row is not None else 0


def usage(conn: psycopg.Connection, workspace: UUID) -> Usage:
    """The workspace's live cards and distinct companies on them (read-only; the CLI prints it)."""
    return Usage(
        live_cards=len(_live_cards(conn, workspace)),
        companies=len(_companies(conn, workspace, excluding_thesis=None)),
    )


def _plural(n: int, word: str, words: str | None = None) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {words or word + 's'}"


def _cards_sentence(adding: Adding, cap: int, before: int, after: int) -> str:
    if adding is Adding.RESTORE:
        return (
            f"Restoring this card would make {_plural(after, 'live card')}; this workspace's limit is "
            f"{cap}. Archive another card first."
        )
    return (
        f"This workspace can have at most {_plural(cap, 'live card')} and has {before}. "
        "Archive a card to start another."
    )


def _companies_sentence(adding: Adding, cap: int, before: int, after: int) -> str:
    put = f"would put {_plural(after, 'company', 'companies')} on your live cards"
    limit = f"this workspace's limit is {cap}."
    if adding is Adding.RESTORE:
        return f"Restoring this card {put}; {limit}"
    if adding is Adding.FUND:
        return f"Adding this fund {put}; {limit}"
    if adding is Adding.COMPANY:
        return f"Adding this company {put}; {limit}"
    return f"Saving {put}; {limit} Remove {after - max(cap, before)} or archive a card."


def _terms_sentence(cap: int, before: int, after: int, *, at_least: bool) -> str:
    would = f"would have at least {after}" if at_least else f"would have {after}"
    return (
        f"A card can carry at most {_plural(cap, 'search term')}; this one {would}. "
        f"Remove {after - max(cap, before)}."
    )


def check(
    conn: psycopg.Connection,
    workspace: UUID,
    *,
    thesis_id: UUID,
    adding: Adding,
    live_after: bool | None = None,
    company_ids_after: Collection[UUID] | None = None,
    terms_after: int | None = None,
    at_least: bool = False,
) -> None:
    """Take the workspace's caps lock, then raise 409 when this request would push a count past its
    cap. The caller writes and commits in this same transaction.

    ``thesis_id`` is the card being written. ``live_after``, ``company_ids_after`` and
    ``terms_after`` describe the card after the write; None means unchanged. ``at_least`` words
    ``terms_after`` as a lower bound.
    """
    lock(conn, workspace)
    caps = read_caps(conn, workspace)
    if caps.live_cards is None and caps.companies is None and caps.terms_per_card is None:
        return
    live = _live_cards(conn, workspace)
    live_now = thesis_id in live
    live_then = live_now if live_after is None else live_after
    if caps.live_cards is not None:
        before = len(live)
        after = before - int(live_now) + int(live_then)
        if refused(cap=caps.live_cards, before=before, after=after):
            raise HTTPException(CAP_STATUS, _cards_sentence(adding, caps.live_cards, before, after))
    if caps.companies is not None:
        others = _companies(conn, workspace, excluding_thesis=thesis_id)
        stored = _card_companies(conn, workspace, thesis_id)
        own_now = stored if live_now else set()
        # a restore brings the card's stored companies back; an archived card's companies never count
        own_then = (
            (set(company_ids_after) if company_ids_after is not None else stored)
            if live_then
            else set()
        )
        before = len(others | own_now)
        after = len(others | own_then)
        if refused(cap=caps.companies, before=before, after=after):
            raise HTTPException(
                CAP_STATUS, _companies_sentence(adding, caps.companies, before, after)
            )
    if caps.terms_per_card is not None and terms_after is not None:
        before = _card_terms(conn, workspace, thesis_id)
        if refused(cap=caps.terms_per_card, before=before, after=terms_after):
            raise HTTPException(
                CAP_STATUS,
                _terms_sentence(caps.terms_per_card, before, terms_after, at_least=at_least),
            )

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Json

from domain.scopes import WorkspaceScope, workspace_filter
from domain.thesis import BasketMember, Catalyst, ExcludedName, KillCriterion, TermSetEntry, Thesis
from repositories import thesis_catalyst_repo
from repositories.mappers import (
    _row_to_basket_member,
    _row_to_catalyst,
    _row_to_kill,
    row_to_thesis,
    thesis_to_row,
)


class ThesisNotInWorkspace(LookupError):
    """``upsert`` was handed a thesis id that exists under ANOTHER workspace (the foreign-id overwrite guard). A
    caller answers 404 "thesis not found": it never learns that another workspace's id exists.
    """


def get(conn: psycopg.Connection, thesis_id: UUID, *, workspace: WorkspaceScope) -> Thesis | None:
    """Load a Thesis (with its children) by id, or None. Raw rows never escape this package.

    ``workspace`` is REQUIRED: the caller's workspace id (a thesis in another workspace reads as None — the API's
    404), or ``domain.scopes.WORKSPACE_ANY`` for system code (the nightly, the CLIs, the replay harness).
    """
    found = _get_many(conn, [thesis_id], workspace=workspace)
    return found[0] if found else None


def _get_many(
    conn: psycopg.Connection, thesis_ids: Sequence[UUID], *, workspace: WorkspaceScope
) -> list[Thesis]:
    """Load the theses ``thesis_ids`` names, each with its children, in six queries however many
    ids: the single load path behind ``get`` and ``list_all``. Children keep ``get``'s order; an id
    missing or in another workspace is absent; the answer keeps the caller's order. Read-only."""
    ids = list(thesis_ids)
    if not ids:
        return []
    clause, params = workspace_filter(workspace)
    with conn.cursor() as cur:
        cur.execute(f"SELECT * FROM thesis WHERE id = ANY(%s){clause}", (ids, *params))
        theses = {t["id"]: t for t in cur.fetchall()}
        if not theses:
            return []
        found = list(theses)
        cur.execute(
            "SELECT * FROM basket_member WHERE thesis_id = ANY(%s) ORDER BY thesis_id, ordinal",
            (found,),
        )
        basket = cur.fetchall()
        cur.execute(
            "SELECT * FROM evidence WHERE thesis_id = ANY(%s) ORDER BY thesis_id, ordinal", (found,)
        )
        evidence = cur.fetchall()
        cur.execute(
            "SELECT * FROM catalyst WHERE thesis_id = ANY(%s) ORDER BY thesis_id, ordinal", (found,)
        )
        catalysts = cur.fetchall()
        cur.execute(
            "SELECT * FROM kill_criterion WHERE thesis_id = ANY(%s) ORDER BY thesis_id, ordinal",
            (found,),
        )
        kills = cur.fetchall()
        cur.execute(
            "SELECT * FROM thesis_exclusion WHERE thesis_id = ANY(%s) "
            "ORDER BY thesis_id, recorded_at, id",
            (found,),
        )
        exclusions = cur.fetchall()
    children: list[dict[UUID, list[dict[str, Any]]]] = []
    for rows in (basket, evidence, catalysts, kills, exclusions):
        by_thesis: dict[UUID, list[dict[str, Any]]] = {tid: [] for tid in found}
        for r in rows:
            by_thesis[r["thesis_id"]].append(r)
        children.append(by_thesis)
    return [
        row_to_thesis(
            theses[tid],
            children[0][tid],
            children[1][tid],
            children[2][tid],
            children[3][tid],
            children[4][tid],
        )
        for tid in ids
        if tid in theses
    ]


def get_asof(
    conn: psycopg.Connection,
    thesis_id: UUID,
    known_at: datetime | None,
    *,
    workspace: WorkspaceScope,
    loaded_thesis: Thesis | None = None,
) -> Thesis | None:
    """Load a Thesis with its basket roster as known at ``known_at`` (None -> now): the body and
    other children load live via ``get``, then the basket is replaced by the latest
    ``basket_snapshot`` with ``taken_at <= known_at`` (invariant #1); with none, the live roster
    stays. A ``loaded_thesis`` matching ``thesis_id`` is copied instead of re-running ``get``. The
    caller owns the transaction."""
    if loaded_thesis is not None and loaded_thesis.id == thesis_id:
        thesis = loaded_thesis.model_copy(deep=True)
    else:
        thesis = get(conn, thesis_id, workspace=workspace)
    if thesis is None:
        return None
    with conn.cursor() as cur:
        cur.execute(
            "SELECT members FROM basket_snapshot "
            "WHERE thesis_id = %s AND taken_at <= COALESCE(%s, now()) "
            "ORDER BY taken_at DESC, id DESC LIMIT 1",
            (thesis_id, known_at),
        )
        row = cur.fetchone()
    if row is not None:
        # jsonb comes back as list[dict]; sort by the stored ordinal (mirrors get's ORDER BY ordinal)
        # and rebuild through the SAME mapper get uses, so the reconstructed members are byte-identical.
        members = sorted(row["members"], key=lambda b: b["ordinal"])
        thesis.basket = [_row_to_basket_member(b) for b in members]
    return thesis


def snapshots_asof_for(
    conn: psycopg.Connection, thesis_ids: Sequence[UUID], known_at: datetime | None
) -> dict[UUID, list[BasketMember]]:
    """``thesis_id -> roster`` as ``get_asof`` reads it at ``known_at``, for many theses in one
    query, by the same predicate, pick, order and mapper. A thesis with no qualifying snapshot is
    absent (the caller keeps the live roster). Read-only."""
    ids = list(thesis_ids)
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (thesis_id) thesis_id, members FROM basket_snapshot "
            "WHERE thesis_id = ANY(%s) AND taken_at <= COALESCE(%s, now()) "
            "ORDER BY thesis_id, taken_at DESC, id DESC",
            (ids, known_at),
        )
        rows = cur.fetchall()
    return {
        r["thesis_id"]: [
            _row_to_basket_member(m) for m in sorted(r["members"], key=lambda b: b["ordinal"])
        ]
        for r in rows
    }


def snapshot_exists_asof(
    conn: psycopg.Connection, thesis_id: UUID, known_at: datetime | None
) -> bool:
    """Did this thesis have a roster snapshot at ``known_at``? The label half of ``get_asof``, which
    falls back to the live roster invisibly: a replay window before the snapshot table is a labeled
    counterfactual on membership. Same predicate as ``get_asof`` (``snapshot_taken_at_asof``).
    Read-only."""
    return snapshot_taken_at_asof(conn, thesis_id, known_at) is not None


def snapshot_taken_at_asof(
    conn: psycopg.Connection, thesis_id: UUID, known_at: datetime | None
) -> datetime | None:
    """Which roster snapshot ``get_asof`` reads at ``known_at`` (its ``taken_at``), or ``None`` when
    it falls back to the live roster. The same predicate and pick as ``get_asof``, so the label
    never names a different snapshot than the assembly read. Read-only."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT taken_at FROM basket_snapshot "
            "WHERE thesis_id = %s AND taken_at <= COALESCE(%s, now()) "
            "ORDER BY taken_at DESC, id DESC LIMIT 1",
            (thesis_id, known_at),
        )
        row = cur.fetchone()
    return row["taken_at"] if row is not None else None


def basket_size_asof(
    conn: psycopg.Connection, thesis_id: UUID, known_at: datetime | None, *, live_fallback: int
) -> int:
    """The roster count as known at ``known_at``: ``jsonb_array_length`` of the latest snapshot by
    ``get_asof``'s predicate, without hydrating the thesis. ``live_fallback`` (the caller's
    ``len(thesis.basket)``) when no qualifying snapshot exists. ``known_at`` None -> now. Read-only.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT jsonb_array_length(members) AS n FROM basket_snapshot "
            "WHERE thesis_id = %s AND taken_at <= COALESCE(%s, now()) "
            "ORDER BY taken_at DESC, id DESC LIMIT 1",
            (thesis_id, known_at),
        )
        row = cur.fetchone()
    return row["n"] if row is not None else live_fallback


def basket_sizes_asof(
    conn: psycopg.Connection, thesis_ids: Sequence[UUID], known_at: datetime | None
) -> dict[UUID, int]:
    """Batch form of ``basket_size_asof``: ``thesis_id -> roster count`` as known at ``known_at`` in
    ONE query. Uses the identical ``taken_at <= COALESCE(known_at, now())`` predicate and
    ``taken_at DESC, id DESC`` pick as ``basket_size_asof`` / ``get_asof`` (no lookahead, #1). Theses
    with no qualifying snapshot are absent so the caller falls back to the live roster count
    (``live_fallback``). Read-only; the caller owns the transaction."""
    ids = list(dict.fromkeys(thesis_ids))
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (thesis_id) thesis_id, jsonb_array_length(members) AS n "
            "FROM basket_snapshot "
            "WHERE thesis_id = ANY(%s) AND taken_at <= COALESCE(%s, now()) "
            "ORDER BY thesis_id, taken_at DESC, id DESC",
            (ids, known_at),
        )
        return {r["thesis_id"]: r["n"] for r in cur.fetchall()}


def _member_to_snapshot(ordinal: int, m: BasketMember) -> dict[str, Any]:
    """One basket member as a JSON-native snapshot object, with the same keys and types the
    migration seed builds, so ``md5(members::text)`` agrees across the seed and this write;
    ``get_asof`` round-trips it. ``context_role`` is emitted only when set, so a role-less roster's
    hash stays the same and an unchanged re-promote appends no snapshot."""
    out: dict[str, Any] = {
        "ordinal": ordinal,
        "ticker": m.ticker,
        "role": m.role,
        "security_id": str(m.security_id) if m.security_id is not None else None,
        "detail": m.detail,
        "segment": m.segment,
        "thesis_fit": m.thesis_fit,
        "conviction": m.conviction,
        "surfaced_terms": list(m.surfaced_terms),
        "authored_by": m.authored_by.value,
        "signed_off": m.signed_off,
    }
    if m.context_role is not None:
        out["context_role"] = m.context_role.value
    return out


def _write_basket_snapshot(cur: psycopg.Cursor, thesis: Thesis, tenant_id: UUID) -> None:
    """Append a ``basket_snapshot`` row for the roster ``upsert`` just wrote, skipped when its
    ``content_hash`` (``md5(members::text)``, computed by Postgres) equals the thesis's latest
    snapshot, so an unchanged re-promote does not grow the table. Same cursor and transaction as the
    upsert."""
    members = [_member_to_snapshot(i, m) for i, m in enumerate(thesis.basket)]
    cur.execute(
        """
        INSERT INTO basket_snapshot (id, tenant_id, thesis_id, taken_at, members, content_hash)
        SELECT gen_random_uuid(), %(tenant)s, %(tid)s, now(), m.members, md5(m.members::text)
        FROM (SELECT %(members)s::jsonb AS members) m
        WHERE md5(m.members::text) IS DISTINCT FROM (
            SELECT content_hash FROM basket_snapshot
            WHERE thesis_id = %(tid)s ORDER BY taken_at DESC, id DESC LIMIT 1
        )
        """,
        {"tenant": tenant_id, "tid": thesis.id, "members": Json(members)},
    )


def set_term_set(conn: psycopg.Connection, thesis_id: UUID, term_set: list[TermSetEntry]) -> None:
    """Persist the thesis's tiered discovery term set: the sole writer of ``thesis.term_set``, a
    narrow single-column UPDATE. Not part of ``upsert``, so a promote cannot blank it. Overwrites
    the whole set. The caller owns the transaction."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE thesis SET term_set = %s, updated_at = now() WHERE id = %s",
            (Json([e.model_dump(mode="json") for e in term_set]), thesis_id),
        )


def set_surfaced_terms(
    conn: psycopg.Connection, thesis_id: UUID, terms_by_security: dict[UUID, list[str]]
) -> None:
    """Freeze per-member ``surfaced_terms`` for the given members: a per-member UPDATE of that column
    alone, so no other member field changes. A ``security_id`` with no matching row updates nothing. No
    caller now; kept because this module is an editions engine source. The caller owns the transaction.
    """
    with conn.cursor() as cur:
        for sid, terms in terms_by_security.items():
            cur.execute(
                "UPDATE basket_member SET surfaced_terms = %s "
                "WHERE thesis_id = %s AND security_id = %s",
                (terms, thesis_id, sid),  # psycopg adapts list[str] <-> text[]
            )


class CountingCatalystRemoval(RuntimeError):
    """The wipe guard: a new catalyst list would drop the calendar row of an entry that still counts
    toward the call (``fact_thesis_catalyst``). Nothing was written. The message names each entry in
    plain words; the list route answers 409 with it."""

    def __init__(self, labels: list[str]) -> None:
        self.labels = labels
        super().__init__(
            " ".join(
                f"“{label}” counts toward the call. Turn that off before removing it."
                for label in labels
            )
        )


def set_catalysts(
    conn: psycopg.Connection,
    thesis_id: UUID,
    catalysts: list[Catalyst],
    *,
    tenant_id: UUID,
    user_id: UUID | None = None,
) -> None:
    """Persist the thesis's narrative catalysts: the sole writer of the ``catalyst`` table,
    full-list replace, not part of ``upsert``. Each row keeps the id it carries; an id on another
    card raises ``ValueError``. Dropping the row of a counting entry raises
    ``CountingCatalystRemoval`` before any write. A label edit on a counting row appends a version
    through ``thesis_catalyst_repo.append_version`` in the same transaction."""
    ids = [c.id for c in catalysts]
    if len(set(ids)) != len(ids):
        raise ValueError("a catalyst id appears more than once in the list")
    current = {r["entry_id"]: r for r in thesis_catalyst_repo.current(conn, thesis_id)}
    counting = {eid for eid, r in current.items() if r["counts"]}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, label FROM catalyst WHERE thesis_id = %s ORDER BY ordinal", (thesis_id,)
        )
        existing = {r["id"]: r["label"] for r in cur.fetchall()}
        if ids:
            cur.execute(
                "SELECT 1 FROM catalyst WHERE id = ANY(%s) AND thesis_id <> %s LIMIT 1",
                (ids, thesis_id),
            )
            if cur.fetchone() is not None:
                raise ValueError("a catalyst id belongs to another card")
    kept = set(ids)
    dropped = [eid for eid in existing if eid in counting and eid not in kept]
    if dropped:
        raise CountingCatalystRemoval([existing[eid] for eid in dropped])
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("DELETE FROM catalyst WHERE thesis_id = %s", (thesis_id,))
        for i, c in enumerate(catalysts):
            cur.execute(
                """INSERT INTO catalyst
                   (id, tenant_id, thesis_id, label, kind, when_date, when_label, ordinal)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (c.id, tenant_id, thesis_id, c.label, c.kind, c.when_date, c.when_label, i),
            )
        for c in catalysts:
            prev = current.get(c.id)
            if c.id in counting and prev is not None and prev["label"] != c.label.strip():
                thesis_catalyst_repo.append_version(
                    conn,
                    thesis_id,
                    c.id,
                    counts=True,
                    grade=prev["grade"],
                    security_ids=prev["security_ids"],
                    citation=prev["citation"],
                    relevant_until=prev["relevant_until"],
                    label=c.label,
                    user_id=user_id,
                )


def set_kill_criteria(
    conn: psycopg.Connection, thesis_id: UUID, kills: list[KillCriterion], *, tenant_id: UUID
) -> None:
    """Persist the thesis's kill criteria (the counter-case's documented "what would kill this").
    The SOLE writer of the ``kill_criterion`` child table — same structural wipe-guard as
    ``set_catalysts``. Full-list replace; the caller owns the transaction."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM kill_criterion WHERE thesis_id = %s", (thesis_id,))
        for i, k in enumerate(kills):
            cur.execute(
                """INSERT INTO kill_criterion (id, tenant_id, thesis_id, text, ordinal)
                   VALUES (%s, %s, %s, %s, %s)""",
                (k.id, tenant_id, thesis_id, k.text, i),
            )


def set_exclusions(
    conn: psycopg.Connection, thesis_id: UUID, exclusions: list[ExcludedName], *, tenant_id: UUID
) -> None:
    """Persist the thesis's exclusion set (the operator's no per name, with an optional reason): the
    sole writer of ``thesis_exclusion``, full-list replace, not part of ``upsert``. Discovery never
    reads it (invariant #9). The caller owns the transaction."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM thesis_exclusion WHERE thesis_id = %s", (thesis_id,))
        for e in exclusions:
            cur.execute(
                """INSERT INTO thesis_exclusion (tenant_id, thesis_id, security_id, ticker, reason)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (thesis_id, security_id) DO NOTHING""",
                (tenant_id, thesis_id, e.security_id, e.ticker, e.reason),
            )


def entries_for(
    conn: psycopg.Connection, thesis_ids: Iterable[UUID]
) -> dict[UUID, tuple[list[Catalyst], list[KillCriterion], list[ExcludedName]]]:
    """``thesis_id -> (catalysts, kill criteria, exclusions)`` as they stand now, in ``get``'s
    order: a card with none has empty lists, an unknown id is absent. None of their writers writes a
    ``basket_snapshot``, so a reader caching a roster by snapshot reads these live. Read-only."""
    ids = list(thesis_ids)
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM thesis WHERE id = ANY(%s)", (ids,))
        known = [r["id"] for r in cur.fetchall()]
        cur.execute(
            "SELECT * FROM catalyst WHERE thesis_id = ANY(%s) ORDER BY thesis_id, ordinal", (ids,)
        )
        cats = cur.fetchall()
        cur.execute(
            "SELECT * FROM kill_criterion WHERE thesis_id = ANY(%s) ORDER BY thesis_id, ordinal",
            (ids,),
        )
        kills = cur.fetchall()
        cur.execute(
            "SELECT * FROM thesis_exclusion WHERE thesis_id = ANY(%s) "
            "ORDER BY thesis_id, recorded_at, id",
            (ids,),
        )
        excl = cur.fetchall()
    out: dict[UUID, tuple[list[Catalyst], list[KillCriterion], list[ExcludedName]]] = {
        i: ([], [], []) for i in known
    }
    for c in cats:
        out[c["thesis_id"]][0].append(_row_to_catalyst(c))
    for k in kills:
        out[k["thesis_id"]][1].append(_row_to_kill(k))
    for e in excl:
        out[e["thesis_id"]][2].append(
            ExcludedName(security_id=e["security_id"], ticker=e["ticker"], reason=e["reason"])
        )
    return out


def list_all(
    conn: psycopg.Connection, *, workspace: WorkspaceScope, include_archived: bool = False
) -> list[Thesis]:
    """Every thesis, fully loaded, by name. Archived theses are excluded unless
    ``include_archived``. ``workspace`` is required: the caller's, or ``WORKSPACE_ANY`` for the
    nightly's walk and the CLIs."""
    clause, params = workspace_filter(workspace)
    where = "TRUE" if include_archived else "archived_at IS NULL"
    with conn.cursor() as cur:
        cur.execute(f"SELECT id FROM thesis WHERE {where}{clause} ORDER BY name", params)
        ids = [r["id"] for r in cur.fetchall()]
    return _get_many(conn, ids, workspace=workspace)


def created_at_for(
    conn: psycopg.Connection, thesis_ids: Iterable[UUID], *, workspace: WorkspaceScope
) -> dict[UUID, datetime]:
    """``thesis_id -> created_at`` (an aware instant) for the ids given; an unknown id or one in
    another workspace is absent. ``upsert`` never names the column, so it is stable for the row's
    life: ``pipeline.backfill``'s existence gate. Read-only."""
    ids = list(thesis_ids)
    if not ids:
        return {}
    clause, params = workspace_filter(workspace)
    with conn.cursor() as cur:
        cur.execute(f"SELECT id, created_at FROM thesis WHERE id = ANY(%s){clause}", (ids, *params))
        return {r["id"]: r["created_at"] for r in cur.fetchall()}


def lifespans(conn: psycopg.Connection, *, workspace: WorkspaceScope) -> list[dict]:
    """``{id, created_at, archived_at}`` for EVERY thesis, archived ones included (all tenants, like the
    cron's walk) — the per-(thesis, night) coverage read's roster (M1, ``pipeline/night_coverage.py``):
    which theses a given night's pass was due to record. Both columns are ``timestamptz`` (aware);
    ``archived_at`` is ``NULL`` for a live thesis. Read-only. ``workspace`` as ``list_all``."""
    clause, params = workspace_filter(workspace)
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT id, created_at, archived_at FROM thesis WHERE TRUE{clause} ORDER BY id", params
        )
        return list(cur.fetchall())


def set_archived(conn: psycopg.Connection, thesis_id: UUID, archived: bool) -> None:
    """Archive (never delete) or restore a thesis: the sole writer of ``archived_at``; ``upsert``
    never names it. Archiving re-stamps the time. The caller owns the transaction."""
    stamp = "now()" if archived else "NULL"
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE thesis SET archived_at = {stamp}, updated_at = now() WHERE id = %s",
            (thesis_id,),
        )


def set_meta_index(conn: psycopg.Connection, thesis_id: UUID, on: bool) -> None:
    """Mark or unmark a thesis as a meta index card: the sole writer of ``meta_index``; ``upsert``
    never names it. On, none of the card's names count toward the call
    (``domain.thesis.voting_thesis``). Idempotent. The caller owns the transaction."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE thesis SET meta_index = %s, updated_at = now() WHERE id = %s",
            (bool(on), thesis_id),
        )


def upsert(conn: psycopg.Connection, thesis: Thesis) -> None:
    """Insert or update a thesis: the basket is replaced, evidence is append-only, catalysts and
    kill criteria are untouched (their own writers own them), and a roster snapshot is appended. A
    thesis id that exists under another tenant raises ``ThesisNotInWorkspace`` with nothing written.
    The caller owns the transaction."""
    row = thesis_to_row(thesis)
    tid = thesis.id
    tenant = row["tenant_id"]
    with conn.cursor() as cur:
        cur.execute("SELECT tenant_id FROM thesis WHERE id = %s FOR UPDATE", (tid,))
        existing = cur.fetchone()
        if existing is not None and existing["tenant_id"] != tenant:
            raise ThesisNotInWorkspace(f"thesis {tid} is not in workspace {tenant}")
        cur.execute(
            """
            INSERT INTO thesis (id, tenant_id, parent_id, name, narrative, ticker,
                position_entry_price, position_current_price, position_opened_on, segments)
            VALUES (%(id)s, %(tenant_id)s, %(parent_id)s, %(name)s, %(narrative)s, %(ticker)s,
                %(position_entry_price)s, %(position_current_price)s, %(position_opened_on)s, %(segments)s)
            ON CONFLICT (id) DO UPDATE SET
                parent_id = EXCLUDED.parent_id,
                name = EXCLUDED.name,
                narrative = EXCLUDED.narrative,
                ticker = EXCLUDED.ticker,
                position_entry_price = EXCLUDED.position_entry_price,
                position_current_price = EXCLUDED.position_current_price,
                position_opened_on = EXCLUDED.position_opened_on,
                segments = EXCLUDED.segments,
                updated_at = now()
            """,
            row,
        )
        cur.execute("DELETE FROM basket_member WHERE thesis_id = %s", (tid,))
        for i, m in enumerate(thesis.basket):
            cur.execute(
                """INSERT INTO basket_member
                   (tenant_id, thesis_id, ordinal, ticker, role, security_id, detail,
                    segment, thesis_fit, conviction, surfaced_terms, authored_by, signed_off,
                    context_role)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    tenant,
                    tid,
                    i,
                    m.ticker,
                    m.role,
                    m.security_id,
                    m.detail,
                    m.segment,
                    m.thesis_fit,
                    m.conviction,
                    m.surfaced_terms,  # psycopg adapts list[str] <-> text[]
                    m.authored_by.value,
                    m.signed_off,
                    m.context_role.value if m.context_role is not None else None,
                ),
            )
        # evidence is append-only: add new rows, never modify/remove existing ones
        for i, e in enumerate(thesis.evidence):
            cur.execute(
                """INSERT INTO evidence (id, tenant_id, thesis_id, kind, label, ref, date_label, ordinal)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO NOTHING""",
                (e.id, tenant, tid, e.kind, e.label, e.ref, e.date_label, i),
            )
        # freeze the roster just written as a point-in-time snapshot (deduped when unchanged),
        # ATOMIC with this upsert. get_asof(known_at) reads it back so a past-dated recompute runs
        # on the roster as it was known then. Roster metadata only, never a call input.
        _write_basket_snapshot(cur, thesis, tenant)

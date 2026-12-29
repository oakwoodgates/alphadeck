from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from datetime import date, datetime
from typing import Any, NamedTuple
from uuid import UUID

import psycopg
from psycopg.types.json import Json

from db.session import DEFAULT_TENANT_ID
from domain.call import CallCard
from domain.scopes import WORKSPACE_ANY, WorkspaceScope, workspace_filter
from repositories.mappers import call_to_row, row_to_call


def append(
    conn: psycopg.Connection,
    card: CallCard,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    *,
    ingest_fresh: bool | None = None,
    ingest_errors: int | None = None,
    reconstructed: bool = False,
    config_hash: str | None = None,
    code_sha: str | None = None,
    run_kind: str | None = None,
) -> UUID:
    """Append an assembled CallCard to the write-only accountability log under ``tenant_id``; not
    the read path. ``ingest_fresh`` / ``ingest_errors`` (ingest health), ``reconstructed`` (a
    ``pipeline.backfill`` row) and ``config_hash`` / ``code_sha`` / ``run_kind`` (run identity) are
    provenance stamped beside the card, never inside it, so they cannot fake a change in
    ``_canonical``. ``None`` = not supplied, never fabricated. The caller owns the transaction."""
    row = call_to_row(card, tenant_id)
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO calls
                   (tenant_id, thesis_id, asof, state, verdict, card, ingest_fresh, ingest_errors,
                    reconstructed, config_hash, code_sha, run_kind)
               VALUES (%(tenant_id)s, %(thesis_id)s, %(asof)s, %(state)s, %(verdict)s, %(card)s,
                       %(ingest_fresh)s, %(ingest_errors)s, %(reconstructed)s,
                       %(config_hash)s, %(code_sha)s, %(run_kind)s)
               RETURNING id""",
            {
                **row,
                "card": Json(row["card"]),
                "ingest_fresh": ingest_fresh,
                "ingest_errors": ingest_errors,
                "reconstructed": reconstructed,
                "config_hash": config_hash,
                "code_sha": code_sha,
                "run_kind": run_kind,
            },
        )
        return cur.fetchone()["id"]


def _canonical(card: CallCard) -> str:
    """A deterministic, order-independent serialization for the change-compare: dict keys and list
    elements sorted and floats rounded, so a pure reorder or jsonb float noise never reads as a
    change (a meaningful reorder always comes with a changed field)."""

    def norm(x: Any) -> Any:
        if isinstance(x, dict):
            return {k: norm(x[k]) for k in sorted(x)}
        if isinstance(x, list):
            return sorted(
                (norm(e) for e in x), key=lambda e: json.dumps(e, sort_keys=True, default=str)
            )
        if isinstance(x, float):
            return round(x, 9)
        return x

    return json.dumps(norm(card.model_dump(mode="json")), sort_keys=True, default=str)


class _ReadPrior:
    """The sentinel type of ``record_if_changed``'s ``prior`` default: read the prior row here."""

    def __repr__(self) -> str:
        return "READ_PRIOR"


READ_PRIOR: Any = _ReadPrior()


def record_if_changed(
    conn: psycopg.Connection,
    card: CallCard,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    *,
    ingest_fresh: bool | None = None,
    ingest_errors: int | None = None,
    reconstructed: bool = False,
    config_hash: str | None = None,
    code_sha: str | None = None,
    run_kind: str | None = None,
    prior: CallCard | None = READ_PRIOR,
) -> bool:
    """Append the call-of-record for ``(thesis, card.asof)`` only when none exists for that as-of or
    the latest differs in substance (``_canonical``); returns whether it appended. The log is
    immutable, so this reads, compares, then appends; the provenance stamps are not compared.
    ``prior`` hands over a row already read (``None`` = none at ``card.asof``); one dated another
    night raises ``ValueError``."""
    if prior is READ_PRIOR:
        prior = latest_at_or_before(conn, card.thesis_id, card.asof)
        if prior is not None and prior.asof != card.asof:
            prior = None
    elif prior is not None and prior.asof != card.asof:
        raise ValueError(
            f"record_if_changed: the supplied prior is dated {prior.asof}, the card {card.asof}"
        )
    if prior is not None and _canonical(prior) == _canonical(card):
        return False
    append(
        conn,
        card,
        tenant_id,
        ingest_fresh=ingest_fresh,
        ingest_errors=ingest_errors,
        reconstructed=reconstructed,
        config_hash=config_hash,
        code_sha=code_sha,
        run_kind=run_kind,
    )
    return True


def record_edge(conn: psycopg.Connection, *, tenant_id: UUID | None = None) -> date | None:
    """The record's edge: the latest call-of-record ``asof`` (all tenants, or one with
    ``tenant_id``), or ``None`` when the log is empty. Every completed daily pass advances it, so a
    stuck edge means the cron is not completing. Read-only."""
    with conn.cursor() as cur:
        if tenant_id is None:
            cur.execute("SELECT MAX(asof) AS edge FROM calls")
        else:
            cur.execute("SELECT MAX(asof) AS edge FROM calls WHERE tenant_id = %s", (tenant_id,))
        return cur.fetchone()["edge"]


def record_first(conn: psycopg.Connection, *, tenant_id: UUID | None = None) -> date | None:
    """The record's FIRST as-of — ``MIN(asof)`` across every thesis (``record_edge``'s mirror), or
    ``None`` when the log is empty. The hole-aware freshness read's lower bound: a night before the
    record began is pre-history, never a "missed" run. ``tenant_id`` narrows it to ONE workspace's record
    (the Scoreboard's Edition 0 descriptor, V2 W8a); ``None`` keeps the platform-wide read. Read-only.
    """
    with conn.cursor() as cur:
        if tenant_id is None:
            cur.execute("SELECT MIN(asof) AS first FROM calls")
        else:
            cur.execute("SELECT MIN(asof) AS first FROM calls WHERE tenant_id = %s", (tenant_id,))
        return cur.fetchone()["first"]


def record_start(conn: psycopg.Connection, *, tenant_id: UUID) -> date | None:
    """Where one workspace's record starts: the earliest ``asof`` of a non-reconstructed ``calls``
    row in that workspace, or ``None`` when it holds none yet. Read-only."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT MIN(asof) AS first FROM calls WHERE tenant_id = %s AND NOT reconstructed",
            (tenant_id,),
        )
        return cur.fetchone()["first"]


def recorded_asof_stamps(conn: psycopg.Connection, *, since: date) -> dict[date, datetime]:
    """``asof -> MAX(recorded_at)`` for every as-of with a call-of-record on or after ``since`` (all
    tenants): the hole-aware freshness read's input. The caller treats a night as covered only when
    some row was recorded at or after that night's run time, so a daytime row alone does not cover
    it; the comparison lives with the caller. Reconstructed rows count. Read-only."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT asof, max(recorded_at) AS recorded_at FROM calls "
            "WHERE asof >= %s GROUP BY asof",
            (since,),
        )
        return {r["asof"]: r["recorded_at"] for r in cur.fetchall()}


def thesis_night_stamps(conn: psycopg.Connection, *, asofs: Sequence[date]) -> list[dict]:
    """Every ``calls`` row's ``{thesis_id, asof, reconstructed, recorded_at}`` for the as-ofs in
    ``asofs`` (all tenants): the per-(thesis, night) coverage read. Every row, never the deduped
    read, so the caller can tell an on-time row from a later catch-up row for the same night.
    Read-only."""
    if not asofs:
        return []
    with conn.cursor() as cur:
        cur.execute(
            "SELECT thesis_id, asof, reconstructed, recorded_at FROM calls WHERE asof = ANY(%s)",
            (list(asofs),),
        )
        return list(cur.fetchall())


def list_for_thesis(conn: psycopg.Connection, thesis_id: UUID) -> list[CallCard]:
    """Every logged card for a thesis, oldest first — the full append-only history (accountability
    inspection), never the serve path (the API recomputes from facts).
    """
    with conn.cursor() as cur:
        cur.execute("SELECT card FROM calls WHERE thesis_id = %s ORDER BY seq", (thesis_id,))
        return [row_to_call(r) for r in cur.fetchall()]


def _reconstructed_clause(include_reconstructed: bool) -> str:
    """The one honest filter (migration 0042): with ``include_reconstructed=False`` a row written by
    ``pipeline.backfill`` is dropped BEFORE the per-as-of dedup, so on a night that carries both a
    nightly row and a later reconstruction the NIGHTLY row wins — never a silent swap to the
    reconstruction. Applied inside the WHERE, so DISTINCT ON never sees the excluded rows."""
    return "" if include_reconstructed else " AND NOT reconstructed"


def _ids_clause(exclude_call_ids: Collection[UUID]) -> tuple[str, tuple]:
    """The late-row filter: the ``calls`` rows whose ids are given are dropped inside the WHERE,
    before the per-as-of dedup, so ``DISTINCT ON`` picks among the rest. Which rows are late is the
    caller's judgment. Returns ``(sql, params)``; no ids = ``("", ())``."""
    ids = list(exclude_call_ids)
    if not ids:
        return "", ()
    return " AND NOT (calls.id = ANY(%s))", (ids,)


def call_stamps(
    conn: psycopg.Connection,
    *,
    thesis_id: UUID | None = None,
    thesis_ids: Sequence[UUID] | None = None,
    upto: date | None = None,
    asofs: Sequence[date] | None = None,
    workspace: WorkspaceScope = WORKSPACE_ANY,
) -> list[dict]:
    """Every ``calls`` row's ``{id, seq, thesis_id, thesis_name, asof, reconstructed, recorded_at}``
    for one thesis, a batch, or ledger-wide (scoped to ``workspace``), optionally capped at ``upto``
    or limited to ``asofs`` (empty ``asofs`` or ``thesis_ids`` reads nothing), ordered ``asof,
    thesis, seq``. Every row, never the deduped read; stamps only. Read-only."""
    if (asofs is not None and not asofs) or (thesis_ids is not None and not thesis_ids):
        return []
    where, params = ["TRUE"], []
    if thesis_id is not None:
        where.append("c.thesis_id = %s")
        params.append(thesis_id)
    if thesis_ids is not None:
        where.append("c.thesis_id = ANY(%s)")
        params.append(list(dict.fromkeys(thesis_ids)))
    if upto is not None:
        where.append("c.asof <= %s")
        params.append(upto)
    if asofs is not None:
        where.append("c.asof = ANY(%s)")
        params.append(list(asofs))
    ws_sql, ws_params = workspace_filter(workspace, "c.tenant_id")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT c.id, c.seq, c.thesis_id, t.name AS thesis_name, c.asof, c.reconstructed, "
            "c.recorded_at FROM calls c JOIN thesis t ON t.id = c.thesis_id WHERE "
            + " AND ".join(where)
            + ws_sql
            + " ORDER BY c.asof, c.thesis_id, c.seq",
            [*params, *ws_params],
        )
        return list(cur.fetchall())


def latest_for_thesis(
    conn: psycopg.Connection,
    thesis_id: UUID,
    *,
    include_reconstructed: bool = True,
    exclude_call_ids: Collection[UUID] = (),
    drop_card_keys: Sequence[str] = (),
) -> list[CallCard]:
    """The call of record at each ``asof`` (the latest append wins), newest first: the deduped read
    a scoreboard wants, never the serve path. ``include_reconstructed=False`` and
    ``exclude_call_ids`` drop rows before the dedup. ``drop_card_keys`` removes top-level card keys
    in SQL; the rows chosen are unchanged."""
    ids_sql, ids_params = _ids_clause(exclude_call_ids)
    card_sql, card_params = (
        ("card - %s::text[] AS card", (list(drop_card_keys),)) if drop_card_keys else ("card", ())
    )
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT DISTINCT ON (asof) {card_sql} FROM calls WHERE thesis_id = %s"
            + _reconstructed_clause(include_reconstructed)
            + ids_sql
            + " ORDER BY asof DESC, seq DESC",
            (*card_params, thesis_id, *ids_params),
        )
        return [row_to_call(r) for r in cur.fetchall()]


def latest_at_or_before(
    conn: psycopg.Connection,
    thesis_id: UUID,
    asof: date,
    *,
    recorded_before: datetime | None = None,
) -> CallCard | None:
    """The one newest call of record at or before ``asof`` for a thesis, or ``None``: the first row
    of ``latest_for_thesis``'s default read at or before ``asof``, without fetching the whole
    history. ``recorded_before`` drops the rows written at or after that instant first, so the
    answer is what the log said then. Read-only."""
    cut_sql, cut_params = (
        ("", ()) if recorded_before is None else (" AND recorded_at < %s", (recorded_before,))
    )
    with conn.cursor() as cur:
        cur.execute(
            "SELECT card FROM calls WHERE thesis_id = %s AND asof <= %s"
            + cut_sql
            + " ORDER BY asof DESC, seq DESC LIMIT 1",
            (thesis_id, asof, *cut_params),
        )
        row = cur.fetchone()
    return None if row is None else row_to_call(row)


def reconstructed_asofs(
    conn: psycopg.Connection,
    *,
    upto: date,
    workspace: WorkspaceScope = WORKSPACE_ANY,
) -> list[date]:
    """Every as-of on or before ``upto`` whose rows are all reconstructed, scoped to ``workspace``,
    ascending: the nights the record path has nothing honest for. A night with an honest row too is
    not listed. Read-only."""
    ws_sql, ws_params = workspace_filter(workspace, "tenant_id")
    with conn.cursor() as cur:
        cur.execute(
            "SELECT asof FROM calls WHERE asof <= %s"
            + ws_sql
            + " GROUP BY asof HAVING bool_and(reconstructed) ORDER BY asof",
            (upto, *ws_params),
        )
        return [r["asof"] for r in cur.fetchall()]


def ingest_health_for_thesis(
    conn: psycopg.Connection,
    thesis_id: UUID,
    *,
    include_reconstructed: bool = True,
    exclude_call_ids: Collection[UUID] = (),
) -> dict[date, tuple[bool | None, int | None]]:
    """The ingest-health stamp ``(ingest_fresh, ingest_errors)`` of the winning row per as-of, by
    the same dedup and the same ``include_reconstructed`` / ``exclude_call_ids`` as
    ``latest_for_thesis``, so it belongs to the scored row. ``(None, None)`` = not stamped. A narrow
    read because the stamps live off the card. Read-only."""
    ids_sql, ids_params = _ids_clause(exclude_call_ids)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (asof) asof, ingest_fresh, ingest_errors FROM calls "
            "WHERE thesis_id = %s"
            + _reconstructed_clause(include_reconstructed)
            + ids_sql
            + " ORDER BY asof DESC, seq DESC",
            (thesis_id, *ids_params),
        )
        return {r["asof"]: (r["ingest_fresh"], r["ingest_errors"]) for r in cur.fetchall()}


class RunIdentity(NamedTuple):
    """Which policy, which code, and which kind of run wrote one call-of-record row (migration 0044).
    All three ``None`` = a legacy row that predates the stamp — never coerced to a judgment."""

    config_hash: str | None
    code_sha: str | None
    run_kind: str | None


def run_identity_for_thesis(
    conn: psycopg.Connection,
    thesis_id: UUID,
    *,
    include_reconstructed: bool = True,
    exclude_call_ids: Collection[UUID] = (),
) -> dict[date, RunIdentity]:
    """The run identity ``(config_hash, code_sha, run_kind)`` of the winning row per as-of. Must
    keep the same winning-row rule and filters as ``ingest_health_for_thesis`` and
    ``latest_for_thesis``, so all three describe one row (a test asserts the same ``seq``).
    Read-only."""
    ids_sql, ids_params = _ids_clause(exclude_call_ids)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (asof) asof, config_hash, code_sha, run_kind FROM calls "
            "WHERE thesis_id = %s"
            + _reconstructed_clause(include_reconstructed)
            + ids_sql
            + " ORDER BY asof DESC, seq DESC",
            (thesis_id, *ids_params),
        )
        return {
            r["asof"]: RunIdentity(r["config_hash"], r["code_sha"], r["run_kind"])
            for r in cur.fetchall()
        }


class LatestCallRow(NamedTuple):
    """One winning ``calls`` row per ``(thesis_id, asof)`` for batched Scoreboard reads: carries the
    raw (optionally key-trimmed) card JSONB alongside the row's id, ingest-health stamp and run
    identity from the EXACT same winning row. Callers parse ``raw_card`` via ``parse_card()`` inside a
    per-thesis fault-isolation guard so one unreadable historical card never aborts sibling theses.
    """

    id: UUID
    thesis_id: UUID
    asof: date
    raw_card: Any
    ingest_fresh: bool | None
    ingest_errors: int | None
    identity: RunIdentity
    risk_signals_invalid: bool = False

    def parse_card(self) -> CallCard:
        if self.risk_signals_invalid:
            raise ValueError("malformed card: risk_signals must be a JSON array")
        return row_to_call({"card": self.raw_card})


def latest_records_for_theses(
    conn: psycopg.Connection,
    thesis_ids: Sequence[UUID],
    *,
    upto: date,
    include_reconstructed: bool = True,
    exclude_call_ids: Collection[UUID] = (),
    drop_card_keys: Sequence[str] = (),
) -> dict[UUID, list[LatestCallRow]]:
    """Batch form of ``latest_for_thesis``, ``ingest_health_for_thesis`` and
    ``run_identity_for_thesis`` in one query, ascending by ``asof``, capped at ``upto``, by the same
    winning-row rule, so card, stamp and identity come from one ``seq``. The card JSONB is left
    unvalidated for the caller. Read-only."""
    ids = list(dict.fromkeys(thesis_ids))
    if not ids:
        return {}
    ids_sql, ids_params = _ids_clause(exclude_call_ids)
    if drop_card_keys:
        card_sql = (
            "CASE WHEN jsonb_typeof(card) = 'object' THEN card - %s::text[] ELSE card END AS card"
        )
        card_params: tuple[Any, ...] = (list(drop_card_keys),)
    else:
        card_sql = "card"
        card_params = ()
    risk_check_sql = (
        "(jsonb_typeof(card) = 'object' AND card ? 'risk_signals' "
        "AND jsonb_typeof(card -> 'risk_signals') <> 'array') AS risk_signals_invalid"
        if "risk_signals" in drop_card_keys
        else "FALSE AS risk_signals_invalid"
    )
    out: dict[UUID, list[LatestCallRow]] = {tid: [] for tid in ids}
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT DISTINCT ON (thesis_id, asof) "
            f"id, thesis_id, asof, {card_sql}, ingest_fresh, ingest_errors, "
            f"config_hash, code_sha, run_kind, {risk_check_sql} "
            f"FROM calls WHERE thesis_id = ANY(%s) AND asof <= %s"
            + _reconstructed_clause(include_reconstructed)
            + ids_sql
            + " ORDER BY thesis_id, asof ASC, seq DESC",
            (*card_params, ids, upto, *ids_params),
        )
        for r in cur.fetchall():
            out[r["thesis_id"]].append(
                LatestCallRow(
                    id=r["id"],
                    thesis_id=r["thesis_id"],
                    asof=r["asof"],
                    raw_card=r["card"],
                    ingest_fresh=r["ingest_fresh"],
                    ingest_errors=r["ingest_errors"],
                    identity=RunIdentity(r["config_hash"], r["code_sha"], r["run_kind"]),
                    risk_signals_invalid=bool(r["risk_signals_invalid"]),
                )
            )
    return out


def risk_signals_for_calls(
    conn: psycopg.Connection,
    call_ids: Sequence[UUID],
    security_ids: Collection[UUID],
) -> dict[UUID, list[Any]]:
    """Selective Pass-2 read of ``card -> 'risk_signals'`` elements for the winning ``calls`` rows
    named by ``call_ids`` whose ``security_id`` is in ``security_ids``, preserving exact wire order
    (``WITH ORDINALITY``). Returns raw JSONB elements keyed by ``calls.id`` so callers validate each
    ``TriggerRef`` inside a per-thesis fault-isolation guard. Read-only."""
    cids = list(dict.fromkeys(call_ids))
    sids = sorted({str(sid).lower() for sid in security_ids})
    if not cids or not sids:
        return {}
    out: dict[UUID, list[Any]] = {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT c.id, r.elem AS risk_signal "
            "FROM calls c "
            "CROSS JOIN LATERAL jsonb_array_elements("
            "  CASE WHEN jsonb_typeof(c.card) = 'object' "
            "        AND jsonb_typeof(c.card -> 'risk_signals') = 'array' "
            "       THEN c.card -> 'risk_signals' ELSE '[]'::jsonb END"
            ") WITH ORDINALITY AS r(elem, ord) "
            "WHERE c.id = ANY(%s::uuid[]) "
            "  AND lower(r.elem ->> 'security_id') = ANY(%s::text[]) "
            "ORDER BY c.id, r.ord",
            (cids, sids),
        )
        for row in cur.fetchall():
            out.setdefault(row["id"], []).append(row["risk_signal"])
    return out


# --- the record in effect on a night (one query for a batch of theses) -------------------------------------

# "In effect at D" = the greatest (asof, seq) with asof <= D, one row per thesis. Lifted from the Hot Board and
# Forming Quietly dashboards (they held byte-identical copies); the Theme Leaderboard keeps its own read.
_IN_EFFECT_SQL = (
    "SELECT DISTINCT ON (thesis_id) thesis_id, asof, seq, reconstructed, recorded_at, card FROM calls "
    "WHERE thesis_id = ANY(%s) AND asof <= %s ORDER BY thesis_id, asof DESC, seq DESC"
)


class Recorded(NamedTuple):
    """One ``calls`` row in effect on a night: its own night (``asof``), its insertion order (``seq``), whether
    ``pipeline.backfill`` wrote it (``reconstructed``), when our store wrote it (``recorded_at``: bookkeeping,
    never the history gate) and the card."""

    asof: date
    seq: int
    reconstructed: bool
    recorded_at: datetime
    card: CallCard


def in_effect_for(
    conn: psycopg.Connection, thesis_ids: Collection[UUID], asof: date
) -> dict[UUID, Recorded]:
    """The recorded card in effect at ``asof`` per thesis (the greatest ``(asof, seq)`` with ``asof <=`` the
    as-of), in ONE query; a thesis with no row by then is absent. A plain SELECT: it writes nothing.
    """
    ids = list(thesis_ids)
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(_IN_EFFECT_SQL, (ids, asof))
        return {
            r["thesis_id"]: Recorded(
                asof=r["asof"],
                seq=r["seq"],
                reconstructed=r["reconstructed"],
                recorded_at=r["recorded_at"],
                card=CallCard.model_validate(r["card"]),
            )
            for r in cur.fetchall()
        }

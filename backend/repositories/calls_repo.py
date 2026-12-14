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
    """Append an assembled CallCard to the write-only accountability log, under ``tenant_id`` (the call of
    record lands in the thesis's tenant). NOT the read path — the API recomputes the card live from facts.
    The caller owns the transaction (commit/rollback).

    ``tenant_id`` defaults to the demo tenant (a test/seed convenience, like the ingest fns); the production
    write path (``call_for_thesis``) always passes ``thesis.tenant_id`` explicitly, so the call of record can
    never land in the wrong tenant on that path.

    ``ingest_fresh`` / ``ingest_errors`` are the run's INGEST-HEALTH provenance (cron R2b, migration 0023):
    was every name's back-half ingest clean, and how many errored. PROVENANCE only — the scoring reads never
    branch on them; they are stamped SEPARATELY from the card (never inside it, or a stale->fresh flip would
    fake a change in ``_canonical``). ``None`` = not supplied (a manual/legacy append).

    ``reconstructed`` (migration 0042) marks a row written by ``pipeline.backfill`` — a reconstruction of a
    missed night, never the nightly record. Provenance too, off the card for the same reason; the cron and
    every manual append leave the default ``False``. Its ONE reader is the Scoreboard's record path, which
    EXCLUDES such rows (``latest_for_thesis(include_reconstructed=False)``) — a reconstructed row never
    defines an episode boundary.

    ``config_hash`` / ``code_sha`` / ``run_kind`` (migration 0044) are the RUN IDENTITY: which policy, which
    code, and which kind of run produced this row. Provenance too, off the card for the same reason, and the
    third stamp on the same keyword path — so the record can finally tell "the facts changed" from "the
    policy or the code changed" (MEASURED: the two largest arm bursts in the record were weekend MANUAL runs
    on deploy days). ``config_hash`` is ``domain.config.config_hash(cfg)`` for the cfg the assembler actually
    ran with; ``code_sha`` is ``Settings.image_sha`` — ``None`` when unknown, NEVER fabricated; ``run_kind``
    is ``cron`` | ``manual`` | ``backfill`` (a DB CHECK pins the set). All three ``None`` = a legacy/manual
    append that did not stamp.
    """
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
    """A deterministic, ORDER-INDEPENDENT serialization for the change-compare.

    The CallCard has lists whose order is not load-bearing for "did the call change" (triggers, members,
    a member's own triggers, provenance) — a pure reorder must NOT read as a change, or `record_if_changed`
    would re-append every run. So this recursively sorts dict keys AND list elements, and rounds floats so
    jsonb/IEEE repr noise (e.g. a `Provenance.detail` number round-tripped through jsonb) can't fake a diff.
    (A genuinely meaningful reorder — e.g. a member rank change — is always accompanied by a changed field,
    so sorting cannot mask it.)"""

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
    """Append the call-of-record for ``(thesis, card.asof)`` ONLY if none exists for that as-of yet, or the
    latest logged one differs in substance (a canonical, order-independent compare). Returns ``True`` iff it
    appended. The caller owns the transaction.

    This is the cron's idempotent writer: a same-day re-run on UNCHANGED facts appends NOTHING (the table
    does not grow), while a GENUINE change (state / verdict / confidence / exit_by / provenance / members)
    appends EXACTLY ONE new versioned row (latest-append-per-asof wins on read). It is the only correct path
    because the ``calls`` log is immutable (the ``no_update`` trigger) and its ``(thesis_id, asof)`` index is
    non-unique — so an UPSERT is impossible; we read-compare-then-conditionally-append.

    ``ingest_fresh`` / ``ingest_errors`` (R2b) ride the WRITE only — they are NOT in ``_canonical``, so a
    stale->fresh flip on an otherwise-identical card does NOT append a spurious row (freshness is provenance
    of the run, not a change in the call). The stamp is the ingest health of the run that FIRST recorded this
    card version; a later re-run producing the identical card doesn't re-stamp (there's no new row).

    ``reconstructed`` rides the write the same way (off the card, out of the compare): the backfill passes
    ``True``; the compare still runs against the latest row for the as-of WHATEVER its marker, so a
    backfill re-run with the same pin appends zero rows, and a nightly row already on the night keeps a
    faithful reconstruction from appending a duplicate.

    ``config_hash`` / ``code_sha`` / ``run_kind`` (0044) ride the WRITE the same way, and that is the whole
    guarantee: they are NOT in ``_canonical``, so a dial change (or a deploy, or a Sunday manual run) on an
    otherwise-identical card appends NOTHING — the first dial edit does not re-record every thesis — and an
    unchanged config never suppresses a genuinely changed card. The stamp therefore belongs to the run that
    FIRST recorded this card version, exactly like ``ingest_fresh``; a later run producing the identical card
    leaves the earlier row's identity in place because there is no new row to stamp.

    ``prior`` lets a caller that has ALREADY read the row hand it over instead of a second read (the nightly
    reads the newest row at or before the as-of for its transition compare). Three states: the default
    ``READ_PRIOR`` reads it here (every other caller, unchanged); ``None`` says the thesis holds no row at
    ``card.asof``; a ``CallCard`` is that row, the newest one at ``card.asof`` on the default read
    (reconstructed included). A supplied card dated another night is a caller bug and raises ``ValueError``
    rather than compare against the wrong row.
    """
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
    """The record's EDGE — the latest call-of-record ``asof`` across every thesis (all tenants: the cron
    walks them all), or ``None`` when the log is empty (the record has never begun). THE dead-man's
    signal for the admin freshness read: ``record_if_changed`` always appends the FIRST row at a new
    as-of (its prior-compare matches on the same ``asof``), so every completed daily pass advances this
    even on an all-quiet night — a stuck edge means the cron is not completing. ``tenant_id`` narrows it to
    ONE workspace's record (the Scoreboard's Edition 0 descriptor, V2 W8a); ``None`` keeps the platform-wide
    read (the freshness reads, which describe the cron). Read-only.
    """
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
    """Where ONE workspace's record starts: the first night it holds an HONEST call of record — the earliest
    ``asof`` of a non-reconstructed ``calls`` row in that workspace — or ``None`` when it holds none yet (the
    honest "no record yet", never a zero date). A reconstructed row (a backfill's) is not the record of what
    the system said that night, so it never starts it. Another workspace's nights, and the data tenant's,
    never count. ``GET /record/start`` (V2 W8a). Read-only."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT MIN(asof) AS first FROM calls WHERE tenant_id = %s AND NOT reconstructed",
            (tenant_id,),
        )
        return cur.fetchone()["first"]


def recorded_asof_stamps(conn: psycopg.Connection, *, since: date) -> dict[date, datetime]:
    """``asof -> MAX(recorded_at)`` for every as-of with at least one call-of-record on or after ``since``
    (all tenants, every thesis — the cron walks them all). The hole-aware freshness read's input.

    Replaces the older ``recorded_asofs`` (a bare set of dates), because mere EXISTENCE of a row turned out
    to be too weak a test for "that night ran" (G2c): a pre-open Admin "Run daily now" at 09:15 writes a row
    for today's as-of from the PRIOR session's bars, and the hole check counted it, so a night whose 22:30
    pass then failed read as covered. The caller compares each stamp against that night's ``RUN_AT`` in
    market time and treats only a row recorded at/after it as covering the night.

    **MAX is the right aggregate**: ``MAX(recorded_at) >= cutoff`` is exactly "SOME row for this as-of was
    recorded at or after the cutoff", which is the question — a daytime row plus a proper night row makes the
    night covered, and the daytime row alone does not.

    Value-free by design (the repository discipline): it returns stamps and judges nothing. The cutoff needs
    ``RUN_AT`` and the market timezone — deploy config — which live in the router, so the comparison lives
    there too and this read stays testable without either. A ``reconstructed`` row (``pipeline.backfill``) is
    counted like any other, and its ``recorded_at`` is the reconstruction instant, so a backfilled night
    reads as covered — unchanged from before, and deliberate: freshness asks whether the log advanced.
    Read-only, bounded by ``since`` (the window's first scheduled day)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT asof, max(recorded_at) AS recorded_at FROM calls "
            "WHERE asof >= %s GROUP BY asof",
            (since,),
        )
        return {r["asof"]: r["recorded_at"] for r in cur.fetchall()}


def thesis_night_stamps(conn: psycopg.Connection, *, asofs: Sequence[date]) -> list[dict]:
    """Every ``calls`` row's ``{thesis_id, asof, reconstructed, recorded_at}`` for the as-ofs in ``asofs``
    (all tenants, every thesis) — the per-(thesis, night) coverage read (M1/M2,
    ``pipeline/night_coverage.py``).

    ``recorded_asof_stamps`` (above) answers "did ANY row for the night land after the cutoff" — one stamp per
    as-of across every thesis, which is exactly how a pass killed after 4 of 12 theses read as a covered
    night (2026-10-12). This keeps the thesis and the ``reconstructed`` marker on every row so the caller can
    ask per thesis, tell a backfilled thesis from a live one, and ask WHEN each row landed relative to a
    window (on-time vs late — a thesis can hold an on-time row AND a later catch-up row for the same night,
    which a per-group MAX would collapse to the late one). Every row, never the deduped read: it COUNTS THE
    TABLE. A handful of rows per (thesis, night). Value-free and read-only; the window is the caller's.
    """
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
    """The SECOND honest filter (L1 — the late-row reading), in the same place as its twin: the
    ``calls`` rows whose ids are given are dropped INSIDE the WHERE, BEFORE the per-as-of dedup, so
    ``DISTINCT ON`` picks among the remaining rows (an on-time row for the night wins over a later late one;
    a night whose only rows are dropped reads exactly like a cron gap). Value-free like the rest of this
    module: WHICH rows are late is the caller's judgment (``scoreboard/late.py``, over
    ``pipeline.night_coverage.is_late`` — the on-time window needs the market timezone, deploy config that
    lives outside the repository, the ``recorded_asof_stamps`` precedent). Returns ``(sql, params)``; no ids
    = ``("", ())`` — every reader that does not opt in sees every row, unchanged."""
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
    """Every ``calls`` row's ``{id, seq, thesis_id, thesis_name, asof, reconstructed, recorded_at}`` —
    one thesis's (``thesis_id``), a batch of theses' (``thesis_ids``), or ledger-wide (or scoped to one
    ``workspace``, defaulting to ``WORKSPACE_ANY`` for system/admin reads), optionally capped at
    ``asof <= upto`` and/or limited to the as-ofs in ``asofs`` (the Admin readout's window — an empty
    ``asofs`` or empty ``thesis_ids`` reads nothing), ordered ``asof, thesis, seq``. The late-row
    judgment's input (L1, ``scoreboard/late.py``): every row, never the deduped read — a night can hold
    an on-time row AND a later late one, and the judge must see both. Stamps only, never the card (cheap
    at any record size). Value-free and read-only; the window is the caller's."""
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
    """The call of record at each ``asof`` — one row per as-of, the latest append wins (a re-run after
    a fact correction supersedes the earlier row), newest as-of first. This is the deduped read a
    scoreboard wants; ``list_for_thesis`` keeps the full history. Never the serve path.

    ``drop_card_keys`` (default empty: the whole card, the SQL unchanged) projects top-level card keys
    away IN SQL before they are fetched — for a reader that only builds snapshot timelines (the editions
    "what changed" comparison), where the bulky keys it never reads are most of the bytes. The rows chosen
    and their order are exactly the default read's; only the returned cards are thinner (each dropped key
    reads as its default).

    ``include_reconstructed`` (default ``True``: every row, the behavior every existing caller relies
    on — the cron's transition compare, the backfill's prior-row report, ``record_if_changed``'s
    idempotency compare, the decision log's stance-at-logging). The Scoreboard's record path passes
    ``False``: a reconstructed row (``pipeline.backfill``, 0042) can never be shown to be the night's
    record (its roster is the night's ``basket_snapshot`` since 2026-09-15, today's basket before that), so
    it never defines an episode boundary — it is reported, not scored.
    The filter runs BEFORE the dedup (see ``_reconstructed_clause``).

    ``exclude_call_ids`` (default empty: every row) is the L1 late-row reading: the Scoreboard passes the
    ids of the rows recorded after their night's on-time window closed (``scoreboard/late.py``), dropped
    BEFORE the same dedup (``_ids_clause``) — so an on-time row for the night wins over a later late one.
    """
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


def latest_at_or_before(conn: psycopg.Connection, thesis_id: UUID, asof: date) -> CallCard | None:
    """The ONE newest call of record at or before ``asof`` for a thesis, or ``None`` when it holds none by
    then: exactly ``next((c for c in latest_for_thesis(conn, thesis_id) if c.asof <= asof), None)`` on the
    default read (reconstructed rows included, no ids excluded, the whole card), without fetching and parsing
    the thesis's whole history. The same winning-row rule (``ORDER BY asof DESC, seq DESC``), cut to one row;
    ``ix_calls_thesis_asof`` serves it. The nightly's transition baseline and ``record_if_changed``'s prior.
    Read-only."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT card FROM calls WHERE thesis_id = %s AND asof <= %s "
            "ORDER BY asof DESC, seq DESC LIMIT 1",
            (thesis_id, asof),
        )
        row = cur.fetchone()
    return None if row is None else row_to_call(row)


def reconstructed_asofs(
    conn: psycopg.Connection,
    *,
    upto: date,
    workspace: WorkspaceScope = WORKSPACE_ANY,
) -> list[date]:
    """Every as-of on or before ``upto`` for which EVERY row is reconstructed (``pipeline.backfill``,
    0042) — no honest (nightly / manual) row shares the night — scoped to ``workspace`` (defaulting to
    ``WORKSPACE_ANY`` for system/ledger-wide reads), ascending. The Scoreboard banner's list:
    the nights the record path has NOTHING honest for. A night that carries both a reconstruction and
    an honest row is NOT listed — the record path scored it from the honest row(s) (MEASURED on prod,
    2026-09-09: 8 reconstructed + 17 honest rows, 13 episodes arming honestly, yet the first cut named
    it "not scored"). Said once and quietly, never per row (with the filter in place a reconstructed
    row produces no ledger row). Capped at ``upto`` so a scrubbed-back view names only nights it can
    see. Read-only."""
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
    """The R2b ingest-health stamp of the WINNING row per as-of: asof -> ``(ingest_fresh,
    ingest_errors)`` (migration 0023). The IDENTICAL dedup as ``latest_for_thesis`` (latest append
    per as-of wins), so the stamp read here belongs to the same row as the scored card — the health
    of the run that FIRST recorded that card version. ``(None, None)`` = a legacy/manual append,
    never coerced to a judgment. The stamps live deliberately OFF the card (a freshness field IN it
    would fake a change in ``_canonical``), which is why this is a separate, narrow peer read — its
    only consumer is the Scoreboard's provenance layer; the as-of/scoring reads never branch on it.
    ``include_reconstructed`` mirrors ``latest_for_thesis`` exactly, and the Scoreboard passes the SAME
    value to both — so the stamp read here is the stamp of the row that was actually scored, never
    a reconstruction's NULL stamp standing in for a nightly row's. ``exclude_call_ids`` (L1, the late rows)
    mirrors ``latest_for_thesis`` the same way, for the same reason.
    """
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
    """The RUN IDENTITY of the WINNING row per as-of: asof -> ``(config_hash, code_sha, run_kind)``
    (migration 0044) — the policy + code + run-kind fingerprint of the run that recorded that card version.

    **MUST stay on the same winning-row rule as ``ingest_health_for_thesis``** — the identical
    ``DISTINCT ON (asof) ... WHERE thesis_id = %s [AND NOT reconstructed] ORDER BY asof DESC, seq DESC`` —
    and its ``include_reconstructed`` mirrors that read exactly. The Scoreboard passes the SAME value to
    ``latest_for_thesis``, ``ingest_health_for_thesis`` and this one, so all three describe ONE row; a
    divergence here would caption a scored card with a different run's fingerprint, which is worse than no
    caption at all. A test asserts the two reads pick the same ``seq``, not merely plausible values.

    A separate narrow peer read for the same reason ``ingest_health_for_thesis`` is one: the stamps live
    deliberately OFF the card (a field IN it would fake a change in ``_canonical``), so they cannot ride
    ``latest_for_thesis``'s ``CallCard``. Its only consumer is the Scoreboard's provenance layer; no scoring
    or as-of read branches on it. Read-only. ``exclude_call_ids`` (L1, the late rows) mirrors
    ``latest_for_thesis`` exactly, under the same must-match rule.
    """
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
    """Batch form of ``latest_for_thesis`` + ``ingest_health_for_thesis`` + ``run_identity_for_thesis``
    in ONE query, ascending by ``asof`` and capped at ``asof <= upto``.

    Uses the identical winning-row rule (``DISTINCT ON (thesis_id, asof) ... ORDER BY thesis_id, asof
    ASC, seq DESC`` after ``_reconstructed_clause`` and ``_ids_clause``), guaranteeing by construction
    that the card, ingest health stamp and run identity all come from the same ``seq``. Raw card JSONB
    is left unvalidated on ``LatestCallRow`` so the caller validates each thesis inside its own
    fault-isolation boundary. Read-only."""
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

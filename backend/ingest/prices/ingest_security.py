"""The per-security price leg, one implementation for the Workbench and the per-thesis ingest.

Appends bars newer than the latest stored one; an overlap bar the vendor restated gets a new
version (``restatement``; a revert is held until a later pull agrees). Only settled, session-dated
bars are written. Bars before a split in force go on the store's scale (``split_normalize``),
and pre-split writes land all-or-nothing at one stamp (``_guard``). A ``gap_source`` fills a
missing close from Massive.com (``gap_fill``; protection: ``vendor_read``).
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import psycopg

from domain.market_time import market_tz
from domain.security import Security
from domain.settings import get_settings
from domain.splits import ListedSplit, applicable, listed_from_row
from domain.splits import pending as pending_splits
from ingest.prices.eod_loader import (
    bar_versions,
    ingest_prices,
    latest_bar_date,
    stored_bars,
    stored_rows,
)
from ingest.prices.gap_fill import SOURCE_MASSIVE, FillBar, FillPlan, GapSource
from ingest.prices.restatement import (
    HeldRevert,
    classify,
    decide,
    restated_old,
    trailing_window_start,
)
from ingest.prices.settle import withhold_closed_days, withhold_unsettled
from ingest.prices.source import PriceSource, VendorAnswer, YahooPriceSource, vendor_answer
from ingest.prices.split_guard import NO_RAW_PRINTS, judge, must_judge
from ingest.prices.split_normalize import (
    REASON_FIRST_NIGHT,
    REASON_HOLE_AS_SERVED,
    SCALE_BAND,
    Normalized,
    ScaleUnread,
    normalize,
)
from ingest.prices.vendor_read import protected_closes, record_vendor_reads
from pipeline import split_repair as sr
from repositories import split_repo

_log = logging.getLogger(__name__)

# where a first night's provenance file is written (``_write_provenance``); None = the repair tool's own
# directory (``pipeline.repair_split_basis``: ``data/repairs``, ``/data/repairs`` in the container), so
# ``--revoke STAMP`` finds it. Tests point it at a temporary directory.
PROVENANCE_DIR: Path | None = None


@dataclass(frozen=True)
class BarsResult:
    """The price leg's receipt. ``appended``: the incremental tail; ``reversioned``: overlap bars
    re-stored as restated, or holes. Not stored, and not in ``total``: ``withheld`` (session not
    settled), ``held`` (a revert awaiting a later pull), ``closed_day`` (dated a day with no
    session).
    """

    appended: int
    reversioned: int
    withheld: int = 0
    held: int = 0
    closed_day: int = 0
    # fresh bars put onto the split list's scale before the compare (``split_normalize``), per
    # reason: bars READ differently, not written. Carried into the run artifact and the pass
    # summary.
    split_normalized: dict[str, int] = field(default_factory=dict)
    # the splits applied to the stored history for the FIRST time this pass (``Normalized.first_night``)
    split_first_night: tuple[str, ...] = ()
    # sessions filled from Massive.com's raw bar this pass (``gap_fill``; counted inside
    # ``appended`` / ``reversioned``): the dates, the newest split in force, ``fill_deferred`` = a
    # range read past the night's cap, ``fill_error`` = a failed read or fill fault (the vendor's
    # bars still landed)
    filled_dates: tuple[date, ...] = ()
    fill_split: str | None = None
    fill_deferred: bool = False
    fill_error: str | None = None
    # ``split_guard`` — a guarded split whose vendor re-based its own history tonight (not a first
    # night of ours: nothing rescaled here); the splits whose pre-split writes were REFUSED (``"<split>:
    # <reason>"`` — nothing before the split written, the post-split bars appended); the stamp, count and
    # provenance file of the pre-split bars a split moved tonight (``--revoke STAMP`` puts them back)
    split_vendor_rebased: tuple[str, ...] = ()
    split_refused: tuple[str, ...] = ()
    split_stamp: str | None = None
    split_stamped: int = 0
    split_provenance: str | None = None
    # what the pass could not settle, for the report only: pre-split bars left on the vendor's scale
    # (``split_normalize.ScaleUnread``), and the sessions whose Massive.com row could not be read
    scale_unread: tuple[ScaleUnread, ...] = ()
    fill_unreadable: tuple[date, ...] = ()
    answer: VendorAnswer | None = None

    @property
    def total(self) -> int:
        return self.appended + self.reversioned

    @property
    def normalized(self) -> int:
        return sum(self.split_normalized.values())

    @property
    def filled(self) -> int:
        return len(self.filled_dates)


def _num(x: object) -> float | None:
    return None if x is None else float(x)  # numeric columns arrive as Decimal; fresh bars as float


def _moved(fresh: dict, stored: dict, field: str) -> bool:
    """Did one bar field move beyond float noise? Both absent = unchanged; one absent = moved; else
    ``math.isclose`` at rel_tol 1e-9. The exact rule, shared with
    ``pipeline.repair_benchmark_bars``; the older-bar tolerance is ``restatement.restated_old``.
    """
    a, b = _num(fresh.get(field)), _num(stored.get(field))
    if a is None and b is None:
        return False
    if a is None or b is None:
        return True
    return not math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def _restated(fresh: dict, stored: dict) -> bool:
    """A restatement: close or volume moved beyond float noise (the exact compare). OHL cannot be
    re-based without close moving, so they need no compare of their own.
    """
    return any(_moved(fresh, stored, field) for field in ("close", "volume"))


@dataclass(frozen=True)
class OverlapPlan:
    """The fresh pull's overlap with the stored tape, split three ways (pure — ``plan_overlap``):
    ``holes`` = overlap dates never stored (always stored); ``recent`` = trailing-window bars restated
    under the EXACT compare (always stored); ``old`` = older bars restated beyond the tolerance (the
    set ``restatement.decide`` decides, all-or-nothing)."""

    holes: list[dict]
    recent: list[dict]
    old: list[dict]


def plan_overlap(
    fresh: list[dict],
    stored: dict[date, dict],
    *,
    last: date,
    window_rows: list[dict] | None = None,
) -> OverlapPlan:
    """Split the fresh pull's overlap (``d <= last``) against the latest stored version per date
    (pure). A bar in the trailing window (``restatement.trailing_window_start``) is compared
    exactly, an older one under the tolerance. ``window_rows`` (default ``fresh``) are the rows the
    window is counted over: the vendor's own bars when ``fresh`` carries fills."""
    window = trailing_window_start(fresh if window_rows is None else window_rows)
    holes: list[dict] = []
    recent: list[dict] = []
    old: list[dict] = []
    for r in fresh:
        if r["d"] > last:
            continue  # quiet: the tail, appended by the caller
        prior = stored.get(r["d"])
        if prior is None:
            # unseen d inside the overlap = a hole the source backfilled — store it (new info, not a
            # restatement, but the same honest append)
            holes.append(r)
        elif window is not None and r["d"] >= window:
            if _restated(r, prior):
                recent.append(r)
        elif restated_old(r, prior):
            old.append(r)
    return OverlapPlan(holes, recent, old)


# --- the held-revert state: operational, replaced and deleted freely ------------------------------


def load_hold(conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID) -> HeldRevert | None:
    """The held revert carried from an earlier pass for this security, or None."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT pull_date, bars FROM price_restatement_hold "
            "WHERE tenant_id = %s AND security_id = %s",
            (tenant_id, security_id),
        )
        row = cur.fetchone()
    if row is None:
        return None
    return HeldRevert(
        row["pull_date"], {date.fromisoformat(d): bar for d, bar in (row["bars"] or {}).items()}
    )


def save_hold(
    conn: psycopg.Connection,
    security_id: UUID,
    state: HeldRevert | None,
    *,
    tenant_id: UUID,
) -> None:
    """Persist (upsert) or clear (``None``) this security's held revert. The caller owns the transaction,
    so the state commits or rolls back WITH the bars of the same pass."""
    with conn.cursor() as cur:
        if state is None:
            cur.execute(
                "DELETE FROM price_restatement_hold WHERE tenant_id = %s AND security_id = %s",
                (tenant_id, security_id),
            )
            return
        bars = {
            d.isoformat(): {"close": _num(b.get("close")), "volume": _num(b.get("volume"))}
            for d, b in state.bars.items()
        }
        cur.execute(
            "INSERT INTO price_restatement_hold (tenant_id, security_id, pull_date, bars) "
            "VALUES (%s, %s, %s, %s::jsonb) "
            "ON CONFLICT (tenant_id, security_id) DO UPDATE SET "
            "pull_date = EXCLUDED.pull_date, bars = EXCLUDED.bars, updated_at = now()",
            (tenant_id, security_id, state.pull_date, json.dumps(bars, sort_keys=True)),
        )


def ingest_bars_for_security(
    conn: psycopg.Connection,
    sec: Security,
    *,
    tenant_id: UUID,
    allow_live: bool = True,
    force_refresh: bool = False,
    source: PriceSource | None = None,
    now: datetime | None = None,
    gap_source: GapSource | None = None,
) -> BarsResult:
    """Ingest a security's EOD bars (see the module docstring); idempotent, and the caller commits.
    A ticker-less security contributes nothing.

    ``now`` (aware; default UTC wall clock) is the settle guard's clock and the held-revert pull
    date. Only a real re-fetch (``force_refresh`` with ``allow_live``) may start, confirm or clear a
    hold. ``gap_source`` ``None`` means no fill."""
    if not sec.ticker:
        return BarsResult(0, 0)
    now = now or datetime.now(timezone.utc)
    src = source or YahooPriceSource()
    # Price under the resolved vendor symbol when set, else the SEC ticker. ``price_symbol`` is
    # stored only when it differs; the bars land under the same ``security_id`` either way.
    price_symbol = sec.price_symbol or sec.ticker
    # settled bars only, BEFORE the tail/overlap split: an in-progress bar must neither append nor
    # re-version a stored one
    pulled = src.get_bars(price_symbol, allow_live=allow_live, force_refresh=force_refresh)
    fresh, withheld = withhold_unsettled(pulled, now=now)
    # a bar dated a day with no session (a weekend, an NYSE closure) is never a close: dropped
    # before every write path, counted, never stored (``settle.withhold_closed_days``)
    fresh, closed_day = withhold_closed_days(fresh)
    answer = vendor_answer(pulled, fresh)
    last = latest_bar_date(conn, sec.id, tenant_id=tenant_id)
    stored = stored_bars(conn, sec.id, tenant_id=tenant_id) if last is not None else {}

    # the split list: every fresh bar before a split in force is put on the store's (the list's)
    # scale BEFORE the tail / overlap split, so the restatement compare below sees the vendor's flip
    # back to an unadjusted basis as no change at all (``split_normalize``)
    split_normalized: dict[str, int] = {}
    split_first_night: tuple[str, ...] = ()
    day = now.astimezone(market_tz()).date()
    listed = listed_splits(conn, sec.id, tenant_id=tenant_id)
    in_force = applicable(listed, on=day)
    # a session filled from Massive.com's raw bar joins the vendor's settled pull HERE: after the
    # settle / closed-day guards, BEFORE the normalizer (which reads it as the post-split tail and
    # never rescales it). ``vendor`` keeps the vendor's own bars for the compare's trailing window
    # and the held-revert covered dates. Fail-open: a Massive.com fault costs only the fill.
    vendor = fresh
    fill, fill_error = plan_fills(gap_source, fresh, stored, listed, symbol=price_symbol, now=now)
    # a protected session's vendor bar leaves the write path here: BEFORE the normalizer, so a first night
    # rescales the stored bar with the rest of the company (``Normalized.from_store``)
    if protected := protected_closes(conn, sec.id, tenant_id=tenant_id):
        fresh = [r for r in fresh if r["d"] not in protected]
    if fill.fills:
        fresh = sorted([*fresh, *(f.bar() for f in fill.fills)], key=lambda r: r["d"])
    norm: Normalized | None = None
    if in_force:
        norm = normalize(fresh, stored, in_force)
        fresh, split_normalized, split_first_night = (
            norm.bars,
            dict(norm.scaled),
            tuple(norm.first_night),
        )
        if norm.as_served:
            split_normalized[REASON_HOLE_AS_SERVED] = norm.as_served
        # no log line here: a divide-back that stands night after night is a standing condition, not
        # news. The pass summary names it only when it changes, or on a first night
        # (``pipeline.ingest_thesis.print_split_lines``)

    # what the pass would write: the tail (newer than the latest stored bar), then the re-version pass — only
    # meaningful when the fresh pull overlaps stored history (a cache-first re-click returns the very series
    # already ingested → zero diffs → a no-op)
    tail_rows = [r for r in fresh if last is None or r["d"] > last]
    overlap_rows: list[dict] = []
    held = 0
    refreshed = force_refresh and allow_live
    filled_dates = {f.d for f in fill.fills}
    if last is not None and any(r["d"] <= last for r in vendor):
        own = [r for r in fresh if r["d"] not in filled_dates]  # the vendor's bars, normalized
        plan = plan_overlap(fresh, stored, last=last, window_rows=vendor)
        old: list[dict] = []
        if plan.old or refreshed:
            old, held = _resolve_older(
                conn, sec, plan.old, own, tenant_id=tenant_id, now=now, refreshed=refreshed
            )
        overlap_rows = plan.holes + plan.recent + old
    elif last is not None and fill.fills:
        # the vendor served nothing inside the stored window: a fill there is a hole, stored as one
        overlap_rows = [f.bar() for f in fill.fills if f.d <= last]

    # the all-or-nothing gate for a guarded split's pre-split writes (``split_guard``)
    guarded = (
        _guard(
            conn,
            sec,
            norm,
            in_force,
            tail_rows,
            overlap_rows,
            stored,
            tenant_id=tenant_id,
            day=day,
        )
        if norm is not None and norm.guard
        else None
    )
    stamp = None
    if guarded is not None:
        tail_rows, overlap_rows = guarded.tail, guarded.overlap
        if guarded.refused:
            split_first_night = ()
            split_normalized.pop(REASON_FIRST_NIGHT, None)
            for line in guarded.refused:
                _log.warning(
                    "price split NOT applied: %s — %s; nothing before the split written",
                    sec.ticker,
                    line,
                )
        else:
            if guarded.from_store:
                split_normalized[REASON_FIRST_NIGHT] = split_normalized.get(
                    REASON_FIRST_NIGHT, 0
                ) + len(guarded.from_store)
            stamp = guarded.stamp

    scale_unread = tuple(norm.scale_unread) if norm is not None else ()
    if guarded is not None and guarded.judged_before is not None:
        # those bars were judged whole: refused and reported, or shown to be on one scale
        judged = guarded.judged_before
        scale_unread = tuple(u for u in scale_unread if u.split.effective_date > judged)

    appended = ingest_prices(conn, sec.id, tail_rows, tenant_id=tenant_id)
    reversioned = ingest_prices(conn, sec.id, overlap_rows, tenant_id=tenant_id)
    if guarded is not None and guarded.stamped:
        # one stamp per company per pass: what the provenance file names (``--revoke STAMP`` puts it back)
        ingest_prices(
            conn, sec.id, guarded.stamped, tenant_id=tenant_id, recorded_at=stamp, rescale=True
        )
        appended += sum(1 for r in guarded.stamped if last is None or r["d"] > last)
        reversioned += sum(1 for r in guarded.stamped if last is not None and r["d"] <= last)
    if fill.fills:
        record_fills(conn, sec.id, fill.fills, tenant_id=tenant_id)
    if refreshed:  # a cached answer is not a new one
        record_vendor_reads(conn, sec.id, vendor, tenant_id=tenant_id)

    return BarsResult(
        appended,
        reversioned,
        withheld,
        held,
        closed_day=closed_day,
        split_normalized=split_normalized,
        split_first_night=split_first_night,
        filled_dates=tuple(sorted(filled_dates)),
        fill_split=fill.split_label if fill.fills else None,
        fill_deferred=fill.deferred,
        fill_error=fill_error,
        split_vendor_rebased=guarded.vendor_rebased if guarded and not guarded.refused else (),
        split_refused=guarded.refused if guarded else (),
        split_stamp=None if stamp is None else stamp.isoformat(),
        split_stamped=len(guarded.stamped) if guarded and stamp is not None else 0,
        split_provenance=guarded.provenance if guarded and stamp is not None else None,
        scale_unread=scale_unread,
        fill_unreadable=fill.unreadable,
        answer=answer,
    )


@dataclass
class _Guarded:
    """The all-or-nothing gate's verdict for one company's pass (``_guard``): the rows to write at the pass's
    own stamp (``tail`` / ``overlap``), the pre-split rows to write at ONE stamp of their own (``stamped``, named
    by the provenance file), and what to report."""

    tail: list[dict]
    overlap: list[dict]
    stamped: list[dict] = field(default_factory=list)
    refused: tuple[str, ...] = ()
    vendor_rebased: tuple[str, ...] = ()
    from_store: tuple[date, ...] = ()
    stamp: datetime | None = None
    provenance: str | None = None
    judged_before: date | None = None  # the pre-split writes before this day were judged


def _scale_row(row: Mapping, c: float) -> dict:
    """A stored bar rescaled by ``c`` (prices x, volume /) — recipe B, the repair tool's."""
    out: dict = {"d": row["d"]}
    for f in ("open", "high", "low", "close"):
        out[f] = None if row.get(f) is None else float(row[f]) * c
    out["volume"] = None if row.get("volume") is None else float(row["volume"]) / c
    return out


def _sanitize(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9.-]", "_", name)


def _guard(
    conn: psycopg.Connection,
    sec: Security,
    norm: Normalized,
    in_force: list[ListedSplit],
    tail_rows: list[dict],
    overlap_rows: list[dict],
    stored: dict[date, dict],
    *,
    tenant_id: UUID,
    day: date,
) -> _Guarded:
    """One scale or nothing for a split's pre-split writes (``split_guard``): every pre-split bar
    ends on one scale, or none of tonight's pre-split writes land and the reason is named.
    Post-split bars land either way. Pre-split writes that move a split land at one stamp with a
    provenance file, so ``pipeline.repair_split_basis --revoke STAMP`` can put them back.
    """
    s_g = max(g.split.effective_date for g in norm.guard)
    full = {r["d"]: r for r in stored_rows(conn, sec.id, tenant_id=tenant_id)}
    store_rows = [_scale_row(full[d], c) for d, c in sorted(norm.from_store.items()) if d in full]
    writes = [*tail_rows, *overlap_rows, *store_rows]
    pre = [r for r in writes if r["d"] < s_g]
    if not must_judge(norm.guard, writes_pre=bool(pre)):
        return _Guarded(tail_rows, overlap_rows)
    post_tail = [r for r in tail_rows if r["d"] >= s_g]
    post_overlap = [r for r in overlap_rows if r["d"] >= s_g]
    after: dict[date, Mapping] = dict(full)
    for r in writes:
        after[r["d"]] = r
    reasons = judge(full, after, in_force, norm.guard, asof=day, writes_pre=bool(pre))
    if reasons:
        return _Guarded(post_tail, post_overlap, refused=tuple(reasons), judged_before=s_g)
    ours = set(norm.ours) | {r["d"] for r in store_rows}
    rebased: list[str] = []
    for g in norm.guard:
        k = float(g.split.factor)
        n = 0
        for r in pre:
            old = full.get(r["d"])
            nc, oc = _num(r.get("close")), _num(old.get("close")) if old else None
            if r["d"] in ours or r["d"] >= g.split.effective_date or not (nc and oc):
                continue  # quiet: not a pre-split bar the vendor itself moved; this loop only counts those
            if abs(math.log(nc / oc) - math.log(k)) <= math.log(SCALE_BAND):
                n += 1
        if n:
            rebased.append(f"{g.split.label} {g.split.effective_date.isoformat()}")
    if not (ours & {r["d"] for r in pre}) and not rebased:
        # nothing split-sized moved: ordinary writes
        return _Guarded(tail_rows, overlap_rows, judged_before=s_g)
    with conn.cursor() as cur:
        cur.execute("SELECT clock_timestamp() AS t")
        stamp = cur.fetchone()["t"]
    try:
        path = _write_provenance(
            sec,
            in_force,
            full,
            pre,
            ours,
            stamp,
            first_night=list(norm.first_night),
            vendor_rebased=rebased,
            t4_before=sr.t4_labels(_tape(full), asof=day),
        )
    except Exception as e:  # noqa: BLE001  # quiet: returned as a refusal, which the pass names
        return _Guarded(
            post_tail,
            post_overlap,
            refused=(f"the provenance file could not be written ({type(e).__name__}: {e})",),
            judged_before=s_g,
        )
    return _Guarded(
        post_tail,
        post_overlap,
        stamped=pre,
        vendor_rebased=tuple(rebased),
        from_store=tuple(r["d"] for r in store_rows),
        stamp=stamp,
        provenance=str(path),
        judged_before=s_g,
    )


def _tape(rows: Mapping[date, Mapping]) -> list:
    return [
        sr.Bar(d, *(_num(r.get(f)) for f in ("open", "high", "low", "close", "volume")))
        for d, r in sorted(rows.items())
    ]


def _write_provenance(
    sec: Security,
    in_force: list[ListedSplit],
    full: Mapping[date, Mapping],
    pre: list[dict],
    ours: set[date],
    stamp: datetime,
    *,
    first_night: list[str],
    vendor_rebased: list[str],
    t4_before: list[str],
) -> Path:
    """The first night's provenance, in the repair tool's format (``repair_split_basis.build_payload``): per
    bar old -> new and the stamp, so ``--revoke STAMP`` reads it. A bar the store did not hold (a new date) has
    nothing to put back and is listed under ``added``. No journal row: a nightly first night is data flow, not
    a repair."""
    from pipeline import repair_split_basis as rsb  # lazy: that module imports this one

    bars, added = [], []
    for r in sorted(pre, key=lambda r: r["d"]):
        old = full.get(r["d"])
        if old is None:
            added.append(r["d"].isoformat())
            continue  # quiet: listed under ``added`` in the provenance file
        oc, nc = _num(old.get("close")), _num(r.get("close"))
        bars.append(
            {
                "d": r["d"].isoformat(),
                "label": "first_night" if r["d"] in ours else "vendor",
                "factor": f"x{nc / oc:.6g}" if oc and nc else "x1",
                "island": None,
                "old": {f: rsb._jsonable(old.get(f)) for f in rsb._FIELDS},
                "old_recorded_at": rsb._jsonable(old.get("recorded_at")),
                "new": {f: rsb._jsonable(r.get(f)) for f in rsb._FIELDS},
            }
        )
    payload = {
        "kind": rsb.KIND_FIRST_NIGHT,
        "rule": f"{rsb.RULE_FIRST_NIGHT}@{get_settings().image_sha or 'unknown'}",
        "recorded_at": stamp.isoformat(),
        "appended": len(bars),
        "holds_cleared": 0,
        "spot_file": None,
        "spot_file_sha256": None,
        "raw_prints": NO_RAW_PRINTS,
        "companies": [
            {
                "ticker": sec.ticker,
                "price_symbol": sec.price_symbol,
                "security_id": str(sec.id),
                "splits": [
                    {
                        "key_date": s.key_date.isoformat(),
                        "effective_date": s.effective_date.isoformat(),
                        "ratio": f"{s.ratio_from}->{s.ratio_to}",
                        "factor": str(s.factor),
                        "label": s.label,
                        "status": s.status,
                        "sec_accession": s.sec_accession,
                        "version_id": s.version_id,
                    }
                    for s in in_force
                ],
                "first_night": first_night,
                "vendor_rebased": vendor_rebased,
                "runs": [],
                "islands": [],
                "gates": {
                    "t4_before": t4_before,
                    "t4_after": [],
                    "k_steps_after": [],
                    "spot_checked": 0,
                    "spot_near": [],
                    "raw_prints": NO_RAW_PRINTS,
                },
                "bars": bars,
                "added": added,
            }
        ],
    }
    name = _sanitize(sec.ticker or str(sec.id)[:8])
    return rsb.write_payload(payload, PROVENANCE_DIR, suffix=f"{name}-first-night-split-basis")


def plan_fills(
    gap_source: GapSource | None,
    fresh: list[dict],
    stored: Mapping[date, dict],
    listed: list[ListedSplit],
    *,
    symbol: str,
    now: datetime,
) -> tuple[FillPlan, str | None]:
    """One tape's fills under the split list as of ``now``'s market day, and what went wrong reading them.
    The companies and the benchmarks both fill through here. Never raises: a fault is an empty plan.
    """
    if gap_source is None:
        return FillPlan(), None
    day = now.astimezone(market_tz()).date()
    try:
        fill = gap_source.plan(
            fresh,
            stored,
            applicable(listed, on=day),
            symbol=symbol,
            now=now,
            pending=pending_splits(listed, on=day),
        )
    except Exception as e:  # noqa: BLE001  # quiet: the caller reports the returned error
        return FillPlan(), f"{type(e).__name__}: {e}"[:200]
    return fill, fill.note


def record_fills(
    conn: psycopg.Connection,
    security_id: UUID,
    fills: list[FillBar],
    *,
    tenant_id: UUID,
    recorded_at: datetime | None = None,
) -> int:
    """One ``price_bar_fill`` row per filled bar, in the caller's transaction, AFTER the bar was
    written: ``bar_recorded_at`` is read off that bar (stamped ``recorded_at``; ``None`` = the transaction's
    ``now()``), so the row names exactly the version it explains; an INSERT that finds no such bar fails the
    transaction (NOT NULL), never a fill without its provenance."""
    with conn.cursor() as cur:
        for f in fills:
            cur.execute(
                "INSERT INTO price_bar_fill (tenant_id, security_id, d, bar_recorded_at, source, "
                "vendor_symbol, raw_close, raw_volume, factor, reason) "
                "SELECT %s, %s, %s, (SELECT recorded_at FROM fact_price_eod WHERE tenant_id = %s "
                "AND security_id = %s AND d = %s AND recorded_at = coalesce(%s::timestamptz, now())), "
                "%s, %s, %s, %s, %s, %s",
                (
                    tenant_id,
                    security_id,
                    f.d,
                    tenant_id,
                    security_id,
                    f.d,
                    recorded_at,
                    SOURCE_MASSIVE,
                    f.vendor_symbol,
                    f.raw_close,
                    f.raw_volume,
                    Decimal(f.factor.numerator) / Decimal(f.factor.denominator),
                    f.reason,
                ),
            )
    return len(fills)


def listed_splits(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID
) -> list[ListedSplit]:
    """The split list for one security: the newest version of each split (``split_repo.latest_versions``, as of
    the database clock now), every status."""
    rows = split_repo.latest_versions(conn, tenant_id=tenant_id, security_ids=[security_id])
    return [listed_from_row(v.model_dump()) for v in rows]


def splits_in_force(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID, on: date
) -> list[ListedSplit]:
    """The split list's splits IN FORCE for one security on market day ``on`` — the newest version of each
    that is confirmed, or announced with its first session arrived (``domain.splits.applicable``).
    """
    return applicable(listed_splits(conn, security_id, tenant_id=tenant_id), on=on)


def _resolve_older(
    conn: psycopg.Connection,
    sec: Security,
    old: list[dict],
    fresh: list[dict],
    *,
    tenant_id: UUID,
    now: datetime,
    refreshed: bool,
) -> tuple[list[dict], int]:
    """The revert hold for one pass: classify the older restated set against its superseded
    versions, decide with the pending state, persist the state when it changed. Returns ``(bars to
    write, bars held)`` — the whole set or none of it."""
    pending = load_hold(conn, sec.id, tenant_id=tenant_id)
    history = bar_versions(conn, sec.id, (r["d"] for r in old), tenant_id=tenant_id)
    kind, _ = classify(old, {d: vs[:-1] for d, vs in history.items()})
    decision = decide(
        kind,
        old=old,
        pending=pending,
        covered={r["d"] for r in fresh},
        pull_date=now.astimezone(market_tz()).date(),
        refreshed=refreshed,
    )
    if decision.state is not pending:
        save_hold(conn, sec.id, decision.state, tenant_id=tenant_id)
    if not decision.apply:
        _log.info(
            "price restatement held: %s — %d older bar(s) revert to a value stored before; stored once "
            "a pull on a later market date agrees (Q11/T5)",
            sec.ticker,
            decision.held,
        )
        return [], decision.held
    return old, 0

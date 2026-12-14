"""§2.2 fundamentals backfill CLI — pull each basket member's quarterly REVENUE series + the Band 03 S4
SHARES-OUTSTANDING series (SEC companyfacts — both ride the same single pull per name) into
``fact_fundamentals`` with honest historical knowability.

companyfacts returns the FULL multi-year history in one pull, each period carrying its own ``filed``/``accn``,
so a single run reconstructs every historical quarter dated at its TRUE filing date (``valid_from = filed``,
R17 — never today) while ``recorded_at`` says honestly when THIS system stored it (the run's own database
instant — ``ingest.fundamentals.store_quarters``; never backdated since migration 0057). This is the multi-year
backfill the acceleration backtest needs. Incremental + idempotent: a re-run appends ZERO rows for
already-stored (security, metric, period_end, filed) versions (count-the-table guarded).

    python -m pipeline.ingest_fundamentals                 # bare = every (non-archived) thesis's basket
    python -m pipeline.ingest_fundamentals --thesis <uuid> # one thesis
    python -m pipeline.ingest_fundamentals --no-live        # cache-only (no network)

Fail-visible: each name runs in its own try; a failure (e.g. companyfacts 404 for a name data.sec.gov
doesn't serve) is captured into that name's result and the run continues. A security appearing in two
baskets is pulled ONCE (companyfacts is per-CIK). Advisory back-half data — never an operator-ratified fact,
but a DETERMINISTIC parse (#3): the number is XBRL, never model-sourced.

Q17 — THE PULL IS GATED ON NEW FILINGS. This leg builds a RECURRING client, so a cached companyfacts is
re-pulled only when the company's submissions index shows a new XBRL-bearing filing since the last pull, or
after the weekly backstop (``ingest/edgar/companyfacts_gate.py``); a known 404 is re-asked on the same
terms (``known_absent`` on the result, counted quietly instead of an ERROR line every night). A name the gate
leaves alone still RE-PARSES its cached document and appends any version not yet stored, so nothing already
on disk is skipped.

THE NIGHTLY PATH RUNS PER THESIS (Q17 zero-lag): ``pipeline.daily.run_daily`` calls
``ingest_fundamentals_for_securities`` for each thesis right AFTER that thesis's ``ingest_thesis`` re-pulled
its members' submissions indexes, and BEFORE its call is assembled — so the gate reads TONIGHT's index and a
quarter filed today reaches tonight's call. One ``PassMemo`` spans the pass: a security already handled is
skipped, and a company (CIK) is pulled at most ONCE (a second share class reads the copy this pass just
wrote; a failed company repeats its error without a second request) — the 24 h grace would otherwise make a
name held by two theses due twice in one night.

THE NIGHTLY PREFETCH (``Settings.nightly_fundamentals_prefetch``): before that serial loop, the nightly pulls the
companyfacts of each security's CURRENT company the loop is about to read that the gate says is DUE
(``EdgarClient.would_fetch``, no request), on a small pool through the same per-thesis client, discarding each
body. Predecessor CIKs are read by the loop as before (only after their successor's read succeeded). MEASURED on prod 2026-12:
the step took 355 s a night, 692 live companyfacts requests made one after another. The parse and every
database write stay serial on the writer. Each pull's outcome then stands in for the loop's own read of that
company: a success is read from the copy just written (the cache-only reader a company pulled earlier this pass
gets), and a failure's exception is raised once in place of the read, so the result, the error text and
``known_absent`` are what the serial read would have produced and nothing is asked twice. An outcome is taken
only under the company lock; one no read took (a busy lock) is remembered as pulled if it succeeded, and undone
if it failed (its 404 marker restored), so a later thesis's retry asks again as the serial step would. A company
the gate leaves alone is read by the loop as before. Every other caller (this module's CLI, onboarding) has no pool.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus

from db.session import connect, name_session
from db.write_lock import CompanyLockBusy, acquire_company_lock
from domain.scopes import DATA_TENANT_ID, WORKSPACE_ANY
from domain.security import Security
from domain.settings import get_settings
from ingest.edgar.client import RECURRING_CACHE_TTL_S, CachedNotFound, EdgarClient, _is_http_404
from ingest.edgar.extract import companyfacts_url
from ingest.edgar.lineage_facts import ShareBasis
from ingest.fundamentals import ScreenedRow, ingest_fundamentals_for_security
from pipeline import pass_timings
from pipeline.pass_timings import timed
from repositories import thesis_repo
from securities import cik_lineage, master


@dataclass
class NameResult:
    """Per-name outcome — what was appended, what was already stored (idempotency), and any captured error.
    ``known_absent`` marks an error that is the NEGATIVE CACHE answering (X8): data.sec.gov already said 404
    for this company and nothing it filed since says to re-ask — a known "has no companyfacts", not news.
    """

    ticker: str | None
    security_id: UUID
    appended: int = 0
    skipped: int = 0
    error: str | None = None
    known_absent: bool = False
    # the error IS a 404 (``ingest.edgar.client._is_http_404``: data.sec.gov's fresh 404 or the negative cache's
    # ``CachedNotFound``), for this company or for a predecessor it is read with: the company has no companyfacts.
    # Not a refresh failure (``pipeline/fundamentals_failures.py``); ``known_absent`` implies it.
    absent: bool = False
    # the revenue rows the data-quality screen kept out of this name's series (never stored), carried so the
    # nightly prints and records WHY a filing's figure is absent (``pipeline.daily._print_fundamentals``,
    # the run artifact's per-thesis ``fundamentals_screened``) — a dropped data row is never silent (#9)
    screened: tuple[ScreenedRow, ...] = ()
    # S31 PR 2 — the predecessors whose share rows this read held out (share basis not shown 1:1): counted on the
    # nightly's summary line (``pipeline.daily._print_fundamentals``); the data flag says why on read
    held_out: tuple[ShareBasis, ...] = ()


@dataclass
class PassMemo:
    """What one pass has already done (Q17 zero-lag): the securities it handled, and per company (CIK) the
    outcome of its ONE pull — ``None`` = pulled (the cache now holds tonight's copy), or ``(error,
    known_absent)`` to repeat for a sibling security without asking again."""

    securities: set[UUID] = field(default_factory=set)
    companies: dict[int, tuple[str, bool] | None] = field(default_factory=dict)
    # the companies (CIK) whose failure this pass was a 404 (fresh or cached): a sibling or successor repeating
    # that failure from the memo repeats it as ``absent`` too
    absent_ciks: set[int] = field(default_factory=set)


def ingest_fundamentals_for_securities(
    conn: psycopg.Connection,
    securities: Iterable[Security],
    *,
    client: EdgarClient,
    tenant_id: UUID,
    memo: PassMemo | None = None,
    prefetch_workers: int = 1,
) -> list[NameResult]:
    """Refresh + store the fundamentals series for each security, per-name fail-visible and committing
    per name (the caller owns nothing). ``memo`` makes a whole pass pull each company at most once (see the
    module docstring); a security the memo already holds is skipped (its facts were stored this pass).
    ``prefetch_workers`` > 1 (the nightly only, ``pipeline.daily._refresh_fundamentals``) first pulls the DUE
    companyfacts on a pool of that size (``_prefetch_companyfacts``); 1 = no pool, the loop exactly as before.
    """
    memo = memo if memo is not None else PassMemo()
    securities = list(securities)
    # the nightly's prefetch: per company (CIK) the outcome of its pooled read — None = the fresh copy is on
    # disk, else the exception that read raised. Empty (no pool) everywhere else: the loop below then runs
    # exactly as it always did.
    pulled = (
        _prefetch_companyfacts(conn, securities, client, memo, prefetch_workers)
        if prefetch_workers > 1
        else _Prefetch()
    )
    prefetched = pulled.outcomes
    results: list[NameResult] = []
    for sec in securities:
        if sec.id in memo.securities:
            continue  # already handled this pass (a name held by two theses)
        memo.securities.add(sec.id)
        cik = int(sec.cik) if sec.cik else None
        if cik is not None and memo.companies.get(cik) is not None:
            failed = memo.companies[cik]
            # this company already failed this pass — never a second request
            results.append(
                NameResult(
                    sec.ticker,
                    sec.id,
                    error=failed[0],
                    known_absent=failed[1],
                    absent=cik in memo.absent_ciks,
                )
            )
            continue
        # S31 PR 2 — a successor issuer's confirmed predecessors (``securities/cik_lineage.py``) are read with it; each
        # predecessor CIK is pulled at most once per pass too (a copy pulled this pass is read from the cache)
        preds = cik_lineage.predecessor_ciks(conn, [sec.id]).get(sec.id, ()) if cik else ()
        # a predecessor that FAILED this pass fails its successor without a read; one that 404'd (no
        # companyfacts) does not: the successor's own read runs and the predecessor adds nothing
        # (``ingest.fundamentals._companyfacts_or_none``)
        pred_failed = next(
            (
                (p, memo.companies[int(p)])
                for p in preds
                if memo.companies.get(int(p)) is not None and int(p) not in memo.absent_ciks
            ),
            None,
        )
        if pred_failed is not None:
            p, (perr, _absent) = pred_failed
            results.append(NameResult(sec.ticker, sec.id, error=f"predecessor CIK {p}: {perr}"))
            continue
        # W1 — the per-company write lock (`db/write_lock.py`): the store is a read-compare-append on this
        # security's `fact_fundamentals` versions, so it runs only while this connection holds the company —
        # a concurrent writer (a hand-run CLI vs the nightly) can never interleave with it. A company still
        # held after the bounded wait is reported as this name's error (visible, never silent, never cached
        # in the memo — the next pass re-tries it); the fundamentals step is a passenger either way.
        if conn.info.transaction_status == TransactionStatus.INERROR:
            conn.rollback()
        else:
            conn.commit()  # never wait for a lock "idle in transaction" (every name already committed)
        try:
            lock = acquire_company_lock(conn, sec.id, wait_s=get_settings().ingest_lock_wait_s)
        except CompanyLockBusy as busy:
            memo.securities.discard(sec.id)  # a later thesis holding it this pass may try again
            results.append(NameResult(sec.ticker, sec.id, error=f"not refreshed: {busy}"))
            continue
        try:
            with lock:  # released after the commit — the commit happens under the lock
                # the readers are chosen only now, under the lock: a busy lock consumes no prefetched outcome
                reader, pred_readers = _readers(client, memo, prefetched, cik, preds)
                res = ingest_fundamentals_for_security(
                    conn,
                    sec,
                    client=reader,
                    tenant_id=tenant_id,
                    predecessor_clients=pred_readers,
                )
                conn.commit()
            if cik is not None:
                memo.companies.setdefault(cik, None)
                for p in preds:
                    memo.companies.setdefault(int(p), None)
            results.append(
                NameResult(
                    sec.ticker,
                    sec.id,
                    appended=res.appended,
                    skipped=res.skipped,
                    screened=res.screened,
                    held_out=res.held_out,
                )
            )
        except Exception as e:  # noqa: BLE001 — fail-visible: capture, roll back, keep going
            conn.rollback()
            known = isinstance(e, CachedNotFound)
            # a 404 on the exception itself; its cause only when the exception carries no response of its own
            # (a 5xx or a parse error raised from a 404 is a failure, not "no companyfacts")
            no_facts = _is_http_404(e) or (
                getattr(e, "response", None) is None
                and e.__cause__ is not None
                and _is_http_404(e.__cause__)
            )
            if cik is not None:
                memo.companies.setdefault(cik, (str(e), known))
                if no_facts and memo.companies[cik] == (str(e), known):
                    memo.absent_ciks.add(cik)
            results.append(
                NameResult(sec.ticker, sec.id, error=str(e), known_absent=known, absent=no_facts)
            )
    # a pull no read consumed (its security's company lock was busy, or a predecessor failed earlier in this
    # call): a later thesis retrying it must see what the serial step would — so a success is remembered as
    # pulled (the cache holds tonight's copy, read instead of pulled again), and a failure leaves no trace: its
    # 404 marker is put back as it was, so the retry asks data.sec.gov exactly when the serial step first would
    for k, outcome in prefetched.items():
        if outcome is None:
            memo.companies.setdefault(k, None)
        else:
            pulled.restore_marker(k)
    return results


def _readers(
    client: EdgarClient,
    memo: PassMemo,
    prefetched: dict[int, Exception | None],
    cik: int | None,
    preds: tuple[str, ...],
) -> tuple[Any, dict[str, Any]]:
    """The readers for one security's companyfacts: its own company's and each predecessor's. A company pulled
    earlier this pass is read from the copy just written (cache-only); a company the prefetch pulled is read from
    its outcome (``_settled``), and then its unpulled predecessors read through the live client, as they would
    had the company been read live; otherwise the live client, exactly as before the prefetch."""
    reader: Any = client
    from_prefetch = False
    if cik is not None and cik in memo.companies:
        # pulled earlier this pass: read the copy just written, never the network again
        reader = EdgarClient(cache_dir=client.cache_dir, allow_live=False)
    elif cik is not None and cik in prefetched:
        reader = _settled(client, prefetched, cik)
        from_prefetch = True
    pred_readers: dict[str, Any] = {
        # a predecessor that 404'd this pass is read through the recurring client, whose negative cache answers
        # it again with no request (a cache-only reader would miss instead of reading "no companyfacts")
        p: (
            client
            if int(p) in memo.absent_ciks
            else EdgarClient(cache_dir=client.cache_dir, allow_live=False)
        )
        for p in preds
        if int(p) in memo.companies
    }
    if from_prefetch:
        for p in preds:
            # (``ingest_fundamentals_for_security`` falls back to ``reader`` for a predecessor not mapped here)
            pred_readers.setdefault(p, client)
    return reader, pred_readers


# --- the nightly's companyfacts PREFETCH ----------------------------------------------------------------------


def _companyfacts_key(cik: int) -> str:
    """The cache key every companyfacts read uses (``ingest.fundamentals``)."""
    return f"companyfacts/CIK{int(cik):010d}.json"


class _Settled:
    """The client as one read sees it after the prefetch pulled its company: the FIRST read of that company's
    companyfacts key raises the exception the pooled read raised (the same object, so its text, its class and
    its ``response.status_code`` are what the serial read would have met); every other read goes to the client.
    """

    def __init__(self, inner: Any, cache_key: str, error: Exception) -> None:
        self._inner = inner
        self._key = cache_key
        self._error: Exception | None = error

    def get_json(self, url: str, cache_key: str, **kw: Any) -> dict[str, Any]:
        if cache_key == self._key and self._error is not None:
            err, self._error = self._error, None
            raise err
        return self._inner.get_json(url, cache_key, **kw)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _settled(client: EdgarClient, prefetched: dict[int, Exception | None], cik: int) -> Any:
    """The reader for a company the prefetch pulled. A success: a cache-only client over the copy just written
    (exactly the reader the loop gives a company pulled earlier this pass — the 24 h grace would otherwise make
    it due again and pull it twice). A failure: its exception, raised ONCE in place of the read (``_Settled``) and
    then forgotten, so any later read of that company in this call reaches the live client as it always did.
    """
    outcome = prefetched[cik]
    if outcome is None:
        return EdgarClient(cache_dir=client.cache_dir, allow_live=False)
    del prefetched[cik]
    return _Settled(client, _companyfacts_key(cik), outcome)


def _pull_companyfacts(client: EdgarClient, cik: int) -> Exception | None:
    """A pool worker: the client's NORMAL read of one company's companyfacts (so the gate, the cache write and
    the 404 marker are exactly what the serial read would do), the body DISCARDED (never held across the pool).
    Returns the exception it raised, or None. Never touches the database (the SEC budget's own connection
    aside, as on every live read)."""
    key = _companyfacts_key(cik)
    try:
        timed("fundamentals")(client.get_text)(companyfacts_url(cik), key)
    except (
        Exception
    ) as exc:  # noqa: BLE001 — handed back: the serial step meets it in place of its read
        return exc
    return None


@dataclass
class _Prefetch:
    """One call's prefetch: per company (CIK) the outcome of its pooled read (None = the fresh copy is on disk,
    else the exception it raised), and each pulled company's 404 marker as it stood before the pull (its mtime,
    or None when there was none) so an outcome no read consumed can be undone (``restore_marker``).
    """

    outcomes: dict[int, Exception | None] = field(default_factory=dict)
    markers: dict[int, float | None] = field(default_factory=dict)
    cache_dir: Any = None

    def restore_marker(self, cik: int) -> None:
        if self.cache_dir is None or cik not in self.markers:
            return
        marker = Path(self.cache_dir) / (_companyfacts_key(cik) + ".404")
        before = self.markers[cik]
        try:
            if before is None:
                marker.unlink(missing_ok=True)
            elif marker.exists():
                os.utime(marker, (before, before))
        except OSError:
            pass  # best effort: a marker left newer only delays a re-ask to the next qualifying filing


def _marker_mtime(client: EdgarClient, cik: int) -> float | None:
    marker = Path(client.cache_dir) / (_companyfacts_key(cik) + ".404")
    try:
        return marker.stat().st_mtime
    except OSError:
        return None


def _prefetch_companyfacts(
    conn: psycopg.Connection,
    securities: list[Security],
    client: EdgarClient,
    memo: PassMemo,
    workers: int,
) -> _Prefetch:
    """Pull the DUE companyfacts of the companies the loop is about to read, concurrently, before it runs.

    The companies: the CURRENT CIK of each security the loop will read — not in ``memo.securities``, with a CIK,
    its company not yet in ``memo.companies`` (pulled or failed this pass), and none of its predecessors failed
    this pass (the loop reports those without a read). Predecessor CIKs are not pulled here: the loop reads one
    only after its successor's read succeeded, so a pooled pull could ask (and write a 404 marker) where the
    serial step never would. A company is pulled only when its read would go to the network now
    (``EdgarClient.would_fetch``: the key class, the Q17 gate, the X8 marker); the rest the loop reads from the
    cache as before. Each pull is the client's own read, on THIS client: its counters (``live_fetches`` /
    ``live_completed``, under its lock), its per-client rate limiter (locked) and the global SEC budget
    (``ingest/sec_budget.py``: a process-wide registry, a semaphore and a lock) are thread-safe, which the walk's
    fetch-ahead already relies on. Every database read happens here on the writer before the pool starts, and
    the transaction is ended before the wait.

    Fail-open: a connection already in a failed transaction, or a planning read that fails, means no prefetch
    (the loop then reads every company itself, as before). The pool is always shut down before this returns.
    Timings: each pull runs under a worker meter (``pass_timings.in_worker``) and is absorbed on the writer, so
    its seconds land in ``concurrent_s`` and its request counts under ``fundamentals``; the writer's wait stays
    in the ``fundamentals`` leg's own time."""
    if not callable(getattr(client, "would_fetch", None)):
        return _Prefetch()
    pending: list[Security] = []
    seen: set[UUID] = set()
    for sec in securities:
        if sec.id in memo.securities or sec.id in seen or not sec.cik:
            continue
        seen.add(sec.id)
        if int(sec.cik) in memo.companies:
            continue  # pulled earlier this pass (read from that copy), or failed (reported without a read)
        pending.append(sec)
    if not pending:
        return _Prefetch()
    if conn.info.transaction_status == TransactionStatus.INERROR:
        return _Prefetch()  # the loop meets that failed transaction exactly as before
    conn.commit()  # what the loop does before its first company: never plan inside a caller's transaction
    try:
        lineage = cik_lineage.predecessor_ciks(conn, [s.id for s in pending])
        conn.commit()
    except Exception as exc:  # noqa: BLE001 — a planning read failed: every company is read in line
        conn.rollback()
        print(f"  warn: fundamentals prefetch not planned ({type(exc).__name__}: {exc})")
        return _Prefetch()
    ciks: list[int] = []
    for sec in pending:
        if any(memo.companies.get(int(p)) is not None for p in lineage.get(sec.id, ())):
            continue  # a predecessor already failed this pass: the loop reports it without a read
        k = int(sec.cik)
        if k not in ciks:
            ciks.append(k)
    due: list[int] = []
    for k in ciks:
        try:
            if client.would_fetch(_companyfacts_key(k)):
                due.append(k)
        except OSError:
            continue  # a cache file that moved under the check: the loop's own read decides
    if not due:
        return _Prefetch()
    pulled = _Prefetch(
        markers={k: _marker_mtime(client, k) for k in due}, cache_dir=client.cache_dir
    )
    job = pass_timings.in_worker(_pull_companyfacts)  # decided HERE, in the writer's meter context
    pool = ThreadPoolExecutor(
        max_workers=max(1, min(workers, len(due))), thread_name_prefix="fundamentals-prefetch"
    )
    try:
        futures = [(k, pool.submit(job, client, k)) for k in due]
        for k, fut in futures:
            try:
                error, child = fut.result()
            except Exception:  # noqa: BLE001 — nothing known about this pull: read in line
                continue
            pass_timings.absorb(child)
            pulled.outcomes[k] = error
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return pulled


def ingest_fundamentals(
    conn: psycopg.Connection,
    *,
    thesis_id: UUID | None = None,
    allow_live: bool = True,
    user_agent: str | None = None,
    edgar_client: EdgarClient | None = None,
) -> list[NameResult]:
    """Ingest the quarterly revenue series for each resolved basket member of ``thesis_id`` (or, bare, EVERY
    non-archived thesis). Securities are de-duplicated across baskets (one companyfacts pull per CIK).
    Per-name fail-visible + committing on success; the caller owns nothing (this commits per name).
    """
    # Q17 (2026-10-17) — this leg is now a RECURRING client like every other nightly leg (it used to be the
    # one deliberate exception, keeping the 12h interactive TTL). That did not save bandwidth: by 22:30 the
    # 12h clock had always expired, so every basket name's companyfacts was re-pulled every night (MEASURED
    # 680 documents, 1.18 GB) to pick up the ~38 that had filed something. On a recurring client the
    # ``companyfacts/`` key class is FILING-GATED instead (``ingest/edgar/companyfacts_gate.py``): re-pulled
    # when uncached, when the cached submissions index shows a new XBRL-bearing filing since the last pull,
    # or after a weekly backstop. The gate lives on the key class in the client, so nothing here threads a
    # flag; the cost of a client built WITHOUT the recurring dial is the old bandwidth, never staleness.
    # The CLI (``python -m pipeline.ingest_fundamentals``) is this same leg run by hand, so it is gated too;
    # a name not cached yet (a new basket member) is always pulled.
    client = edgar_client or EdgarClient(
        allow_live=allow_live, user_agent=user_agent, cache_ttl_s=RECURRING_CACHE_TTL_S
    )
    if thesis_id is not None:
        one = thesis_repo.get(conn, thesis_id, workspace=WORKSPACE_ANY)
        if one is None:
            raise LookupError(f"thesis {thesis_id} not found")
        theses = [one]
    else:
        theses = thesis_repo.list_all(conn, workspace=WORKSPACE_ANY)

    memo = PassMemo()
    results: list[NameResult] = []
    for thesis in theses:
        secs: list[Security] = []
        for m in thesis.basket:
            if m.security_id is None or m.security_id in memo.securities:
                continue  # unresolved placement, or a name already pulled from another basket
            sec = master.get(conn, m.security_id, tenant_id=DATA_TENANT_ID)  # DATA (domain.scopes)
            if sec is None:
                memo.securities.add(m.security_id)
                results.append(NameResult(m.ticker, m.security_id, error="not in tenant master"))
                continue
            secs.append(sec)
        results += ingest_fundamentals_for_securities(
            conn, secs, client=client, tenant_id=DATA_TENANT_ID, memo=memo
        )
    return results


def _report(results: list[NameResult]) -> int:
    """Print a per-name summary; return the number that errored (the process exit signal). A known-absent
    name (the X8 negative cache) still counts as errored here — this CLI reports every name it walked.
    """
    total_new = sum(r.appended for r in results)
    errored = [r for r in results if r.error]
    for r in results:
        if r.error:
            print(f"  {r.ticker or r.security_id}: ERROR: {r.error}")
        else:
            # skips (already-stored versions) surface only when nonzero — loudness marks the exception
            sk = f", {r.skipped} already stored" if r.skipped else ""
            sc = f", {len(r.screened)} row(s) screened out" if r.screened else ""
            print(f"  {r.ticker or r.security_id}: +{r.appended} quarters{sk}{sc}")
    screened = sum(len(r.screened) for r in results)
    sc = f", {screened} revenue row(s) screened out (data quality)" if screened else ""
    print(f"done: {len(results)} names, +{total_new} quarterly facts{sc}, {len(errored)} errored")
    return len(errored)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Backfill the §2.2 quarterly revenue series (companyfacts) into fact_fundamentals."
    )
    p.add_argument("--thesis", default=None, help="thesis id (uuid); omit to run EVERY basket")
    p.add_argument(
        "--no-live",
        action="store_true",
        help="cache-only (no network); else live (needs ALPHADECK_USER_AGENT)",
    )
    args = p.parse_args(argv)

    conn = connect()
    # W1 — how a writer waiting for one of this run's companies names it
    name_session(conn, "alphadeck-writer:cli-fundamentals")
    try:
        results = ingest_fundamentals(
            conn,
            thesis_id=UUID(args.thesis) if args.thesis else None,
            allow_live=not args.no_live,
        )
    finally:
        conn.close()
    if _report(results):
        raise SystemExit(1)  # surface partial failure to a wrapper, non-silently


if __name__ == "__main__":
    main()

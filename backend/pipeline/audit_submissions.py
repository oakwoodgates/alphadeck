"""Nightly passenger step: cache the complete submission of a filing a steward cited.

The share-count audit reads the EDGAR cache alone, so a steward-set share count whose cited filing
is not cached could never be checked. This step fetches that filing's complete submission once and
caches it. Bounded per night (``MAX_FETCHES_PER_NIGHT``, the pass's time bound, failures in a row);
a filing that failed last pass goes last; an oversized or cut-off body is not cached. Fail-open;
writes no row.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from domain.filing_refs import filing_accession
from domain.market_time import market_today
from domain.platform_values import ratifier_kind
from domain.settings import get_settings
from ingest.edgar.client import EdgarClient, InvalidBody

BLOCK_KEY = "audit_submissions"
LEG = "audit_submissions"
# The most complete submissions fetched in one night. Normal need is a handful (the steward's Fixes since the last
# pass, each from a filing nothing else fetched); this is a backstop well above that, so a backlog (the first night,
# or a long outage) drains over a few nights without one night spending minutes of SEC requests. A submission can be
# tens of MB (exhibits and encoded graphics travel in it).
MAX_FETCHES_PER_NIGHT = 25
STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_NO_LIVE = "skipped: no-live"
VALUE_TYPES = ("shares_outstanding",)

# the CIK in an EDGAR archive path: /edgar/data/<cik>/<accession, dashed or not>/
_ARCHIVE_CIK = re.compile(r"/edgar/data/(\d+)/\d{10}-?\d{2}-?\d{6}/")


@dataclass(frozen=True)
class Wanted:
    """One filing to fetch: its accession, the complete submission's URL and the cache key the audit reads."""

    accession: str
    url: str
    cache_key: str


@dataclass
class Plan:
    """What tonight's step found: the filings to fetch (one per accession, in ``run``'s order), and the values it
    skipped because their ``source_ref`` names no EDGAR accession."""

    wanted: list[Wanted] = field(default_factory=list)
    unparsed: int = 0
    readable: int = (
        0  # steward-set values whose cited filing the audit can already read from the cache
    )


def submission_key(accession: str) -> str:
    """The cache key of a filing's complete submission (``forms/<accession>/<accession>.txt``)."""
    return f"forms/{accession}/{accession}.txt"


def submission_url(source_ref: str | None, *, archives_base: str) -> str | None:
    """The complete submission's URL for the filing ``source_ref`` names, else None (no accession, or no CIK in the
    path): the settings' archive base, never the cited host."""
    acc = filing_accession(source_ref)
    m = _ARCHIVE_CIK.search(source_ref or "")
    if acc is None or m is None:
        return None
    return f"{archives_base}/{int(m.group(1))}/{acc.replace('-', '')}/{acc}.txt"


def readable(cache_dir: Path, source_ref: str) -> bool:
    """Can the audit read the cited filing from the cache: the cited document under its own key, or the filing's
    complete submission (``platform_values.audit._read_cited_document``'s two keys; a folder citation needs the
    submission)."""
    from platform_values.verify import doc_cache_key

    acc = filing_accession(source_ref)
    if acc is None:
        return False
    if (cache_dir / submission_key(acc)).is_file():
        return True
    key = doc_cache_key(source_ref)
    folder = key is not None and key.rsplit("/", 1)[-1] in (acc, acc.replace("-", ""))
    return key is not None and not folder and (cache_dir / key).is_file()


def plan(values: Iterable[Mapping[str, Any]], *, cache_dir: Path, archives_base: str) -> Plan:
    """PURE over the cache's file listing: the filings to fetch for ``values`` (the values shown today), each
    accession once. Only steward-set values count."""
    out = Plan()
    seen: set[str] = set()
    for v in values:
        if ratifier_kind(v.get("ratified_by")) != "steward":
            continue  # quiet: a value no steward set: this step fetches only what a steward cited
        ref = v.get("source_ref")
        url = submission_url(ref, archives_base=archives_base)
        if url is None:
            out.unparsed += 1
            continue
        acc = filing_accession(ref)
        assert acc is not None  # submission_url read it
        if readable(cache_dir, ref):
            out.readable += 1
            continue
        if acc in seen:
            continue  # quiet: the same filing cited by another value is already wanted
        seen.add(acc)
        out.wanted.append(Wanted(accession=acc, url=url, cache_key=submission_key(acc)))
    return out


def shown_values(conn: psycopg.Connection, *, today: date) -> list[dict[str, Any]]:
    """Every share count shown today (``platform_values.state.read_states``: a fixed number of reads)."""
    from platform_values import state
    from repositories import platform_value_repo as repo

    ids: list[UUID] = list(repo.companies_with_platform_rows(conn))
    out: list[dict[str, Any]] = []
    for fact_type in VALUE_TYPES:
        for st in state.read_states(conn, ids, fact_type, asof=today).values():  # type: ignore[arg-type]
            if st.value is not None:
                out.append(dict(st.value))
    return out


class TooLarge(InvalidBody):
    """A submission larger than the audit reads: never cached."""


def max_bytes() -> int:
    """The largest complete submission the audit reads (``platform_values.audit._read_cited_document``'s bound)."""
    from ingest.edgar import cached_filing
    from platform_values.audit import SUBMISSION_BOUND_MULTIPLE

    return SUBMISSION_BOUND_MULTIPLE * cached_filing.MAX_DOCUMENT_BYTES


def _whole_submission(text: str) -> None:
    """``validate`` for the client: a body over ``max_bytes`` is ``TooLarge``; a complete submission ends
    ``</SEC-DOCUMENT>``. Either way the body is not cached."""
    if len(text.encode("utf-8")) > max_bytes():
        raise TooLarge(f"over {max_bytes():,} bytes, the most the audit reads")
    if not text.rstrip().endswith("</SEC-DOCUMENT>"):
        raise InvalidBody("not a whole complete submission (it does not end </SEC-DOCUMENT>)")


def _line(block: Mapping[str, Any]) -> str:
    if block["status"] == STATUS_NO_LIVE:
        return "audit filings: skipped (no-live)"
    if block["status"] == STATUS_ERROR:
        return f"audit filings: the step failed ({block.get('error')}); nothing else changes"
    line = (
        f"audit filings: {block['fetched']} fetched, {block['failed']} failed, {block['too_large']} too large, "
        f"{block['left']} left for tomorrow (of {block['wanted']} not cached; {block['unparsed']} cite no EDGAR "
        "filing)"
    )
    return f"{line}; stopped: {block['stopped']}" if block.get("stopped") else line


def previous(block: Mapping[str, Any] | None) -> tuple[set[str], set[str]]:
    """``(failed, too large)`` accessions of the previous finished live pass's block (empty sets with none)."""
    b = block if isinstance(block, Mapping) else {}

    def accs(key: str) -> set[str]:
        v = b.get(key)
        return {str(x) for x in v} if isinstance(v, list) else set()

    return accs("failed_accessions"), accs("too_large_accessions")


def _now() -> datetime:
    """The wall clock the time-bound check reads (a seam: the test fakes it)."""
    return datetime.now(timezone.utc)


def run(
    *,
    live: bool,
    connect: Callable[[], psycopg.Connection],
    client: EdgarClient | None = None,
    today: date | None = None,
    max_fetches: int = MAX_FETCHES_PER_NIGHT,
    pass_started_at: datetime | None = None,
    previous_block: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Run the step and return its block (counts, ``stopped``, ``errors``, accessions,
    ``admin_line``).

    ``pass_started_at`` enables the time-bound check (None: no check); ``previous_block`` is this
    step's block on the previous finished live pass. Never raises: a fault is a ``status: error``
    block."""
    from notify.escape import one_line
    from pipeline.nightly_extraction import recurring_client
    from pipeline.vendor_share_check import MAX_FAILURES_IN_A_ROW
    from pipeline.vendor_share_evidence import RESERVE_S, STOP_NO_TIME

    block: dict[str, Any] = {
        "status": STATUS_OK,
        "max_per_night": max_fetches,
        "wanted": 0,
        "fetched": 0,
        "failed": 0,
        "too_large": 0,
        "left": 0,
        "unparsed": 0,
        "stopped": None,
        "errors": [],
        "failed_accessions": [],
        "too_large_accessions": [],
    }
    if not live:
        block["status"] = STATUS_NO_LIVE
        block["admin_line"] = _line(block)
        return block
    try:
        day = today or market_today()
        conn = connect()
        try:
            conn.read_only = True  # a look: the step writes no row
            values = shown_values(conn, today=day)
            conn.rollback()
        finally:
            conn.close()
        c = client or recurring_client(True)
        p = plan(values, cache_dir=c.cache_dir, archives_base=get_settings().sec_archives_base)
        failed_before, large_before = previous(previous_block)
        block["wanted"] = len(p.wanted)
        block["unparsed"] = p.unparsed
        # too large on the previous pass: not asked again, still counted and carried forward
        held = [w for w in p.wanted if w.accession in large_before]
        block["too_large"] = len(held)
        block["too_large_accessions"] = sorted(w.accession for w in held)
        # by accession, a filing that failed on the previous pass last
        order = sorted(
            (w for w in p.wanted if w.accession not in large_before),
            key=lambda w: (w.accession in failed_before, w.accession),
        )
        tonight, rest = order[:max_fetches], order[max_fetches:]
        block["left"] = len(rest)
        limit_s = float(get_settings().cron_run_timeout_s)
        in_a_row = 0
        for i, w in enumerate(tonight):
            if pass_started_at is not None:
                left_s = limit_s - (_now() - pass_started_at).total_seconds()
                if left_s < RESERVE_S:
                    block["stopped"] = STOP_NO_TIME
            if in_a_row >= MAX_FAILURES_IN_A_ROW:
                block["stopped"] = f"{MAX_FAILURES_IN_A_ROW} failed fetches in a row"
            if block["stopped"]:
                block["left"] += len(tonight) - i
                break
            try:
                c.get_text(w.url, w.cache_key, validate=_whole_submission)
                block["fetched"] += 1
                in_a_row = 0
            except TooLarge:
                block["too_large"] += 1
                block["too_large_accessions"].append(w.accession)
                in_a_row = 0
            except Exception as e:  # noqa: BLE001 — one filing's failure never stops the rest
                block["failed"] += 1
                block["failed_accessions"].append(w.accession)
                block["errors"].append(one_line(f"{w.accession}: {type(e).__name__}: {e}", 200))
                in_a_row += 1
    except Exception as e:  # noqa: BLE001 # quiet: Admin lists it as a failed leg
        block["status"] = STATUS_ERROR
        block["error"] = f"{type(e).__name__}: {e}"
    block["admin_line"] = _line(block)
    return block


__all__ = [
    "BLOCK_KEY",
    "LEG",
    "MAX_FETCHES_PER_NIGHT",
    "Plan",
    "TooLarge",
    "max_bytes",
    "previous",
    "Wanted",
    "plan",
    "readable",
    "run",
    "shown_values",
    "submission_key",
    "submission_url",
]

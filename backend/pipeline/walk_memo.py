"""Walk each company once per nightly pass (``Settings.nightly_walk_once``).

The nightly (``pipeline.daily.run_daily``) walks every thesis's basket through ``ingest_thesis``. Theses share
companies: MEASURED on prod 2026-12, 67 theses held 2,599 basket memberships over 1,768 distinct companies, so 831
company walks a night repeated a walk an earlier thesis made minutes before (a Yahoo pull under the 4 per second
gate, SEC submissions reads, thousands of cached Form 4 reads) and appended nothing. ``PassMemo``
(``pipeline/ingest_fundamentals.py``) already spares the fundamentals step that repeat; this does the same for the
company walk.

THE RULE. The pass keeps ``security_id -> NameResult`` of the CLEAN walks (``is_clean``). For each thesis, a
resolved basket member is REUSABLE when its company is in the memo and is not in this thesis's onboarding windows;
``ingest_thesis`` walks only the others (``only_security_ids``), and ``merge`` rebuilds the thesis's result list in
basket order, one row per resolved basket row exactly as a full walk returns it. A reused row is a COPY
(``reused_copy``, never the memo's own object): it carries the first walk's STATE facts and zeroes its EVENT
counts, because a second walk of the same company in the same pass appends nothing. So every count, line and
artifact key reads as it did when the company was walked twice. The memo is filled only from what
``ingest_thesis`` returned, before the T3 excuse, and never when the thesis's ingest raised.

ACCEPTED DIFFERENCES (the next pass picks each up): a company on a later thesis no longer gets a second walk
minutes after its first, so within one pass it loses a second Yahoo pull that could catch a late close, a
re-version of an 8-K / 13D / fund-shares row that changed mid-pass, a filing accepted mid-pass on a daytime manual
run, and a bar withheld before the settle time that a later walk would store. And where a later thesis's second
walk could itself fail or meet a busy company lock (stamping that thesis ``ingest_fresh=false``), the thesis now
rests on the first, clean walk.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from uuid import UUID

from domain.thesis import Thesis
from ingest.skips import FORM4_UNPARSEABLE, is_known
from pipeline.ingest_thesis import NameResult


def is_clean(r: NameResult, known_skips: Collection[str] | None) -> bool:
    """Is ``r`` a walk a later thesis may reuse? Only a walk that fully ran and left nothing a second walk would
    retry: no error, no busy lock, not onboarding, no failed filing index or gap fill, no leg error, no vendor
    404, no 13D/G row stored without its filer identity, and no Form 4 skipped as unparseable that the previous
    finished pass did not also skip (a NEW one is retried by every walk). In doubt, not clean: a second walk is
    only slower, a wrong reuse can lose a retry."""
    if r.error is not None or r.lock_busy or r.leg_errors or r.price_not_found:
        return False
    if r.onboarding is not None or r.onboarding_deferred:
        return False
    if r.filing_index_error or r.price_fill_error:
        return False
    if r.sched13_identity_skipped:
        return False
    return not any(
        s.kind == FORM4_UNPARSEABLE and not is_known(known_skips, s.kind, s.accession)
        for s in r.ingest_skips
    )


def reused_copy(r: NameResult) -> NameResult:
    """A new ``NameResult`` for a basket row whose company an earlier thesis walked this pass: the STATE facts of
    that walk (what a second walk would report again: the edges, the stop and rename facts, the standing skips
    and holds, the EDGAR coverage facts) and ZERO for every EVENT (what only the first walk did: appends,
    re-versions, holds and acceptance set-asides it wrote, fills, first-night split stamps, its lock wait).
    """
    return replace(
        r,
        form4_appended=0,
        price_bars_appended=0,
        form4_txn_rejected=0,
        price_bars_reversioned=0,
        price_split_first_night=(),
        price_split_stamp=None,
        price_split_stamped=0,
        price_split_provenance=None,
        price_bars_filled=(),
        price_fill_split=None,
        fund_shares_appended=0,
        fund_shares_reversioned=0,
        form8k_appended=0,
        form8k_reversioned=0,
        sched13_appended=0,
        sched13_reversioned=0,
        sched13_identity_skipped=0,
        lock_waited_s=0.0,
        acceptance_header=0,
        acceptance_bounded=0,
        filing_index_appended=0,
        filing_index_accepted_set_aside=0,
        # the containers are shared with the memo's copy: give the copy its own
        price_bars_split_normalized=dict(r.price_bars_split_normalized),
        reused=True,
    )


@dataclass
class WalkMemo:
    """One pass's clean company walks (``security_id -> NameResult``, each a private snapshot)."""

    walks: dict[UUID, NameResult] = field(default_factory=dict)

    def reusable(self, thesis: Thesis, onboarding: Mapping[UUID, object]) -> frozenset[UUID]:
        """The thesis's resolved members already walked cleanly this pass and not in its onboarding windows."""
        return frozenset(
            m.security_id
            for m in thesis.basket
            if m.security_id is not None
            and m.security_id in self.walks
            and m.security_id not in onboarding
        )

    @staticmethod
    def to_walk(thesis: Thesis, reusable: Collection[UUID]) -> frozenset[UUID]:
        """The thesis's resolved members ``ingest_thesis`` still walks (``only_security_ids``)."""
        return frozenset(
            m.security_id
            for m in thesis.basket
            if m.security_id is not None and m.security_id not in reusable
        )

    def merge(
        self, thesis: Thesis, walked: Iterable[NameResult], reusable: Collection[UUID]
    ) -> list[NameResult]:
        """The thesis's results in basket order, one per resolved basket row as a full walk returns them: a
        walked row takes the next result ``ingest_thesis`` returned for its company (a company in two segments
        is two rows, walked twice, as before), a reused row a fresh copy of the memo's. A returned result no
        row takes is kept at the end, never dropped (#9), unless its company was reused (a walk the scope did
        not ask for: the reused copy already stands for that row)."""
        queues: dict[UUID, deque[NameResult]] = {}
        for r in walked:
            queues.setdefault(r.security_id, deque()).append(r)
        out: list[NameResult] = []
        for m in thesis.basket:
            sid = m.security_id
            if sid is None:
                continue
            if sid in reusable:
                out.append(reused_copy(self.walks[sid]))
                continue
            q = queues.get(sid)
            if q:
                out.append(q.popleft())
        for sid, q in queues.items():
            if sid not in reusable:
                out.extend(q)
        return out

    def remember(self, walked: Iterable[NameResult], known_skips: Collection[str] | None) -> None:
        """Keep each company this thesis walked when EVERY row of its walk is clean (a company in two segments
        is walked twice); the first walk is kept, as a private copy, and an earlier entry is never replaced.
        """
        by_sid: dict[UUID, list[NameResult]] = {}
        for r in walked:
            by_sid.setdefault(r.security_id, []).append(r)
        for sid, rows in by_sid.items():
            if sid in self.walks or not all(is_clean(r, known_skips) for r in rows):
                continue
            first = rows[0]
            self.walks[sid] = replace(
                first, price_bars_split_normalized=dict(first.price_bars_split_normalized)
            )


def print_reuse_line(rows: Iterable[NameResult]) -> None:
    """ONE quiet line counting the basket rows that reused an earlier thesis's walk this pass; nothing when
    none did. Information only (#7): the walk it reused is the one counted everywhere else."""
    n = sum(1 for r in rows if getattr(r, "reused", False))
    if n:
        print(
            f"{n} company walk(s) reused from an earlier thesis this pass (each company is walked once a "
            "pass; ALPHADECK_NIGHTLY_WALK_ONCE=false walks every basket in full)"
        )

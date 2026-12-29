"""Walk each company once per nightly pass (``Settings.nightly_walk_once``).

Theses share companies, so one pass keeps its CLEAN walks (``is_clean``) by ``security_id``. A later
thesis walks only members not yet walked cleanly and not onboarding; ``merge`` rebuilds its results
in basket order. A reused row (``reused_copy``) keeps the first walk's state facts and zeroes its
event counts. What a second walk could have caught mid-pass waits for the next pass.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from uuid import UUID

from domain.thesis import Thesis
from pipeline.ingest_thesis import NameResult
from skips.kinds import FORM4_UNPARSEABLE
from skips.tally import is_known


def is_clean(r: NameResult, known_skips: Collection[str] | None) -> bool:
    """Is ``r`` a walk a later thesis may reuse? Only one that left nothing a second walk would
    retry, including a Form 4 skipped as unparseable that ``known_skips`` does not hold. In doubt,
    not clean: a second walk is only slower, a wrong reuse can lose a retry."""
    if r.error is not None or r.lock_busy or r.leg_errors or r.price_not_found:
        return False
    if r.onboarding is not None or r.onboarding_deferred:
        return False
    if r.filing_index_error or r.price_fill_error:
        return False
    if r.sched13_identity_skipped:
        return False
    return not any(
        s.kind == FORM4_UNPARSEABLE
        and not is_known(known_skips, s.kind, s.accession, s.security_id)
        for s in r.ingest_skips
    )


def reused_copy(r: NameResult) -> NameResult:
    """A copy of an earlier walk this pass, marked ``reused``: it keeps the STATE facts a second
    walk would report again and zeroes every EVENT only the first walk did (appends, re-versions,
    fills, split stamps, set-asides, its lock wait)."""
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
        price_reread=None,
        price_seconds=None,
        price_version_rows=0,
        price_session=None,
        fund_shares_appended=0,
        fund_shares_reversioned=0,
        form8k_appended=0,
        form8k_reversioned=0,
        sched13_appended=0,
        sched13_reversioned=0,
        sched13_identity_skipped=0,
        sched13_outbound_skipped=0,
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
        """The thesis's resolved members already walked cleanly this pass and not in its onboarding
        windows."""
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
        """The thesis's results in basket order, one per resolved basket row: a walked row takes the
        next result returned for its company, a reused row a fresh copy of the memo's. A returned
        result no row takes is kept at the end, never dropped (invariant #9), unless its company was
        reused."""
        queues: dict[UUID, deque[NameResult]] = {}
        for r in walked:
            queues.setdefault(r.security_id, deque()).append(r)
        out: list[NameResult] = []
        for m in thesis.basket:
            sid = m.security_id
            if sid is None:
                continue  # quiet: no company to walk; the Cockpit shows it as unresolved
            if sid in reusable:
                out.append(reused_copy(self.walks[sid]))
                continue  # quiet: the copy of the first walk is in the results
            q = queues.get(sid)
            if q:
                out.append(q.popleft())
        for sid, q in queues.items():
            if sid not in reusable:
                out.extend(q)
        return out

    def remember(self, walked: Iterable[NameResult], known_skips: Collection[str] | None) -> None:
        """Keep each company this thesis walked when EVERY row of its walk is clean (a company in
        two segments is walked twice); the first walk is kept, as a private copy, and an earlier
        entry is never replaced.
        """
        by_sid: dict[UUID, list[NameResult]] = {}
        for r in walked:
            by_sid.setdefault(r.security_id, []).append(r)
        for sid, rows in by_sid.items():
            if sid in self.walks or not all(is_clean(r, known_skips) for r in rows):
                continue  # quiet: the first clean walk is kept; an unclean one is walked again
            first = rows[0]
            self.walks[sid] = replace(
                first, price_bars_split_normalized=dict(first.price_bars_split_normalized)
            )


def print_reuse_line(rows: Iterable[NameResult]) -> None:
    """ONE quiet line counting the basket rows that reused an earlier thesis's walk this pass;
    nothing when none did. Information only (#7): the walk it reused is the one counted everywhere
    else."""
    n = sum(1 for r in rows if getattr(r, "reused", False))
    if n:
        print(
            f"{n} company walk(s) reused from an earlier thesis this pass (each company is walked once a "
            "pass; ALPHADECK_NIGHTLY_WALK_ONCE=false walks every basket in full)"
        )

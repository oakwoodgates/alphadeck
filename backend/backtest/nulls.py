"""The two null models a backtest on a hindsight-built universe is read against.

  TIMING NULL          same name, K random entry sessions in the window, same horizon and scorer.
  NAME-SELECTION NULL  same entry date, K random other roster members, same horizon and scorer.

Both sides carry the same selection bias. Draws are priced through ``RealizedPrices``, never a
point-in-time view, each episode from its own sub-seed, so adding one never reshuffles the others.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from random import Random
from statistics import median
from uuid import UUID

from replay.schema import Episode
from replay.scoring import RealizedPrices, score_window

DEFAULT_DRAWS = 50

# A thesis's roster as of a date, supplied by the caller so this module needs no database. Where no
# basket snapshot covers the date it may be the live basket; the real arm and the name null then
# draw from the same roster, which is symmetric but not point-in-time.
RosterAt = Callable[[UUID, date], Sequence[UUID]]


@dataclass(frozen=True)
class NullDraw:
    """One counterfactual decision, priced through the same scorer as the real one."""

    kind: str  # "timing" | "name"
    thesis_id: UUID
    episode_security_id: UUID
    episode_arm_date: date
    security_id: (
        UUID  # the name actually priced (differs from the episode's only for the name null)
    )
    entry_date: date
    horizon_days: int
    forward_return: float | None
    #: against the basket's equal-weight MEAN move — what an equal-weight basket position earned
    excess_return: float | None
    #: against the basket's MEDIAN move — what the TYPICAL member earned
    excess_return_vs_median: float | None = None


@dataclass(frozen=True)
class EpisodeNulls:
    """One episode's real result beside its two null distributions."""

    thesis_id: UUID
    security_id: UUID
    arm_date: date
    horizon_days: int
    forward_return: float | None
    excess_return: float | None
    excess_return_vs_median: float | None
    timing: list[NullDraw]
    name: list[NullDraw]


def episode_seed(seed: str, ep: Episode) -> int:
    """This episode's own RNG seed. Derived from the run seed plus the episode's identity, so a draw is a
    pure function of (run, episode) and adding episodes never reshuffles the existing ones."""
    key = f"{seed}|{ep.thesis_id}|{ep.security_id}|{ep.arm_date.isoformat()}"
    return int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big")


def horizon_days(ep: Episode) -> int | None:
    """The episode's OWN hold horizon. Every null draw uses it, so a null is never scored over a window
    the real decision did not claim -- the comparison would otherwise be between two horizons rather than
    between two decisions."""
    if ep.exit_by is None or ep.arm_date is None:
        return None
    days = (ep.exit_by - ep.arm_date).days
    return days if days > 0 else None


@dataclass(frozen=True)
class BasketMove:
    """What a thesis's basket did over one window, over the members that priced.

    ``mean`` is what an equal-weight basket position earned (the ``excess_return`` benchmark);
    ``median`` is what the typical member did, which one outlier cannot move. Which one headlines is
    ``pooled.HEADLINE_EXCESS``.
    """

    mean: float | None
    median: float | None
    #: how many members PRICED — the denominator both statistics were taken over
    n: int


_NO_MOVE = BasketMove(mean=None, median=None, n=0)


class _BasketBenchmark:
    """The basket's move over a window as a ``BasketMove``, read from the same prices as every other
    return here. Memoized on ``(thesis, entry, exit)``, since the nulls repeat the same arguments.
    """

    def __init__(self, realized: RealizedPrices, roster_at: RosterAt) -> None:
        self._realized = realized
        self._roster_at = roster_at
        self._cache: dict[tuple[UUID, date, date], BasketMove] = {}

    def __call__(self, thesis_id: UUID, entry: date, exit_: date) -> BasketMove:
        key = (thesis_id, entry, exit_)
        if key not in self._cache:
            members = list(self._roster_at(thesis_id, entry))
            rets = [
                w.forward_return
                for sid in members
                if (w := score_window(self._realized, sid, entry, exit_)) is not None
            ]
            # EQUAL-weight, and the denominator is the names that actually PRICED, not the roster size:
            # dividing by names with no tape would drag the benchmark toward zero and flatter every
            # excess return against it. The median is taken over the SAME list, so the two figures never
            # describe different populations.
            self._cache[key] = (
                BasketMove(mean=sum(rets) / len(rets), median=median(rets), n=len(rets))
                if rets
                else _NO_MOVE
            )
        return self._cache[key]


def _excess(ret: float | None, bench: float | None) -> float | None:
    return None if ret is None or bench is None else ret - bench


def draw_nulls(
    episodes: list[Episode],
    realized: RealizedPrices,
    *,
    roster_at: RosterAt,
    sessions: Sequence[date],
    seed: str,
    draws: int = DEFAULT_DRAWS,
) -> list[EpisodeNulls]:
    """Both nulls for every scoreable episode.

    ``sessions`` is the run's own trading-session list — the timing null draws entry dates from the days
    the market was actually open in this window, not from a calendar, so a draw is a decision that could
    have been made rather than one that could not.
    """
    bench = _BasketBenchmark(realized, roster_at)
    out: list[EpisodeNulls] = []
    for ep in episodes:
        h = horizon_days(ep)
        if h is None or ep.arm_date is None:
            continue  # quiet: no horizon for a null to match; the pooled report shows scoreable against all
        real = score_window(realized, ep.security_id, ep.arm_date, ep.exit_by)
        real_ret = real.forward_return if real else None
        real_exit = real.exit_date if real else ep.exit_by
        rng = Random(episode_seed(seed, ep))

        timing: list[NullDraw] = []
        # the days this decision could have been made instead: the run's real sessions, minus the one it
        # WAS made on (a null that can draw the real answer is not a null)
        candidates = [d for d in sessions if d != ep.arm_date]
        for entry in _sample(rng, candidates, draws):
            exit_ = entry + (ep.exit_by - ep.arm_date)
            w = score_window(realized, ep.security_id, entry, exit_)
            timing.append(
                NullDraw(
                    kind="timing",
                    thesis_id=ep.thesis_id,
                    episode_security_id=ep.security_id,
                    episode_arm_date=ep.arm_date,
                    security_id=ep.security_id,
                    entry_date=entry,
                    horizon_days=h,
                    forward_return=w.forward_return if w else None,
                    excess_return=_excess(
                        w.forward_return if w else None, bench(ep.thesis_id, entry, exit_).mean
                    ),
                    excess_return_vs_median=_excess(
                        w.forward_return if w else None, bench(ep.thesis_id, entry, exit_).median
                    ),
                )
            )

        name: list[NullDraw] = []
        # ...and the names it could have been made ON, from the roster AS OF the entry date, minus itself
        peers = [s for s in roster_at(ep.thesis_id, ep.arm_date) if s != ep.security_id]
        for sid in _sample(rng, peers, draws):
            w = score_window(realized, sid, ep.arm_date, ep.exit_by)
            name.append(
                NullDraw(
                    kind="name",
                    thesis_id=ep.thesis_id,
                    episode_security_id=ep.security_id,
                    episode_arm_date=ep.arm_date,
                    security_id=sid,
                    entry_date=ep.arm_date,
                    horizon_days=h,
                    forward_return=w.forward_return if w else None,
                    excess_return=_excess(
                        w.forward_return if w else None,
                        bench(ep.thesis_id, ep.arm_date, ep.exit_by).mean,
                    ),
                    excess_return_vs_median=_excess(
                        w.forward_return if w else None,
                        bench(ep.thesis_id, ep.arm_date, ep.exit_by).median,
                    ),
                )
            )

        out.append(
            EpisodeNulls(
                thesis_id=ep.thesis_id,
                security_id=ep.security_id,
                arm_date=ep.arm_date,
                horizon_days=h,
                forward_return=real_ret,
                excess_return=_excess(real_ret, bench(ep.thesis_id, ep.arm_date, real_exit).mean),
                excess_return_vs_median=_excess(
                    real_ret, bench(ep.thesis_id, ep.arm_date, real_exit).median
                ),
                timing=timing,
                name=name,
            )
        )
    return out


def _sample(rng: Random, population: Sequence, k: int) -> list:
    """``k`` draws without replacement, or the whole population when it has ``k`` or fewer.

    A small population is never resampled up to ``k``: that would invent confidence the data
    lacks."""
    if not population:
        return []
    if len(population) <= k:
        return list(population)
    return rng.sample(list(population), k)

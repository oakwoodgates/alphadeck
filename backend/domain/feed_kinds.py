"""The feed kinds a recency monitor can report on: one vocabulary, one prose table.

``pipeline/tape_health.py`` owns the staleness rule. This module owns what differs per feed: the
noun and the repair advice (a dead price tape and a dead fund-shares sample need different fixes).
``stale_feed_bits`` is the one builder the notifier and the Admin run row call, so a kind's wording
exists once. No I/O, clock, DB or settings.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class FeedKind:
    """One monitored per-name feed: its wire ``key``, its display ``noun``, the word for ONE datum
    (``edge_noun`` — what the edge date is the date OF), and the ``advice`` a page gives when it stops.
    ``key`` is what rides the artifact and the wire (a stable string, never reformatted for display);
    ``noun`` is singular and gets a "(s)" from the formatter."""

    key: str
    noun: str
    edge_noun: str
    advice: str


PRICE = FeedKind(
    key="price",
    noun="price tape",
    edge_noun="bar",
    # The SEC ticker stays canonical while the vendor prices the name under a new symbol after a
    # rename (or it delisted), so the fix is to point the price leg at the vendor's current symbol
    # on the master.
    advice="no new bars; check for a ticker rename or a delisting and set the vendor price symbol",
)

FUND_SHARES = FeedKind(
    key="fund_shares",
    noun="fund-shares tape",
    edge_noun="sample",
    # A different repair from the price tape's. The sampler is a fallback chain (Massive.com when
    # keyed -> the issuer page -> the aggregator) whose legs miss independently: the fund may have
    # closed or renamed, a page redesign may have broken the parse, or the key may be absent.
    advice=(
        "no new samples; check the fund still trades under that ticker, the run's fund-shares warnings "
        "for a broken source page, and MASSIVE_API_KEY"
    ),
)

# Every kind the monitor knows, by wire key. A kind is added HERE and the pages, panel and summary follow.
FEED_KINDS: dict[str, FeedKind] = {k.key: k for k in (PRICE, FUND_SHARES)}


def feed_kind(key: str | None) -> FeedKind:
    """The ``FeedKind`` for a wire key, fail-soft to ``PRICE``.

    Older run artifacts carry stale rows with no ``kind``, and those are price rows, so ``PRICE`` is
    the correct reading; an unknown key from a newer build lands here too rather than blanking a
    panel."""
    if key is None:
        return PRICE
    return FEED_KINDS.get(key, PRICE)


@dataclass(frozen=True)
class StaleFeedLabel:
    """One newly-stale name: which feed stopped (``kind``, a wire key) and what to call the name
    (``label``: its ticker, or its security id when it has none). A pair so the page groups by kind
    and the Admin history re-derives the same page from the artifact."""

    kind: str
    label: str


def stale_feed_bits(labels: Sequence[StaleFeedLabel] | Iterable[StaleFeedLabel]) -> list[str]:
    """The newly-stale page lines: one per feed kind present, in ``FEED_KINDS`` order, each naming
    its count, its names and its own repair advice. ``[]`` when nothing is newly stale. Each caller
    appends its own tail: a stopped feed is a feed gap to repair, never a cron fault."""
    by_kind: dict[str, list[str]] = {}
    for item in labels:
        by_kind.setdefault(feed_kind(item.kind).key, []).append(item.label)
    out: list[str] = []
    for key, kind in FEED_KINDS.items():
        names = by_kind.get(key)
        if not names:
            continue  # quiet: no feed of this kind went stale tonight
        out.append(f"{len(names)} {kind.noun}(s) newly STALE — {', '.join(names)} ({kind.advice})")
    return out

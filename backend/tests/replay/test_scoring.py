from __future__ import annotations

import ast
import inspect
import uuid
from datetime import date

import pytest

import replay.harness
import replay.scoring
from replay.schema import Episode
from replay.scoring import score_episode, score_window


def _import_modules(module) -> set[str]:
    """The modules a module actually IMPORTS (via the AST — docstring/comment mentions don't count)."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def _imported_names(module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if isinstance(node, ast.ImportFrom):
            names |= {a.name for a in node.names}
    return names


def test_lookahead_boundary_is_structural():
    """The scorer must not import the as-of-capped replay pit, and the replay loop must not import the
    forward RealizedPrices reader — so neither pass can reach the other's data (the lookahead boundary,
    as a CI-checkable import-graph fact)."""
    assert "replay.pit" not in _import_modules(replay.scoring)
    assert "RealizedPrices" not in _imported_names(replay.harness)


class _StubPrices:
    def __init__(self, bars: list[tuple[date, float]]) -> None:
        self._bars = sorted(bars, key=lambda b: b[0])

    def first_close_on_or_after(self, security_id: uuid.UUID, d: date) -> tuple[date, float] | None:
        for bd, close in self._bars:
            if bd >= d:
                return (bd, close)
        return None

    def last_close_through(
        self, security_id: uuid.UUID, through: date
    ) -> tuple[date, float] | None:
        hits = [(bd, close) for bd, close in self._bars if bd <= through]
        return hits[-1] if hits else None

    def bars_between(self, security_id: uuid.UUID, start: date, end: date) -> list[dict]:
        return [
            {"d": bd, "open": None, "high": None, "low": None, "close": close, "volume": None}
            for bd, close in self._bars
            if start <= bd <= end
        ]

    def tape_edge(self, security_id: uuid.UUID, on_or_after: date) -> date | None:
        hits = [bd for bd, _ in self._bars if bd >= on_or_after]
        return hits[-1] if hits else None

    def market_tape_edge(self, security_id: uuid.UUID) -> date | None:
        return self._bars[-1][0] if self._bars else None


def test_score_episode_arm_until_return_is_none_when_no_bar_between_entry_and_arm_until():
    """Sunday arm with Sunday arm_until has no bar in [entry_date, arm_until]; arm_until_return must
    be None rather than reading Friday's bar backwards in time."""
    sid = uuid.uuid4()
    fri, sun, mon, wed = date(2026, 8, 14), date(2026, 8, 16), date(2026, 8, 17), date(2026, 8, 19)
    realized = _StubPrices([(fri, 100.0), (mon, 96.0), (wed, 108.0)])
    ep = Episode(
        thesis_id=uuid.uuid4(),
        security_id=sid,
        is_headline=True,
        arm_date=sun,
        last_armed_date=mon,
        close_reason="window_end",
        exit_by=wed,
        arm_until=sun,
    )
    out = score_episode(ep, realized)  # type: ignore[arg-type]
    assert out.insufficient_prices is False
    assert out.entry_close == 96.0
    assert out.forward_return == pytest.approx(108.0 / 96.0 - 1.0)
    assert out.arm_until_return is None

    # Control: when arm_until reaches Monday (same day as entry), arm_until_return is computed.
    valid_au = score_episode(ep.model_copy(update={"arm_until": mon}), realized)  # type: ignore[arg-type]
    assert valid_au.arm_until_return == pytest.approx(0.0)


def test_score_window_and_episode_reject_nonpositive_entry_close():
    sid = uuid.uuid4()
    mon, tue = date(2026, 8, 17), date(2026, 8, 18)
    for bad in (0.0, -5.0):
        realized = _StubPrices([(mon, bad), (tue, 10.0)])
        assert score_window(realized, sid, mon, tue) is None  # type: ignore[arg-type]
        ep = Episode(
            thesis_id=uuid.uuid4(),
            security_id=sid,
            is_headline=True,
            arm_date=mon,
            last_armed_date=tue,
            close_reason="window_end",
            exit_by=tue,
        )
        out = score_episode(ep, realized)  # type: ignore[arg-type]
        assert out.insufficient_prices is True
        assert out.forward_return is None

"""The lazy completeness scan (``pipeline.backup``): ``newest_complete_snapshot`` and ``complete_through`` (the Admin
backup alarm's read) give the same answer as the full scan for every arrangement of dumps, and read only the tails
that answer rests on.

The oracle is the full scan as it stood before the lazy read (copied here, so the lazy code is checked against the
rule, not against itself). No database.
"""

from __future__ import annotations

import random
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.routers.admin import _backup_alarm
from pipeline import backup

NOW = datetime(2026, 10, 16, 3, 0, 0, tzinfo=timezone.utc)
BIG = "x" * 10_000 + "\n" + backup.DUMP_COMPLETE_MARKER + "\n"
SMALL = (
    "-- dump\n" + backup.DUMP_COMPLETE_MARKER + "\n"
)  # complete-looking but under half the median
TRUNCATED = "x" * 10_000 + "\nCREATE TABLE a("


def _name(hours_ago: float, label: str | None = None) -> str:
    stamp = (NOW - timedelta(hours=hours_ago)).strftime(backup._TS)
    return f"alphadeck-{stamp}{'-' + label if label else ''}.sql"


def _write(d: Path, hours_ago: float, kind: str, label: str | None = None) -> None:
    if kind == "tmp":
        (d / (_name(hours_ago) + ".tmp")).write_text(BIG, encoding="utf-8")
        return
    body = {"big": BIG, "small": SMALL, "truncated": TRUNCATED, "empty": ""}[kind]
    (d / _name(hours_ago, label)).write_text(body, encoding="utf-8")


def _oracle(d: Path) -> list[backup.BackupInfo]:
    """The full scan as it stood before the lazy read (every tail read, then the rule per dump)."""
    infos = backup.list_backups(base_dir=d)
    trailer = [backup._has_trailer(d / i.name) for i in infos]
    out = []
    for idx, info in enumerate(infos):
        if not trailer[idx]:
            continue
        older = [infos[j].bytes for j in range(idx + 1, len(infos)) if trailer[j]][
            : backup._REFERENCE_DUMPS
        ]
        if older and info.bytes < backup._MIN_SIZE_FRACTION * backup._median(older):
            continue
        out.append(info)
    return out


@pytest.fixture
def reads(monkeypatch) -> list[str]:
    seen: list[str] = []
    real = backup._has_trailer

    def counting(path: Path) -> bool:
        seen.append(path.name)
        return real(path)

    monkeypatch.setattr(backup, "_has_trailer", counting)
    return seen


def test_the_newest_complete_dump_reads_only_the_tails_it_rests_on(tmp_path, reads):
    """Newest first: a too-small complete-looking dump, a truncated one, an empty one and a .tmp, then ten complete
    dumps. The full scan reads all 13 tails; the newest complete one (the first of the ten) needs 7: the small one's
    and its three trailer-carrying elders' (through the truncated and empty ones), then one more elder for itself.
    """
    _write(tmp_path, 1, "small")
    _write(tmp_path, 2, "truncated")
    _write(tmp_path, 3, "empty")
    _write(tmp_path, 3.5, "tmp")
    for h in range(10):
        _write(tmp_path, 24 * (h + 1), "big")
    want = _oracle(tmp_path)
    reads.clear()
    got = backup.newest_complete_snapshot(base_dir=tmp_path)
    assert got == want[0] and got.name == _name(24)
    assert len(reads) == 7 and len(set(reads)) == 7
    reads.clear()
    assert backup.complete_through(NOW, base_dir=tmp_path) == want[:1]
    assert len(reads) == 7
    reads.clear()
    assert backup.complete_snapshots(base_dir=tmp_path) == want
    assert len(reads) == 13


def test_a_future_dated_complete_dump_walks_on_to_the_one_the_alarm_reads(tmp_path, reads):
    """The alarm reads the newest complete dump NOT in the future; a complete dump dated ahead of now is listed
    before it, and both are in the prefix."""
    _write(tmp_path, -5, "big")  # the clock went backwards
    _write(tmp_path, 1, "truncated")
    for h in range(6):
        _write(tmp_path, 24 * (h + 1), "big")
    want = _oracle(tmp_path)
    reads.clear()
    got = backup.complete_through(NOW, base_dir=tmp_path)
    assert got == want[:2] and got[-1].name == _name(24)
    assert (
        len(reads) == 6
    )  # the future one (+3 elders), the truncated one, and the 24 h one's 4th elder
    assert backup.newest_complete_snapshot(base_dir=tmp_path).name == _name(-5)


def test_no_complete_dump_reads_every_tail_and_says_none(tmp_path, reads):
    for h, kind in ((1, "truncated"), (2, "empty"), (3, "truncated")):
        _write(tmp_path, h, kind)
    assert backup.newest_complete_snapshot(base_dir=tmp_path) is None
    assert backup.complete_through(NOW, base_dir=tmp_path) == []
    assert backup.newest_complete_snapshot(base_dir=tmp_path / "missing") is None


@pytest.mark.parametrize("seed", range(60))
def test_every_arrangement_gives_the_full_scans_answer(tmp_path, seed):
    """Random arrangements (complete, too small, truncated, empty, .tmp, labeled, a future-dated one): the lazy reads
    answer as the full scan does, and so does the Admin alarm built on them."""
    rng = random.Random(seed)
    used: set[float] = set()
    for _ in range(rng.randint(0, 12)):
        h = rng.choice([-30, -2, 0.5, 1, 2, 5, 12, 20, 30, 40, 54, 70, 78, 100, 150, 200, 300])
        if h in used:
            continue
        used.add(h)
        kind = rng.choice(["big", "big", "big", "small", "truncated", "empty", "tmp"])
        label = rng.choice([None, None, "pre-deploy"]) if kind != "tmp" else None
        _write(tmp_path, h, kind, label)
    want = _oracle(tmp_path)
    assert backup.newest_complete_snapshot(base_dir=tmp_path) == (want[0] if want else None)
    prefix = backup.complete_through(NOW, base_dir=tmp_path)
    assert prefix == want[: len(prefix)]
    assert (not want) or prefix[-1].created_at <= NOW or prefix == want
    listing = backup.list_backups(base_dir=tmp_path)
    assert backup.complete_through(NOW, base_dir=tmp_path, infos=listing) == prefix
    tz = ZoneInfo("America/New_York")
    kw = dict(now=NOW, run_at=time(22, 30), tz=tz, stale_hours=30.0)
    payloads = [{"run_kind": "cron"}]
    assert _backup_alarm(listing, prefix, payloads, **kw) == _backup_alarm(
        listing, want, payloads, **kw
    )

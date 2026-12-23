"""The one reader and writer of a job's run files: a JSON file per run, its name the start instant.

A file that cannot be read is passed over, so the caller gets an older run; the caller's ``unread`` list
then names it, and the screen that shows the run says so. A file that cannot be written is counted in the
issue log and read back with ``unsaved_at``. Neither ever fails the job. The readers need no database.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Iterator, Mapping
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple, TypeVar

import psycopg

_log = logging.getLogger("alphadeck.run_files")

NOT_SAVED = "run_file_not_saved"  # the issue-log kind (``db.ops_issue.KINDS``)
_STAMP = "%Y%m%dT%H%M%S"  # what every run file's name starts with, in UTC

T = TypeVar("T")


class UnreadFile(NamedTuple):
    """One run file that could not be read. ``newer``: how many newer files in its folder could be."""

    name: str
    newer: int = 0

    @property
    def started_on(self) -> date | None:
        try:
            return datetime.strptime(self.name[:15], _STAMP).date()
        except ValueError:
            return None  # quiet: the file is listed without its day

    def is_since(self, at: datetime) -> bool:
        """Did this run start at or after ``at``? A name with no start instant (the folder) counts as yes."""
        return self.name[:15] >= _utc(at).strftime(_STAMP)


class NoReadableRun(RuntimeError):
    """Run files exist and none could be read: never "the job has not run yet"."""


def _utc(at: datetime) -> datetime:
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def names(folder: Path, unread: list[UnreadFile]) -> list[str]:
    """The ``*.json`` names in ``folder``, sorted. A folder that cannot be opened is one ``unread`` entry."""
    try:
        listed = os.listdir(folder)
    except FileNotFoundError:
        return []  # quiet: the job has never run on this stack
    except OSError:
        unread.append(UnreadFile(f"{folder.name}/"))
        return []
    return sorted(n for n in listed if n.endswith(".json") and not n.startswith("."))


def newest_first(folder: Path, unread: list[UnreadFile] | None = None) -> Iterator[dict[str, Any]]:
    """Each run file's object, newest first, parsed as it is asked for: once a caller stops, ``unread`` holds
    exactly the files passed over on the way."""
    unread = [] if unread is None else unread
    read = 0
    for name in reversed(names(folder, unread)):
        try:
            doc = json.loads((folder / name).read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - any fault: the file is named, an older run is read
            unread.append(UnreadFile(name, read))
            continue
        if not isinstance(doc, dict):
            unread.append(UnreadFile(name, read))
            continue
        read += 1
        yield doc


def readable(doc: T | None, unread: list[UnreadFile]) -> T | None:
    """``doc``, or ``None`` when the job has no run; raises ``NoReadableRun`` when it has only unreadable ones."""
    if doc is None and unread:
        raise NoReadableRun(f"{len(unread)} run file(s), none readable")
    return doc


def _unsaved_key(job: str, scope: str) -> str:
    return f"{NOT_SAVED}|{job}|{scope}"


def save(
    folder: Path,
    name_of: Callable[[], str],
    doc: Mapping[str, Any] | Callable[[], Mapping[str, Any]],
    *,
    job: str,
    scope: str = "",
    indent: int = 2,
) -> Path | None:
    """Write one run file atomically and return its path. ``None`` = it could not be written: logged, and counted
    in the issue log under ``job`` (its plain name) and ``scope`` (one workspace's run, where runs have one).
    """
    try:
        payload = doc() if callable(doc) else doc
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name_of()
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(json.dumps(payload, indent=indent, default=str), encoding="utf-8")
        os.replace(tmp, path)
        return path
    except (
        Exception
    ) as e:  # noqa: BLE001 - the record is best-effort; the work it describes is done
        from db import ops_issue  # lazy: the readers here stay free of the issue log

        _log.exception("%s: the run file could not be written (the run is unaffected)", job)
        ops_issue.report(
            NOT_SAVED, subject=job, message=type(e).__name__, dedupe_key=_unsaved_key(job, scope)
        )
        return None


def ended_at(doc: Mapping[str, Any] | None) -> datetime | None:
    """When the run a file describes ended, else started; ``None`` when it does not say."""
    try:
        return _utc(datetime.fromisoformat(str((doc or {}).get("finished_at") or doc["started_at"])))  # type: ignore[index]
    except (KeyError, TypeError, ValueError):
        return None  # quiet: any unsaved run then counts as newer


def unsaved_at(
    conn: psycopg.Connection, job: str, *, shown: Mapping[str, Any] | None, scope: str = ""
) -> datetime | None:
    """When a run of ``job`` newer than ``shown`` last failed to write its file; ``None`` = not since."""
    from db import ops_issue

    try:
        with conn.transaction():
            at = ops_issue.last_seen(conn, NOT_SAVED, _unsaved_key(job, scope))
    except Exception:  # noqa: BLE001
        _log.exception("%s: the issue log could not be read", job)
        return None  # quiet: Admin's Issues tab reads the same log and says when it cannot
    ended = ended_at(shown)
    return at if at is not None and (ended is None or at > ended) else None

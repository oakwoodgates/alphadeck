"""Database snapshots: create a ``pg_dump`` snapshot, list existing ones, and prune by retention.

``pg_dump`` (a read-only subprocess) is the only database touch. Restore is CLI-only, into an empty
database (docs/CRON_SIDECAR.md). A dump is staged, then published into the backups dir. Retention
keeps the newest ``backup_keep`` unlabeled dumps; a labeled dump goes only when both too old and
outside the newest ``backup_labeled_keep``. A failed dump never prunes.
"""

from __future__ import annotations

import argparse
import errno
import logging
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

from db.session import database_url as _database_url
from domain.settings import get_settings

# Snapshots live under the repo's gitignored data/ (== the container's volume-mounted /data/backups);
# tests pass an explicit base_dir.
_DEFAULT_BACKUPS = Path(__file__).resolve().parents[2] / "data" / "backups"

_PREFIX = "alphadeck-"
_SUFFIX = ".sql"
# UTC, fixed 15-char width (%Y%m%d + 'T' + %H%M%S) — sortable + deterministic; it names the file AND is
# the created_at. A reverse filename sort is therefore a reverse-time sort (the cron_run_log idiom).
_TS = "%Y%m%dT%H%M%S"

_log = logging.getLogger("alphadeck.backup")

# The line plain-text ``pg_dump`` writes at the very end of a COMPLETE dump (pg_backup_archiver.c; newer releases
# follow it with an unrestrict line, still inside the tail read here). ``pipeline.v2_reset`` re-exports both.
DUMP_COMPLETE_MARKER = "-- PostgreSQL database dump complete"
TAIL_BYTES = 4096
# a dump smaller than this fraction of the median of the complete dumps before it is not complete.
_MIN_SIZE_FRACTION = 0.5
_REFERENCE_DUMPS = 3

# the publish step (staging dir -> backups dir). The copy writes in chunks so an ENOMEM write can be
# retried from its own offset; only ENOMEM is retried, at most once per entry here (seconds to wait
# first), per copy.
_COPY_CHUNK = 8 * 1024 * 1024
_ENOMEM_RETRY_SLEEPS_S: tuple[float, ...] = (5.0, 15.0, 30.0, 60.0)
# a staged leftover (a dump whose publish failed, or a killed run's .tmp) older than this is removed, by name,
# after a later successful publish; a dump runs at most ``backup_timeout_s`` (900 s), so none is still live
_STAGED_MAX_AGE = timedelta(hours=24)
_sleep = time.sleep  # the retry wait; a test replaces it


def staging_dir_for(base_dir: Path) -> Path:
    """Where ``pg_dump`` writes before the publish: the backups dir's SIBLING ``<name>_staging``. In the container
    ``/data/backups`` is the host bind mount and ``/data`` the Linux-side ``appdata`` volume, so this is
    ``/data/backups_staging``, off the bind mount; on the host it is ``data/backups_staging`` (gitignored).
    """
    return base_dir.with_name(f"{base_dir.name}_staging")


def dump_is_complete(tail: bytes) -> bool:
    """Does this tail of a plain-SQL dump carry ``pg_dump``'s completion trailer? PURE."""
    return DUMP_COMPLETE_MARKER.encode("ascii") in tail


@dataclass
class BackupInfo:
    """One snapshot as a value-free file listing (the route maps it to the ``BackupOut`` wire model).
    ``labeled`` marks a named dump (a deliberate recovery point, pruned by age and rank rather than
    the rolling keep-N); ``created_at`` is parsed from the filename timestamp.
    """

    name: str
    bytes: int
    created_at: datetime
    labeled: bool


@dataclass(frozen=True)
class PruneCandidate:
    """One snapshot a prune WOULD remove (``plan_prune``): the dry-run's row and the real prune's input, so
    the two can never disagree. ``reason`` is the rule that selected it, in words."""

    name: str
    bytes: int
    created_at: datetime
    labeled: bool
    reason: str


@dataclass
class BackupResult(BackupInfo):
    """A completed ``run_backup``: the listing fields plus the on-disk ``path`` and the names ``pruned``
    by retention (empty when nothing was over the keep-window)."""

    path: Path
    pruned: list[str]


def _slugify(label: str) -> str:
    """Lower-case, collapse any run of non-alphanumerics to a single ``-``, strip, truncate ~40 chars —
    a filesystem-safe label segment. An empty / punctuation-only label yields ``""`` (an unlabeled dump).
    """
    s = re.sub(r"[^a-z0-9]+", "-", label.strip().lower()).strip("-")
    return s[:40].strip("-")


def _parse_backup_name(name: str) -> tuple[datetime, bool] | None:
    """Parse ``alphadeck-<15ts>[-<label>].sql`` -> (created_at UTC, labeled). ``None`` for any name that
    is not a backup we wrote (bad prefix/suffix or an unparseable timestamp) — so a stray file in the dir
    is skipped fail-open by the readers and NEVER auto-pruned."""
    if not name.startswith(_PREFIX) or not name.endswith(_SUFFIX):
        return None
    core = name[len(_PREFIX) : -len(_SUFFIX)]  # <15ts>[-<label>]
    try:
        created_at = datetime.strptime(core[:15], _TS).replace(tzinfo=timezone.utc)
    except ValueError:
        return None  # quiet: not a dump this module wrote, so never listed or pruned
    rest = core[15:]
    labeled = rest.startswith("-") and len(rest) > 1
    return created_at, labeled


# A key=value DSN's password (``password=secret`` / ``password='a b'``) and a URI's userinfo password — the
# two shapes a libpq connection string can carry one in.
_DSN_PASSWORD = re.compile(r"(password\s*=\s*)('(?:[^'\\]|\\.)*'|\S+)", re.IGNORECASE)
_URI_PASSWORD = re.compile(r"(://[^:/@\s]*:)([^@\s]*)(@)")


def _dump_target(url: str) -> tuple[str, str | None]:
    """Split the password out of a connection string: ``(string without it, password or None)``.

    The password goes to ``pg_dump`` as ``PGPASSWORD``, never on its command line, which ``ps``
    shows and failure tracebacks print. Handles a URI's userinfo (percent-decoded), a URI
    ``?password=`` parameter and a key=value DSN; anything else passes through.
    """
    if "://" in url:
        parts = urlsplit(url)
        password: str | None = None
        netloc = parts.netloc
        if "@" in netloc:
            userinfo, hostport = netloc.rsplit("@", 1)
            if ":" in userinfo:
                user, raw = userinfo.split(":", 1)
                password = unquote(raw)
                netloc = f"{user}@{hostport}"
        query = parse_qsl(parts.query, keep_blank_values=True)
        kept = [(k, v) for k, v in query if k.lower() != "password"]
        if len(kept) != len(query):
            password = next(v for k, v in query if k.lower() == "password")
        safe = urlunsplit(parts._replace(netloc=netloc, query=urlencode(kept)))
        return safe, password
    m = _DSN_PASSWORD.search(url)
    if m is None:
        return url, None
    raw = m.group(2)
    password = raw[1:-1].replace("\\'", "'").replace("\\\\", "\\") if raw.startswith("'") else raw
    return (url[: m.start()] + url[m.end() :]).strip(), password


def _redact(text: str, secrets: list[str]) -> str:
    """``text`` with every credential replaced by ``***``: each known secret (raw and percent-encoded),
    then — belt and braces — any URI userinfo password or ``password=`` value still in it."""
    for s in secrets:
        if s:
            text = text.replace(s, "***").replace(quote(s, safe=""), "***")
    text = _URI_PASSWORD.sub(r"\1***\3", text)
    return _DSN_PASSWORD.sub(r"\1***", text)


def _pg_dump_argv(url: str, dest: Path, *, tables: Sequence[str] | None = None) -> list[str]:
    """The ``pg_dump`` command line (PURE). ``url`` must already be the password-free string
    ``_dump_target`` returns. ``tables`` adds one ``--table`` per name, so only those tables are
    dumped; ``None`` dumps the whole database.
    """
    argv = ["pg_dump", "--no-owner", "--dbname", url, "--file", str(dest)]
    for t in tables or ():
        argv += ["--table", t]
    return argv


def _pg_dump(
    url: str, dest: Path, *, timeout_s: float, tables: Sequence[str] | None = None
) -> None:
    """Run a read-only ``pg_dump`` (``--no-owner``, plain SQL); the only seam that shells it.

    A missing binary, a non-zero exit or ``timeout_s`` raises ``RuntimeError``. The password goes in
    ``PGPASSWORD``; every message is ``_redact``-ed and raised ``from None``, because the chained
    exception would print the command line.
    """
    safe_url, password = _dump_target(url)
    secrets = [password] if password else []
    env = {**os.environ, "PGPASSWORD": password} if password else None
    try:
        subprocess.run(
            _pg_dump_argv(safe_url, dest, tables=tables),
            check=True,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
        )
    except FileNotFoundError:
        raise RuntimeError(
            "pg_dump not found — the image needs postgresql-client-16 (see backend/Dockerfile)"
        ) from None
    except subprocess.CalledProcessError as exc:
        stderr = _redact((exc.stderr or "").strip(), secrets)
        raise RuntimeError(f"pg_dump failed (exit {exc.returncode}): {stderr}") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"pg_dump timed out after {timeout_s:g} s") from None


def run_backup(
    *,
    label: str | None = None,
    database_url: str | None = None,
    base_dir: Path | None = None,
    keep: int | None = None,
    now: datetime | None = None,
    dump_runner: Callable[..., None] | None = None,
    tables: Sequence[str] | None = None,
) -> BackupResult:
    """Create one snapshot: dump to a staged ``.tmp``, rename it, publish it, then prune.

    Prune runs only after the publish succeeds. ``dump_runner`` defaults to ``_pg_dump`` resolved at
    call time, so a monkeypatch takes effect. A raising runner deletes only this run's ``.tmp`` and
    re-raises; nothing is published or pruned. ``tables`` dumps only those tables.
    """
    now = now or datetime.now(timezone.utc)  # ONE timestamp: names the file AND is created_at
    settings = get_settings()
    runner = dump_runner or _pg_dump  # resolved here, so a monkeypatched _pg_dump is honored
    slug = _slugify(label) if label else ""
    name = f"{_PREFIX}{now.strftime(_TS)}" + (f"-{slug}" if slug else "") + _SUFFIX
    d = base_dir or _DEFAULT_BACKUPS
    d.mkdir(parents=True, exist_ok=True)
    stage = staging_dir_for(d)
    stage.mkdir(parents=True, exist_ok=True)
    dest = d / name
    staged = stage / name
    tmp = stage / f"{name}.tmp"

    try:
        extra = {"tables": list(tables)} if tables else {}
        runner(database_url or _database_url(), tmp, timeout_s=settings.backup_timeout_s, **extra)
    except BaseException:
        # a failed dump (timeout, pg_dump error) leaves a half-written file that prune never touches (it lists
        # only finished ``*.sql``): remove THIS run's ``.tmp`` and nothing else (a concurrent backup may be
        # writing its own), then re-raise the original error unchanged
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, staged)  # same directory: atomic, so a staged *.sql is always a FINISHED dump
    _publish(staged, dest)  # rename or verified copy; raises (staged kept) when it cannot
    size = dest.stat().st_size
    _remove_staged_leftovers(stage, now)

    pruned = _prune(  # only after success
        d,
        keep if keep is not None else settings.backup_keep,
        labeled_keep=settings.backup_labeled_keep,
        labeled_max_age_days=settings.backup_labeled_max_age_days,
        now=now,
    )
    _log.info(
        "backup created: %s (%d bytes)%s",
        name,
        size,
        f", pruned {len(pruned)}: {', '.join(pruned)}" if pruned else "",
    )
    return BackupResult(
        name=name,
        bytes=size,
        created_at=now,
        labeled=bool(slug),
        path=dest,
        pruned=pruned,
    )


class PublishFailed(RuntimeError):
    """The dump FINISHED but could not be put into the backups dir. ``staged`` is the kept, finished dump."""

    def __init__(self, staged: Path, dest: Path, reason: str) -> None:
        self.staged = staged
        super().__init__(
            f"backup {dest.name}: the dump finished but was NOT published to {dest.parent} ({reason}); the "
            f"finished dump is KEPT at {staged}. Copy it by hand: inside the container `cp {staged} {dest}`, "
            f"or from the host `docker cp <cron or backend container>:{staged} ./data/backups/`"
        )


def _rename_into_place(src: Path, dest: Path) -> None:
    """``os.replace`` (atomic). Its own name so a test can make it raise EXDEV, the cross-mount case."""
    os.replace(src, dest)


def _open_copy_target(path: Path):
    """The copy's write handle: UNBUFFERED, so a failed write leaves the offset where the retry seeks back to."""
    return open(path, "wb", buffering=0)  # closed by the caller's ``with``


def _tail(path: Path) -> bytes:
    size = path.stat().st_size
    with path.open("rb") as f:
        f.seek(max(0, size - TAIL_BYTES))
        return f.read()


def _copy_retrying_enomem(src: Path, dst: Path) -> None:
    """Copy ``src`` to ``dst`` in ``_COPY_CHUNK`` pieces, then fsync. A write that fails with ENOMEM is retried
    from its own offset after ``_ENOMEM_RETRY_SLEEPS_S[i]`` seconds, at most ``len(_ENOMEM_RETRY_SLEEPS_S)`` times
    for the whole copy, each retry logged at WARNING; any other error, or one ENOMEM too many, raises.
    """
    retries = 0
    offset = 0
    with src.open("rb") as fin, _open_copy_target(dst) as fout:
        while chunk := fin.read(_COPY_CHUNK):
            view = memoryview(chunk)
            while view:
                try:
                    n = fout.write(view)
                except OSError as exc:
                    if exc.errno != errno.ENOMEM or retries >= len(_ENOMEM_RETRY_SLEEPS_S):
                        raise
                    wait = _ENOMEM_RETRY_SLEEPS_S[retries]
                    retries += 1
                    _log.warning(
                        "backup publish: ENOMEM writing %s at byte %d; retry %d of %d in %g s",
                        dst.name,
                        offset,
                        retries,
                        len(_ENOMEM_RETRY_SLEEPS_S),
                        wait,
                    )
                    _sleep(wait)
                    fout.seek(offset)
                    continue
                if not n:  # a regular file never takes zero bytes; never spin on it
                    raise OSError(f"a write to {dst.name} at byte {offset} made no progress")
                offset += n
                view = view[n:]
        fout.flush()
        os.fsync(fout.fileno())


def _publish(staged: Path, dest: Path) -> None:
    """Put the finished staged dump at ``dest``: a rename, or across mounts (EXDEV) a copy checked
    by size and tail, then renamed into place. Any failure removes the partial copy, keeps the
    staged dump and raises ``PublishFailed`` naming it."""
    try:
        _rename_into_place(staged, dest)
        return
    except OSError as exc:  # quiet: across mounts the copy below publishes it
        if exc.errno != errno.EXDEV:
            raise PublishFailed(staged, dest, f"rename failed: {exc}") from None
    part = dest.with_name(f"{dest.name}.tmp")
    try:
        _copy_retrying_enomem(staged, part)
        want, got = staged.stat().st_size, part.stat().st_size
        if got != want or _tail(part) != _tail(staged):
            raise OSError(
                f"the copy does not match the staged dump ({got} of {want} bytes, or a different tail)"
            )
        os.replace(part, dest)  # same directory: atomic
    except Exception as exc:  # noqa: BLE001 — every failure keeps the staged dump and raises loudly
        try:
            part.unlink(missing_ok=True)
        except OSError:  # quiet: the failed publish is raised just below
            _log.exception("backup publish: could not remove the partial copy %s", part.name)
        raise PublishFailed(staged, dest, f"copy failed: {exc}") from None
    try:  # published and verified: the staged copy is now redundant (a leftover is swept after 24 h)
        staged.unlink(missing_ok=True)
    except OSError:  # quiet: published; a later publish sweeps this copy
        _log.exception("backup publish: could not remove the staged copy %s", staged.name)


def _remove_staged_leftovers(stage: Path, now: datetime) -> list[str]:
    """After a successful publish: remove staged dumps (``*.sql``) and dead ``*.sql.tmp`` files older than
    ``_STAGED_MAX_AGE`` by their filename timestamp, each logged by name at WARNING. A name we did not write, or a
    younger file (a concurrent run's), is never touched; a file that cannot be removed is logged and skipped.
    """
    removed: list[str] = []
    for p in sorted(stage.glob(f"{_PREFIX}*")):
        base = p.name[: -len(".tmp")] if p.name.endswith(".tmp") else p.name
        parsed = _parse_backup_name(base)
        if parsed is None or now - parsed[0] <= _STAGED_MAX_AGE:
            continue  # quiet: not ours, or young enough to be a running dump's
        try:
            p.unlink()
            removed.append(p.name)
            _log.warning(
                "backup staging: removed %s (older than %s; a newer dump is published)",
                p.name,
                _STAGED_MAX_AGE,
            )
        except OSError:  # quiet: the file stays, and the next publish tries again
            _log.exception("backup staging: failed to remove %s", p.name)
    return removed


def list_backups(*, base_dir: Path | None = None) -> list[BackupInfo]:
    """Every snapshot in the dir, NEWEST-FIRST (reverse filename sort == time sort). A pure file read: no
    DB, no network, writes nothing. Skip-unreadable fail-open (the run-log read discipline) — a stray
    file, an unparseable name, or a stat failure is skipped, never a failed listing; a missing dir is [].
    """
    d = base_dir or _DEFAULT_BACKUPS
    if not d.exists():
        return []
    out: list[BackupInfo] = []
    for p in sorted(d.glob(f"*{_SUFFIX}"), key=lambda x: x.name, reverse=True):
        parsed = _parse_backup_name(p.name)
        if parsed is None:
            continue  # quiet: not a dump this module wrote
        created_at, labeled = parsed
        try:
            size = p.stat().st_size
        except OSError:  # a vanished/unreadable file is skipped, never a failed read
            continue  # quiet: vanished or unreadable, so never offered as a backup
        out.append(BackupInfo(name=p.name, bytes=size, created_at=created_at, labeled=labeled))
    return out


def fresh_snapshot(
    max_age_h: float, *, base_dir: Path | None = None, now: datetime | None = None
) -> BackupInfo | None:
    """The age gate: the newest complete snapshot (labeled or not) when it is younger than
    ``max_age_h`` hours, else ``None`` (a dump is due). Age comes from the filename timestamp. A
    future-dated snapshot counts as not fresh, so the gate fails toward dumping.
    """
    now = now or datetime.now(timezone.utc)
    info = newest_complete_snapshot(base_dir=base_dir)
    if info is None:
        return None
    age = now - info.created_at
    return info if timedelta(0) <= age < timedelta(hours=max_age_h) else None


def _has_trailer(path: Path) -> bool:
    """Non-empty and ``pg_dump``'s trailer in the file's last ``TAIL_BYTES``. An unreadable file is not complete
    (the gate then fails toward dumping)."""
    try:
        size = path.stat().st_size
        if size == 0:
            return False
        with path.open("rb") as f:
            f.seek(max(0, size - TAIL_BYTES))
            return dump_is_complete(f.read())
    except OSError:
        return False  # quiet: read as incomplete, and the Admin backup alarm names a newer incomplete file


def _median(values: list[int]) -> float:
    s = sorted(values)
    mid = len(s) // 2
    return float(s[mid]) if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def _judged(d: Path, infos: Sequence[BackupInfo]) -> Iterator[tuple[BackupInfo, bool]]:
    """The completeness rule (``complete_snapshots``), newest-first, as ``(info, complete)`` pairs.
    Lazy: each tail is read only when the rule first needs it, and at most once, so a caller that
    stops early reads only the tails its answer rests on."""
    trailer: dict[int, bool] = {}

    def has(j: int) -> bool:
        if j not in trailer:
            trailer[j] = _has_trailer(d / infos[j].name)
        return trailer[j]

    for idx, info in enumerate(infos):
        if not has(idx):
            yield info, False
            continue  # quiet: yielded just above as incomplete
        older: list[int] = []
        j = idx + 1
        while j < len(infos) and len(older) < _REFERENCE_DUMPS:
            if has(j):
                older.append(infos[j].bytes)
            j += 1
        yield info, not (older and info.bytes < _MIN_SIZE_FRACTION * _median(older))


def complete_snapshots(*, base_dir: Path | None = None) -> list[BackupInfo]:
    """The complete snapshots, newest-first. Complete =
    non-empty, the ``pg_dump`` trailer in the tail, and at least ``_MIN_SIZE_FRACTION`` of the median size of the
    ``_REFERENCE_DUMPS`` newest trailer-carrying dumps OLDER than it (none older: no size test). Reads only sizes
    and tails; a file that cannot be checked is not complete. Reads every dump's tail.
    """
    d = base_dir or _DEFAULT_BACKUPS
    return [info for info, ok in _judged(d, list_backups(base_dir=d)) if ok]


def complete_through(
    now: datetime,
    *,
    base_dir: Path | None = None,
    infos: Sequence[BackupInfo] | None = None,
) -> list[BackupInfo]:
    """The newest-first prefix of ``complete_snapshots`` ending at the first complete dump not dated
    after ``now`` (inclusive; the whole list when there is none). It stops there, so only the tails
    it needs are read. ``infos`` is an already-read ``list_backups`` of the same dir. ``now`` must
    be aware.
    """
    d = base_dir or _DEFAULT_BACKUPS
    listed = list_backups(base_dir=d) if infos is None else list(infos)
    out: list[BackupInfo] = []
    for info, ok in _judged(d, listed):
        if not ok:
            continue  # quiet: the Admin backup alarm names a newer incomplete file
        out.append(info)
        if info.created_at <= now:
            break
    return out


def newest_complete_snapshot(*, base_dir: Path | None = None) -> BackupInfo | None:
    """The newest COMPLETE snapshot (see ``complete_snapshots``), or ``None``. Walks newest-first and stops at the
    first complete one, reading only the tails the rule needs for it (``_judged``)."""
    d = base_dir or _DEFAULT_BACKUPS
    return next((info for info, ok in _judged(d, list_backups(base_dir=d)) if ok), None)


def newest_line(*, base_dir: Path | None = None, now: datetime | None = None) -> str:
    """One plain line naming the newest complete snapshot, or saying there is none. A complete
    staged dump newer than it (its publish failed) is named too, with where it is kept."""
    now = now or datetime.now(timezone.utc)
    d = base_dir or _DEFAULT_BACKUPS
    info = newest_complete_snapshot(base_dir=d)
    staged = newest_complete_snapshot(base_dir=staging_dir_for(d))
    staged_tail = (
        f"; a newer finished dump was NOT published and is kept at {staging_dir_for(d) / staged.name}"
        if staged is not None and (info is None or staged.created_at > info.created_at)
        else ""
    )
    if info is None:
        return f"NO complete snapshot{staged_tail}"
    age_h = (now - info.created_at).total_seconds() / 3600
    kind = "labeled" if info.labeled else "unlabeled"
    return f"newest complete snapshot: {info.name} ({kind}, {age_h:.1f} h old){staged_tail}"


def plan_prune(
    base_dir: Path,
    *,
    keep: int,
    labeled_keep: int = 0,
    labeled_max_age_days: float = 0.0,
    now: datetime | None = None,
) -> list[PruneCandidate]:
    """What a prune would remove, oldest-first; pure over the dir listing.

    Unlabeled: every one older than the newest ``keep``. Labeled: only when both older than
    ``labeled_max_age_days`` and outside the newest ``labeled_keep``; either dial ``<= 0`` selects
    no labeled dump. A future-dated dump is never selected, nor is a name we did not write."""
    now = now or datetime.now(timezone.utc)
    infos = list_backups(
        base_dir=base_dir
    )  # newest-first, unparseable / unstat-able already skipped
    unlabeled = [i for i in infos if not i.labeled]
    labeled = [i for i in infos if i.labeled]
    out: list[PruneCandidate] = [
        PruneCandidate(
            name=i.name,
            bytes=i.bytes,
            created_at=i.created_at,
            labeled=False,
            reason=f"unlabeled, older than the newest {keep} unlabeled",
        )
        for i in unlabeled[keep:]
    ]
    if labeled_keep > 0 and labeled_max_age_days > 0:
        max_age = timedelta(days=labeled_max_age_days)
        for i in labeled[labeled_keep:]:
            age = now - i.created_at
            if age > max_age:
                out.append(
                    PruneCandidate(
                        name=i.name,
                        bytes=i.bytes,
                        created_at=i.created_at,
                        labeled=True,
                        reason=(
                            f"labeled, {age.days} days old (> {labeled_max_age_days:g}) and not among "
                            f"the newest {labeled_keep} labeled"
                        ),
                    )
                )
    out.sort(key=lambda c: c.name)  # oldest-first: the order a reader expects a deletion list in
    return out


def _prune(
    base_dir: Path,
    keep: int,
    *,
    labeled_keep: int = 0,
    labeled_max_age_days: float = 0.0,
    now: datetime | None = None,
) -> list[str]:
    """Delete exactly what ``plan_prune`` selected and return the deleted names. The labeled dials
    default off, so a caller passing only ``keep`` leaves labeled dumps alone. Each deletion is
    logged by name at WARNING, since the root logger is not configured and INFO would be dropped. A
    file that cannot be deleted is logged and skipped."""
    deleted: list[str] = []
    for c in plan_prune(
        base_dir,
        keep=keep,
        labeled_keep=labeled_keep,
        labeled_max_age_days=labeled_max_age_days,
        now=now,
    ):
        try:
            (base_dir / c.name).unlink()
            deleted.append(c.name)
            _log.warning("backup prune: removed %s (%d bytes; %s)", c.name, c.bytes, c.reason)
        except OSError:  # quiet: the dump stays on Admin's list and the next prune tries again
            _log.exception("backup prune: failed to remove %s", c.name)
    return deleted


def prune_dry_run_lines(
    *,
    base_dir: Path | None = None,
    now: datetime | None = None,
) -> list[str]:
    """The ``--prune-dry-run`` report as lines; removes nothing. Lists each file the next prune
    would remove, with its size and rule, and the bytes freed. When a window is full, it also names
    the extra file the triggering dump would push out.
    """
    s = get_settings()
    now = now or datetime.now(timezone.utc)
    d = base_dir or _DEFAULT_BACKUPS
    plan = plan_prune(
        d,
        keep=s.backup_keep,
        labeled_keep=s.backup_labeled_keep,
        labeled_max_age_days=s.backup_labeled_max_age_days,
        now=now,
    )
    infos = list_backups(base_dir=d)
    labeled_rule = (
        f"labeled: removed only when > {s.backup_labeled_max_age_days:g} days old AND not among the "
        f"newest {s.backup_labeled_keep} labeled"
        if s.backup_labeled_keep > 0 and s.backup_labeled_max_age_days > 0
        else "labeled: never removed (labeled pruning is OFF)"
    )
    lines = [
        f"backup prune DRY RUN — nothing is removed. dir={d} now={now.isoformat(timespec='seconds')}",
        f"rules: unlabeled: keep the newest {s.backup_keep} · {labeled_rule}",
        f"snapshots now: {len(infos)} ({sum(1 for i in infos if i.labeled)} labeled, "
        f"{sum(1 for i in infos if not i.labeled)} unlabeled), {sum(i.bytes for i in infos)} bytes",
    ]
    if plan:
        lines.append(f"a prune now would remove {len(plan)} file(s):")
        lines += [f"  {c.name}  {c.bytes} bytes  ({c.reason})" for c in plan]
    else:
        lines.append("a prune now would remove nothing")
    freed = sum(c.bytes for c in plan)
    lines.append(f"bytes freed: {freed} ({freed / 1e9:.2f} GB)")
    # The prune runs right after a dump, and that dump shifts one window by one. Name the extra file it
    # would push out, so the listing is exact for whichever kind of dump triggers the first prune.
    unlabeled = [i for i in infos if not i.labeled]
    if s.backup_keep > 0 and len(unlabeled) >= s.backup_keep:
        rolls = unlabeled[s.backup_keep - 1]
        lines.append(
            f"note: if an UNLABELED dump triggers the prune (the nightly), it also removes {rolls.name} "
            f"({rolls.bytes} bytes), the oldest unlabeled one inside the keep-{s.backup_keep} window "
            "(the rolling window, unchanged by Q16)"
        )
    labeled = [i for i in infos if i.labeled]
    if s.backup_labeled_keep > 0 and s.backup_labeled_max_age_days > 0:
        if len(labeled) >= s.backup_labeled_keep:
            edge = labeled[s.backup_labeled_keep - 1]
            if now - edge.created_at > timedelta(days=s.backup_labeled_max_age_days):
                lines.append(
                    f"note: if a LABELED dump triggers the prune, it also removes {edge.name} "
                    f"({edge.bytes} bytes), which then falls outside the newest {s.backup_labeled_keep}"
                )
    return lines


def main(argv: list[str] | None = None) -> None:
    """``python -m pipeline.backup [--label X | --if-older-than-h H | --prune-dry-run | --newest]
    [--dir D]``: the snapshot CLI the cron sidecar runs. ``--prune-dry-run`` and ``--newest`` dump
    nothing and remove nothing.
    """
    p = argparse.ArgumentParser(
        description="Create a pg_dump snapshot of the database (the operator DB-snapshot / nightly backup)."
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--label",
        default=None,
        help="name a snapshot (e.g. pre-migration), kept 90 days or while among the newest 20 labeled "
        "(Q16) — omit for a rolling nightly dump",
    )
    mode.add_argument(
        "--prune-dry-run",
        action="store_true",
        help="dump NOTHING and remove NOTHING: list exactly what the next prune would delete (each file, "
        "its size and the rule that selected it) and the bytes it would free",
    )
    mode.add_argument(
        "--newest",
        action="store_true",
        help="dump NOTHING: print the newest COMPLETE snapshot (name, labeled or not, age), or say there is "
        "none; the cron's failure page appends this line",
    )
    mode.add_argument(
        "--if-older-than-h",
        type=float,
        default=None,
        metavar="H",
        help="M3 age gate: dump ONLY if the newest COMPLETE snapshot (labeled or not) is at least H hours old "
        "(or there is none); otherwise print a no-op line and exit 0 — the cron sidecar's boot call",
    )
    p.add_argument(
        "--dir",
        default=None,
        metavar="D",
        help="the snapshot directory (default: the repo's data/backups, /data/backups in the container) — "
        "e.g. to dry-run the prune against the host's copy of a bind-mounted dir",
    )
    args = p.parse_args(argv)
    base_dir = Path(args.dir) if args.dir else None
    if args.prune_dry_run:
        for line in prune_dry_run_lines(base_dir=base_dir):
            print(line)
        return
    if args.newest:
        print(newest_line(base_dir=base_dir))
        return
    if args.if_older_than_h is not None:
        now = datetime.now(timezone.utc)
        h = args.if_older_than_h
        fresh = fresh_snapshot(h, base_dir=base_dir, now=now)
        if fresh is not None:
            age_h = (now - fresh.created_at).total_seconds() / 3600
            print(
                f"backup: skipped — the newest complete snapshot {fresh.name} is {age_h:.1f} h old "
                f"(< {h:g} h)"
            )
            return
        print(f"backup: due — no complete snapshot younger than {h:g} h")
    result = run_backup(label=args.label, base_dir=base_dir)
    tail = f" · pruned {len(result.pruned)}" if result.pruned else ""
    print(f"backup: wrote {result.name} ({result.bytes} bytes){tail}")


if __name__ == "__main__":
    main()

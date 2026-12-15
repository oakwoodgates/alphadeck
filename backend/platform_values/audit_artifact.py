"""THE SHARE-COUNT AUDIT'S STORED RUN: what the scheduled audit (``python -m pipeline.share_audit``, the cron step
``share_audit``) found, kept as one JSON file the Admin page reads (``docs/VALUE_FLAGS.md``, "Audit findings").

The audit (``platform_values.audit``) takes minutes, so no request runs it. The cron sidecar runs it once a night
after the pass and its late steps, and this module turns its report into ``data/share_audit/latest.json`` (beside
``data/cron_steps``, the same ``/data`` volume the backend reads):

- ``build``: the run's time, the code sha, the counts and three lists of rows (``must_see``: the shown number may be
  wrong; ``needs_reader``: no machine evidence can confirm or contradict it; ``unaudited``: it could not be checked,
  with why). PLATFORM DATA ONLY: a company's id, ticker and name, the value shown and its date, who set it as a kind
  (``machine`` / ``steward`` / ``carried``, never an email), the reasons and the audit's evidence. No user id, no
  email, no workspace data.
- ``write``: atomic (a temp file in the same directory, then ``os.replace``), so a reader never sees half a file and
  a failed run leaves the last good one in place.
- ``read``: pure file reads, FAIL-OPEN (missing, too large or malformed is a state, never an exception), cached on
  the file's modification time and size, so the queue route parses it again only after a new run wrote it.
- ``open_must_see``: the must-see rows as they stand NOW, from the database: a row with an open audit finding on the
  value shown today has left the list (it is in the Audit findings queue), a row whose value changed since the audit
  read it is marked ``changed`` (the next run judges the new value), one whose finding was closed KEPT since (same
  fact, same key) is marked ``kept``, one with an open flag from a user ``user_flag``, and one on no card or only in
  a Discovered pen by its ``card``. Each such row stays LISTED and is not owed (``OpenRow.owed``).
- ``targets``: the rows the Admin button raises as findings (``platform_values.audit.raise_targets``), from the
  stored rows: the multi-minute audit never runs in a request. A stale run (``STALE_AFTER``) or one made by other
  code than the server runs (``code_differs``) raises nothing: the route refuses.

The audit's rules (``must_see``, ``attention``, ``needs_reader``, ``material_key``) are not this module's: it only
stores what they decided. Writes no database row.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from domain.platform_values import ratifier_kind
from platform_values import audit as au

KIND = "share-audit"
VERSION = 1
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "data" / "share_audit"
FILE_NAME = "latest.json"
# the run is OLD after this long: the card says plainly when it last ran and no finding is raised from it. A nightly
# step: a Friday run read on Monday night is 3 days and some hours old and must not read old; a holiday weekend can
# pass 4 days, and then the card says so, which is true
STALE_AFTER = timedelta(days=4)
STALE_DAYS = STALE_AFTER.days  # the same bound in words ("in 4 days")
# a stored file past this size is not ours (a full run of every shown count is well under 10 MB)
MAX_BYTES = 32 * 1024 * 1024
EVIDENCE_MAX = au.NOTE_MAX

MISSING = "missing"
UNREADABLE = "unreadable"
OK = "ok"


def _path(dir: Path | str | None) -> Path:  # noqa: A002 — the caller's word
    return (Path(dir) if dir is not None else DEFAULT_DIR) / FILE_NAME


def _cut(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def _evidence(r: au.AuditRow) -> str:
    """Every finding that is not info, as the report lists it (check: detail), bounded."""
    return _cut(
        "; ".join(f"{f.check}: {f.detail}" for f in r.findings if f.severity != au.INFO),
        EVIDENCE_MAX,
    )


def _row(r: au.AuditRow, names: Mapping[UUID, Mapping[str, Any]]) -> dict[str, Any]:
    """One audited value as the Admin needs it. ``note`` (the finding's text, opening ``Audit: [key ...]``) and
    ``audit_key`` are set when the value is loud (a finding could be raised on it), else None."""
    loud = r.loud
    must, reason = au.must_see(r)
    return {
        "security_id": str(r.security_id),
        "ticker": r.ticker,
        "name": (names.get(r.security_id) or {}).get("name"),
        "fact_id": str(r.fact_id),
        "value": r.value,
        "value_text": au._value_text(r),
        "as_of": r.valid_from.isoformat(),
        "set_by": ratifier_kind(r.ratified_by),
        "attention": r.attention,
        "reason": reason if (loud and must) else None,
        "evidence": _evidence(r) or None,
        "needs_reader": au.needs_reader(r) if r.attention == au.NEEDS_READER else [],
        "unaudited": list(r.unaudited),
        "audit_key": r.material_key() if loud else None,
        "note": r.note() if loud else None,
    }


def build(
    rep: au.AuditReport,
    *,
    ran_at: datetime,
    code_sha: str | None,
    seconds: int,
    names: Mapping[UUID, Mapping[str, Any]],
) -> dict[str, Any]:
    """The stored run from one audit report. PURE. ``names``: ``{security_id: {name}}`` (the master's company
    names); ``ran_at`` when the run ended (aware)."""
    c = rep.counts
    by = {a: [r for r in rep.loud if r.attention == a] for a in (au.MUST_SEE, au.NEEDS_READER)}
    unaudited = sorted(
        (r for r in rep.rows if r.unaudited), key=lambda r: (r.ticker or "", str(r.security_id))
    )
    return {
        "kind": KIND,
        "version": VERSION,
        "ran_at": ran_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "today": rep.today.isoformat(),
        "code_sha": code_sha,
        "seconds": int(seconds),
        "counts": {
            "audited": int(c.get("values", 0)),
            "loud": int(c.get("loud_values", 0)),
            "must_see": int(c.get("must_see_values", 0)),
            "needs_reader": int(c.get("needs_reader_values", 0)),
            "quiet": int(c.get("quiet_values", 0)),
            "unaudited": int(c.get("unaudited_values", 0)),
            "kept": int(c.get("kept_values", 0)),
            "live_fetches": int(c.get("live_fetches", 0)),
        },
        "must_see": [_row(r, names) for r in by[au.MUST_SEE]],
        "needs_reader": [_row(r, names) for r in by[au.NEEDS_READER]],
        "unaudited": [_row(r, names) for r in unaudited],
    }


def write(doc: Mapping[str, Any], dir: Path | str | None = None) -> Path:  # noqa: A002
    """Write the stored run atomically (a temp file beside it, readable by any user, then ``os.replace``); a reader
    or a kill never sees half a file, and the last good file stays until this one is whole."""
    path = _path(dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(doc, indent=1), encoding="utf-8")
        try:
            os.chmod(tmp, 0o644)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return path


@dataclass(frozen=True)
class Stored:
    """The stored run as read: ``state`` ``ok`` (``doc`` holds it), ``missing`` (no file) or ``unreadable`` (a
    file that is not a whole stored run: too large, not JSON, another kind or version)."""

    state: str
    doc: Mapping[str, Any] | None = None

    @property
    def ran_at(self) -> datetime | None:
        raw = (self.doc or {}).get("ran_at")
        if not isinstance(raw, str):
            return None
        try:
            at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
        return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)

    def stale(self, now: datetime) -> bool:
        """Missing, unreadable, undated or older than ``STALE_AFTER`` at ``now`` (aware)."""
        at = self.ran_at
        return at is None or now - at > STALE_AFTER

    def rows(self, key: str) -> list[dict[str, Any]]:
        got = (self.doc or {}).get(key)
        return [r for r in got if isinstance(r, dict)] if isinstance(got, list) else []


_CACHE: dict[Path, tuple[tuple[int, int], Stored]] = {}


def read(dir: Path | str | None = None) -> Stored:  # noqa: A002
    """The stored run. Never raises; cached on the file's (mtime, size), so a new run is read at once."""
    path = _path(dir)
    try:
        st = path.stat()
    except OSError:
        return Stored(MISSING)
    sig = (st.st_mtime_ns, st.st_size)
    hit = _CACHE.get(path)
    if hit is not None and hit[0] == sig:
        return hit[1]
    out = _parse(path, st.st_size)
    _CACHE[path] = (sig, out)
    return out


def _parse(path: Path, size: int) -> Stored:
    if size > MAX_BYTES:
        return Stored(UNREADABLE)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — any unreadable file is a state, never a failed request
        return Stored(UNREADABLE)
    if not isinstance(doc, dict) or doc.get("kind") != KIND or doc.get("version") != VERSION:
        return Stored(UNREADABLE)
    if not isinstance(doc.get("counts"), dict):
        return Stored(UNREADABLE)
    return Stored(OK, doc)


# --- the must-see rows as they stand now (the database) -------------------------------------------------------------

# where a company sits on the cards, as the queue reads it (``platform_values.cards.card_counts``): on at least one
# card outside a Discovered pen (owed), only in a Discovered pen, or on no live card (both listed, never owed)
ON_CARD, PEN_ONLY, NO_CARD = "on_card", "pen_only", "no_card"


@dataclass(frozen=True)
class OpenRow:
    """A stored must-see row that has no open audit finding on the value shown today, with why it may not be owed:
    ``changed`` the value shown is no longer the one the audit read (the next run judges the new value); ``kept``
    a finding the audit raised on that fact was closed KEPT since, with the row's own key (the steward decided it;
    the next run lists it as kept); ``user_flag`` a user's flag is open on the share count (the company is owed
    under User flags already, and no finding is raised over a user's flag); ``card`` where the company sits
    (``ON_CARD`` / ``PEN_ONLY`` / ``NO_CARD``: the tab's rule, a company held only in a Discovered pen or on no card
    is never owed). ``owed`` is none of those; ``raisable`` is what "Raise as findings" raises."""

    row: Mapping[str, Any]
    security_id: UUID
    fact_id: UUID
    changed: bool
    user_flag: bool
    kept: bool = False
    card: str = ON_CARD

    @property
    def raisable(self) -> bool:
        return not self.changed and not self.kept and self.card == ON_CARD

    @property
    def owed(self) -> bool:
        return self.raisable and not self.user_flag


def _uuid(raw: Any) -> UUID | None:
    try:
        return UUID(str(raw))
    except (TypeError, ValueError):
        return None


def kept_since(
    conn: psycopg.Connection, rows: Iterable[tuple[UUID, str | None]]
) -> set[tuple[UUID, str]]:
    """The ``(fact_id, audit_key)`` pairs of ``rows`` that an audit finding closed KEPT covers: one on that fact
    (``seen_fact_id``) whose note's key (``audit.note_key``, the audit's own reader) equals the stored key, not
    reopened since (``value_flag_repo.kept_with_note_prefix``, one statement). A note with no key (before the key)
    never matches here."""
    from repositories import value_flag_repo

    wanted = {(fid, key) for fid, key in rows if key}
    if not wanted:
        return set()
    found = value_flag_repo.kept_with_note_prefix(
        conn, [fid for fid, _key in wanted], au.NOTE_PREFIX
    )
    have = {(k["seen_fact_id"], au.note_key(k.get("note"))) for k in found}
    return wanted & have


def _card(counts: Mapping[UUID, Any], sid: UUID) -> str:
    c = counts.get(sid)
    if c is None:
        return NO_CARD
    return PEN_ONLY if c.pen_only else ON_CARD


def open_must_see(conn: psycopg.Connection, rows: Iterable[Mapping[str, Any]]) -> list[OpenRow]:
    """The stored must-see ``rows`` less those with an open audit finding on the value shown today, each marked
    ``changed``, ``kept``, ``user_flag`` and ``card``, the owed ones first, then the rest of the companies on a card,
    then those on none (each group in the stored order). A fixed number of statements whatever the rows (none with
    no rows): the open findings, the users' open flags, the share-count states, the kept findings and the card
    counts of those companies, each one batched read. Read-only; the caller ends the transaction."""
    from platform_values import flags
    from platform_values.cards import card_counts
    from platform_values.state import read_states

    parsed = [(r, _uuid(r.get("security_id")), _uuid(r.get("fact_id"))) for r in rows]
    parsed = [(r, s, f) for r, s, f in parsed if s is not None and f is not None]
    if not parsed:
        return []
    ids = list(dict.fromkeys(s for _r, s, _f in parsed))
    found = flags.audit_findings_by_company(conn, ids)
    users = flags.open_by_company(conn, ids)
    states = read_states(conn, ids, "shares_outstanding")
    kept = kept_since(conn, [(f, r.get("audit_key")) for r, _s, f in parsed])
    cards = card_counts(conn, ids)
    out: list[OpenRow] = []
    for r, sid, fid in parsed:
        cur = (found.get(sid) or flags.AuditFindings()).current
        if cur is not None and cur.shares > 0:
            continue  # a finding is open on the value shown: it waits in the Audit findings queue
        st = states.get(sid)
        shown = flags.seen_of(st)[0] if st is not None else None
        u = (users.get(sid) or flags.OpenByOrigin()).user
        out.append(
            OpenRow(
                row=r,
                security_id=sid,
                fact_id=fid,
                changed=shown != fid,
                user_flag=u is not None and u.shares > 0,
                kept=(fid, r.get("audit_key")) in kept,
                card=_card(cards, sid),
            )
        )
    return sorted(out, key=lambda o: (not o.owed, o.card != ON_CARD))


def targets(open_rows: Iterable[OpenRow]) -> list[au.RaiseTarget]:
    """The rows the button raises (``OpenRow.raisable``: unchanged since the audit, not kept since, on a card),
    each with its stored note (``Audit: [key ...]`` and its findings). A row with a user's flag stays a target: the
    raise skips it under the lock and says why (``SKIP_USER_FLAG``), so a flag opened after the read is honored.
    """
    out: list[au.RaiseTarget] = []
    for o in open_rows:
        note = o.row.get("note")
        if not o.raisable or not isinstance(note, str) or not note.startswith(au.NOTE_PREFIX):
            continue
        ticker = o.row.get("ticker")
        label = f"{ticker} ({o.security_id})" if ticker else str(o.security_id)
        out.append(
            au.RaiseTarget(label=label, security_id=o.security_id, fact_id=o.fact_id, note=note)
        )
    return out


def code_differs(stored: Stored, running: str | None) -> bool:
    """Was the stored run made by other code than this server runs? Only when both shas are known and differ (a
    build without ``GIT_SHA`` cannot tell, and says nothing)."""
    sha = (stored.doc or {}).get("code_sha")
    return isinstance(sha, str) and bool(sha) and bool(running) and sha != running


def as_of_day(stored: Stored) -> date | None:
    raw = (stored.doc or {}).get("today")
    try:
        return date.fromisoformat(raw) if isinstance(raw, str) else None
    except ValueError:
        return None


__all__ = [
    "DEFAULT_DIR",
    "FILE_NAME",
    "KIND",
    "MISSING",
    "OK",
    "NO_CARD",
    "ON_CARD",
    "PEN_ONLY",
    "STALE_AFTER",
    "STALE_DAYS",
    "UNREADABLE",
    "VERSION",
    "OpenRow",
    "Stored",
    "as_of_day",
    "build",
    "code_differs",
    "kept_since",
    "open_must_see",
    "read",
    "targets",
    "write",
]

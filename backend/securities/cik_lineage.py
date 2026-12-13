"""THE CIK LINEAGE of a security (S31): its current CIK plus every CIK of a company it SUCCEEDED.

A successor issuer (Rule 12g-3: a holding-company reorganization, a redomicile) files under a NEW CIK and keeps
the ticker; EDGAR keeps the predecessor's filings under the OLD CIK. A reader keyed by the master's one CIK
therefore sees a company born on the succession date. The lineage is the set of CIKs whose filings ARE this
security's history:

- the master's current ``cik``;
- the ``prior_cik`` of every T7 adopt no undo reverses (``security_cik_change``, migration 0049) — the steward
  ratified it when re-pointing the row, so it needs no second confirm;
- the ``predecessor_cik`` of every confirmed link no undo reverses (``security_predecessor``, migration 0225).

Nothing here judges: which CIK is a predecessor is the steward's (invariant #10), recommended by the nightly
detector from exact identifiers only (invariant #11). An undone link or adopt leaves the lineage, so the
filings it brought in are screened out again at read (the rows stay stored; facts are append-only).

The ONE place the rule is stated: the filing legs (``pipeline/ingest_thesis.py``), the fetch-ahead, the
insider reader's own-issuer screen (``db/insider_resolution.py``) and the replay mirror (``replay/export.py``)
all read it from here. DATA scope: a lineage is platform identity, the same for every workspace.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

import psycopg

# A STANDING link / adopt: no undo row reverses it (the two tables' shared shape: ``undoes`` names the row)
_ADOPT_STANDING = "NOT EXISTS (SELECT 1 FROM security_cik_change u WHERE u.undoes = c.id)"
_LINK_STANDING = "NOT EXISTS (SELECT 1 FROM security_predecessor u WHERE u.undoes = p.id)"

# The standing predecessor CIKs, as ``(security_id, cik, tenant_id)`` rows. Callers that need their own
# projection (the insider reader, the replay mirror) select from these inside their own UNION.
STANDING_ADOPT_PRIOR_SQL = (
    "SELECT c.security_id, c.prior_cik AS cik, c.tenant_id FROM security_cik_change c "
    f"WHERE c.action = 'adopt' AND c.prior_cik IS NOT NULL AND {_ADOPT_STANDING}"
)
STANDING_LINK_SQL = (
    "SELECT p.security_id, p.predecessor_cik AS cik, p.tenant_id FROM security_predecessor p "
    f"WHERE p.action = 'link' AND {_LINK_STANDING}"
)
# Both together: every standing predecessor CIK of a security. With the master's current ``cik`` this IS the
# lineage, so a reader that needs the set in SQL (the insider reader's own-issuer screen, the replay mirror)
# unions exactly this with the master and nothing else from the two logs: an undone adopt's or link's CIK is
# in neither, and an ``undo`` row is never read as a CIK source.
STANDING_PREDECESSOR_SQL = f"{STANDING_ADOPT_PRIOR_SQL} UNION {STANDING_LINK_SQL}"


def cik10(v: object) -> str | None:
    """A CIK as the master stores it (10 digits, zero-padded), or ``None`` when ``v`` is not one."""
    s = str(v or "").strip()
    if not s.isdigit():
        return None
    n = int(s)
    return f"{n:010d}" if 0 < n < 10**10 else None


def predecessor_ciks(
    conn: psycopg.Connection, security_ids: Iterable[UUID]
) -> dict[UUID, tuple[str, ...]]:
    """``security_id -> its predecessor CIKs`` (10-digit, sorted, never its own current CIK): the standing T7
    adopts' prior CIKs and the standing confirmed links. A security with none is absent. Read-only.
    """
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT x.security_id, x.cik, sm.cik AS current_cik
                  FROM ({STANDING_PREDECESSOR_SQL}) x
                  JOIN security_master sm ON sm.id = x.security_id AND sm.tenant_id = x.tenant_id
                 WHERE x.security_id = ANY(%s)""",  # noqa: S608 — module constants
            (ids,),
        )
        rows = cur.fetchall()
    out: dict[UUID, set[str]] = {}
    for r in rows:
        c = cik10(r["cik"])
        if c is None or c == cik10(r["current_cik"]):
            continue  # an adopt undone by a later re-point back, or a malformed value: not a predecessor
        out.setdefault(r["security_id"], set()).add(c)
    return {sid: tuple(sorted(v)) for sid, v in out.items()}


def lineage(current_cik: str | None, predecessors: Iterable[str] = ()) -> tuple[str, ...]:
    """The CIKs a security's filing legs walk, in order: the CURRENT CIK first (as the master stores it —
    every existing read is byte-identical for a security with no predecessor), then each predecessor once.
    Empty when the security has no current CIK (the legs' own guard: no CIK, no filings)."""
    if not current_cik:
        return ()
    out = [current_cik]
    seen = {cik10(current_cik)}
    for p in predecessors:
        c = cik10(p)
        if c is not None and c not in seen:
            seen.add(c)
            out.append(c)
    return tuple(out)


def ciks_for(conn: psycopg.Connection, security_ids: Iterable[UUID]) -> dict[UUID, tuple[str, ...]]:
    """``security_id -> lineage`` (``lineage``: the current CIK first, then the predecessors) for every given
    security the master holds with a CIK. Two SELECTs. Read-only."""
    ids = list(dict.fromkeys(security_ids))
    if not ids:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, cik FROM security_master WHERE id = ANY(%s) AND cik IS NOT NULL", (ids,)
        )
        current = {r["id"]: r["cik"] for r in cur.fetchall()}
    preds = predecessor_ciks(conn, current)
    return {sid: lineage(c, preds.get(sid, ())) for sid, c in current.items()}

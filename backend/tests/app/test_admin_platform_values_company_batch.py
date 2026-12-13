"""The steward's company page (``admin_platform_values._company_out``) reads its standing decisions, seen candidates
and linked decisions in BATCHES: the same answer, byte for byte, as the per-row reads it replaced, and a number of
queries that does not grow with the company's candidates and flags.

What is pinned:

- a company with several flag candidates (each closed by a standing decision, a correct among them) and several of
  its users' flags (closed as fixed, each naming a seen candidate and the decision that fixed it), read with the
  read windows shrunk to one candidate and one decision (``state.CANDIDATES_SHOWN`` / ``DECISIONS_SHOWN``, so
  nearly every row needs the fallback read): the response with the batch reads equals the response with each batch
  read replaced by a loop over the per-row read it replaced (``standing_decision_for_candidate``, ``candidate``,
  ``decision``);
- the statement count of the read is the same for two candidates and flags as for six.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest

from app.routers import admin_platform_values as router
from domain.scopes import DATA_TENANT_ID
from platform_values import state
from repositories import platform_value_repo as repo
from tests.workspaces import new_workspace

STEWARD = "steward@batch.test"


def _company(db, ticker: str) -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, '0000000007', '2026-01-01')",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp"),
        )
    return sid


def _user(db) -> UUID:
    uid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
            "VALUES (%s, %s, 'u', 'x', 'user', %s)",
            (uid, f"{uid.hex}@batch.test", new_workspace(db, "batch")),
        )
    return uid


def _decide(db, sid: UUID, cid: UUID, action: str) -> UUID:
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO platform_value_decision (tenant_id, security_id, fact_type, action, candidate_id, "
            "fact_id, reason, decided_by) VALUES (%s, %s, 'shares_outstanding', %s, %s, %s, 'checked', %s) "
            "RETURNING id",
            (
                DATA_TENANT_ID,
                sid,
                action,
                cid,
                uuid4() if action == "correct" else None,  # a correct names the fact it wrote
                STEWARD,
            ),
        )
        return cur.fetchone()["id"]


def _world(db, n: int, today: date) -> UUID:
    """One company with ``n`` flag candidates, each closed by a standing decision (every third a correct, the rest
    dismissals), and ``n`` users' flags closed as fixed, each naming one candidate as seen and its decision.
    """
    sid = _company(db, f"BAT{n}")
    uid = _user(db)
    for i in range(n):
        cid = repo.append_candidate(
            db,
            security_id=sid,
            fact_type="shares_outstanding",
            outcome="flag",
            flags=["dual-class"],
            source="10-q-cover",
            source_ref=f"https://www.sec.gov/Archives/edgar/data/7/00000000072600000{i}/q.htm",
            event_date=today - timedelta(days=200 - i),
            shares=30_000_000 + i,
        )
        did = _decide(db, sid, cid, "correct" if i % 3 == 0 else "dismiss")
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO value_flag (origin, user_id, security_id, value_type, note, seen_candidate_id, "
                "closed_at, closed_by, outcome, fixed_decision_id) "
                "VALUES ('user', %s, %s, 'shares_outstanding', %s, %s, now(), %s, 'fixed', %s)",
                (uid, sid, f"flag {i}", cid, STEWARD, did),
            )
        # one transaction per row: ``recorded_at`` / ``opened_at`` are the transaction's ``now()``, and rows sharing
        # one would order by their random ids, so which rows the narrowed windows hold would change run to run
        db.commit()
    return sid


@pytest.fixture
def narrow(monkeypatch):
    """The read windows shrunk to one row each, so the fallback reads carry nearly every row."""
    monkeypatch.setattr(state, "CANDIDATES_SHOWN", 1)
    monkeypatch.setattr(state, "DECISIONS_SHOWN", 1)


def _read(db, sid: UUID) -> str:
    db.rollback()
    out = router._company_out(db, sid).model_dump_json()
    db.rollback()
    return out


def test_the_batch_reads_answer_byte_for_byte_as_the_per_row_reads(
    db, pinned_today, narrow, monkeypatch
):
    sid = _world(db, 6, pinned_today)
    batched = _read(db, sid)

    # the per-row reads the batches replaced, one call per id
    def standing_one_by_one(conn, ids):
        out = {}
        for cid in ids:
            d = repo.standing_decision_for_candidate(conn, cid)
            if d is not None:
                out[cid] = d
        return out

    def candidates_one_by_one(conn, ids):
        return {cid: c for cid in ids if (c := repo.candidate(conn, cid)) is not None}

    def decisions_one_by_one(conn, ids):
        return {did: d for did in ids if (d := repo.decision(conn, did)) is not None}

    monkeypatch.setattr(repo, "standing_decisions_for_candidates", standing_one_by_one)
    monkeypatch.setattr(repo, "candidates_by_id", candidates_one_by_one)
    monkeypatch.setattr(repo, "decisions_by_id", decisions_one_by_one)
    assert _read(db, sid) == batched
    # the read is not empty: six candidates' decisions and six flags reached the answer
    assert batched.count('"action":"dismiss"') >= 4 and batched.count('"outcome":"fixed"') == 6


def _statements(monkeypatch) -> list[str]:
    seen: list[str] = []
    real = psycopg.Cursor.execute

    def counting(self, query, *args, **kwargs):
        seen.append(str(query)[:60])
        return real(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, "execute", counting)
    return seen


def test_the_statement_count_does_not_grow_with_the_candidates_and_flags(
    db, pinned_today, narrow, monkeypatch
):
    small, large = _world(db, 2, pinned_today), _world(db, 6, pinned_today)
    seen = _statements(monkeypatch)
    _read(db, small)
    n_small = len(seen)
    seen.clear()
    _read(db, large)
    assert len(seen) == n_small, (n_small, len(seen))

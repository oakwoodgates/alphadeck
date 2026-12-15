"""The steward's share-count audit routes (``app/routers/admin_share_audit.py``) and the queue's owed count.

Over the verify kit's own world (``tests/platform_values/test_verify_audit.py``: GENMAB must see, OLDV1 quiet, CLEAN
not checked), stored by the real scheduled run (``pipeline.share_audit.run``):

- ``GET /admin/share-audit`` says when the audit ran and its counts, lists GENMAB under "may show a wrong number" with
  its reason and evidence, and the values it could not check; with no stored run, or an old one, it says so plainly;
- the queue's ``section_counts.audit_must_see`` counts the owed must-see company and ``facts`` counts it ONCE, also
  after a finding is raised on it (it moves to ``audit_findings``);
- "Raise as findings" raises one finding per listed value under the SIGNED-IN steward (never another account), with
  the stored note and the value shown as its fact; a second click raises nothing (the table is counted); a user's
  flag, a changed value, the nightly window and a missing run are each skipped or refused, with why.

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

import pytest

from app.auth import CurrentUser, require_super_admin
from app.main import app
from domain.scopes import DATA_TENANT_ID
from ingest.shares import ingest_shares_outstanding
from pipeline import share_audit as job
from pipeline import verify_values
from platform_values import audit as au
from platform_values import audit_artifact as artifact
from platform_values import flags as value_flags
from tests.platform_values.test_verify_audit import _count, _user, _world

AUDIT = "/admin/share-audit"
RAISE = "/admin/share-audit/raise"
QUEUE = "/admin/platform-values/queue?pen=exclude&section=facts"


def _id(db, email: str) -> UUID:
    with db.cursor() as cur:
        cur.execute("SELECT id FROM app_user WHERE email = %s", (email,))
        out = cur.fetchone()["id"]
    db.rollback()
    return out


@pytest.fixture
def scene(db, client, tmp_path, share_audit_dir, monkeypatch):
    """The world, one stored run, and the request signed in as a REAL steward account (``me``); ``other`` is a
    second steward who must never own a finding raised by ``me``."""
    monkeypatch.setattr(verify_values, "_window_now", lambda now: None)
    cache = tmp_path / "edgar_cache"
    ids = _world(db, cache)
    me, other = _user(db, "super_admin"), _user(db, "super_admin")
    db.commit()
    rc = job.run(cache_dir=cache, out_dir=share_audit_dir, echo=lambda _s: None)
    assert rc == 0
    signed_in = CurrentUser(
        id=_id(db, me), email=me, display_name="me", role="super_admin",
        workspace_id=DATA_TENANT_ID, principal="session",
    )  # fmt: skip
    app.dependency_overrides[require_super_admin] = lambda: signed_in
    return {"ids": ids, "me": me, "other": other, "cache": cache, "dir": share_audit_dir}


def _flags(db) -> list[dict]:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            "SELECT f.*, u.email FROM value_flag f JOIN app_user u ON u.id = f.user_id ORDER BY f.opened_at"
        )
        out = [dict(r) for r in cur.fetchall()]
    db.rollback()
    return out


def test_the_card_reads_the_stored_run(client, scene):
    body = client.get(AUDIT).json()
    assert body["state"] == "ok" and body["stale"] is False
    assert body["summary"].startswith("The share-count audit last ran ")
    assert (
        "3 share counts checked; 1 may show a wrong number, 0 need a reader, 1 quiet"
        in body["summary"]
    )
    assert body["counts"]["audited"] == 3 and body["counts"]["must_see"] == 1
    (row,) = body["must_see"]
    assert row["ticker"] == "GENMAB" and row["name"] == "GENMAB Corp"
    assert row["value_text"] == "64,000,000 (ADS 1:1)" and row["as_of"] == "2025-12-31"
    assert row["reason"] == "the stored ADS ratio of 1 has evidence against it in the filing"
    assert row["evidence"].startswith("ads-one-unproven: ")
    assert (row["changed"], row["user_flag"]) == (False, False)
    assert (body["must_see_total"], body["must_see_changed"], body["must_see_with_finding"]) == (
        1,
        0,
        0,
    )
    assert body["needs_reader"] == []
    assert {r["ticker"] for r in body["unaudited"]} >= {"CLEAN", "OLDV1"}
    assert all(r["unaudited"] for r in body["unaudited"])
    # platform data only: no email, no user id
    text = json.dumps(body)
    assert "@" not in text and scene["me"] not in text


def test_the_owed_count_counts_the_must_see_company_once(client, db, scene):
    sc = client.get(QUEUE).json()["section_counts"]
    assert (sc["audit_must_see"], sc["audit_findings"], sc["facts"]) == (1, 0, 1)
    # a user's flag on the same company: it waits on User flags AND stays listed, owed once
    plain = _user(db, "user")
    db.commit()
    value_flags.raise_flag(
        db, user_id=_id(db, plain), security_id=scene["ids"]["GENMAB"],
        value_type="shares_outstanding", note="looks off", charge=lambda: True,
    )  # fmt: skip
    db.commit()
    sc = client.get(QUEUE).json()["section_counts"]
    assert (sc["audit_must_see"], sc["user_flags"], sc["facts"]) == (1, 1, 1)
    (row,) = client.get(AUDIT).json()["must_see"]
    assert row["user_flag"] is True


def test_raise_as_findings_raises_under_the_signed_in_steward_once(client, db, scene):
    stored = artifact.read(scene["dir"]).rows("must_see")
    before = _count(db, "value_flag")
    r = client.post(RAISE)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["raised"], body["skipped_user_flag"], body["skipped_finding"], body["skipped_changed"]) == (
        1, 0, 0, 0,
    )  # fmt: skip
    assert body["stopped"] is None and body["summary"].startswith(
        "Raised 1 audit finding under your account."
    )
    (f,) = _flags(db)
    assert _count(db, "value_flag") == before + 1
    assert (
        f["email"] == scene["me"] and f["email"] != scene["other"]
    )  # the signed-in steward, never another
    assert f["origin"] == "audit" and f["security_id"] == scene["ids"]["GENMAB"]
    assert f["note"] == stored[0]["note"] and str(f["seen_fact_id"]) == stored[0]["fact_id"]
    # the row leaves the list at once and waits in the Audit findings queue; the company is owed once
    body = client.get(AUDIT).json()
    assert body["must_see"] == [] and (body["must_see_total"], body["must_see_with_finding"]) == (
        0,
        1,
    )
    sc = client.get(QUEUE).json()["section_counts"]
    assert (sc["audit_must_see"], sc["audit_findings"], sc["facts"]) == (0, 1, 1)
    # a second click raises nothing: the table is counted
    again = client.post(RAISE).json()
    assert again["raised"] == 0 and _count(db, "value_flag") == before + 1
    assert _count(db, "fact_shares_outstanding") == 3  # no value changed


def test_a_users_flag_blocks_the_finding_and_says_so(client, db, scene):
    plain = _user(db, "user")
    db.commit()
    value_flags.raise_flag(
        db, user_id=_id(db, plain), security_id=scene["ids"]["GENMAB"],
        value_type="shares_outstanding", note="looks off", charge=lambda: True,
    )  # fmt: skip
    db.commit()
    body = client.post(RAISE).json()
    assert (body["raised"], body["skipped_user_flag"]) == (0, 1)
    assert "1 with a user's flag open on the share count" in body["summary"]
    assert [f["origin"] for f in _flags(db)] == ["user"]


def test_a_value_changed_since_the_audit_is_listed_not_owed_and_not_raised(client, db, scene):
    ingest_shares_outstanding(
        db, scene["ids"]["GENMAB"], shares=65_000_000, source="annual-cover",
        source_ref="https://example.test/newer", event_date=date(2026, 3, 31), ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
    )  # fmt: skip
    db.commit()
    body = client.get(AUDIT).json()
    (row,) = body["must_see"]
    assert row["changed"] is True and (body["must_see_total"], body["must_see_changed"]) == (0, 1)
    assert client.get(QUEUE).json()["section_counts"]["audit_must_see"] == 0
    assert client.post(RAISE).json()["raised"] == 0 and _flags(db) == []


def test_the_nightly_window_refuses_and_raises_nothing(client, db, scene, monkeypatch):
    monkeypatch.setattr(
        verify_values,
        "_window_now",
        lambda now: (datetime(2026, 1, 1, 22), datetime(2026, 1, 1, 23)),
    )
    r = client.post(RAISE)
    assert r.status_code == 409 and "nightly window" in r.json()["detail"]
    assert _flags(db) == []


def test_no_stored_run_says_so_and_raises_nothing(client, db, share_audit_dir, monkeypatch):
    monkeypatch.setattr(verify_values, "_window_now", lambda now: None)
    body = client.get(AUDIT).json()
    assert body["state"] == "missing" and body["stale"] is True and body["must_see"] == []
    assert body["summary"] == "The share-count audit has not run yet: no stored run was found."
    assert client.post(RAISE).status_code == 409
    assert client.get(QUEUE).json()["section_counts"]["audit_must_see"] == 0
    share_audit_dir.mkdir(parents=True, exist_ok=True)
    (share_audit_dir / artifact.FILE_NAME).write_text("{half a fi", encoding="utf-8")
    body = client.get(AUDIT).json()
    assert body["state"] == "unreadable" and "cannot be read" in body["summary"]


def test_an_old_run_says_when_it_last_ran(client, share_audit_dir):
    at = datetime.now(timezone.utc) - timedelta(days=4)
    artifact.write(
        {"kind": artifact.KIND, "version": artifact.VERSION, "ran_at": at.isoformat(), "today": "2026-12-01",
         "counts": {"audited": 2, "must_see": 0}, "must_see": [], "needs_reader": [], "unaudited": []},
        share_audit_dir,
    )  # fmt: skip
    body = client.get(AUDIT).json()
    assert body["state"] == "ok" and body["stale"] is True
    assert body["summary"].startswith("The share-count audit has not run since ")
    assert "That run: 2 share counts checked" in body["summary"]


def test_the_raise_counts_skips_by_reason():
    from app.routers.admin_share_audit import _raise_words

    res = au.ApplyResult(
        raised=["A"],
        skipped_open=[("B", au.SKIP_USER_FLAG), ("C", au.SKIP_FINDING)],
        skipped_changed=["D"],
    )
    users, found, words = _raise_words(res, "inside the nightly window (21:30-23:30)")
    assert (users, found) == (1, 1)
    assert words == (
        "Raised 1 audit finding under your account. Skipped 1 with a user's flag open on the share count; 1 with "
        "an audit finding already open on the value shown; 1 whose value changed since the audit read it. "
        "Stopped part way: inside the nightly window (21:30-23:30). The findings already raised stand."
    )

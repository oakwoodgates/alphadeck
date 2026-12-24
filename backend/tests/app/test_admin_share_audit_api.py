"""The steward's share-count audit routes (``app/routers/admin_share_audit.py``) and the queue's owed count.

Over the verify kit's own world (``tests/platform_values/test_verify_audit.py``: GENMAB must see, OLDV1 quiet, CLEAN
not checked), stored by the real scheduled run (``pipeline.share_audit.run``), with GENMAB on a live card:

- ``GET /admin/share-audit`` says when the audit ran and its counts, lists GENMAB under "may show a wrong number"
  with its reason and evidence, counts the two quiet lists, and ``/rows`` pages each one; with no stored run, an old
  one or one made by other code, it says so plainly and the button may not run;
- the queue's ``section_counts.audit_must_see`` counts the OWED must-see company and ``facts`` counts it ONCE;
  ``audit_must_see_listed`` counts every listed value;
- a value is listed and NOT owed when a user's flag is open on it, when its finding was closed kept since (same
  key; another key is owed again), when it changed since the audit, or when its company is on no card or only in a
  Discovered pen;
- "Raise as findings" raises one finding per raisable value under the SIGNED-IN steward (never another account),
  with the stored note and the value shown as its fact; a second click raises nothing (the table is counted).

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable).
"""

from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timedelta, timezone
from uuid import UUID

import pytest

from app.auth import CurrentUser, require_super_admin
from app.main import app
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest.shares import ingest_shares_outstanding
from pipeline import share_audit as job
from pipeline import verify_values
from pipeline.run_lock import UNKNOWN_HOLDER
from platform_values import audit as au
from platform_values import audit_artifact as artifact
from platform_values import flags as value_flags
from tests.platform_values.test_verify_audit import _count, _user, _world
from tests.workspaces import new_workspace

AUDIT = "/admin/share-audit"
ROWS = "/admin/share-audit/rows"
RAISE = "/admin/share-audit/raise"
QUEUE = "/admin/platform-values/queue?pen=exclude&section=facts"


def _id(db, email: str) -> UUID:
    with db.cursor() as cur:
        cur.execute("SELECT id FROM app_user WHERE email = %s", (email,))
        out = cur.fetchone()["id"]
    db.rollback()
    return out


def _on_card(db, sid: UUID, segment: str | None = None) -> None:
    """A live card in a workspace of its own holding ``sid`` (``segment`` ``Discovered``: only in a pen)."""
    wid = new_workspace(db, "audit card")
    tid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, 'a card', 'n')",
            (tid, wid),
        )
        cur.execute(
            "INSERT INTO basket_member (tenant_id, thesis_id, ordinal, ticker, role, security_id, segment) "
            "VALUES (%s, %s, 0, 'T', 'r', %s, %s)",
            (wid, tid, sid, segment),
        )
    db.commit()


def _scene(db, tmp_path, share_audit_dir, monkeypatch, *, card: str | None = "on_card") -> dict:
    """The world, GENMAB on a card (``card``: ``on_card``, ``pen_only`` or None = on no card), one stored run, and
    the request signed in as a REAL steward account (``me``); ``other`` is a second steward who must never own a
    finding raised by ``me``."""
    monkeypatch.setattr(verify_values, "_window_now", lambda now: None)
    cache = tmp_path / "edgar_cache"
    ids = _world(db, cache)
    if card is not None:
        _on_card(db, ids["GENMAB"], "Discovered" if card == "pen_only" else None)
    me, other = _user(db, "super_admin"), _user(db, "super_admin")
    db.commit()
    assert job.run(cache_dir=cache, out_dir=share_audit_dir, echo=lambda _s: None) == 0
    signed_in = CurrentUser(
        id=_id(db, me), email=me, display_name="me", role="super_admin",
        workspace_id=DATA_TENANT_ID, principal="session",
    )  # fmt: skip
    app.dependency_overrides[require_super_admin] = lambda: signed_in
    return {"ids": ids, "me": me, "other": other, "cache": cache, "dir": share_audit_dir}


@pytest.fixture
def scene(db, client, tmp_path, share_audit_dir, monkeypatch):
    return _scene(db, tmp_path, share_audit_dir, monkeypatch)


def _flags(db) -> list[dict]:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            "SELECT f.*, u.email FROM value_flag f JOIN app_user u ON u.id = f.user_id ORDER BY f.opened_at"
        )
        out = [dict(r) for r in cur.fetchall()]
    db.rollback()
    return out


def _user_flag(db, sid: UUID) -> None:
    plain = _user(db, "user")
    db.commit()
    value_flags.raise_flag(
        db, user_id=_id(db, plain), security_id=sid, value_type="shares_outstanding",
        note="looks off", charge=lambda: True,
    )  # fmt: skip
    db.commit()


def _rewrite(dir_, **over) -> None:
    doc = dict(artifact.read(dir_).doc)
    doc.update(over)
    artifact.write(doc, dir_)


def test_the_card_reads_the_stored_run(client, scene):
    body = client.get(AUDIT).json()
    assert body["state"] == "ok" and body["stale"] is False and body["code_differs"] is False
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
    assert (row["owed"], row["card"], row["changed"], row["kept"], row["user_flag"]) == (
        True, "on_card", False, False, False,
    )  # fmt: skip
    assert (body["must_see_total"], body["must_see_listed"], body["must_see_more"]) == (1, 1, 0)
    assert (body["raisable"], body["can_raise"], body["raise_blocked"]) == (1, True, None)
    # the quiet lists are counted here and read when a fold opens, paged
    assert body["needs_reader_total"] == 0 and body["unaudited_total"] >= 2
    assert "needs_reader" not in body and "unaudited" not in body
    page = client.get(ROWS, params={"list": "unaudited"}).json()
    assert page["total"] == body["unaudited_total"]
    assert {r["ticker"] for r in page["rows"]} >= {"CLEAN", "OLDV1"} and all(
        r["unaudited"] for r in page["rows"]
    )
    one = client.get(ROWS, params={"list": "unaudited", "offset": 1, "limit": 1}).json()
    assert (one["total"], one["offset"], len(one["rows"])) == (page["total"], 1, 1)
    assert one["rows"][0]["ticker"] == page["rows"][1]["ticker"]
    assert client.get(ROWS, params={"list": "nothing"}).status_code == 422
    assert client.get(ROWS, params={"list": "unaudited", "limit": 201}).status_code == 422
    # platform data only: no email, no user id
    text = json.dumps(body) + json.dumps(page)
    assert "@" not in text and scene["me"] not in text


def test_the_owed_count_counts_the_must_see_company_once(client, db, scene):
    sc = client.get(QUEUE).json()["section_counts"]
    assert (
        sc["audit_must_see"],
        sc["audit_must_see_listed"],
        sc["audit_findings"],
        sc["facts"],
    ) == (1, 1, 0, 1)


def test_a_users_flag_lists_it_grayed_not_owed_and_the_raise_skips_it(client, db, scene):
    _user_flag(db, scene["ids"]["GENMAB"])
    sc = client.get(QUEUE).json()["section_counts"]
    # owed once, under User flags; listed by the audit, not owed there
    assert (sc["audit_must_see"], sc["audit_must_see_listed"], sc["user_flags"], sc["facts"]) == (
        0,
        1,
        1,
        1,
    )
    body = client.get(AUDIT).json()
    (row,) = body["must_see"]
    assert (row["user_flag"], row["owed"]) == (True, False) and body["must_see_total"] == 0
    out = client.post(RAISE).json()
    assert (out["raised"], out["skipped_user_flag"]) == (0, 1)
    assert "1 with a user's flag open on the share count" in out["summary"]
    assert [f["origin"] for f in _flags(db)] == ["user"]


def test_raise_as_findings_raises_under_the_signed_in_steward_once(client, db, scene):
    stored = artifact.read(scene["dir"]).rows("must_see")
    before = _count(db, "value_flag")
    r = client.post(RAISE)
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["raised"], body["skipped_user_flag"], body["skipped_finding"], body["skipped_changed"]) == (
        1, 0, 0, 0,
    )  # fmt: skip
    assert body["stopped"] is None
    assert body["summary"] == "1 raised under your account: they are in the findings below."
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
    assert (
        body["can_raise"] is False and body["raise_blocked"] == "Nothing listed can be raised now."
    )
    sc = client.get(QUEUE).json()["section_counts"]
    assert (sc["audit_must_see"], sc["audit_findings"], sc["facts"]) == (0, 1, 1)
    # a second click raises nothing: the table is counted
    again = client.post(RAISE).json()
    assert again["raised"] == 0 and again["summary"] == "Nothing raised."
    assert _count(db, "value_flag") == before + 1
    assert _count(db, "fact_shares_outstanding") == 3  # no value changed


def test_a_finding_kept_since_the_run_is_listed_not_owed_and_never_raised_again(client, db, scene):
    assert client.post(RAISE).json()["raised"] == 1
    (f,) = _flags(db)
    r = client.post(
        f"/admin/platform-values/flags/{f['id']}/close",
        json={"outcome": "kept", "note": "Audit: the filing says one ordinary share per ADS"},
    )
    assert r.status_code == 200, r.text
    before = _count(db, "value_flag")
    body = client.get(AUDIT).json()
    (row,) = body["must_see"]
    assert (row["kept"], row["owed"]) == (True, False) and body["must_see_total"] == 0
    assert body["can_raise"] is False
    sc = client.get(QUEUE).json()["section_counts"]
    assert (sc["audit_must_see"], sc["audit_must_see_listed"], sc["facts"]) == (0, 1, 0)
    assert client.post(RAISE).json()["raised"] == 0
    assert _count(db, "value_flag") == before
    # the same fact with ANOTHER key (the audit found something else): owed again, and raised
    (stored,) = artifact.read(scene["dir"]).rows("must_see")
    other_key = "0" * 12 if stored["audit_key"] != "0" * 12 else "1" * 12
    note = stored["note"].replace(f"[key {stored['audit_key']}]", f"[key {other_key}]")
    _rewrite(scene["dir"], must_see=[{**stored, "audit_key": other_key, "note": note}])
    (row,) = client.get(AUDIT).json()["must_see"]
    assert (row["kept"], row["owed"]) == (False, True)
    assert client.get(QUEUE).json()["section_counts"]["audit_must_see"] == 1
    assert client.post(RAISE).json()["raised"] == 1 and _count(db, "value_flag") == before + 1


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


@pytest.mark.parametrize("card", [None, "pen_only"])
def test_a_company_on_no_card_or_only_in_a_pen_is_listed_never_owed_or_raised(
    client, db, tmp_path, share_audit_dir, monkeypatch, card
):
    _scene(db, tmp_path, share_audit_dir, monkeypatch, card=card)
    body = client.get(AUDIT).json()
    (row,) = body["must_see"]
    assert row["card"] == (card or "no_card") and row["owed"] is False
    assert (body["must_see_total"], body["must_see_listed"], body["raisable"]) == (0, 1, 0)
    sc = client.get(QUEUE).json()["section_counts"]
    assert (sc["audit_must_see"], sc["audit_must_see_listed"], sc["facts"]) == (0, 1, 0)
    out = client.post(RAISE).json()
    assert out["raised"] == 0 and out["not_on_card"] == 1
    assert (
        "1 value on no card or only in a Discovered pen stays listed and is not raised."
        in out["summary"]
    )
    assert _flags(db) == []


def test_the_nightly_window_refuses_and_raises_nothing(client, db, scene, monkeypatch):
    monkeypatch.setattr(
        verify_values,
        "_window_now",
        lambda now: (datetime(2026, 1, 1, 22), datetime(2026, 1, 1, 23)),
    )
    r = client.post(RAISE)
    assert r.status_code == 409 and "nightly window" in r.json()["detail"]
    assert _flags(db) == []


def test_an_unread_pass_lock_refuses_or_stops_and_raises_nothing(
    client, db, scene, monkeypatch, unreadable_lock
):
    r = client.post(RAISE)
    assert r.status_code == 409 and "could not tell whether" in r.json()["detail"]

    unreadable_lock.broken = False
    real = au.raise_targets

    def then_unreadable(*a, **kw):
        unreadable_lock.broken = True
        return real(*a, **kw)

    monkeypatch.setattr(au, "raise_targets", then_unreadable)
    body = client.post(RAISE).json()
    assert body["raised"] == 0 and body["stopped"] == UNKNOWN_HOLDER
    assert f"Stopped part way: {UNKNOWN_HOLDER}." in body["summary"]
    assert _flags(db) == []
    assert unreadable_lock.reported() == [("share audit findings", "DivisionByZero")]


def test_a_run_older_than_four_days_is_said_plainly_and_raises_nothing(client, db, scene):
    now = datetime.now(timezone.utc)
    _rewrite(scene["dir"], ran_at=(now - timedelta(days=3, hours=20)).isoformat())
    body = client.get(AUDIT).json()
    assert body["stale"] is False and body["can_raise"] is True  # a Friday run read on Monday night
    _rewrite(scene["dir"], ran_at=(now - timedelta(days=4, hours=1)).isoformat())
    body = client.get(AUDIT).json()
    assert body["stale"] is True and body["summary"].startswith(
        "The share-count audit has not run since "
    )
    assert "That run: 3 share counts checked" in body["summary"]
    assert body["can_raise"] is False and "more than 4 days old" in body["raise_blocked"]
    assert len(body["must_see"]) == 1  # still listed
    r = client.post(RAISE)
    assert r.status_code == 409 and "too old" in r.json()["detail"]
    assert _flags(db) == []


def test_a_run_made_by_other_code_says_so_and_raises_nothing(client, db, scene, monkeypatch):
    _rewrite(scene["dir"], code_sha="aaaaaaa1111")
    monkeypatch.setenv("ALPHADECK_IMAGE_SHA", "bbbbbbb2222")
    get_settings.cache_clear()
    try:
        body = client.get(AUDIT).json()
        assert (
            body["code_differs"] is True
            and "Found by an earlier version of the audit" in body["summary"]
        )
        assert body["can_raise"] is False and "earlier version" in body["raise_blocked"]
        assert len(body["must_see"]) == 1
        r = client.post(RAISE)
        assert r.status_code == 409 and "earlier version" in r.json()["detail"]
        assert _flags(db) == []
    finally:
        monkeypatch.delenv("ALPHADECK_IMAGE_SHA")
        get_settings.cache_clear()


def test_no_stored_run_says_so_and_raises_nothing(client, db, share_audit_dir, monkeypatch):
    monkeypatch.setattr(verify_values, "_window_now", lambda now: None)
    body = client.get(AUDIT).json()
    assert body["state"] == "missing" and body["stale"] is True and body["must_see"] == []
    assert body["summary"] == "The share-count audit has not run yet: no stored run was found."
    assert body["can_raise"] is False
    assert client.post(RAISE).status_code == 409
    assert client.get(QUEUE).json()["section_counts"]["audit_must_see"] == 0
    assert client.get(ROWS, params={"list": "needs_reader"}).json() == {
        "list": "needs_reader", "total": 0, "offset": 0, "rows": [], "unreadable": 0,
    }  # fmt: skip
    share_audit_dir.mkdir(parents=True, exist_ok=True)
    (share_audit_dir / artifact.FILE_NAME).write_text("{half a fi", encoding="utf-8")
    body = client.get(AUDIT).json()
    assert body["state"] == "unreadable" and "cannot be read" in body["summary"]


def test_the_raise_counts_skips_by_reason():
    from app.routers.admin_share_audit import _raise_words

    res = au.ApplyResult(
        raised=["A"],
        skipped_open=[("B", au.SKIP_USER_FLAG), ("C", au.SKIP_FINDING)],
        skipped_changed=["D"],
    )
    users, found, words = _raise_words(res, "inside the nightly window (21:30-23:30)", 2)
    assert (users, found) == (1, 1)
    assert words == (
        "1 raised under your account: they are in the findings below. Skipped 1 with a user's flag open on the "
        "share count; 1 with an audit finding already open on the value shown; 1 whose value changed since the "
        "audit read it. 2 values on no card or only in a Discovered pen stay listed and are not raised. Stopped "
        "part way: inside the nightly window (21:30-23:30). The findings already raised stand."
    )


def test_a_damaged_row_is_counted_apart_and_never_as_a_finding(client, db, scene):
    clean = client.get(AUDIT).json()
    assert clean["must_see_unreadable"] == 0
    doc = artifact.read(scene["dir"]).doc
    _rewrite(
        scene["dir"],
        must_see=[*doc["must_see"], "junk", {**doc["must_see"][0], "security_id": "junk"}],
        unaudited=[*doc["unaudited"], "junk"],
    )
    body = client.get(AUDIT).json()
    assert [r["ticker"] for r in body["must_see"]] == ["GENMAB"]
    assert body["must_see_unreadable"] == 2
    assert body["must_see_with_finding"] == clean["must_see_with_finding"] == 0
    assert body["unaudited_total"] == clean["unaudited_total"] + 1

    before = client.get(ROWS, params={"list": "quiet"}).status_code  # only the two folds are lists
    assert before == 422
    page = client.get(ROWS, params={"list": "unaudited"}).json()
    assert page["unreadable"] == 1 and page["total"] == len(page["rows"]) + 1

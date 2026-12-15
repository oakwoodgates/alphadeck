"""The SCHEDULED share-count audit (``python -m pipeline.share_audit``, the cron step ``share_audit``) and its stored
run (``platform_values.audit_artifact``).

What is pinned:

- on the database, over the verify kit's own world (``tests/platform_values/test_verify_audit.py``: GENMAB a HIGH ADS
  finding, must see; OLDV1 a carried V1 count, quiet; CLEAN not cached, unaudited): the run stores one JSON file with
  when it ran, the code sha, the counts and the three lists, writes NO row (every table counted), and the stored run
  carries platform data only (no email, no user id);
- the step's guards: a pass holding the call-of-record lock refuses (exit 75), a live SEC fetch fails (exit 1), and
  a crash raises; none of them writes a file, and the last stored run stays byte for byte;
- the write is atomic (no temp file left) and the read is fail-open (missing, unreadable, another kind) and sees a
  new run at once;
- ``--must-see-only`` raises one finding per MUST SEE value by hand (the button's set), as the steward.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from pipeline import share_audit as job
from pipeline import verify_values as cli
from platform_values import audit as au
from platform_values import audit_artifact as artifact
from tests.platform_values.test_verify_audit import _count, _user, _world

TABLES = (
    "fact_shares_outstanding",
    "value_flag",
    "extraction_candidate",
    "platform_value_decision",
)


def _run(cache, out, **kw) -> tuple[int, list[str]]:
    lines: list[str] = []
    rc = job.run(cache_dir=cache, out_dir=out, echo=lines.append, **kw)
    return rc, lines


def test_the_run_stores_what_it_found_and_writes_no_row(db, tmp_path):
    cache, out = tmp_path / "edgar_cache", tmp_path / "share_audit"
    ids = _world(db, cache)
    steward = _user(db, "super_admin")
    db.commit()
    before = {t: _count(db, t) for t in TABLES}
    rc, lines = _run(cache, out)
    assert rc == 0, lines
    assert {t: _count(db, t) for t in TABLES} == before  # report only: no flag, no value
    doc = json.loads((out / artifact.FILE_NAME).read_text(encoding="utf-8"))
    assert (doc["kind"], doc["version"]) == (artifact.KIND, artifact.VERSION)
    assert datetime.fromisoformat(doc["ran_at"].replace("Z", "+00:00")) <= datetime.now(
        timezone.utc
    )
    assert "code_sha" in doc and doc["seconds"] >= 0
    assert doc["counts"] == {
        "audited": 3,
        "loud": 2,
        "must_see": 1,
        "needs_reader": 0,
        "quiet": 1,
        "unaudited": doc["counts"]["unaudited"],
        "kept": 0,
        "live_fetches": 0,
    }
    (gm,) = doc["must_see"]
    assert gm["security_id"] == str(ids["GENMAB"]) and gm["ticker"] == "GENMAB"
    assert gm["name"] == "GENMAB Corp" and gm["value_text"] == "64,000,000 (ADS 1:1)"
    assert gm["as_of"] == "2025-12-31" and gm["set_by"] == "machine"
    assert gm["reason"] == "the stored ADS ratio of 1 has evidence against it in the filing"
    assert gm["evidence"].startswith("ads-one-unproven: ") and gm["attention"] == au.MUST_SEE
    assert gm["note"].startswith(f"{au.NOTE_PREFIX} [key {gm['audit_key']}] ")
    with db.cursor() as cur:
        cur.execute(
            "SELECT id FROM fact_shares_outstanding WHERE security_id = %s", (ids["GENMAB"],)
        )
        assert gm["fact_id"] == str(cur.fetchone()["id"])
    db.rollback()
    unaudited = {r["ticker"]: r for r in doc["unaudited"]}
    assert {"CLEAN", "OLDV1"} <= set(unaudited) and len(unaudited) == doc["counts"]["unaudited"]
    assert unaudited["OLDV1"]["unaudited"][0] == "the value cites no EDGAR filing document"
    assert unaudited["CLEAN"]["note"] is None  # not loud: nothing to raise
    # platform data only: no email (not the steward's, not anyone's) and no user id anywhere in the file
    text = json.dumps(doc)
    assert "@" not in text and steward not in text
    assert (
        lines[-1].startswith(f"{job.NAME}: audited 3 share counts")
        and "0 live SEC fetches" in lines[-1]
    )
    assert [p.name for p in out.iterdir()] == [artifact.FILE_NAME]  # no temp file left behind


def test_a_steward_set_value_is_stored_as_a_kind_never_an_email(db, tmp_path):
    """The stored row says WHO set a value only as a kind (``steward``), never the steward's email."""
    from domain.market_time import market_today
    from domain.scopes import DATA_TENANT_ID
    from ingest.shares import ingest_shares_outstanding
    from tests.platform_values.test_verify_audit import _company

    steward = _user(db, "super_admin")
    sid = _company(db, "STEW", 901)
    ingest_shares_outstanding(
        db, sid, shares=5_000_000, source="10-q-cover", source_ref="https://example.test/s",
        event_date=market_today(), ratified_by=steward, tenant_id=DATA_TENANT_ID,
    )  # fmt: skip
    db.commit()

    def broken(client, cik, *, values_only=True, today=None):
        raise RuntimeError("no extractor in this test")

    rep = au.audit(db, today=market_today(), cache_dir=tmp_path / "empty", extract=broken)
    db.rollback()
    doc = artifact.build(rep, ran_at=datetime.now(timezone.utc), code_sha=None, seconds=0, names={})
    rows = doc["must_see"] + doc["needs_reader"] + doc["unaudited"]
    assert rows and {r["set_by"] for r in rows} == {"steward"}
    assert steward not in json.dumps(doc) and "@" not in json.dumps(doc)


def _stored(out) -> bytes:
    return (out / artifact.FILE_NAME).read_bytes()


def test_a_refusal_a_live_fetch_or_a_crash_keeps_the_last_stored_run(db, tmp_path, monkeypatch):
    cache, out = tmp_path / "edgar_cache", tmp_path / "share_audit"
    _world(db, cache)
    assert _run(cache, out)[0] == 0
    last = _stored(out)

    monkeypatch.setattr(job, "pass_holder", lambda conn: "pid 7 (nightly)")
    rc, lines = _run(cache, out)
    assert rc == 75 and "REFUSED" in lines[-1] and _stored(out) == last
    monkeypatch.undo()

    real = au.audit

    def fetched(*a, **kw):
        rep = real(*a, **kw)
        rep.counts["live_fetches"] = 2
        return rep

    monkeypatch.setattr(job.audit_mod, "audit", fetched)
    rc, lines = _run(cache, out)
    assert rc == job.EXIT_FAILED and "2 live SEC fetches" in lines[-1] and _stored(out) == last

    def crash(*a, **kw):
        raise RuntimeError("the cache disk went away")

    monkeypatch.setattr(job.audit_mod, "audit", crash)
    with pytest.raises(RuntimeError):
        _run(cache, out)
    assert _stored(out) == last and [p.name for p in out.iterdir()] == [artifact.FILE_NAME]


def test_the_read_is_fail_open_and_sees_a_new_run_at_once(tmp_path):
    out = tmp_path / "share_audit"
    assert artifact.read(out).state == artifact.MISSING
    out.mkdir()
    path = out / artifact.FILE_NAME
    for junk in ("", "{not json", "[1, 2]", '{"kind": "other", "version": 1, "counts": {}}',
                 '{"kind": "share-audit", "version": 99, "counts": {}}'):  # fmt: skip
        path.write_text(junk, encoding="utf-8")
        assert artifact.read(out).state == artifact.UNREADABLE, junk
    now = datetime(2026, 12, 14, 12, tzinfo=timezone.utc)
    doc = {"kind": artifact.KIND, "version": artifact.VERSION, "ran_at": "2026-12-14T04:00:00Z",
           "counts": {"audited": 1}, "must_see": [{"ticker": "A"}, "junk"]}  # fmt: skip
    artifact.write(doc, out)
    got = artifact.read(out)
    assert got.state == artifact.OK and got.rows("must_see") == [{"ticker": "A"}]
    assert got.rows("unaudited") == [] and not got.stale(now)
    assert got.stale(now + timedelta(days=3, hours=9))  # older than 3 days
    artifact.write({**doc, "ran_at": "2026-12-15T04:00:00Z", "must_see": []}, out)
    assert artifact.read(out).rows("must_see") == []  # a new run is read at once (mtime and size)


def test_must_see_only_raises_the_buttons_set_by_hand_as_the_steward(db, tmp_path):
    cache = tmp_path / "edgar_cache"
    ids = _world(db, cache)
    steward = _user(db, "super_admin")
    db.commit()
    out: list[str] = []
    rc = cli.run_audit(
        today=None, out=None, cache_dir=cache, apply=True, as_email=steward, must_see_only=True,
        echo=out.append,
    )  # fmt: skip
    assert rc == 0 and "APPLY (MUST SEE only)" in out[-1] and "1 audit findings raised" in out[-1]
    with db.cursor() as cur:
        cur.execute(
            "SELECT f.security_id, u.email FROM value_flag f JOIN app_user u ON u.id = f.user_id"
        )
        rows = [dict(r) for r in cur.fetchall()]
    db.rollback()
    assert rows == [
        {"security_id": ids["GENMAB"], "email": steward}
    ]  # never OLDV1 (quiet), never CLEAN
    with pytest.raises(SystemExit):
        cli.main(["audit", "--must-see-only"])  # it goes with --apply


def test_targets_skip_a_changed_row_and_one_without_an_audit_note():
    sid, fid = UUID(int=1), UUID(int=2)
    note = f"{au.NOTE_PREFIX} [key abc] x: y"
    rows = [
        artifact.OpenRow({"ticker": "A", "note": note}, sid, fid, changed=False, user_flag=True),
        artifact.OpenRow({"ticker": "B", "note": note}, sid, fid, changed=True, user_flag=False),
        artifact.OpenRow(
            {"ticker": "C", "note": "not ours"}, sid, fid, changed=False, user_flag=False
        ),
    ]
    (t,) = artifact.targets(rows)
    assert (t.label, t.security_id, t.fact_id, t.note) == (f"A ({sid})", sid, fid, note)

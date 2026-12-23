"""The data-flag endpoints (split plan S3), end to end over a real DB holding REAL bars and split rows (the
``tests/fixtures/splits/s3`` extracts of prod: MVNC's tape and its needs-review 1-for-100 split, SKYT's tape that
stopped 2026-08-07). Display-only: the endpoints write nothing, and the call card beside them is unchanged.
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

from db.session import DEFAULT_TENANT_ID
from domain import market_time
from domain.trading_days import is_scheduled_day
from pipeline import fundamentals_lag
from repositories import split_repo
from tests.pipeline.test_data_flags import view

ASOF = "2026-10-22"
_CONTENT = set(split_repo.CONTENT_COLUMNS)


def _seed(db) -> tuple[uuid.UUID, dict[str, uuid.UUID]]:
    tid = uuid.uuid4()
    ids: dict[str, uuid.UUID] = {}
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DEFAULT_TENANT_ID, "data flags test", "n"),
        )
        for i, tk in enumerate(("MVNC", "SKYT")):
            v = view(tk, ASOF)
            sid = uuid.uuid4()
            ids[tk] = sid
            cur.execute(
                "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
                (sid, DEFAULT_TENANT_ID, tk, "2024-01-01"),
            )
            cur.execute(
                "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (uuid.uuid4(), DEFAULT_TENANT_ID, tid, i, tk, "—", sid),
            )
            cur.executemany(
                "INSERT INTO fact_price_eod (tenant_id, security_id, d, close, volume, valid_from) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [
                    (DEFAULT_TENANT_ID, sid, b["d"], b["close"], b["volume"], b["d"])
                    for b in v["bars"]
                ],
            )
            for r in v["splits"]:
                split_repo.append_version(
                    db,
                    tenant_id=DEFAULT_TENANT_ID,
                    security_id=sid,
                    key_date=r["key_date"],
                    values={k: r.get(k) for k in _CONTENT if k in r}
                    | {"valid_from": r["polygon_execution_date"] or r["effective_date"]},
                    action="detect",
                    author="system:detect_splits",
                )
    db.commit()
    return tid, ids


def _count(db) -> tuple[int, ...]:
    with db.cursor() as cur:
        out = []
        for t in ("fact_price_eod", "security_split", "calls"):
            cur.execute(f"SELECT count(*) AS n FROM {t}")  # noqa: S608 — literal table names
            out.append(cur.fetchone()["n"])
    return tuple(out)


def test_the_thesis_read_flags_the_real_issues_and_writes_nothing(client, db):
    tid, ids = _seed(db)
    before = _count(db)
    card_before = client.get(f"/theses/{tid}/call", params={"asof": ASOF}).json()
    r = client.get(f"/theses/{tid}/data-flags", params={"asof": ASOF})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["thesis_id"] == str(tid) and body["names"] == 2
    by = {mm["ticker"]: mm for mm in body["members"]}
    mvnc, skyt = by["MVNC"], by["SKYT"]
    assert mvnc["marked"] and [f["kind"] for f in mvnc["flags"]] == ["split_needs_review"]
    review = mvnc["flags"][0]
    assert review["level"] == "in_doubt" and review["since"] == "2026-10-13"
    assert "ret_7d" in review["columns"] and "ret_1d" not in review["columns"]
    assert review["affects"] == ["price", "volume", "insider"] and not review["call_affected"]
    (split,) = mvnc["splits"]
    assert (split["label"], split["status"], split["factor"]) == (
        "1-for-100 reverse split",
        "needs_review",
        100.0,
    )
    assert skyt["marked"] and [f["kind"] for f in skyt["flags"]] == ["price_feed_stopped"]
    stopped = skyt["flags"][0]
    assert stopped["level"] == "known_wrong" and stopped["since"] == "2026-08-07"
    assert stopped["reason"].startswith("Price feed stopped: no price since 2026-08-07")
    assert "mktcap" in stopped["columns"]
    # display-only: nothing written, and the call card beside it is byte-identical
    assert _count(db) == before
    assert client.get(f"/theses/{tid}/call", params={"asof": ASOF}).json() == card_before


def test_the_union_read_lists_flagged_names_with_their_theses(client, db):
    tid, ids = _seed(db)
    r = client.get("/data-flags", params={"asof": ASOF})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["thesis_id"] is None and body["names"] == 2
    assert [mm["ticker"] for mm in body["members"]] == ["MVNC", "SKYT"]
    assert all(
        mm["theses"] == [{"id": str(tid), "name": "data flags test"}] for mm in body["members"]
    )


def test_todays_view_says_secs_data_is_behind_and_marks_a_short_history_quietly(
    client, db, tmp_path, monkeypatch, pinned_today
):
    """Data hygiene (2026-10-24), end to end on TODAY's view: PYPL with its REAL cached filing index and
    companyfacts (``tests/fixtures/edgar/fundamentals_lag``: SEC's data lacks its Q2 10-Q) and a tape that
    starts 120 days back. The flag and the marker both reach no cell: the row is NOT marked; the per-thesis
    read and the union read list the name; nothing is written and the call card is unchanged."""
    fx = Path(__file__).resolve().parents[1] / "fixtures" / "edgar" / "fundamentals_lag"
    for sub in ("submissions", "companyfacts"):
        (tmp_path / sub).mkdir()
        shutil.copy(fx / sub / "CIK0001633917.json", tmp_path / sub / "CIK0001633917.json")
    os.utime(tmp_path / "companyfacts" / "CIK0001633917.json", (1792872246, 1792872246))
    monkeypatch.setattr(fundamentals_lag, "DEFAULT_EDGAR_CACHE", tmp_path)

    tid, sid = uuid.uuid4(), uuid.uuid4()
    first = pinned_today - timedelta(days=120)
    days = [first + timedelta(days=i) for i in range(121)]
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DEFAULT_TENANT_ID, "hygiene test", "n"),
        )
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, "PYPL", "0001633917", "2020-01-01"),
        )
        cur.execute(
            "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (uuid.uuid4(), DEFAULT_TENANT_ID, tid, 0, "PYPL", "—", sid),
        )
        cur.executemany(
            "INSERT INTO fact_price_eod (tenant_id, security_id, d, close, volume, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            # sessions only — no bar on an NYSE closure, as a vendor serves none (F5: the view skips one;
            # 120 days before a late-October today lands on 07-03, the observed Independence Day)
            [(DEFAULT_TENANT_ID, sid, d, 70.0, 1_000_000, d) for d in days if is_scheduled_day(d)],
        )
    db.commit()
    first_bar = min(d for d in days if is_scheduled_day(d))
    before = _count(db)
    card_before = client.get(f"/theses/{tid}/call", params={"asof": str(pinned_today)}).json()

    r = client.get(f"/theses/{tid}/data-flags", params={"asof": str(pinned_today)})
    assert r.status_code == 200, r.text
    (mm,) = r.json()["members"]
    assert not mm["marked"]  # neither reaches a Cockpit number: no row mark, no ticker mark
    (flag,) = mm["flags"]
    assert flag["kind"] == "fundamentals_not_current" and flag["columns"] == []
    assert flag["reason"] == (
        "Fundamentals end at 2026-03-31; the 10-Q filed 2026-07-28 isn't in SEC's data yet."
    )
    (note,) = mm["notes"]
    assert note["kind"] == "short_price_history" and note["since"] == first_bar.isoformat()
    assert note["reason"].startswith(f"Price history starts {first_bar.isoformat()};")

    union = client.get("/data-flags", params={"asof": str(pinned_today)}).json()
    assert [u["ticker"] for u in union["members"]] == ["PYPL"] and not union["members"][0]["marked"]

    # a history view never borrows today's cached copy: the flag is today's only (the marker is not). A history
    # view is an as-of BEFORE the current night (F1: the current night itself is read live, like today)
    before_the_night = market_time.current_night() - timedelta(days=1)
    past = client.get(f"/theses/{tid}/data-flags", params={"asof": str(before_the_night)}).json()
    (pm,) = past["members"]
    assert pm["flags"] == [] and [n["kind"] for n in pm["notes"]] == ["short_price_history"]

    assert _count(db) == before
    assert (
        client.get(f"/theses/{tid}/call", params={"asof": str(pinned_today)}).json() == card_before
    )


@pytest.mark.parametrize(
    "kind, label, listed, says",
    [
        (
            "fundamentals_refresh_failed",
            "fundamentals refresh failed",
            {"fundamentals_failures": {"error": "HTTP 500"}},
            "HTTP 500",
        ),
        (
            "fundamentals_refresh_skipped",
            "fundamentals refresh skipped",
            {"fundamentals_skipped": {"held_by": "another writer holds this company"}},
            "because another job held it",
        ),
    ],
)
def test_todays_view_says_the_fundamentals_refresh_failed_or_was_skipped_and_a_history_view_does_not(
    client, db, cron_runs_dir, pinned_today, kind, label, listed, says
):
    """The refresh failed and refresh skipped flags, end to end: a run artifact whose live pass recorded the
    company's refresh so. Today's view carries it (in doubt, why and that pass's as-of, no cell, so
    the row is not marked); a history view never borrows tonight's record; the read writes nothing.
    """
    tid, sid = uuid.uuid4(), uuid.uuid4()
    days = [pinned_today - timedelta(days=i) for i in range(30)]
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DEFAULT_TENANT_ID, "refresh test", "n"),
        )
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, "RFSH", "2020-01-01"),
        )
        cur.execute(
            "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (uuid.uuid4(), DEFAULT_TENANT_ID, tid, 0, "RFSH", "—", sid),
        )
        cur.executemany(
            "INSERT INTO fact_price_eod (tenant_id, security_id, d, close, volume, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [(DEFAULT_TENANT_ID, sid, d, 10.0, 100_000, d) for d in days if is_scheduled_day(d)],
        )
    db.commit()
    night = pinned_today - timedelta(days=1)
    cron_runs_dir.mkdir(parents=True, exist_ok=True)
    (cron_runs_dir / "20991231T033000Z.json").write_text(
        json.dumps(
            {
                "status": "finished",
                "mode": "live",
                "asof": night.isoformat(),
                "started_at": "2099-12-31T03:30:00+00:00",
                "fundamentals_evaluated": True,
                "fundamentals_failures": [],
                "fundamentals_clean": [],
                **{
                    key: [{"security_id": str(sid), "ticker": "RFSH", "cik": None, **row}]
                    for key, row in listed.items()
                },
            }
        ),
        encoding="utf-8",
    )
    before = _count(db)

    r = client.get(f"/theses/{tid}/data-flags", params={"asof": str(pinned_today)})
    assert r.status_code == 200, r.text
    (mm,) = r.json()["members"]
    flags = [f for f in mm["flags"] if f["kind"] == kind]
    assert len(flags) == 1
    (flag,) = flags
    assert flag["level"] == "in_doubt" and flag["columns"] == []
    assert flag["since"] == night.isoformat() and says in flag["reason"]
    assert flag["label"] == label
    union = client.get("/data-flags", params={"asof": str(pinned_today)}).json()
    assert any(f["kind"] == kind for u in union["members"] for f in u["flags"])

    before_the_night = market_time.current_night() - timedelta(days=1)
    past = client.get(f"/theses/{tid}/data-flags", params={"asof": str(before_the_night)}).json()
    assert not any(f["kind"] == kind for u in past["members"] for f in u["flags"])
    assert _count(db) == before


def test_a_view_before_the_split_and_the_stop_flags_nothing(client, db):
    tid, _ = _seed(db)
    r = client.get(f"/theses/{tid}/data-flags", params={"asof": date(2026, 8, 5).isoformat()})
    assert r.status_code == 200, r.text
    # MVNC's split is not public yet and SKYT still traded: neither name has a flag or a split row
    assert r.json()["members"] == []


def test_todays_view_says_sec_fundamentals_newly_missing_and_a_history_view_does_not(
    client, db, cron_runs_dir, pinned_today
):
    """The ``fundamentals_newly_missing`` flag, end to end: an earlier live pass read the company clean, the
    newest one met a 404. Today's view carries it (in doubt, no cell, the stale-since sentence); a history view
    never borrows tonight's record; the read writes nothing."""
    tid, sid = uuid.uuid4(), uuid.uuid4()
    days = [pinned_today - timedelta(days=i) for i in range(30)]
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DEFAULT_TENANT_ID, "missing test", "n"),
        )
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, "GONE", "2020-01-01"),
        )
        cur.execute(
            "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (uuid.uuid4(), DEFAULT_TENANT_ID, tid, 0, "GONE", "—", sid),
        )
        cur.executemany(
            "INSERT INTO fact_price_eod (tenant_id, security_id, d, close, volume, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [(DEFAULT_TENANT_ID, sid, d, 10.0, 100_000, d) for d in days if is_scheduled_day(d)],
        )
    db.commit()
    night = pinned_today - timedelta(days=1)
    before_night = pinned_today - timedelta(days=2)
    cron_runs_dir.mkdir(parents=True, exist_ok=True)
    for name, started, on, key in (
        ("20991230T033000Z", "2099-12-30T03:30:00+00:00", before_night, "fundamentals_clean"),
        ("20991231T033000Z", "2099-12-31T03:30:00+00:00", night, "fundamentals_absent"),
    ):
        (cron_runs_dir / f"{name}.json").write_text(
            json.dumps(
                {
                    "status": "finished",
                    "mode": "live",
                    "asof": on.isoformat(),
                    "started_at": started,
                    "fundamentals_evaluated": True,
                    "fundamentals_failures": [],
                    key: [str(sid)],
                }
            ),
            encoding="utf-8",
        )
    before = _count(db)

    r = client.get(f"/theses/{tid}/data-flags", params={"asof": str(pinned_today)})
    assert r.status_code == 200, r.text
    (mm,) = r.json()["members"]
    (flag,) = [f for f in mm["flags"] if f["kind"] == "fundamentals_newly_missing"]
    assert flag["level"] == "in_doubt" and flag["columns"] == []
    assert flag["since"] == night.isoformat()
    assert f"may be stale since {before_night.isoformat()}" in flag["reason"]
    assert flag["label"] == "SEC fundamentals newly missing"

    before_the_night = market_time.current_night() - timedelta(days=1)
    past = client.get(f"/theses/{tid}/data-flags", params={"asof": str(before_the_night)}).json()
    assert not any(
        f["kind"] == "fundamentals_newly_missing" for u in past["members"] for f in u["flags"]
    )
    assert _count(db) == before


def test_a_404_on_every_recent_pass_with_stored_fundamentals_is_flagged_and_without_is_not(
    client, db, cron_runs_dir, pinned_today
):
    """Past the artifact walk, stored ``fact_fundamentals`` rows decide: the company had companyfacts, so a 404 on
    every recent pass is newly missing; with no stored rows it is the quiet "no SEC fundamentals" fact, no flag.
    """
    tid = uuid.uuid4()
    kept, never = uuid.uuid4(), uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DEFAULT_TENANT_ID, "stored rows test", "n"),
        )
        for i, (sid, tk) in enumerate(((kept, "KEPT"), (never, "NEVR"))):
            cur.execute(
                "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
                (sid, DEFAULT_TENANT_ID, tk, "2020-01-01"),
            )
            cur.execute(
                "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (uuid.uuid4(), DEFAULT_TENANT_ID, tid, i, tk, "—", sid),
            )
        cur.execute(
            "INSERT INTO fact_fundamentals (tenant_id, security_id, metric_key, period_end, value, basis, "
            "accession, valid_from) VALUES (%s, %s, 'revenue', '2020-09-30', 1000000, 'native', "
            "'0000000000-20-000001', '2020-11-01')",
            (DEFAULT_TENANT_ID, kept),
        )
    db.commit()
    night = pinned_today - timedelta(days=1)
    cron_runs_dir.mkdir(parents=True, exist_ok=True)
    (cron_runs_dir / "20991231T033000Z.json").write_text(
        json.dumps(
            {
                "status": "finished",
                "mode": "live",
                "asof": night.isoformat(),
                "started_at": "2099-12-31T03:30:00+00:00",
                "fundamentals_evaluated": True,
                "fundamentals_absent": [str(kept), str(never)],
            }
        ),
        encoding="utf-8",
    )
    r = client.get(f"/theses/{tid}/data-flags", params={"asof": str(pinned_today)})
    assert r.status_code == 200, r.text
    kinds = {m["ticker"]: [f["kind"] for f in m["flags"]] for m in r.json()["members"]}
    assert "fundamentals_newly_missing" in kinds.get("KEPT", [])
    assert "fundamentals_newly_missing" not in kinds.get("NEVR", [])


def _gone_card(db, cron_runs_dir, pinned_today, *, stored: bool) -> tuple[uuid.UUID, uuid.UUID]:
    """A card with one company that read clean, then 404 on the newest pass (``stored`` = beyond the walk instead:
    a 404 on every listing with a stored fundamentals row)."""
    tid, sid = uuid.uuid4(), uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, %s)",
            (tid, DEFAULT_TENANT_ID, "decided test", "n"),
        )
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, "GONE", "2020-01-01"),
        )
        cur.execute(
            "INSERT INTO basket_member (id, tenant_id, thesis_id, ordinal, ticker, role, security_id) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (uuid.uuid4(), DEFAULT_TENANT_ID, tid, 0, "GONE", "—", sid),
        )
        if stored:
            cur.execute(
                "INSERT INTO fact_fundamentals (tenant_id, security_id, metric_key, period_end, value, basis, "
                "accession, valid_from) VALUES (%s, %s, 'revenue', '2020-09-30', 1000000, 'native', "
                "'0000000000-20-000001', '2020-11-01')",
                (DEFAULT_TENANT_ID, sid),
            )
    db.commit()
    night = pinned_today - timedelta(days=1)
    cron_runs_dir.mkdir(parents=True, exist_ok=True)
    docs = [] if stored else [("20991230T033000Z", night - timedelta(days=1), "fundamentals_clean")]
    docs.append(("20991231T033000Z", night, "fundamentals_absent"))
    for name, on, key in docs:
        (cron_runs_dir / f"{name}.json").write_text(
            json.dumps(
                {
                    "status": "finished",
                    "mode": "live",
                    "asof": on.isoformat(),
                    "started_at": f"{name[:4]}-{name[4:6]}-{name[6:8]}T03:30:00+00:00",
                    "fundamentals_evaluated": True,
                    key: [str(sid)],
                }
            ),
            encoding="utf-8",
        )
    return tid, sid


def _missing_kinds(client, tid, pinned_today) -> list[str]:
    r = client.get(f"/theses/{tid}/data-flags", params={"asof": str(pinned_today)})
    assert r.status_code == 200, r.text
    return [f["kind"] for m in r.json()["members"] for f in m["flags"]]


def test_a_steward_decision_hides_the_flag_and_a_reopen_brings_it_back(
    client, db, cron_runs_dir, pinned_today
):
    from repositories import stale_company_repo

    tid, sid = _gone_card(db, cron_runs_dir, pinned_today, stored=False)
    assert "fundamentals_newly_missing" in _missing_kinds(client, tid, pinned_today)
    row = stale_company_repo.append(
        db, security_id=sid, action="reason", reason="wound_down", decided_by="steward@example.test"
    )
    db.commit()
    assert "fundamentals_newly_missing" not in _missing_kinds(client, tid, pinned_today)
    stale_company_repo.append(
        db, security_id=sid, action="reopen", revokes=row["id"], decided_by="steward@example.test"
    )
    db.commit()
    assert "fundamentals_newly_missing" in _missing_kinds(client, tid, pinned_today)


def test_the_flag_reads_fail_open_never_a_500(client, db, cron_runs_dir, pinned_today, monkeypatch):
    """A failed stored-rows read leaves the unproven company unflagged for the request; a failed decisions read
    keeps the flag (loud beats hidden). Neither fails the route."""
    from pipeline import data_flags as flags_reader
    from repositories import fundamentals_repo, stale_company_repo

    tid, sid = _gone_card(db, cron_runs_dir, pinned_today, stored=True)
    assert "fundamentals_newly_missing" in _missing_kinds(client, tid, pinned_today)

    def _boom(*a, **k):
        raise RuntimeError("synthetic read failure")

    real = fundamentals_repo.with_stored_rows
    monkeypatch.setattr(fundamentals_repo, "with_stored_rows", _boom)
    assert "fundamentals_newly_missing" not in _missing_kinds(client, tid, pinned_today)
    monkeypatch.setattr(fundamentals_repo, "with_stored_rows", real)
    stale_company_repo.append(
        db, security_id=sid, action="reason", reason="delisted", decided_by="steward@example.test"
    )
    db.commit()
    # the decisions read itself raising (the Stale companies card's ``standing`` is also read by the share-count
    # withhold, which has its own rules, so the flag's own read is the one made to fail here)
    monkeypatch.setattr(flags_reader, "permanent_decisions", _boom)
    assert "fundamentals_newly_missing" in _missing_kinds(client, tid, pinned_today)


def test_a_check_that_could_not_be_read_says_so_on_every_read_and_is_never_a_flag(
    client, db, cron_runs_dir, pinned_today, monkeypatch
):
    """The stored-rows read fails, so nobody can say whether the company's fundamentals went missing: the thesis,
    union and single-company reads all list it as unread, never as a flag."""
    from repositories import fundamentals_repo

    def _boom(*a, **k):
        raise RuntimeError("synthetic read failure")

    tid, sid = _gone_card(db, cron_runs_dir, pinned_today, stored=True)
    monkeypatch.setattr(fundamentals_repo, "with_stored_rows", _boom)
    for path in (f"/theses/{tid}/data-flags", "/data-flags"):
        body = client.get(path, params={"asof": str(pinned_today)}).json()
        (got,) = [x for x in body["members"] if x["security_id"] == str(sid)]
        # its own flag (no price on file) stands beside it; the unread check adds no flag
        assert [f["kind"] for f in got["flags"]] == ["price_feed_stopped"]
        assert [u["label"] for u in got["unread"]] == ["Fundamentals checks"]
        assert "could not be read" in got["unread"][0]["reason"]
        assert body["unread"] == []


def test_a_damaged_newest_run_record_is_said_once_for_the_card_on_the_live_view_only(
    client, db, cron_runs_dir, pinned_today
):
    tid, sid = _gone_card(db, cron_runs_dir, pinned_today, stored=False)
    (cron_runs_dir / "20991231T040000Z.json").write_text("{", encoding="utf-8")
    body = client.get(f"/theses/{tid}/data-flags", params={"asof": str(pinned_today)}).json()
    assert [u["kind"] for u in body["unread"]] == ["flag_run_record_unread"]
    assert all(x["unread"] == [] for x in body["members"])
    before = market_time.current_night() - timedelta(days=1)
    past = client.get(f"/theses/{tid}/data-flags", params={"asof": str(before)}).json()
    assert past["unread"] == []

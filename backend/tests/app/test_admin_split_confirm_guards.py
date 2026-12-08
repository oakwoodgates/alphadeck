"""The split confirmation guards on the Admin "Splits" routes (2026-12-08), end to end over a real database:

- fix 5: a PLAIN Confirm whose first-served step contradicts the values is refused (409, nothing written), pointing to
  "Confirm with other values"; with no readable step (a history loaded after the split) it works as before. POM's
  shape (``test_admin_split_list_api._seed_pom``: its 6-K reads 10 -> 1, the tape steps x4.53) is the real case.
- fix 1: a cited-values confirm of a factor near 1 (a stock dividend Massive.com lists as a 1 -> 1.05 "split") is
  never supported by the tape: refused in plain words, recorded when the steward overrides it.
- fix 3: a steward-confirmed split Massive.com stopped listing after the decision carries ``needs_attention``.

The stock-dividend and withdrawal inputs are DIRECT-INPUT CONTRACTS (synthetic closes and pull marks). Each action
counts the table.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta

import pytest

from app.routers import admin_splits
from db.session import DEFAULT_TENANT_ID
from domain.market_time import market_tz
from pipeline import cron_run_log, split_unplaced
from repositories import split_repo, split_vendor_pull_repo
from tests.app.test_admin_split_list_api import (
    BASE,
    POM_SESSION,
    TODAY,
    _confirm_values,
    _find,
    _pom_card,
    _seed_pom,
    _served,
)
from tests.domain.test_split_confirm_guards import AIRI_ROWS

DIV_SESSION = date(2026, 6, 1)
DIV_CITED = "https://example.test/div/8-k"


@pytest.fixture(autouse=True)
def unplaced_home(tmp_path, monkeypatch):
    """The unplaced list's homes in a tmp dir (the panel reads them on each GET)."""
    monkeypatch.setattr(cron_run_log, "_DEFAULT_CRON_RUNS", tmp_path / "cron_runs")
    monkeypatch.setattr(split_unplaced, "UNPLACED_DIR", tmp_path / "split_unplaced")


@pytest.fixture
def pinned(monkeypatch):
    monkeypatch.setattr(admin_splits, "market_today", lambda: TODAY)


def _confirm(client, version_id: str, source: str):
    return client.post(f"{BASE}/{version_id}/confirm", json={"source": source})


def test_poms_plain_confirm_of_the_sec_values_goes_ahead_with_the_tapes_words(client, db, pinned):
    """POM's 6-K reads 10 -> 1 (x10); its first-served price moved x4.36 across the window (1.04 on 10-15 to 4.53
    on 10-26): it clearly stepped, by another ratio (the ADSs' 10/3), so a plain Confirm is no refusal: it goes
    ahead with the warning, and the steward's own values belong in "Confirm with other values"."""
    sid = _seed_pom(db)
    # the rest of the window around 10-21 (three sessions either side), flat, each served on its own night
    # (SYNTHETIC closes beside POM's)
    _bars(db, sid, {date(2026, 10, 15): 1.04, date(2026, 10, 19): 1.04})
    _bars(db, sid, {date(2026, 10, 22): 4.53, date(2026, 10, 23): 4.53, date(2026, 10, 26): 4.53})
    card = _pom_card(client)
    assert [o["source"] for o in card["confirm_options"]] == ["sec"]
    n = split_repo.count_rows(db)
    r = _confirm(client, card["version_id"], "sec")
    assert r.status_code == 200, r.text
    warning = r.json()["tape_warning"]
    assert "stepped, but not by the listed ratio" in warning and "x4.36" in warning
    assert split_repo.count_rows(db) == n + 1


def test_airis_plain_confirm_is_refused_by_its_tape(client, db, pinned):
    """AIRI's real first-served rows (DIRECT INPUT, from a copy of prod data), the split night held: 2.59 on 11-16
    to 2.22 on 11-25 where a 1-for-5 needs x5. Refused, nothing written."""
    rows = [(d, c, _served(served)) for d, (c, served) in AIRI_ROWS.items()]
    listed = date(2026, 11, 20)
    _seed_split(db, "AIRI", [(d, c, 300_000, at) for d, c, at in rows], _massive_only(listed, 5, 1))
    _, card = _find(client.get(BASE).json(), "AIRI", listed.isoformat())
    n = split_repo.count_rows(db)
    r = _confirm(client, card["version_id"], "polygon")
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert (
        "The stored tape contradicts these values" in detail
        and '"Confirm with other values"' in detail
    )
    assert split_repo.count_rows(db) == n


def _bars(db, sid: uuid.UUID, closes: dict) -> None:
    """Stored bars, each first served the evening of its own session."""
    with db.cursor() as cur:
        for d, close in closes.items():
            cur.execute(
                "INSERT INTO fact_price_eod (tenant_id, security_id, d, close, volume, valid_from, recorded_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (DEFAULT_TENANT_ID, sid, d, close, 500_000, d, _served(d)),
            )
    db.commit()


def _seed_split(db, ticker: str, rows, values: dict) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, valid_from) VALUES (%s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, date(2025, 1, 1)),
        )
        for d, close, volume, at in rows:
            cur.execute(
                "INSERT INTO fact_price_eod (tenant_id, security_id, d, close, volume, valid_from, recorded_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (DEFAULT_TENANT_ID, sid, d, close, volume, d, at),
            )
    db.commit()
    split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=sid,
        key_date=values["effective_date"],
        values=values,
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()
    return sid


def _massive_only(d: date, rf, rt, **over) -> dict:
    return {
        "effective_date": d,
        "ratio_from": rf,
        "ratio_to": rt,
        "status": "needs_review",
        "value_source": "polygon",
        "polygon_id": f"E-{d.isoformat()}",
        "polygon_ticker": "X",
        "polygon_execution_date": d,
        "polygon_split_from": rf,
        "polygon_split_to": rt,
        "note": "Massive.com only.",
        "valid_from": d,
        **over,
    }


def test_a_plain_confirm_with_no_readable_step_works_as_before(client, db, pinned):
    """The same x4.53 step, but the history was loaded after the split (the prior bar first served after the
    session): the tape proves nothing either way, so plain Confirm confirms."""
    late = _served(date(2026, 11, 1))
    rows = [
        (date(2026, 10, 20), 1.00, 1_000_000, late),
        (POM_SESSION, 4.53, 300_000, late),
    ]
    _seed_split(db, "LATE", rows, _massive_only(POM_SESSION, 10, 1))
    _, card = _find(client.get(BASE).json(), "LATE", POM_SESSION.isoformat())
    n = split_repo.count_rows(db)
    r = _confirm(client, card["version_id"], "polygon")
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "confirmed" and split_repo.count_rows(db) == n + 1


def _dividend(db) -> dict:
    """Massive.com lists a 1 -> 1.05 "split" (a stock dividend), the first-served tape flat (x1.00)."""
    rows = [
        (date(2026, 5, 29), 10.0, 500_000, _served(date(2026, 5, 29))),
        (DIV_SESSION, 10.0, 480_000, _served(DIV_SESSION)),
    ]
    _seed_split(db, "DIVY", rows, _massive_only(DIV_SESSION, 1, 1.05))
    return rows


def _div_body(**over) -> dict:
    return {
        "ratio_from": "1",
        "ratio_to": "1.05",
        "first_session": DIV_SESSION.isoformat(),
        "cited_url": DIV_CITED,
        **over,
    }


def test_a_stock_dividends_cited_confirm_is_never_supported_by_the_tape(client, db, pinned):
    _dividend(db)
    _, card = _find(client.get(BASE).json(), "DIVY", DIV_SESSION.isoformat())
    n = split_repo.count_rows(db)
    step = client.get(
        f"{BASE}/{card['version_id']}/tape-step",
        params={"first_session": DIV_SESSION.isoformat(), "ratio_from": "1", "ratio_to": "1.05"},
    ).json()
    assert step["within_tolerance"] is False and "cannot be proven by the price" in step["reason"]
    r = _confirm_values(client, card["version_id"], _div_body())
    assert r.status_code == 409, r.text
    assert "second written source" in r.json()["detail"]
    assert split_repo.count_rows(db) == n
    ok = _confirm_values(client, card["version_id"], _div_body(override_tape=True))
    assert ok.status_code == 200, ok.text
    assert ok.json()["tape_override"] is True and split_repo.count_rows(db) == n + 1


def test_a_stock_dividends_plain_confirm_is_not_checked_by_the_tape(client, db, pinned):
    """Near 1 the tape neither proves nor contradicts: plain Confirm works as before (fix 5's scope)."""
    _dividend(db)
    _, card = _find(client.get(BASE).json(), "DIVY", DIV_SESSION.isoformat())
    r = _confirm(client, card["version_id"], "polygon")
    assert r.status_code == 200, r.text


def test_a_steward_confirmed_split_massive_withdrew_after_the_decision_needs_attention(
    client, db, pinned
):
    _seed_pom(db)
    card = _pom_card(client)
    body = {
        "ratio_from": "10",
        "ratio_to": "3",
        "first_session": POM_SESSION.isoformat(),
        "cited_url": "https://example.test/pom",
    }
    c = _confirm_values(client, card["version_id"], body).json()
    assert c["status"] == "confirmed" and c.get("needs_attention") is None
    db.rollback()
    decided = datetime.fromisoformat(c["recorded_at"]).astimezone(market_tz()).date()
    # three complete pulls without it, on and after the decision
    marks = [
        split_vendor_pull_repo.PullMark(
            uuid.UUID(c["security_id"]),
            POM_SESSION,
            "E-POM",
            decided + timedelta(days=i),  # the fetch day
            decided + timedelta(days=i),  # the pass's as-of, the same day
            POM_SESSION,
            False,
        )
        for i in range(3)
    ]
    split_vendor_pull_repo.record(db, tenant_id=DEFAULT_TENANT_ID, marks=marks)
    db.commit()
    bucket, listed = _find(client.get(BASE).json(), "POM", POM_SESSION.isoformat())
    assert bucket == "confirmed"
    (said,) = listed["needs_attention"]
    assert "Massive.com stopped listing it" in said
    # nothing was demoted: the steward's decision stands
    assert listed["status"] == "confirmed" and listed["author"] == split_repo.AUTHOR_OPERATOR


def test_a_plain_confirm_whose_price_stepped_by_another_ratio_confirms_with_a_warning(
    client, db, pinned
):
    """A 1-for-5 whose first-served price stepped x12 (above the band, not staying put): confirmed, and the reply
    carries the words the panel shows. SYNTHETIC closes."""
    session = date(2026, 9, 14)
    rows = [
        (date(2026, 9, 11), 1.0, 1_000_000, _served(date(2026, 9, 11))),
        (session, 12.0, 200_000, _served(session)),
    ]
    sid = _seed_split(db, "STEP", rows, _massive_only(session, 5, 1))
    _bars(db, sid, {date(2026, 9, d): 1.0 for d in (8, 9, 10)})
    _bars(db, sid, {date(2026, 9, d): 12.0 for d in (15, 16, 17)})
    _, card = _find(client.get(BASE).json(), "STEP", session.isoformat())
    n = split_repo.count_rows(db)
    r = _confirm(client, card["version_id"], "polygon")
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["status"] == "confirmed" and split_repo.count_rows(db) == n + 1
    assert (
        "stepped, but not by the listed ratio" in c["tape_warning"] and "x12" in c["tape_warning"]
    )
    # the list read carries no warning: it is the confirm's own reply
    _, listed = _find(client.get(BASE).json(), "STEP", session.isoformat())
    assert listed.get("tape_warning") is None


def test_mdcx_plain_confirm_whose_step_came_a_session_early_confirms_with_the_date_in_words(
    client, db, pinned
):
    """MDCX's 1-for-50 listed 10-12 (first-served closes from a copy of prod data, DIRECT INPUT; the flat sessions
    around them are stand-ins): 10-08 0.102, 10-09 4.60, 10-12 3.58. The x45 step is ONE session early: no
    refusal, the warning names the date."""
    listed = date(2026, 10, 12)
    rows = [
        (date(2026, 10, 8), 0.102, 1_000_000, _served(date(2026, 10, 8))),
        (date(2026, 10, 9), 4.60, 30_000, _served(date(2026, 10, 9))),
        (listed, 3.58, 30_000, _served(listed)),
    ]
    sid = _seed_split(db, "MDCX", rows, _massive_only(listed, 50, 1))
    _bars(db, sid, {date(2026, 10, 6): 0.102, date(2026, 10, 7): 0.102})
    _bars(db, sid, {date(2026, 10, d): 3.58 for d in (13, 14, 15)})
    _, card = _find(client.get(BASE).json(), "MDCX", listed.isoformat())
    r = _confirm(client, card["version_id"], "polygon")
    assert r.status_code == 200, r.text
    assert r.json()["tape_warning"].startswith(
        "The price stepped on 2026-10-09, not the listed 2026-10-12 (1 session(s) before)"
    )

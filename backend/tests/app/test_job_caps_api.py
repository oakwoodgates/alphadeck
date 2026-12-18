"""The global ingest cap at the API (security hardening PR 2, item 5).

A basket write that would start a fast-lane ingest while ``Settings.ingest_jobs_max_running`` ingests run starts
none: its new names go to the onboarding queue (the same fallback as a spent allowance), and no allowance is spent.
Driven through Build Studio's add-manual write, which starts the load through ``start_member_load``. The discovery
cap is tested in ``test_build_studio_fixes.py``.
"""

from __future__ import annotations

import uuid

from db.session import DEFAULT_TENANT_ID
from domain.settings import get_settings
from pipeline import onboarding
from tests.cards import save_card
from workbench import ingest_jobs

DATA = "00000000-0000-0000-0000-000000000001"


def _add_new_name(client, db, ticker: str, name: str):
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, valid_from) "
            "VALUES (%s, %s, %s, %s, '2026-01-01')",
            (sid, DATA, ticker, name),
        )
    db.commit()
    tid = save_card(db, DEFAULT_TENANT_ID, {"name": f"Cap card {ticker}"})
    r = client.post(f"/build/theses/{tid}/candidates/add-manual", json={"security_id": str(sid)})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_write_at_the_ingest_cap_queues_its_names_instead(client, db, monkeypatch):
    from app.routers import workbench as wb

    monkeypatch.setattr(get_settings(), "ingest_jobs_max_running", 1)
    monkeypatch.setattr(
        wb, "_plan_lane", lambda conn, tid, tenant, ids: onboarding.PromotePlan(frozenset(), True)
    )
    # another card's ingest is running (the suite's executor never runs it, so its worker never returns)
    ingest_jobs.start_ingest_job(uuid.uuid4(), {uuid.uuid4()}, lambda ids: {})
    body = _add_new_name(client, db, "CAPT", "Cap Test Inc")
    assert body["ingest"] is None
    assert body["onboarding"]["new_members"] == 1
    assert body["onboarding"]["reason"] == wb.INGEST_AT_CAPACITY


def test_a_write_below_the_ingest_cap_still_kicks(client, db, monkeypatch):
    from app.routers import workbench as wb

    monkeypatch.setattr(get_settings(), "ingest_jobs_max_running", 2)
    monkeypatch.setattr(
        wb, "_plan_lane", lambda conn, tid, tenant, ids: onboarding.PromotePlan(frozenset(), True)
    )
    ingest_jobs.start_ingest_job(uuid.uuid4(), {uuid.uuid4()}, lambda ids: {})
    assert _add_new_name(client, db, "CAPU", "Cap Under Inc")["ingest"] is not None

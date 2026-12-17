from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.routers import scoreboard
from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.enums import Grade
from domain.thesis import BasketMember
from repositories import thesis_repo
from tests.calls.factories import (
    breakdown_event,
    breakout_event,
    insider_event,
    insider_sell_event,
    make_thesis,
)
from tests.scoreboard.helpers import bar, keys_fired, persist_thesis, record_day

# GET /scoreboard — the record served: shape, asof scrubbing, the metrics gate (matured +
# non-censored + clean-ingest only, insufficient_n below MIN_N), the archived filter,
# record-freshness (2a), record-provenance (2d), the maturity horizon (2e), and writes-nothing.

ASOF = "2026-07-15"

# The staleness pins mirror test_admin_api's: 2026-07-17 is a Friday, 07-20 the following Monday
# (the don't-cry-wolf weekend pair; RUN_AT defaults to 22:30).
_FRI = date(2026, 7, 17)


def _pin(monkeypatch, now: datetime) -> None:
    """Pin the scoreboard router's container-local clock seam (the schedule math is pure over it)."""
    monkeypatch.setattr(scoreboard, "_now", lambda: now)


def _seed_record_edge(db, security_id, edge: date):
    """One thesis with a single call-of-record at ``edge`` — so the calls-log MAX(asof) lands there."""
    thesis = persist_thesis(db, security_id)
    conv, conf = keys_fired(security_id, edge, conv_liveness=120, conf_liveness=120)
    record_day(db, thesis, [conv, conf], edge)
    return thesis


def _seed_one_open_censored(db, security_id):
    """The launch shape: the record's first card is already armed (censored), still armed at the
    edge (open), exit_by far out (immature)."""
    thesis = persist_thesis(db, security_id)
    conv, conf = keys_fired(security_id, date(2026, 7, 1), conv_liveness=120, conf_liveness=120)
    record_day(db, thesis, [conv, conf], date(2026, 7, 10))
    bar(db, security_id, date(2026, 7, 10), 100.0)
    bar(db, security_id, date(2026, 7, 14), 104.0)
    return thesis


_CYCLE_CLOSES = [(100.0, 105.0), (100.0, 98.0), (100.0, 110.0), (100.0, 99.0), (100.0, 104.0)]


def _seed_matured_cycles(db, security_id, fires: list[date], closes):
    """One arm->aged-out cycle per fire date on one thesis, a warming row first (so cycle 1 isn't
    censored): each a matured, non-censored episode, entry on the fire date, exit two days on."""
    thesis = persist_thesis(db, security_id)
    warm_day = fires[0] - timedelta(days=3)
    warm = [
        insider_event(security_id=security_id, liveness=3).model_copy(update={"asof": warm_day})
    ]
    record_day(db, thesis, warm, warm_day)
    for fire, (entry, exit_) in zip(fires, closes, strict=True):
        conv, conf = keys_fired(security_id, fire, conv_liveness=3, conf_liveness=3)
        record_day(db, thesis, [conv, conf], fire)  # armed; exit_by = fire+3
        record_day(db, thesis, [conv], fire + timedelta(days=4))  # aged out -> de-arm row
        bar(db, security_id, fire, entry)
        bar(db, security_id, fire + timedelta(days=2), exit_)
    return thesis


def _seed_five_matured_cycles(db, security_id):
    """Five matured, non-censored episodes, weekly from 2026-06-01: under MIN_N (10)."""
    fires = [date(2026, 6, 1) + timedelta(days=7 * i) for i in range(5)]
    return _seed_matured_cycles(db, security_id, fires, _CYCLE_CLOSES)


# ten fires five days apart, 2026-04-29 to 06-13: all before the freeze window
_TEN_FIRES = [date(2026, 4, 29) + timedelta(days=5 * i) for i in range(10)]


def _seed_ten_matured_cycles(db, security_id):
    """Ten matured, non-censored episodes: enough to clear MIN_N (10) for the pooled metrics."""
    return _seed_matured_cycles(db, security_id, _TEN_FIRES, _CYCLE_CLOSES * 2)


def _seed_iwm(db, closes: dict[date, float]) -> None:
    """IWM as the benchmark master row the comparison resolves, with these closes."""
    from securities.benchmarks import seed_benchmarks

    iwm = seed_benchmarks(db, tenant_id=DEFAULT_TENANT_ID)["IWM"]
    for d, c in closes.items():
        bar(db, iwm, d, c)
    db.commit()


def test_scoreboard_shape_counts_and_provenance(client, db, security_id):
    thesis = _seed_one_open_censored(db, security_id)
    # the scorecard shows the full company name beside the ticker (master.names_for) — seed one
    with db.cursor() as cur:
        cur.execute(
            "UPDATE security_master SET name = %s WHERE id = %s", ("DevCo Inc.", security_id)
        )
    db.commit()

    r = client.get("/scoreboard", params={"asof": ASOF})
    assert r.status_code == 200
    body = r.json()

    assert body["asof"] == ASOF
    s = body["summary"]
    assert s["n_theses"] == 1 and s["n_with_record"] == 1
    assert s["n_episodes"] == 1 and s["n_open"] == 1 and s["n_censored"] == 1
    assert s["n_eligible"] == 0  # censored + immature: ledger-only, never a metric input
    assert s["record_began"] == "2026-07-10"
    assert s["min_n"] >= 1 and "NOT A CLAIM" in s["banner"]
    assert {m["name"] for m in s["metrics"]} >= {"arm_timing_forward_return", "false_arm_rate"}
    assert all(m["insufficient_n"] for m in s["metrics"])

    (t,) = body["theses"]
    assert t["thesis_id"] == str(thesis.id) and t["record_error"] is None
    (ep,) = t["episodes"]
    assert ep["status"] == "open" and ep["censored_start"] is True and ep["matured"] is False
    assert ep["arm_date"] == "2026-07-10" and ep["ticker"] == "DEVCO"
    assert ep["company_name"] == "DevCo Inc."  # resolved from the master, beside the ticker
    assert ep["entry_close"] == 100.0 and ep["exit_close"] == 104.0
    assert ep["truncated"] is True  # running to the last bar <= asof
    assert len(ep["triggers_at_arm"]) >= 1  # the WHY rides the row
    assert all("label" in tr and "kind" in tr for tr in ep["triggers_at_arm"])


def test_scoreboard_asof_scrub_is_point_in_time(client, db, security_id):
    _seed_one_open_censored(db, security_id)

    before = client.get("/scoreboard", params={"asof": "2026-07-09"}).json()
    assert before["summary"]["n_with_record"] == 0
    assert before["summary"]["n_episodes"] == 0
    assert before["summary"]["record_began"] is None
    (t,) = before["theses"]
    assert t["first_call_asof"] is None and t["episodes"] == []


def test_metrics_stay_gated_under_min_n(client, db, security_id):
    """Five matured episodes are under the shared cutoff (10): computed and marked, never shown."""
    _seed_five_matured_cycles(db, security_id)

    s = client.get("/scoreboard", params={"asof": ASOF}).json()["summary"]
    assert s["min_n"] == 10 and "gate n<10" in s["banner"]
    by_name = {m["name"]: m for m in s["metrics"]}
    arm = by_name["arm_timing_forward_return"]
    assert arm["n"] == 5 and arm["insufficient_n"] is True
    assert arm["summary"]["median"] is not None  # the server still computes it


def test_metrics_clear_the_gate_at_min_n_matured_episodes(client, db, security_id):
    _seed_ten_matured_cycles(db, security_id)

    s = client.get("/scoreboard", params={"asof": ASOF}).json()["summary"]
    assert s["n_episodes"] == 10 and s["n_matured"] == 10 and s["n_censored"] == 0
    assert s["n_eligible"] == 10 and s["min_n"] == 10
    by_name = {m["name"]: m for m in s["metrics"]}
    arm = by_name["arm_timing_forward_return"]
    assert arm["n"] == 10 and arm["insufficient_n"] is False
    assert arm["summary"]["median"] is not None
    false_arm = by_name["false_arm_rate"]
    assert false_arm["n"] == 10 and false_arm["summary"]["adverse"] == 4.0
    # calibration stays gated: one grade bucket can never establish monotonicity
    assert by_name["grade_confidence_calibration"]["insufficient_n"] is True
    # no IWM tape: every span is counted as having no comparison, never priced from a nearby day
    assert arm["vs_iwm"]["n"] == 0 and arm["vs_iwm"]["no_comparison"] == 10


def test_return_metrics_compare_against_iwm_over_the_same_dates(client, db, security_id):
    """Each return metric carries the Track Record's cell against IWM: the name's return minus IWM's
    between the same entry and exit bar dates. The relative metrics name what they compare instead.
    """
    _seed_ten_matured_cycles(db, security_id)
    # IWM +2% over every window but the last, which has no exit bar: that span has no comparison
    closes = {}
    for fire in _TEN_FIRES[:-1]:
        closes[fire] = 200.0
        closes[fire + timedelta(days=2)] = 204.0
    closes[_TEN_FIRES[-1]] = 200.0
    _seed_iwm(db, closes)

    s = client.get("/scoreboard", params={"asof": ASOF}).json()["summary"]
    by_name = {m["name"]: m for m in s["metrics"]}
    arm = by_name["arm_timing_forward_return"]
    cell = arm["vs_iwm"]
    assert arm["comparison"] == "minus IWM over the same entry and exit dates"
    # names: +5, -2, +10, -1, +4 twice; the tenth (+4%) has no IWM exit bar
    assert cell["n"] == 9 and cell["no_comparison"] == 1
    assert cell["too_small"] is True  # 9 is under MIN_N: the page prints n only
    excess = sorted(r - 0.02 for r in [0.05, -0.02, 0.10, -0.01, 0.04, 0.05, -0.02, 0.10, -0.01])
    assert cell["median"] == pytest.approx(excess[4])
    assert cell["held"] == sum(1 for e in excess if e > 0)
    assert cell["bench_median"] == pytest.approx(0.02)
    assert by_name["false_arm_rate"]["vs_iwm"]["n"] == 9
    calib = by_name["grade_confidence_calibration"]
    assert calib["vs_iwm"] is None and calib["comparison"].startswith("relative:")


def _second_security(db) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, "OTHRCO", "0007654321", "2026-01-01"),
        )
    db.commit()
    return sid


def test_running_and_censored_episodes_never_enter_metrics(client, db, security_id):
    _seed_five_matured_cycles(db, security_id)
    _seed_one_open_censored(db, _second_security(db))

    s = client.get("/scoreboard", params={"asof": ASOF}).json()["summary"]
    assert s["n_episodes"] == 6 and s["n_eligible"] == 5  # the open censored one is ledger-only
    assert {m["name"]: m["n"] for m in s["metrics"]}["arm_timing_forward_return"] == 5


def test_include_archived_param(client, db, security_id):
    thesis = _seed_one_open_censored(db, security_id)
    thesis_repo.set_archived(db, thesis.id, True)
    db.commit()

    body = client.get("/scoreboard", params={"asof": ASOF}).json()
    (t,) = body["theses"]
    assert t["archived"] is True and len(t["episodes"]) == 1  # the record is not erased

    body = client.get("/scoreboard", params={"asof": ASOF, "include_archived": "false"}).json()
    assert body["theses"] == [] and body["summary"]["n_episodes"] == 0


def test_slice_c_fields_ride_the_wire(client, db, security_id):
    """dearm_detail + risk_events serialize: the composed WHY on a dearmed_other close, and the
    deduped member risk tape with resolved ticker + clickable provenance (#6 — the same
    ``_trigger_out`` path the arm triggers ride)."""
    thesis = persist_thesis(db, security_id)
    warm = [
        insider_event(security_id=security_id, liveness=60).model_copy(
            update={"asof": date(2026, 5, 29)}
        )
    ]
    record_day(db, thesis, warm, date(2026, 5, 29))  # warming first: the arm is not censored
    conv, conf = keys_fired(security_id, date(2026, 6, 1), conv_liveness=60, conf_liveness=30)
    sell = insider_sell_event().model_copy(
        update={"security_id": security_id, "asof": date(2026, 6, 1)}
    )
    record_day(db, thesis, [conv, conf, sell], date(2026, 6, 1))  # armed, sell risk riding
    down = breakdown_event(dearm_grade=Grade.CORE, asof=date(2026, 6, 5), security_id=security_id)
    record_day(db, thesis, [conv, conf, sell, down], date(2026, 6, 5))  # the break de-arms

    ep = _one_episode(client)
    assert ep["close_reason"] == "dearmed_other"
    # the de-arm-day card carries BOTH member risks -> the detail joins the first two labels
    assert "sold" in ep["dearm_detail"] and "Structural break" in ep["dearm_detail"]
    assert [r["kind"] for r in ep["risk_events"]] == ["insider_sell", "breakdown"]
    assert all(r["ticker"] == "DEVCO" for r in ep["risk_events"])
    assert ep["risk_events"][0]["event_date"] == "2026-06-01"  # the fact-anchored fire date
    form4 = ep["risk_events"][0]["sources"][0]
    assert form4["source"] == "form4" and form4["url"]  # resolved via the issuer CIK (#6)


def test_transitions_ride_the_wire(client, db, security_id):
    """C3: a mid-run confirmation re-fire at FLIP grade serializes as an entry-grade transition on
    the card that first said it; the arm card is the baseline (no 06-01 rows)."""
    thesis = persist_thesis(db, security_id)
    warm = [
        insider_event(security_id=security_id, liveness=60).model_copy(
            update={"asof": date(2026, 5, 29)}
        )
    ]
    record_day(db, thesis, warm, date(2026, 5, 29))
    conv, conf = keys_fired(security_id, date(2026, 6, 1), conv_liveness=60, conf_liveness=30)
    record_day(db, thesis, [conv, conf], date(2026, 6, 1))  # armed core/core
    conf_flip = breakout_event(grade=Grade.FLIP, liveness=10, security_id=security_id).model_copy(
        update={"asof": date(2026, 6, 3)}
    )
    record_day(db, thesis, [conv, conf_flip], date(2026, 6, 3))

    ep = _one_episode(client)
    eg = next(t for t in ep["transitions"] if t["field"] == "entry_grade")
    assert eg == {
        "asof": "2026-06-03",
        "field": "entry_grade",
        "from_value": "core",
        "to_value": "flip",
    }
    assert all(t["asof"] != "2026-06-01" for t in ep["transitions"])


# --- 2d: record provenance — flagged episodes stay in the ledger, out of the aggregates ---


def _one_episode(client):
    body = client.get("/scoreboard", params={"asof": ASOF}).json()
    (t,) = body["theses"]
    (ep,) = t["episodes"]
    return ep


def test_partial_ingest_arm_is_flagged_on_the_wire(client, db, security_id):
    """A (run stamp): an arm recorded on a PARTIAL ingest (fresh=False) flags, with the note."""
    thesis = persist_thesis(db, security_id)
    conv, conf = keys_fired(security_id, date(2026, 6, 1), conv_liveness=30, conf_liveness=10)
    record_day(db, thesis, [conv, conf], date(2026, 6, 1), ingest_fresh=False, ingest_errors=2)

    ep = _one_episode(client)
    assert ep["arm_ingest_fresh"] is False and ep["ingest_flagged"] is True
    assert ep["ingest_note"] == "partial ingest on the arm-date run (2 names errored)"
    assert ep["freeze_era"] is False and ep["thaw_lag_days"] is None


def test_freeze_window_arm_is_flagged_on_the_wire(client, db, security_id):
    """B1: the existing launch seed arms 2026-07-10 — inside the freeze window. The legacy row's
    stamp stays raw None (never coerced); the window alone flags it."""
    _seed_one_open_censored(db, security_id)

    ep = _one_episode(client)
    assert ep["freeze_era"] is True and ep["ingest_flagged"] is True
    assert "armed inside the 2026-07 EDGAR freeze window" in ep["ingest_note"]
    assert ep["arm_ingest_fresh"] is None


def test_thawed_late_arm_is_flagged_with_the_lag(client, db, security_id):
    """B2: a June (pre-freeze) arm citing a form4 fact DISCLOSED 10 days after its event date reads
    thaw_lag_days=10 and flags, with the note. (accepted NULL here -> COALESCE falls back to recorded_at,
    the #9 progressive-rollout behavior.)"""
    thesis = persist_thesis(db, security_id)
    conv, conf = keys_fired(security_id, date(2026, 6, 1), conv_liveness=30, conf_liveness=10)
    record_day(db, thesis, [conv, conf], date(2026, 6, 1))
    # the arm's cited accession (the factory fixture), disclosed 10d after its event date
    append_fact(
        db,
        "fact_insider_txn",
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "security_id": security_id,
            "accession": "0001234567-26-000123",
            "insider_name": "A Buyer",
            "txn_code": "P",
            "valid_from": date(2026, 5, 25),
            "recorded_at": datetime(2026, 6, 4, 12, 0, tzinfo=timezone.utc),
        },
    )
    db.commit()

    ep = _one_episode(client)
    assert ep["thaw_lag_days"] == 10 and ep["ingest_flagged"] is True
    assert "insider source disclosed 10d after its event date" in ep["ingest_note"]
    assert ep["freeze_era"] is False


def test_promptly_disclosed_arm_not_flagged_despite_late_ingest(client, db, security_id):
    """The MRVL flip end-to-end (LOCKED DECISION 3): a June arm citing a form4 fact ACCEPTED just 2 days
    after its txn but RE-INGESTED months later (2026-08-17) reads thaw_lag_days=2 and is NOT flagged — the
    metrics gate keys on public disclosure (COALESCE(accepted, recorded_at)), not our fetch timing, so the
    demo's false "ingested late -> excluded from metrics" exclusion clears. The row's recorded_at is even
    AFTER the request asof, yet it counts, because its acceptance was knowable well before."""
    thesis = persist_thesis(db, security_id)
    conv, conf = keys_fired(security_id, date(2026, 6, 1), conv_liveness=30, conf_liveness=10)
    record_day(db, thesis, [conv, conf], date(2026, 6, 1))
    append_fact(
        db,
        "fact_insider_txn",
        {
            "tenant_id": DEFAULT_TENANT_ID,
            "security_id": security_id,
            "accession": "0001234567-26-000123",  # the arm's cited accession (the factory fixture)
            "insider_name": "A Buyer",
            "txn_code": "P",
            "valid_from": date(2026, 5, 25),
            "recorded_at": datetime(
                2026, 8, 17, 12, 0, tzinfo=timezone.utc
            ),  # the demo re-ingest, late
            "accepted": datetime(
                2026, 5, 27, 18, 0, tzinfo=timezone.utc
            ),  # public 2d after the txn
        },
    )
    db.commit()

    ep = _one_episode(client)
    assert ep["thaw_lag_days"] == 2 and ep["ingest_flagged"] is False
    assert ep["ingest_note"] is None and ep["freeze_era"] is False


def test_clean_stamped_arm_is_not_flagged(client, db, security_id):
    """A clean June arm carries NO flag and NO note — loudness marks the exception."""
    thesis = persist_thesis(db, security_id)
    conv, conf = keys_fired(security_id, date(2026, 6, 1), conv_liveness=30, conf_liveness=10)
    record_day(db, thesis, [conv, conf], date(2026, 6, 1), ingest_fresh=True, ingest_errors=0)

    ep = _one_episode(client)
    assert ep["arm_ingest_fresh"] is True and ep["ingest_flagged"] is False
    assert ep["ingest_note"] is None
    assert ep["freeze_era"] is False and ep["thaw_lag_days"] is None


def _seed_matured_flagged_cycle(db, security_id):
    """One matured, NON-censored arm cycle recorded on a PARTIAL ingest (fresh=False) — June dates
    (outside the freeze window), so the run stamp alone is what flags it."""
    thesis = persist_thesis(db, security_id, thesis_id=uuid.uuid4())
    warm = [
        insider_event(security_id=security_id, liveness=3).model_copy(
            update={"asof": date(2026, 6, 14)}
        )
    ]
    record_day(db, thesis, warm, date(2026, 6, 14))  # warming first: the arm is not censored
    conv, conf = keys_fired(security_id, date(2026, 6, 15), conv_liveness=3, conf_liveness=3)
    record_day(db, thesis, [conv, conf], date(2026, 6, 15), ingest_fresh=False, ingest_errors=2)
    record_day(db, thesis, [conv], date(2026, 6, 19))  # aged out -> de-arm row
    bar(db, security_id, date(2026, 6, 15), 100.0)
    bar(db, security_id, date(2026, 6, 17), 103.0)
    return thesis


def test_flagged_episode_stays_in_ledger_but_leaves_the_metrics(client, db, security_id):
    """Recall-is-sacred cousin, proved by the COUNT: 5 matured clean + 1 matured flagged -> the
    ledger shows 6, the eligible pool and every pooled metric read 5, and the banner names the
    clean-ingest leg of the eligibility rule."""
    _seed_five_matured_cycles(db, security_id)
    _seed_matured_flagged_cycle(db, _second_security(db))

    s = client.get("/scoreboard", params={"asof": ASOF}).json()["summary"]
    assert s["n_episodes"] == 6 and s["n_matured"] == 6 and s["n_censored"] == 0
    assert s["n_ingest_flagged"] == 1
    assert s["n_eligible"] == 5  # the flagged one is ledger-only
    assert {m["name"]: m["n"] for m in s["metrics"]}["arm_timing_forward_return"] == 5
    assert "clean-ingest" in s["banner"] and "NOT A CLAIM" in s["banner"]


def test_flagged_clean_and_legacy_twins_score_identically(client, db, security_id):
    """The migration-0023 rule, pinned: a clean-stamped, a partial-stamped (flagged), and a
    legacy-NULL arm over IDENTICAL bars produce IDENTICAL Outcome wire fields — provenance
    segments/annotates AFTER scoring, never inside it. Only the flags differ."""
    stamps: dict[str, dict] = {
        "clean": {"ingest_fresh": True, "ingest_errors": 0},
        "flagged": {"ingest_fresh": False, "ingest_errors": 2},
        "legacy": {},
    }
    ids: dict[str, str] = {}
    for name, stamp in stamps.items():
        t = persist_thesis(db, security_id, thesis_id=uuid.uuid4())
        ids[name] = str(t.id)
        conv, conf = keys_fired(security_id, date(2026, 6, 1), conv_liveness=5, conf_liveness=5)
        record_day(db, t, [conv, conf], date(2026, 6, 1), **stamp)
    bar(db, security_id, date(2026, 6, 1), 100.0)
    bar(db, security_id, date(2026, 6, 4), 108.0)

    body = client.get("/scoreboard", params={"asof": ASOF}).json()
    eps = {t["thesis_id"]: t["episodes"][0] for t in body["theses"]}
    clean, flagged, legacy = (eps[ids[k]] for k in ("clean", "flagged", "legacy"))
    for f in (
        "entry_close",
        "exit_close",
        "exit_date",
        "forward_return",
        "arm_until_return",
        "warm_return",
        "peak_return",
        "peak_date",
        "exit_vs_peak_days",
        "truncated",
        "insufficient_prices",
    ):
        assert clean[f] == flagged[f] == legacy[f]
    assert clean["forward_return"] == pytest.approx(0.08)  # a REAL scored number on all three
    # ...and only the provenance differs
    assert flagged["ingest_flagged"] is True and flagged["arm_ingest_fresh"] is False
    assert clean["ingest_flagged"] is False and clean["arm_ingest_fresh"] is True
    assert legacy["ingest_flagged"] is False
    assert legacy["arm_ingest_fresh"] is None  # raw, never coerced


# --- 2e: the maturity horizon — the countdown behind the mute gate ---


def _seed_open_immature(db, security_id, arm: date, liveness: int, *, flagged: bool = False):
    """One open, immature, NON-censored episode: warming the day before, armed on ``arm`` with
    exit_by = arm + liveness. ``flagged`` stamps the arm row as a partial ingest (2d)."""
    thesis = persist_thesis(db, security_id, thesis_id=uuid.uuid4())
    warm = [
        insider_event(security_id=security_id, liveness=liveness + 1).model_copy(
            update={"asof": arm - timedelta(days=1)}
        )
    ]
    record_day(db, thesis, warm, arm - timedelta(days=1))
    conv, conf = keys_fired(security_id, arm, conv_liveness=liveness, conf_liveness=10)
    stamp = {"ingest_fresh": False, "ingest_errors": 1} if flagged else {}
    record_day(db, thesis, [conv, conf], arm, **stamp)
    return thesis


def test_maturity_horizon_countdown_and_projection(client, db, security_id):
    """next_maturity/n_maturing_30d are LEDGER-WIDE (a flagged episode still matures first); the
    n>=MIN_N projection counts only non-censored, non-flagged candidates — a flagged immature
    episode does NOT advance it. Arms 2026-07-01 (pre-freeze); asof 2026-07-15."""
    # exit_by: 07-20, 07-23, 07-26, 07-29, 07-31, 08-03, 08-06, 08-10, 08-20, 08-31
    for liveness in (19, 22, 25, 28, 30, 33, 36, 40, 50, 61):
        _seed_open_immature(db, security_id, date(2026, 7, 1), liveness)
    _seed_open_immature(db, security_id, date(2026, 7, 1), 17, flagged=True)  # exit_by 07-18

    s = client.get("/scoreboard", params={"asof": ASOF}).json()["summary"]
    assert s["next_maturity"] == "2026-07-18"  # the flagged one still matures first
    assert s["n_maturing_30d"] == 9  # <= 08-14: everything but the 08-20 and 08-31 tail
    # eligible = 0, so need = MIN_N = 10: the 10th CLEAN future maturity — the flagged 07-18 is
    # skipped, which pushes the projection out to 08-31 (honest, not optimistic)
    assert s["projected_min_n_date"] == "2026-08-31"
    assert s["n_ingest_flagged"] == 1


def test_maturity_projection_none_when_unreachable(client, db, security_id):
    """One clean immature episode cannot reach n >= MIN_N: the projection is honestly None while
    the countdown itself still renders (next_maturity set)."""
    _seed_open_immature(db, security_id, date(2026, 7, 1), 30)

    s = client.get("/scoreboard", params={"asof": ASOF}).json()["summary"]
    assert s["next_maturity"] == "2026-07-31"
    assert s["n_maturing_30d"] == 1
    assert s["projected_min_n_date"] is None


def test_maturity_horizon_quiet_when_cleared_and_nothing_future(client, db, security_id):
    """need <= 0 (the strip already shows real metrics) and no future exit_by: every horizon field
    is quiet — None/0, never a stale countdown."""
    _seed_ten_matured_cycles(db, security_id)

    s = client.get("/scoreboard", params={"asof": ASOF}).json()["summary"]
    assert s["n_eligible"] == 10  # cleared: need <= 0
    assert s["projected_min_n_date"] is None
    assert s["next_maturity"] is None and s["n_maturing_30d"] == 0


# --- 2a: the record-freshness (staleness) line on the summary ---


def test_scoreboard_staleness_fri_edge_monday_morning_current_monday_night_stale(
    client, db, security_id, monkeypatch
):
    """THE spec case, mirrored on the Scoreboard summary: freshness is measured against the last
    EXPECTED Mon-Fri+RUN_AT run, never raw (today - edge) — a Friday edge Monday 09:00 is CURRENT
    (quiet); the same edge Monday 23:00 (past the 22:30 RUN_AT) is 1 behind (loud)."""
    _seed_record_edge(db, security_id, _FRI)

    _pin(monkeypatch, datetime(2026, 7, 20, 9, 0))  # Monday morning, before RUN_AT
    s = client.get("/scoreboard", params={"asof": "2026-07-20"}).json()["summary"]
    assert s["record_edge"] == "2026-07-17"
    assert s["expected_asof"] == "2026-07-17"  # Monday's run isn't due yet
    assert s["days_behind"] == 0
    assert s["stale"] is False  # don't cry wolf over a weekend
    assert s["today"] == "2026-07-20"

    _pin(monkeypatch, datetime(2026, 7, 20, 23, 0))  # Monday night, past RUN_AT
    s = client.get("/scoreboard", params={"asof": "2026-07-20"}).json()["summary"]
    assert s["expected_asof"] == "2026-07-20"
    assert s["days_behind"] == 1
    assert s["stale"] is True


def test_scoreboard_staleness_never_begun_is_quiet(client, db, security_id, monkeypatch):
    """A thesis with NO call-of-record → the record edge is None: the QUIET never-begun state
    (days_behind None, stale False), never an alarm on a fresh install."""
    persist_thesis(db, security_id)  # a thesis, but no call recorded
    _pin(monkeypatch, datetime(2026, 7, 20, 23, 0))
    s = client.get("/scoreboard", params={"asof": "2026-07-20"}).json()["summary"]
    assert s["record_edge"] is None
    assert s["days_behind"] is None
    assert s["stale"] is False


def test_scoreboard_staleness_is_asof_independent(client, db, security_id, monkeypatch):
    """The staleness answers "is the record current NOW" — it must be IDENTICAL whether the view is
    scrubbed to the past or to today (only the FE suppresses it on a past view, decision #2). Clock
    pinned Monday night → 1 behind, regardless of the request asof; record_edge is the UNCAPPED
    calls-log MAX(asof), not the asof-capped view."""
    _seed_record_edge(db, security_id, _FRI)
    _pin(monkeypatch, datetime(2026, 7, 20, 23, 0))

    today_view = client.get("/scoreboard", params={"asof": "2026-07-20"}).json()["summary"]
    past_view = client.get("/scoreboard", params={"asof": "2026-07-09"}).json()["summary"]
    for key in ("record_edge", "expected_asof", "days_behind", "stale", "today"):
        assert today_view[key] == past_view[key]
    assert today_view["stale"] is True and today_view["days_behind"] == 1
    # and the asof genuinely scrubbed the VIEW (only the freshness fields are shared) — the past view
    # sees no record, proving the freshness edge is not the capped read
    assert past_view["n_with_record"] == 0 and today_view["n_with_record"] == 1


def test_scoreboard_get_writes_nothing(client, db, security_id, monkeypatch):
    _seed_one_open_censored(db, security_id)
    _pin(monkeypatch, datetime(2026, 7, 20, 23, 0))  # a pinned clock so the freshness read runs

    def counts():
        with db.cursor() as cur:
            cur.execute(
                "SELECT (SELECT count(*) FROM calls) AS c,"
                " (SELECT count(*) FROM operator_decision) AS d,"
                " (SELECT count(*) FROM fact_price_eod) AS p,"
                " (SELECT count(*) FROM fact_insider_txn) AS i"  # the 2d thaw-lag read path
            )
            r = cur.fetchone()
            return (r["c"], r["d"], r["p"], r["i"])

    before = counts()
    resp = client.get("/scoreboard", params={"asof": ASOF})
    assert resp.status_code == 200
    # the compute-on-read freshness fields were traversed (record_edge is a pure SELECT) …
    assert "stale" in resp.json()["summary"] and "record_edge" in resp.json()["summary"]
    assert counts() == before  # … and the read wrote NOTHING


def test_reconstructed_nights_ride_the_summary_and_never_the_ledger(client, db, security_id):
    """0042: a backfill-reconstructed row is REPORTED (the summary names its night, capped at asof) and
    never SCORED (it neither opens nor closes an episode). The quiet default is an empty list."""
    thesis = _seed_one_open_censored(db, security_id)  # one censored open episode, armed from 07-10
    s = client.get("/scoreboard", params={"asof": ASOF}).json()["summary"]
    assert s["reconstructed_nights"] == []  # nothing reconstructed anywhere: the quiet default

    conv, conf = keys_fired(security_id, date(2026, 7, 1), conv_liveness=120, conf_liveness=120)
    record_day(db, thesis, [conv], date(2026, 7, 12), reconstructed=True)  # a backfill: "de-armed"
    record_day(db, thesis, [conv, conf], date(2026, 7, 13))  # nightly: still armed

    s = client.get("/scoreboard", params={"asof": ASOF}).json()["summary"]
    assert s["reconstructed_nights"] == ["2026-07-12"]
    assert s["n_episodes"] == 1 and s["n_open"] == 1  # the reconstruction closed nothing
    # scrubbed to before the reconstructed night: the list is asof-capped
    before = client.get("/scoreboard", params={"asof": "2026-07-11"}).json()["summary"]
    assert before["reconstructed_nights"] == []


def test_a_night_with_an_honest_row_beside_a_reconstruction_is_scored_NOT_listed(
    client, db, security_id
):
    """The prod shape (2026-09-09: 8 reconstructed + 17 honest rows across the ledger, 13 episodes
    arming honestly): a night is listed only when the record has NOTHING honest for it, ledger-wide.
    Thesis A's nightly row on 07-12 makes 07-12 a scored night even though thesis B's row that night
    is a reconstruction; 07-11, reconstructed on B alone, is listed."""
    a = _seed_one_open_censored(db, security_id)  # A: an honest armed row on 07-10
    b_sid = _second_security(db)
    b = persist_thesis(db, b_sid, thesis_id=uuid.uuid4())
    conv_a, conf_a = keys_fired(security_id, date(2026, 7, 1), conv_liveness=120, conf_liveness=120)
    conv_b, conf_b = keys_fired(b_sid, date(2026, 7, 1), conv_liveness=120, conf_liveness=120)
    record_day(db, b, [conv_b], date(2026, 7, 11), reconstructed=True)  # B alone, reconstructed
    record_day(
        db, b, [conv_b, conf_b], date(2026, 7, 12), reconstructed=True
    )  # B: reconstructed...
    record_day(db, a, [conv_a, conf_a], date(2026, 7, 12))  # ...beside A's NIGHTLY row: scored

    s = client.get("/scoreboard", params={"asof": ASOF}).json()["summary"]
    assert s["reconstructed_nights"] == ["2026-07-11"]  # the mixed 07-12 is NOT listed
    assert (
        s["n_episodes"] == 1 and s["n_open"] == 1
    )  # A's honest run; B's reconstructions score nothing


# --- F1 / migration 0044: the run identity on the wire -------------------------------------------------


def test_run_identity_rides_the_wire_with_the_composed_note(client, db, security_id):
    """The record can finally say WHICH POLICY and WHICH CODE produced an arm. The raw values ride so the
    drawer's hover can show the full hash (#6 — provenance always shows its work); the composed note is
    the only thing rendered, authored here so the hash is shortened in exactly one place."""
    thesis = persist_thesis(db, security_id)
    conv, conf = keys_fired(security_id, date(2026, 6, 1), conv_liveness=30, conf_liveness=10)
    record_day(
        db,
        thesis,
        [conv, conf],
        date(2026, 6, 1),
        config_hash="a1b2c3d4e5f60718",
        code_sha="9f8e7d6c5b4a3210",
        run_kind="manual",
    )

    ep = _one_episode(client)
    assert ep["arm_config_hash"] == "a1b2c3d4e5f60718"  # FULL value, never truncated on the wire
    assert ep["arm_code_sha"] == "9f8e7d6c5b4a3210"
    assert ep["arm_run_kind"] == "manual"
    assert ep["run_identity_note"] == "policy a1b2c3d4 · manual · code 9f8e7d6c"
    # and it is PURE PROVENANCE: it flags nothing and excludes nothing from the aggregates
    assert ep["ingest_flagged"] is False


def test_a_legacy_row_carries_NULLS_and_NO_note_on_the_wire(client, db, security_id):
    """Every row recorded before 0044 — which is the entire existing record — must serve cleanly as
    all-null rather than as a default, and the drawer then renders no identity line at all."""
    thesis = persist_thesis(db, security_id)
    conv, conf = keys_fired(security_id, date(2026, 6, 1), conv_liveness=30, conf_liveness=10)
    record_day(db, thesis, [conv, conf], date(2026, 6, 1))  # the legacy/manual append shape

    ep = _one_episode(client)
    assert ep["arm_config_hash"] is None
    assert ep["arm_code_sha"] is None
    assert ep["arm_run_kind"] is None
    assert ep["run_identity_note"] is None


# --- helpers for the read-policy tests below --------------------------------------------------


def _ep_of(payload: dict) -> dict:
    (ep,) = [e for t in payload["theses"] for e in t["episodes"]]
    return ep


def _db_counts(db) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS c FROM calls")
        return cur.fetchone()["c"]


# --- L1: the late-night READ POLICY over the wire ---------------------------------------------------------


def test_include_late_is_a_tri_state_reading_and_the_get_writes_nothing(client, db, security_id):
    """Friday 07-10's on-time row arms; a catch-up re-versions the night on MONDAY 07-13 at 09:00 ET — after
    the window closed at Monday's 06:00 EDGAR open — and its card reads warming. Default and
    ``include_late=false`` set the late row aside (the on-time arm wins: the episode opens 07-10);
    ``=true`` scores it exactly as before L1 (the late row wins the dedup: the arm moves to 07-13). The
    night is listed under both readings with its stamps; no read writes."""
    ny = ZoneInfo("America/New_York")
    thesis = persist_thesis(db, security_id)
    conv, conf = keys_fired(security_id, date(2026, 7, 9), conv_liveness=120, conf_liveness=120)
    record_day(db, thesis, [conv], date(2026, 7, 9))  # warming, on time
    record_day(db, thesis, [conv, conf], date(2026, 7, 10))  # armed, on time (22:45 ET)
    late_at = datetime(2026, 7, 13, 9, 0, tzinfo=ny)
    record_day(db, thesis, [conv], date(2026, 7, 10), recorded_at=late_at)  # the late re-version
    record_day(db, thesis, [conv, conf], date(2026, 7, 13))  # armed, on time
    bar(db, security_id, date(2026, 7, 10), 100.0)
    bar(db, security_id, date(2026, 7, 13), 103.0)
    before = _db_counts(db)

    default = client.get("/scoreboard", params={"asof": ASOF}).json()
    explicit = client.get("/scoreboard", params={"asof": ASOF, "include_late": "false"}).json()
    included = client.get("/scoreboard", params={"asof": ASOF, "include_late": "true"}).json()

    for view in (default, explicit):
        assert view["summary"]["late_policy"] == "excluded"
        assert _ep_of(view)["arm_date"] == "2026-07-10"  # the on-time arm wins its night
    assert included["summary"]["late_policy"] == "included"
    assert _ep_of(included)["arm_date"] == "2026-07-13"  # the late row wins the dedup, as before L1

    (night,) = default["summary"]["late_nights"]
    assert (night["thesis_name"], night["asof"], night["n_rows"]) == (thesis.name, "2026-07-10", 1)
    assert datetime.fromisoformat(night["recorded_at"]) == late_at
    assert datetime.fromisoformat(night["edgar_open"]) == datetime(2026, 7, 13, 6, 0, tzinfo=ny)
    assert datetime.fromisoformat(night["earlier_recorded_at"]) == datetime(
        2026, 7, 10, 22, 45, tzinfo=ny
    )
    assert night["reason"] == "recorded after the next EDGAR open"
    assert included["summary"]["late_nights"] == default["summary"]["late_nights"]  # BOTH readings
    assert _db_counts(db) == before  # every read wrote nothing


def test_edition_0s_nights_are_the_callers_workspace_and_the_freshness_edge_stays_platform_wide(
    client, db, security_id, monkeypatch
):
    """V2 W8a: Edition 0 (the record) is the caller's OWN calls log, so its first and last nights are the
    workspace's — another workspace that began earlier (and ran later) moves neither. The freshness edge
    (``summary.record_edge``) still describes the cron, which walks every workspace."""
    _seed_record_edge(db, security_id, _FRI)  # the caller's workspace: one night, Fri 2026-07-17
    other = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, name, kind) VALUES (%s, %s, 'workspace')",
            (other, "another workspace"),
        )
    db.commit()
    theirs = make_thesis(
        id=uuid.uuid4(),
        tenant_id=other,
        basket=[BasketMember(ticker="DEVCO", role="Lead developer", security_id=security_id)],
    )
    thesis_repo.upsert(db, theirs)
    db.commit()
    theirs = thesis_repo.get(db, theirs.id, workspace=other)
    for night in (date(2026, 7, 6), date(2026, 7, 20)):
        conv, conf = keys_fired(security_id, night, conv_liveness=120, conf_liveness=120)
        record_day(db, theirs, [conv, conf], night)

    _pin(monkeypatch, datetime(2026, 7, 21, 9, 0))
    body = client.get("/scoreboard", params={"asof": "2026-07-21"}).json()
    assert body["edition"]["number"] == 0
    assert (body["edition"]["first_night"], body["edition"]["last_night"]) == (
        "2026-07-17",
        "2026-07-17",
    )
    assert body["summary"]["record_edge"] == "2026-07-20"  # the cron's edge: every workspace
    (zero,) = [e for e in client.get("/scoreboard/editions").json()["editions"] if e["number"] == 0]
    assert (zero["first_night"], zero["last_night"]) == ("2026-07-17", "2026-07-17")


def test_scoreboard_and_editions_hit_cache_and_invalidate_on_new_record(
    client, db, security_id, monkeypatch
):
    """Consecutive ``GET /scoreboard`` and ``GET /scoreboard/editions`` requests serve from
    ``app.call_cache.CACHE`` without re-running ``assemble_scoreboard`` / ``list_editions``, and
    invalidate immediately when a new call row is appended."""
    thesis = _seed_one_open_censored(db, security_id)
    _pin(monkeypatch, datetime(2026, 7, 15, 12, 0))

    assemble_calls = 0
    real_assemble = scoreboard.assemble_scoreboard

    def spy_assemble(*args, **kwargs):
        nonlocal assemble_calls
        assemble_calls += 1
        return real_assemble(*args, **kwargs)

    editions_calls = 0
    real_list_editions = scoreboard.editions_repo.list_editions

    def spy_editions(*args, **kwargs):
        nonlocal editions_calls
        editions_calls += 1
        return real_list_editions(*args, **kwargs)

    monkeypatch.setattr(scoreboard, "assemble_scoreboard", spy_assemble)
    monkeypatch.setattr(scoreboard.editions_repo, "list_editions", spy_editions)

    r1 = client.get("/scoreboard", params={"asof": ASOF})
    r2 = client.get("/scoreboard", params={"asof": ASOF})
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.json() == r2.json()
    assert assemble_calls == 1

    e1 = client.get("/scoreboard/editions")
    e2 = client.get("/scoreboard/editions")
    assert e1.status_code == 200 and e2.status_code == 200
    assert e1.json() == e2.json()
    assert editions_calls == 1

    # Appending a new call row advances calls_tok and invalidates both caches
    conv, conf = keys_fired(security_id, date(2026, 7, 15), conv_liveness=120, conf_liveness=120)
    record_day(db, thesis, [conv, conf], date(2026, 7, 15))

    r3 = client.get("/scoreboard", params={"asof": ASOF})
    e3 = client.get("/scoreboard/editions")
    assert r3.status_code == 200 and e3.status_code == 200
    assert assemble_calls == 2
    assert editions_calls == 2

"""Coming Up (``docs/dashboards/coming-up.md``): the pure compute on invented cards (every catalyst in exactly one
place, the merge rule, today and the edges of a range), its agreement with the Catalyst Calendar on the same cards,
and the route over the real reads.

A "now" view (``asofAware: false``): catalysts keep no history, so there is no past-as-of case.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.deps import get_conn
from app.main import app
from app.routers.dashboards import coming_up as router_mod
from dashboards.catalyst_calendar import LatestCall, catalyst_calendar
from dashboards.coming_up import PLACES, ComingUp, coming_up
from db.session import DEFAULT_TENANT_ID
from domain.thesis import Catalyst, Thesis
from repositories import thesis_repo
from tests.workspaces import new_workspace

TODAY = date(2027, 1, 2)  # a Saturday


def days(n: int) -> date:
    return TODAY + timedelta(days=n)


def cat(
    label: str, when: date | None = None, words: str | None = None, kind: str | None = "regulatory"
) -> Catalyst:
    return Catalyst(id=uuid.uuid4(), label=label, kind=kind, when_date=when, when_label=words)


def card(name: str, *catalysts: Catalyst) -> Thesis:
    return Thesis(id=uuid.uuid4(), name=name, narrative="x", catalysts=list(catalysts))


def run(theses, calls=None, today=TODAY) -> ComingUp:
    return coming_up(theses, calls or {}, today=today)


def places(result: ComingUp) -> dict[str, str]:
    return {e.label: e.place for e in result.entries}


# every place, some merged across cards
HARBOR = card(
    "Harbor cranes: the rebuild",
    cat("Port vote", days(12)),
    cat("Dock ruling", days(-3)),
    cat("Crane order", words="Q1 2027"),
    cat("Dredging permit", words="Nov 2026"),
    cat("Tariff note", words="early Oct"),
    cat("Union talks", words="unscheduled"),
    cat("Keel laying", words="about Aug 19, 2027"),
)
KITES = card(
    "Kite makers",
    cat("Port vote", days(12), words="mid-month", kind="political"),
    cat("Crane order", words="first quarter of 2027"),
    cat("Union talks", words="unscheduled"),
    cat("Wind study", words="winter 2027", kind="weather"),
)
EMPTY = card("Lanterns")
ALL = [HARBOR, KITES, EMPTY]


def test_every_catalyst_is_in_exactly_one_entry_and_the_counts_add_up():
    result = run(ALL)
    there = sorted(c.id for t in ALL for c in t.catalysts)
    shown = sorted(o.catalyst_id for e in result.entries for o in e.on_cards)
    assert shown == there
    c = result.counts
    assert c.all == len(there) == sum(getattr(c, p) for p in PLACES)
    assert {p: getattr(c, p) for p in PLACES} == {
        "dated": 2,
        "range": 2,
        "passed": 1,
        "range_passed": 1,
        "unplaced": 3,
        "no_timing": 2,
    }
    for p in PLACES:
        in_place = [o for e in result.entries if e.place == p for o in e.on_cards]
        assert len(in_place) == getattr(c, p), p


def test_it_reads_the_same_catalysts_as_the_catalyst_calendar():
    ours, theirs = run(ALL).counts, catalyst_calendar(ALL, {}, today=TODAY)
    assert ours.all == theirs.catalysts
    assert (ours.dated, ours.passed) == (theirs.upcoming_catalysts, theirs.passed_catalysts)
    assert ours.range + ours.range_passed + ours.unplaced + ours.no_timing == theirs.undated


def test_the_same_day_and_wording_merge_and_each_card_keeps_its_own_words():
    vote = next(e for e in run(ALL).entries if e.label == "Port vote")
    assert [(o.thesis_id, o.kind, o.when_label) for o in vote.on_cards] == [
        (HARBOR.id, "regulatory", None),
        (KITES.id, "political", "mid-month"),
    ]
    # two ways to write one range are one range
    order = next(e for e in run(ALL).entries if e.label == "Crane order")
    assert [o.when_label for o in order.on_cards] == ["Q1 2027", "first quarter of 2027"]


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (cat("Port vote", days(5)), cat("Port vote (reported)", days(5))),
        (cat("Port vote", days(5)), cat("port vote", days(5))),
        (cat("Port vote", days(5)), cat("Port vote", days(6))),
        (cat("Port vote", days(5)), cat("Port vote", days(5), kind="earnings")),
        (cat("Port vote", words="Q1 2027"), cat("Port vote", words="by Q1 2027")),
        (cat("Port vote", words="Q4"), cat("Port vote", words="early Oct")),
    ],
)
def test_anything_less_than_identical_stays_apart(a, b):
    result = run([card("Kites", a), card("Lanterns", b)])
    assert len(result.entries) == 2
    assert result.counts.all == 2


def test_today_is_upcoming_and_a_range_passes_the_day_after_its_last_day():
    t = card(
        "Kites",
        cat("today", TODAY),
        cat("yesterday", days(-1)),
        cat("ends today", words="by Jan 2, 2027"),
        cat("ended yesterday", words="by Jan 1, 2027"),
        cat("began long ago", words="no earlier than March 2026"),
    )
    assert places(run([t])) == {
        "today": "dated",
        "yesterday": "passed",
        "ends today": "range",
        "ended yesterday": "range_passed",
        # with no last day there is nothing to pass
        "began long ago": "range",
    }


def test_a_date_on_the_card_wins_over_its_words():
    (e,) = run([card("Kites", cat("vote", days(40), words="Q4 2029"))]).entries
    assert (e.place, e.on, e.start, e.end) == ("dated", days(40), None, None)
    assert e.on_cards[0].when_label == "Q4 2029"


def test_an_unplaced_entry_says_why():
    entries = run(ALL).entries
    why = {e.label: e.unplaced_reason for e in entries if e.place == "unplaced"}
    assert why == {"Tariff note": "no_year", "Keel laying": "one_day", "Wind study": "not_read"}
    assert all(e.unplaced_reason is None for e in entries if e.place != "unplaced")


def test_cards_carry_their_latest_call_as_recorded_and_no_call_reads_as_none():
    call = LatestCall(state="warming", arm_until=days(3), exit_by=days(-1))
    result = run(ALL, {HARBOR.id: call, uuid.uuid4(): call})
    seen = [
        (c.short_name, c.state, c.entry_window_end, c.exit_by, c.catalysts) for c in result.cards
    ]
    assert seen == [
        ("Harbor cranes", "warming", days(3), days(-1), 7),
        ("Kite makers", None, None, None, 4),
        ("Lanterns", None, None, None, 0),
    ]
    assert (result.live_cards, result.cards_without_calls, result.cards_without_catalysts) == (
        3,
        2,
        1,
    )


def test_an_empty_workspace():
    result = run([])
    assert (result.live_cards, result.counts.all, result.cards, result.entries) == (0, 0, (), ())


# ---------------------------------------------------------------------------------------------------------
# the route over the real reads (needs the tests' Postgres)
# ---------------------------------------------------------------------------------------------------------


def _insert_call(db, tid: UUID, asof: date, state: str, card_json: str) -> None:
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO calls (tenant_id, thesis_id, asof, state, verdict, card) "
            "VALUES (%s, %s, %s, %s, 'watching', %s::jsonb)",
            (DEFAULT_TENANT_ID, tid, asof, state, card_json),
        )


def test_the_route_reads_this_workspaces_live_cards_and_their_latest_calls(db, monkeypatch):
    other = new_workspace(db)
    live = card("Live", cat("vote", days(5)), cat("order", words="Q1 2027"), cat("talks"))
    parked = card("Parked", cat("parked vote", days(5)))
    foreign = card("Foreign", cat("foreign vote", days(5)))
    for t, tenant in ((live, DEFAULT_TENANT_ID), (parked, DEFAULT_TENANT_ID), (foreign, other)):
        thesis_repo.upsert(db, t.model_copy(update={"tenant_id": tenant}))
        thesis_repo.set_catalysts(db, t.id, t.catalysts, tenant_id=tenant)
    thesis_repo.set_archived(db, parked.id, True)
    _insert_call(db, live.id, date(2026, 12, 30), "warming", '{"exit_by": "2027-02-01"}')
    _insert_call(db, live.id, date(2026, 12, 31), "armed", '{"arm_until": "2027-01-08"}')
    db.commit()

    monkeypatch.setattr(router_mod, "market_today", lambda: TODAY)
    app.dependency_overrides[get_conn] = lambda: db
    try:
        r = TestClient(app).get("/dashboards/coming-up")
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 200
    body = r.json()
    (c,) = body["cards"]
    assert (c["name"], c["state"], c["entry_window_end"], c["exit_by"]) == (
        "Live",
        "armed",
        "2027-01-08",
        None,
    )
    assert body["today"] == "2027-01-02"
    assert [(e["label"], e["place"], e["on"], e["start"], e["end"]) for e in body["entries"]] == [
        ("vote", "dated", "2027-01-07", None, None),
        ("order", "range", None, "2027-01-01", "2027-03-31"),
        ("talks", "no_timing", None, None, None),
    ]
    assert body["counts"] == {
        "all": 3,
        "dated": 1,
        "range": 1,
        "passed": 0,
        "range_passed": 0,
        "unplaced": 0,
        "no_timing": 1,
    }

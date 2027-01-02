"""The Front Page's rules (``docs/dashboards/front-page.md``) on hand-built cards: no line of What Changed is lost,
the night's counts add up, each tier and the order, the lead, why a name left, the figures each detector keeps, and
what a split or a bad price does to a chart and a percentage. The route and the reads: ``test_front_page_route.py``.
"""

from __future__ import annotations

import random
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

import pytest

from dashboards.baskets import FlagMark, PriceFlagRead
from dashboards.front_page import TIERS, FrontPage, FrontPageInputs, LoggedCard, front_page
from dashboards.front_page.figures import Figures, figures_of, insider_buy
from dashboards.front_page.names import display_name
from dashboards.front_page.prices import (
    CHART_CLOSES,
    Gap,
    RecordedLevel,
    Tape,
    chart,
    chart_level,
    day_move,
    since_move,
)
from dashboards.series import Series
from dashboards.what_changed import what_changed
from domain.call import KeyState
from domain.enums import Kind, State
from domain.signal import Provenance
from domain.splits import STATUS_CONFIRMED, ListedSplit
from signals import corporate_risk, insider_conviction
from tests.dashboards.front_page_cards import (
    ORIGIN,
    PREV,
    SESSIONS,
    T,
    breakdown,
    breakout,
    card,
    inputs,
    price,
    ref,
    run_rows,
    sid,
    stake,
    tape,
    tid,
    withheld,
)

A, B, C, D = sid(0), sid(1), sid(2), sid(3)
ONE, TWO, THREE = tid(1), tid(2), tid(3)


def company(page: FrontPage, s):
    return next(c for c in page.companies if c.security_id == s)


def on_card(page: FrontPage, s, t):
    return next(k for k in company(page, s).cards if k.thesis_id == t)


# ---------------------------------------------------------------------------------------------------------
# no line is lost, and the counts add up
# ---------------------------------------------------------------------------------------------------------


def what_changed_lines(inp: FrontPageInputs) -> Counter:
    got = what_changed(
        inp.names,
        inp.now,
        inp.baseline,
        inp.tickers,
        ciks=inp.ciks,
        latest=inp.latest,
        baseline_on=inp.baseline_on,
        origin=inp.origin,
    )
    return Counter(
        (
            i.change,
            i.thesis_id,
            i.security_id,
            i.ticker,
            i.from_state,
            i.to_state,
            i.label,
            i.signal_kind,
            i.on,
            i.previous_on,
            i.days,
            i.source,
            i.reconstructed,
        )
        for i in got.items
    )


def page_lines(page: FrontPage) -> Counter:
    """What Changed's lines, rebuilt from the page's payload alone."""
    out: Counter = Counter()
    rebuilt = {c.thesis_id: c.reconstructed for c in page.cards}

    def add(change, t, s=None, ticker=None, was=None, to=None, label=None, kind=None, **kw):
        on, previous, days = kw.get("on"), kw.get("previous_on"), kw.get("days")
        source = kw.get("source")
        out[
            (change, t, s, ticker, was, to, label, kind, on, previous, days, source, rebuilt[t])
        ] += 1

    for c in page.cards:
        if c.new:
            add("new_card", c.thesis_id, to=c.state)
        if c.state_before is not None and c.state_before != c.state:
            add("state", c.thesis_id, was=c.state_before, to=c.state)
        for k in c.keys:
            add("key_on" if k.turned else "key_off", c.thesis_id, label=k.label)
        if c.entry_window is not None:
            add("entry_window", c.thesis_id, on=c.entry_window.on, days=c.entry_window.days)
        if c.exit_by is not None:
            add("exit_by", c.thesis_id, on=c.exit_by.on)
    for co in page.companies:
        for k in co.cards:
            for change in k.changes:
                add(change, k.thesis_id, co.security_id, co.ticker)
        for e in co.events:
            for t in e.thesis_ids:
                add(
                    e.change,
                    t,
                    co.security_id,
                    co.ticker,
                    label=e.label,
                    kind=e.kind,
                    on=e.on,
                    previous_on=e.previous_on,
                    source=e.sources[0] if e.sources else None,
                )
    return out


def check_sums(page: FrontPage) -> None:
    n = page.counts
    assert n.armed_before + n.entered - n.left == n.armed
    assert n.newly_armed - n.newly_armed_already + n.entered_on_new_cards == n.entered
    assert n.left_armed - n.left_still_armed == n.left
    assert sum(n.tiers.values()) == len(page.companies)


def random_night(rng: random.Random) -> FrontPageInputs:
    names = [sid(i) for i in range(25)]

    def some_card(t, asof):
        fired, risks = [], []
        for s in rng.sample(names, 9):
            on = rng.choice([T, PREV, PREV - timedelta(days=1)])
            pick = rng.randrange(5)
            if pick == 0:
                fired += [breakout(s, on), breakout(s, on)]  # a re-listed identity is one line
            elif pick == 1:
                fired.append(stake(s, on))
            elif pick == 2:
                risks.append(breakdown(s, on))
            elif pick == 3:
                fired.append(ref(Kind.THEME_CONVICTION, s, "Theme conviction", None))
            else:
                fired.append(breakout(s, on, close=rng.choice([10.0, 11.0])))
        return card(
            t,
            rng.choice(list(State)),
            asof=asof,
            armed=rng.sample(names, rng.randrange(5)),
            watch=rng.sample(names, 3),
            fired=fired,
            risks=risks,
            conviction=KeyState(turned=rng.random() < 0.5, label="Conviction"),
            arm_until=rng.choice([None, ORIGIN, ORIGIN + timedelta(days=9)]),
            exit_by=rng.choice([None, T]),
        )

    ids = [tid(i) for i in range(12)]
    now = {t: some_card(t, T) for t in ids[:11]}
    base = {t: some_card(t, PREV) for t in ids[1:]}
    now[ids[3]] = None  # would not load on the night
    base[ids[4]] = None  # would not load on the baseline night
    tickers = {s: None if s.int % 7 == 0 else f"T{s.int:03d}" for s in names}
    return inputs(now, base, tickers=tickers)


@pytest.mark.parametrize("seed", range(12))
def test_every_line_of_what_changed_is_on_the_page_once(seed):
    inp = random_night(random.Random(seed))
    page = front_page(inp)
    assert page.lines == sum(what_changed_lines(inp).values()) > 50
    assert page_lines(page) == what_changed_lines(inp)
    check_sums(page)


def test_the_counts_add_up_over_two_cards_an_unreadable_card_and_a_new_one():
    """A arms on two cards at once; B arms where it was armed already; C arrives on a new card; D leaves one card
    and stays armed on another; the card that would not load is in neither side of the sum."""
    four, five = tid(4), tid(5)
    page = front_page(
        inputs(
            {
                ONE: card(ONE, State.ARMED, armed=[A, B]),
                TWO: card(TWO, State.ARMED, armed=[A, B, D]),
                THREE: card(THREE, State.ARMED, armed=[C]),
                four: None,
                five: card(five),
            },
            {
                ONE: card(ONE, asof=PREV, armed=[]),
                TWO: card(TWO, State.ARMED, asof=PREV, armed=[B, D]),
                four: card(four, State.ARMED, asof=PREV, armed=[sid(8), sid(9)]),
                five: card(five, State.ARMED, asof=PREV, armed=[D]),
            },
        )
    )
    n = page.counts
    assert (n.armed_before, n.entered, n.left, n.armed) == (2, 2, 0, 4)
    assert (n.newly_armed, n.newly_armed_already, n.entered_on_new_cards) == (2, 1, 1)
    assert (n.left_armed, n.left_still_armed) == (1, 1)
    assert (n.cards_into_armed, n.cards_out_of_armed) == (1, 1)
    check_sums(page)
    assert [c.thesis_id for c in page.unreadable] == [four]
    assert company(page, D).also_armed_on == (TWO,)
    assert len(company(page, A).cards) == 2  # one story over its two cards


def test_an_empty_record_is_a_page_with_no_story():
    page = front_page(
        FrontPageInputs(
            names={ONE: "Card 01"},
            now={},
            baseline={},
            latest=None,
            baseline_on=None,
            asof=T,
            origin=T,
        )
    )
    assert (page.lead, page.companies, page.cards, page.nights, page.lines) == (None, (), (), (), 0)
    assert [c.thesis_id for c in page.unrecorded] == [ONE]
    assert page.counts.armed == 0 and page.counts.armed_before is None


def test_a_name_that_armed_on_no_new_signal_says_what_it_is_armed_on_and_what_lifted():
    """Its breakout fired two weeks ago and was on the earlier card too; the fall that stood on it then is gone."""
    old = breakout(A, SESSIONS[-10])
    fall = breakdown(A, PREV)
    got = one_name({"armed": [A], "fired": [old]}, {"fired": [old], "risks": [fall]})
    assert (got.tier, got.events) == ("newly_armed", ())
    (k,) = got.cards
    assert [(x.kind, x.on, x.label) for x in k.earlier] == [
        (Kind.TECHNICAL_BREAKOUT, SESSIONS[-10], old.label)
    ]
    assert [(x.kind, x.figures.level) for x in k.lifted] == [(Kind.BREAKDOWN, 9.5)]


def test_a_signal_of_the_night_is_not_told_as_an_earlier_one():
    new = one_name({"armed": [A], "fired": [breakout(A)]}, {})
    assert (new.cards[0].earlier, new.cards[0].lifted) == ((), ())
    redated = one_name({"armed": [A], "fired": [breakout(A)]}, {"fired": [breakout(A, PREV)]})
    assert redated.cards[0].earlier == ()
    # the two nights hold neither: nothing is claimed
    bare = one_name({"armed": [A]}, {}).cards[0]
    assert (bare.earlier, bare.lifted) == ((), ())


def test_a_risk_that_only_took_a_new_date_has_not_lifted():
    old = breakout(A, SESSIONS[-10])
    got = one_name(
        {"armed": [A], "fired": [old], "risks": [breakdown(A)]},
        {"fired": [old], "risks": [breakdown(A, PREV)]},
    )
    assert got.cards[0].lifted == ()


def test_a_standing_risk_keeps_its_figures_and_a_fall_leads():
    """A card stored before withheld names were kept: every risk on the name is stated, with its own numbers."""
    sale = ref(Kind.INSIDER_SELL, A, "2 insiders sold", T, price(total_usd=2_400_000.0))
    got = left(card(ONE, risks=[sale, breakdown(A)]))
    assert got.code == "risk_stands"
    assert [(r.kind, r.figures.level, r.figures.usd) for r in got.reasons] == [
        (Kind.BREAKDOWN, 9.5, None),
        (Kind.INSIDER_SELL, None, 2_400_000.0),
    ]


def test_a_severe_8k_is_named_from_the_reason_the_real_detector_wrote():
    """Runs the detector on two live items: the withheld reason carries its sentence word for word, and the item it
    leads with is the one the page names."""

    def filing(item: str, on: date, accession: str) -> dict:
        return {
            "items": [item],
            "form": "8-K",
            "accession": accession,
            "valid_from": on,
            "filed": on,
            "source_ref": "https://www.sec.gov/Archives/edgar/data/1/index.htm",
        }

    facts = [
        filing("3.02", T, "0000000000-26-000002"),
        filing("4.02", PREV, "0000000000-26-000001"),
    ]
    event = corporate_risk.score(facts, A, T)
    assert event is not None and "; also live: " in event.label
    risk = ref(event.kind, A, event.label, event.asof, *event.provenance)
    got = left(card(ONE, risks=[risk], risk_withheld_members=[withheld(A, risk, "blocked")]))
    (reason,) = got.reasons
    assert (got.code, reason.effect, reason.label) == ("blocked", "blocked", event.label)
    assert reason.figures.item == "4.02"
    assert reason.figures.item_words == "non-reliance on prior financials (restatement)"


def test_a_span_longer_than_the_record_compares_nothing():
    """The night to compare with is before the record: every card is new, and no count stands before it."""
    page = front_page(
        inputs({ONE: card(ONE, State.ARMED, armed=[A])}, {}, baseline_on=date(2026, 10, 21))
    )
    assert (page.baseline, page.counts.armed_before, page.counts.armed) == (
        date(2026, 10, 21),
        None,
        1,
    )


def test_the_first_recorded_night_compares_with_nothing():
    page = front_page(inputs({ONE: card(ONE, State.ARMED, armed=[A])}, {}, baseline_on=None))
    assert page.cards[0].new and page.cards[0].state_before is None
    assert (page.counts.armed, page.counts.armed_before, page.lead) == (1, None, None)


# ---------------------------------------------------------------------------------------------------------
# the tiers and the order
# ---------------------------------------------------------------------------------------------------------


def one_name(now: dict, base: dict):
    """A's story on one card, from its card fields on the two nights."""
    page = front_page(inputs({ONE: card(ONE, **now)}, {ONE: card(ONE, asof=PREV, **base)}))
    return company(page, A)


@pytest.mark.parametrize(
    "now,base,tier",
    [
        ({"armed": [A], "fired": [breakout(A)]}, {}, "newly_armed"),
        ({}, {"armed": [A]}, "left_armed"),
        ({"fired": [stake(A)]}, {}, "news"),
        ({"fired": [breakout(A)]}, {}, "broke_out"),
        ({"risks": [breakdown(A)]}, {}, "fell_back"),
        ({"watch": [A]}, {}, "other_new"),
        ({"fired": [ref(Kind.THEME_CONVICTION, A, "Theme", None)]}, {}, "other_new"),
        ({"risks": [breakdown(A)]}, {"risks": [breakdown(A, PREV)]}, "still_below"),
        ({"fired": [breakout(A)]}, {"fired": [breakout(A, PREV)]}, "still_firing"),
        ({}, {"fired": [breakout(A, PREV)]}, "stopped"),
    ],
)
def test_each_change_has_its_tier(now, base, tier):
    assert one_name(now, base).tier == tier


def test_a_company_in_two_tiers_sits_in_the_first_and_keeps_every_event():
    got = one_name({"fired": [stake(A)], "risks": [breakdown(A)]}, {"fired": [breakout(A, PREV)]})
    assert got.tier == "news"
    assert {e.change for e in got.events} == {"trigger_new", "risk_new", "trigger_gone"}


def test_one_signal_on_two_cards_is_one_event_with_both_cards():
    now = {t: card(t, fired=[breakout(A)]) for t in (ONE, TWO)}
    page = front_page(inputs(now, {t: card(t, asof=PREV) for t in (ONE, TWO)}))
    (event,) = company(page, A).events
    assert event.thesis_ids == (ONE, TWO)


def test_stories_go_by_cards_then_by_the_size_of_the_days_move_and_small_print_by_ticker():
    armed = {ONE: [A, B, C, D], TWO: [D]}
    small = [sid(6), sid(5)]
    now = {
        t: card(t, State.ARMED, armed=ids, fired=[breakout(s) for s in small])
        for t, ids in armed.items()
    }
    tapes = {A: tape([10, 10.2]), B: tape([10, 9]), D: tape([10, 10.1])}  # C has no price
    page = front_page(inputs(now, {t: card(t, asof=PREV) for t in armed}, tapes=tapes))
    assert [c.security_id for c in page.companies] == [D, B, A, C, *sorted(small, key=str)]
    assert company(page, C).move.gap == Gap("no_price")  # no price, and the story is still here
    assert list(page.counts.tiers) == list(TIERS)


# ---------------------------------------------------------------------------------------------------------
# the lead
# ---------------------------------------------------------------------------------------------------------


def test_the_lead_is_the_bigger_change_on_the_card_with_the_most_of_it():
    now = {
        ONE: card(ONE, State.ARMED, armed=[A], fired=[breakout(A)]),
        TWO: card(TWO, State.ARMED, armed=[B, C], fired=[breakout(B), breakout(C, PREV)]),
        THREE: card(THREE),
    }
    base = {ONE: card(ONE, asof=PREV), TWO: card(TWO, asof=PREV)}
    base[THREE] = card(THREE, State.ARMED, asof=PREV, armed=[D])
    lead = front_page(inputs(now, base)).lead
    assert (lead.kind, lead.thesis_id, set(lead.company_ids)) == ("newly_armed", TWO, {B, C})
    assert lead.broke_out == 1  # C armed on a breakout of the night before
    assert lead.why == {}


def test_a_night_of_leavers_leads_with_them_and_counts_why():
    gone = {A: breakdown(A), B: breakdown(B)}
    now = card(
        ONE, risks=gone.values(), risk_withheld_members=[withheld(s, r) for s, r in gone.items()]
    )
    base = card(ONE, State.ARMED, asof=PREV, armed=[A, B, C], fired=[breakout(C, PREV)])
    lead = front_page(inputs({ONE: now}, {ONE: base})).lead
    assert (lead.kind, lead.thesis_id) == ("left_armed", ONE)
    assert lead.why == {"below_level": 2, "stopped": 1}


def test_a_tie_goes_to_newly_armed_and_one_name_a_card_leads_with_the_top_company():
    now = {ONE: card(ONE, State.ARMED, armed=[A]), TWO: card(TWO)}
    base = {ONE: card(ONE, asof=PREV), TWO: card(TWO, State.ARMED, asof=PREV, armed=[B])}
    lead = front_page(inputs(now, base)).lead
    assert (lead.kind, lead.thesis_id, lead.company_ids) == ("newly_armed", None, (A,))


def test_two_cards_with_as_many_names_tie_by_name():
    now = {t: card(t, State.ARMED, armed=ids) for t, ids in ((ONE, [A, B]), (TWO, [C, D]))}
    base = {t: card(t, asof=PREV) for t in now}
    page = front_page(inputs(now, base, names={ONE: "Zinc", TWO: "anvil"}))
    assert page.lead.thesis_id == TWO


# ---------------------------------------------------------------------------------------------------------
# why a name left
# ---------------------------------------------------------------------------------------------------------


def left(now, base=None, **kw):
    base = base or card(ONE, State.ARMED, asof=PREV, armed=[A], fired=[breakout(A, PREV)])
    return on_card(front_page(inputs({ONE: now}, {ONE: base}, **kw)), A, ONE).left


def test_a_close_below_its_level_and_a_severe_risk_are_told_apart():
    risk = breakdown(A)
    fell = left(card(ONE, risks=[risk], risk_withheld_members=[withheld(A, risk)]))
    assert fell.code == "below_level"
    assert (fell.reasons[0].figures.close, fell.reasons[0].figures.level) == (9.0, 9.5)
    blocked = left(card(ONE, risks=[risk], risk_withheld_members=[withheld(A, risk, "blocked")]))
    assert blocked.code == "blocked"


def logged(now, recorded_from, base=None, **kw):
    """A's leaving, ``now`` recorded from a roster whose voting names are ``recorded_from``."""
    base = base or card(ONE, State.ARMED, asof=PREV, armed=[A], fired=[breakout(A, PREV)])
    runs = {ONE: run_rows(ONE, {SESSIONS[-3]: set(), PREV: {A}, T: set()})}
    log = {(ONE, PREV): LoggedCard(base), (ONE, T): LoggedCard(now, recorded_from)}
    return left(now, base, runs=runs, log=log, **kw)


def test_a_name_off_the_roster_its_row_was_recorded_from_is_not_blamed_on_a_signal():
    gone = card(ONE, risk_withheld_members=[])
    assert logged(gone, frozenset({B})).code == "off_card"
    # with no roster snapshot by then the roster says nothing
    assert logged(gone, None).code == "stopped"


def test_a_signal_that_stopped_before_the_user_took_the_name_off_is_the_reason():
    """The signal stops on the night; the name leaves the roster before the next one. Both are said, apart."""
    gone = card(ONE, risk_withheld_members=[])
    got = logged(gone, frozenset({A, B}), voting={ONE: frozenset({B})})
    assert (got.code, got.off_since) == ("stopped", True)
    kept = logged(gone, frozenset({A, B}), voting={ONE: frozenset({A, B})})
    assert (kept.code, kept.off_since) == ("stopped", False)


def test_a_name_taken_off_the_card_keeps_the_other_facts_on_record_without_blame():
    base = card(ONE, State.ARMED, asof=PREV, armed=[A], fired=[breakout(A, PREV)])
    base.armed_members[0].arm_until = T  # its entry window ran to the night and no further
    got = logged(card(ONE, risks=[breakdown(A)], risk_withheld_members=[]), frozenset(), base)
    assert (got.code, got.window_ended) == ("off_card", T)
    assert [(r.kind, r.effect) for r in got.reasons] == [(Kind.BREAKDOWN, None)]
    base.armed_members[0].arm_until = ORIGIN  # still open on the action day
    assert logged(card(ONE, risk_withheld_members=[]), frozenset(), base).window_ended is None


def test_over_a_longer_span_the_reason_is_from_the_night_it_left():
    """A fell below its level a week ago and left; by the newest night the risk has gone and the roster with it. The
    two nights compared would say "off the card"; the row it left on says why."""
    fell_on, was_on = SESSIONS[-5], SESSIONS[-6]
    risk = breakdown(A, fell_on)
    fell = card(ONE, asof=fell_on, risks=[risk], risk_withheld_members=[withheld(A, risk)])
    armed = card(ONE, State.ARMED, asof=was_on, armed=[A], fired=[breakout(A, was_on)])
    nights = {SESSIONS[-9]: set(), was_on: {A}, fell_on: set(), T: set()}
    got = left(
        card(ONE, risk_withheld_members=[]),
        armed,
        baseline_on=was_on,
        runs={ONE: run_rows(ONE, nights)},
        log={
            (ONE, was_on): LoggedCard(armed, frozenset({A})),
            (ONE, fell_on): LoggedCard(fell, frozenset({A})),
        },
        voting={ONE: frozenset()},
    )
    assert (got.code, got.left_on, got.armed_on) == ("below_level", fell_on, was_on)
    assert (got.sessions, got.off_since) == (1, True)


def test_a_leaving_row_that_would_not_load_gives_no_reason():
    now = card(ONE, risk_withheld_members=[])
    runs = {ONE: run_rows(ONE, {PREV: {A}, T: set()})}
    assert left(now, runs=runs, log={(ONE, T): LoggedCard(None)}).code == "unknown"


def test_a_reason_keeps_the_sources_of_the_signal_it_quotes():
    got = left(card(ONE, risk_withheld_members=[]), ciks={A: "0001112223"})
    assert [(p.source, p.ref) for p in got.reasons[0].sources] == [("price", "bars")]


def test_a_signal_that_stopped_is_named_and_an_unexplained_leaving_says_so():
    gone = left(card(ONE, risk_withheld_members=[]))
    assert (gone.code, gone.reasons[0].label) == ("stopped", "8-day breakout, closed 10.0")
    still = left(card(ONE, fired=[breakout(A, PREV)], risk_withheld_members=[]))
    assert (still.code, still.reasons) == ("unknown", ())


def test_a_card_stored_before_withheld_names_states_the_risk_without_blame():
    old = card(ONE, risks=[breakdown(A)])
    assert "risk_withheld_members" not in old.model_fields_set
    assert left(old).code == "risk_stands"


def test_sessions_armed_count_the_recorded_run_and_say_over_at_the_start_of_the_record():
    nights = {SESSIONS[-6]: set(), SESSIONS[-5]: {A}, SESSIONS[-2]: {A}, T: set()}
    now = card(ONE, risk_withheld_members=[])
    got = left(now, runs={ONE: run_rows(ONE, nights)}, tapes={A: tape([8, 8, 9, 9, 10, 12])})
    # armed on the 5th-last session through the one before the night; the log keeps no row for a night with no change
    assert (got.armed_on, got.sessions, got.over) == (SESSIONS[-5], 4, False)
    assert got.since.ret == pytest.approx(12 / 8 - 1)
    del nights[SESSIONS[-6]]
    got = left(now, runs={ONE: run_rows(ONE, nights)}, tapes={A: tape([8, 8, 9, 9, 10, 12])})
    assert (got.sessions, got.over, got.since.ret) == (4, True, None)
    assert got.since.gap.code == "before_record"


# ---------------------------------------------------------------------------------------------------------
# the figures
# ---------------------------------------------------------------------------------------------------------


def buy(name: str, usd: float, on: date, role: str = "10% owner", **kw) -> dict:
    return {
        "txn_code": "P",
        "valid_from": on,
        "usd": usd,
        "price": 10.0,
        "shares": usd / 10,
        "insider_name": name,
        "insider_role": role,
        "accession": f"0000000000-26-{len(name):06d}",
        "aff_10b5_1": False,
        **kw,
    }


@pytest.mark.parametrize(
    "txns,expected",
    [
        ([buy("Ann Doe", 600_000, PREV)], (600_000, 1, False)),
        (
            [buy("Ann Doe", 600_000, PREV), buy("Bo Roe", 1_400_000, T, "Chief Executive Officer")],
            (2_000_000, 2, True),
        ),
        # a screened trade is named after a semicolon and is not in the total
        (
            [
                buy("Ann Doe", 600_000, PREV),
                buy("Bo Roe", 90_000, PREV, security_title="Series A Preferred Stock"),
            ],
            (600_000, 1, False),
        ),
    ],
)
def test_an_insider_buys_dollars_and_heads_are_read_from_the_real_detectors_sentence(
    txns, expected
):
    """Runs the detector: a change to its wording fails here, and the page falls back to the sentence."""
    event = insider_conviction.score(txns, A, T)
    got = insider_buy(event.label)
    assert (got.usd, got.people, got.senior) == expected, event.label


def test_the_parse_covers_a_sentence_with_a_screened_trade():
    txns = [buy("Ann Doe", 600_000, PREV), buy("Bo Roe", 90_000, PREV, security_title="Preferred")]
    assert "; " in insider_conviction.score(txns, A, T).label


@pytest.mark.parametrize(
    "label",
    [
        "",
        "2 insiders bought $2,000,000",
        "About 2 insiders bought $2,000,000 open-market (code P) across 2 txns (traded 2026-10-27)",
        "2 insider bought $2,000,000 open-market (code P) across 2 txns (traded 2026-10-27)",
        "2 insiders bought $2000000 open-market (code P) across 2 txns (traded 2026-10-27)",
        "2 insiders bought $2,000,000 open-market (code P) across 2 txns (traded 2026-10-27) net",
    ],
)
def test_any_other_sentence_gives_no_figure(label):
    assert insider_buy(label) == Figures()


def test_no_other_kind_is_read_from_its_label():
    label = "1 insider bought $600,000 open-market (code P) across 1 txns (traded 2026-10-27)"
    assert figures_of(ref(Kind.INSIDER, A, label, T)).usd == 600_000
    for kind in set(Kind) - {Kind.INSIDER}:
        assert figures_of(ref(kind, A, label, T)) == Figures()


def test_figures_come_from_the_recorded_detail():
    got = figures_of(breakout(A))
    assert (got.close, got.level, got.level_kind, got.volume) == (10.0, 9.5, "recent_high", 2.0)
    assert figures_of(breakout(A, volume_backed=True)).volume_backed is True
    assert figures_of(stake(A)).filer == "Example Fund"
    average = ref(Kind.BREAKDOWN, A, "x", PREV, price(close=9.0, sma=9.4, sma_window=200))
    assert (figures_of(average).level_kind, figures_of(average).average_days) == ("average", 200)
    bad = ref(Kind.BREAKDOWN, A, "x", PREV, price(close="n/a", base_high=float("nan")))
    assert figures_of(bad) == Figures()


# ---------------------------------------------------------------------------------------------------------
# prices: a false reading is replaced in its own spot, with its reason
# ---------------------------------------------------------------------------------------------------------

BEFORE = SESSIONS[-2]


def flag(*marks: FlagMark, since: date | None = None) -> PriceFlagRead:
    return PriceFlagRead("r", tuple(m.kind for m in marks), since, marks)


def test_an_unsettled_split_blanks_only_the_windows_that_cross_it():
    step = SESSIONS[-10]
    t = tape(
        [20.0] * 40 + [10.0] * 10, flag=flag(FlagMark("possible_unconfirmed_split", step, True))
    )
    assert day_move(t, T, BEFORE).ret == 0.0  # both closes are after the step
    assert chart(t, T).gap == Gap("split_unconfirmed", on=step)
    assert since_move(t, SESSIONS[-20], T).gap == Gap("split_unconfirmed", on=step)
    assert since_move(t, step, T).ret == 0.0


def test_a_stopped_price_keeps_its_chart_and_says_when_it_ended():
    t = tape([5.0, 5.5, 6.0, 6.5], last=SESSIONS[-7])
    got = chart(t, T)
    assert (got.closes, got.last, got.ends_early) == ((5.0, 5.5, 6.0, 6.5), SESSIONS[-7], True)
    assert day_move(t, T, BEFORE).gap == Gap("no_price_since", on=SESSIONS[-7])


def test_a_missing_or_short_history_says_so():
    assert day_move(Tape(), T, BEFORE).gap == Gap("no_price")
    assert chart(tape([5.0, 6.0]), T).gap == Gap("few_closes", closes=2)
    skipped = Tape(Series((SESSIONS[-3], T), (5.0, 6.0)))
    assert day_move(skipped, T, BEFORE).gap == Gap("no_prior_close", on=SESSIONS[-3])


def split(d: date, new: int, old: int) -> ListedSplit:
    return ListedSplit(d, d, Decimal(old), Decimal(new), STATUS_CONFIRMED)


def test_a_split_in_force_moves_the_recorded_level_onto_the_charts_scale():
    """Recorded at 20 over a 19 high; a 2-for-1 since then puts the closes at half."""
    recorded = SESSIONS[-3]
    level = RecordedLevel(breakout(A, recorded, close=20.0, high=19.0), recorded)
    closes = [9.0, 9.5, 9.2, 10.0, 10.1, 10.2]
    t = tape(closes, splits=(split(SESSIONS[-1], 2, 1),))
    assert chart_level(level, t, T) == (9.5, True)
    # with no split on file the recorded numbers and the closes disagree: the line is left off, never drawn wrong
    assert chart_level(level, tape(closes), T) is None


def told(page: FrontPage, s, tier):
    return next(t for t in company(page, s).told if t.tier == tier)


def test_the_headlines_level_is_the_charts_and_both_are_after_a_split():
    """A falls back below 19 on its old scale; a 2-for-1 listed since puts the chart, and the headline, at 9.5."""
    risk = breakdown(A, PREV, close=18.0, high=19.0)
    now = card(ONE, asof=PREV, risks=[risk], risk_withheld_members=[withheld(A, risk)])
    base = card(ONE, State.ARMED, asof=PREV, armed=[A])
    t = tape([9.0, 9.5, 9.2, 9.0, 9.1], splits=(split(T, 2, 1),))
    runs = {ONE: run_rows(ONE, {SESSIONS[-4]: {A}, PREV: set()})}
    page = front_page(inputs({ONE: now}, {ONE: base}, tapes={A: t}, runs=runs))
    got = told(page, A, "left_armed")
    assert (got.level, got.level_adjusted) == (9.5, True)
    bare = front_page(inputs({ONE: now}, {ONE: base}, tapes={A: tape([9.0] * 5)}, runs=runs))
    got = told(bare, A, "left_armed")
    assert (got.level, got.level_gap, got.level_kind) == (None, Gap("level_scale"), "recent_high")


def test_the_chart_draws_the_level_of_the_signal_the_story_is_about():
    """A fell back below 9.5 with an older breakout over 8 still on the card: the fall is the story."""
    risk = breakdown(A, close=9.0, high=9.5)
    old = breakout(A, SESSIONS[-4], close=8.5, high=8.0)
    now = card(ONE, risks=[risk], fired=[old])
    page = front_page(
        inputs(
            {ONE: now},
            {ONE: card(ONE, asof=PREV, fired=[old])},
            tapes={A: tape([8.0, 8.5, 9.5, 9.2, 9.0])},
        )
    )
    got = told(page, A, "fell_back")
    assert got.level == 9.5
    assert company(page, A).events[got.event].figures.level == 9.5


def test_a_company_that_armed_here_and_left_there_is_told_both_ways():
    risk = breakdown(A, close=9.0, high=9.5)
    now = {
        ONE: card(ONE, State.ARMED, armed=[A], fired=[breakout(A, close=9.0, high=8.0)]),
        TWO: card(TWO, risks=[risk], risk_withheld_members=[withheld(A, risk)]),
    }
    base = {ONE: card(ONE, asof=PREV), TWO: card(TWO, State.ARMED, asof=PREV, armed=[A])}
    page = front_page(inputs(now, base, tapes={A: tape([8.0, 9.5, 8.5, 9.0])}))
    assert [t.tier for t in company(page, A).told] == ["newly_armed", "left_armed"]
    assert (told(page, A, "newly_armed").level, told(page, A, "left_armed").level) == (8.0, 9.5)


def test_two_leavings_for_different_reasons_draw_no_one_level():
    risk = breakdown(A)
    now = {
        ONE: card(ONE, risks=[risk], risk_withheld_members=[withheld(A, risk)]),
        TWO: card(TWO, risk_withheld_members=[]),
    }
    base = {t: card(t, State.ARMED, asof=PREV, armed=[A], fired=[breakout(A, PREV)]) for t in now}
    page = front_page(inputs(now, base, tapes={A: tape([9.5, 9.5, 10.0, 9.0])}))
    assert {k.left.code for k in company(page, A).cards} == {"below_level", "stopped"}
    assert told(page, A, "left_armed").level is None
    assert page.lead.why == {"below_level": 1, "stopped": 1}


@pytest.mark.parametrize(
    "was,tier",
    [("2026-10-20", "still_below"), ("2026-10-12", "fell_back")],  # the same base, an older one
)
def test_a_fall_through_a_new_base_is_not_the_fall_it_had(was, tier):
    got = one_name({"risks": [breakdown(A)]}, {"risks": [breakdown(A, PREV, broke_out=was)]})
    assert got.tier == tier


def test_a_second_cross_below_an_average_is_a_new_fall():
    def under(on):
        return ref(Kind.BREAKDOWN, A, "below", on, price(close=9.0, sma=9.5, sma_window=200))

    assert one_name({"risks": [under(T)]}, {"risks": [under(PREV)]}).tier == "fell_back"


def test_a_name_new_on_watch_with_a_fall_it_had_has_no_signal_behind_it():
    got = one_name({"risks": [breakdown(A)], "watch": [A]}, {"risks": [breakdown(A, PREV)]})
    assert (got.tier, got.told[0].event) == ("other_new", None)


def test_the_chart_keeps_the_last_closes_up_to_the_session():
    got = chart(tape([float(i + 1) for i in range(70)]), T)
    assert len(got.closes) == CHART_CLOSES and got.closes[-1] == 70.0


def test_one_company_whose_prices_break_keeps_its_story_and_the_page():
    class Broken:
        dates = (T,)

        def on_or_before(self, _d):
            raise ValueError("bad series")

        def on_or_after(self, _d):
            raise ValueError("bad series")

    now = card(ONE, State.ARMED, armed=[A, B])
    tapes = {A: Tape(Broken()), B: tape([10, 11])}
    page = front_page(inputs({ONE: now}, {ONE: card(ONE, asof=PREV)}, tapes=tapes))
    assert company(page, A).move.gap == Gap("read_failed")
    assert company(page, B).move.ret == pytest.approx(0.1)


# ---------------------------------------------------------------------------------------------------------
# the names
# ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "registered,shown",
    [
        ("EXAMPLE HOLDINGS, INC.", "Example Holdings"),
        ("Example Therapeutics plc", "Example Therapeutics"),
        ("EXAMPLE CORP /DE/", "Example"),
        ("QRS & CO", "QRS"),
        ("BANK OF EXAMPLE", "Bank of Example"),
        ("Inc", "Inc"),
        ("", None),
        (None, None),
    ],
)
def test_a_company_name_loses_only_its_legal_tail(registered, shown):
    assert display_name(registered) == shown


def test_a_level_trigger_with_no_source_is_ignored():
    assert figures_of(ref(Kind.BREAKDOWN, A, "x", T)) == Figures()
    assert figures_of(ref(Kind.CATALYST, A, "x", T, Provenance(source="doe", ref="r"))) == Figures()

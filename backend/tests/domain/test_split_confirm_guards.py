"""The split confirmation guards (2026-12-08), the pure rules: the near-1 test (``tape_can_tell``), the newest filing
wins (``supersedes`` / ``current``, through ``decide``), the steward's tape checks (``admin_splits.tape_why`` /
``plain_confirm_why``), the vendor-withdrawal run (``split_vendor_pull_repo.withdrawn_on``), the audit's step read
(``self_audit.stepped``) and the steward's needs-attention marker (``admin_splits.needs_attention_for``).

Every input here is a DIRECT-INPUT CONTRACT shaped like a real case the operator's study found (no recorded filing is
cut for these): AIRI's call-off and its x0.94 tape (AIRI's own call-off sentence, ``tests/domain/test_split_calloffs``),
a stock dividend Massive.com lists as a 1 -> 1.05 "split", DFNS's later 8-K raising the ratio to 1-for-125 before the
session, and NA's 6-K/A moving the first session. Accessions and closes other than AIRI's are SYNTHETIC.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from uuid import uuid4

import pytest

from app.routers.admin_splits import (
    DECIDED_DEMOTED,
    _decided_by,
    needs_attention_for,
    plain_confirm_why,
    tape_why,
)
from domain.splits import (
    STATUS_CONFIRMED,
    STATUS_NEEDS_REVIEW,
    STEP_WINDOW_SESSIONS,
    TAPE_CANNOT_PROVE,
    Bracket,
    ListedSplit,
    PolygonEvidence,
    SecEvidence,
    TapeEvidence,
    bracket,
    current,
    decide,
    supersedes,
    tape_can_tell,
    window_sessions,
)
from pipeline.detect_splits import VENDOR_WITHDRAWN_PULLS
from pipeline.self_audit import (
    STEP_CANNOT_CHECK,
    STEP_MATCHED,
    STEP_NEAR,
    STEP_NONE,
    STEP_OTHER,
    stepped,
)
from repositories import split_repo
from repositories.split_repo import SplitVersion
from repositories.split_vendor_pull_repo import withdrawn_on
from tests.domain.test_split_calloffs import FORMS, airi_8k

URL = "https://www.sec.gov/Archives/edgar/data/x/y/z-index.htm"
AIRI_SESSION = date(2026, 11, 20)


def _tape(session: date, prior_close: float, close: float, *, served_before: bool = True):
    return TapeEvidence(
        session=session,
        prior=date.fromordinal(session.toordinal() - 1),
        prior_close=prior_close,
        close=close,
        prior_volume=1_000_000.0,
        volume=400_000.0,
        prior_served_before=served_before,
    )


# AIRI's first-served tape on its listed first session: x0.94 where a 1-for-5 needs x5 (the study's reading)
AIRI_TAPE = _tape(AIRI_SESSION, 1.00, 0.94)


def _sec(acc: str, form: str, filed: date, rf: int, rt: int, eff: date, kind: str = "trading"):
    return SecEvidence(
        accession=acc,
        form=form,
        filed=filed,
        url=URL,
        ratio_from=Decimal(rf),
        ratio_to=Decimal(rt),
        effective_date=eff,
        date_kind=kind,
        passage="synthetic",
        about_a_split=True,
    )


# --- fix 1: the near-1 guard ---------------------------------------------------------------------------------


def test_the_near_1_test_is_one_definition_either_way_round():
    assert not tape_can_tell(Fraction(100, 105))  # a 1 -> 1.05 stock dividend
    assert not tape_can_tell(Fraction(3, 2))
    assert tape_can_tell(2) and tape_can_tell(
        Fraction(1, 2)
    )  # a 1-for-2 reverse, a 2-for-1 forward
    assert tape_can_tell(Fraction(9, 5)) and not tape_can_tell(Fraction(179, 100))


def test_a_stock_dividend_massive_lists_as_a_split_is_never_supported_by_the_tape():
    """1 -> 1.05 over a quiet session (x1.00): the step sits well inside the tolerance of x0.952, which is exactly
    why it proves nothing. Refused in plain words, whatever the step."""
    session = date(2026, 6, 1)
    for close in (1.00, 0.952, 1.10):
        why = tape_why(_tape(session, 1.0, close), session, Decimal(1), Decimal("1.05"))
        assert why is not None and TAPE_CANNOT_PROVE in why and "second written source" in why
    assert TAPE_CANNOT_PROVE in tape_why(None, session, Decimal(1), Decimal("1.05"))


def test_a_real_1_for_2_landing_near_x1_3_is_not_refused():
    """The machine's no-step rule (|ln step| <= ln 2 - 0.5: x0.82 .. x1.21) leaves x1.3 a step."""
    session = date(2026, 6, 1)
    assert tape_why(_tape(session, 1.0, 1.3), session, Decimal(2), Decimal(1)) is None
    flat = tape_why(_tape(session, 1.0, 1.0), session, Decimal(2), Decimal(1))
    assert flat is not None and "not within" in flat


def test_airis_tape_does_not_support_its_1_for_5():
    why = tape_why(AIRI_TAPE, AIRI_SESSION, Decimal(5), Decimal(1))
    assert why is not None and "x0.94" in why


# --- the window around a first session (2026-12-08 follow-up): direct-input helpers --------------------------------

THROUGH = date(2027, 1, 29)  # well after every first session here: the whole window has traded


def _win(listed: date, at_listed, steps: dict | None = None, *, missing=()) -> dict:
    """The first-served steps at every session within ``STEP_WINDOW_SESSIONS`` of ``listed``: ``at_listed`` there
    (a ``TapeEvidence`` or ``None``), a flat x1.00 on every other session, ``steps`` (session -> (prior close,
    close)) where given, and no readable step on the sessions in ``missing``."""
    out = {}
    for d in window_sessions(listed, through=THROUGH):
        if d == listed:
            out[d] = at_listed
        elif d in missing:
            out[d] = None
        elif steps and d in steps:
            out[d] = _tape(d, *steps[d])
        else:
            out[d] = _tape(d, 1.0, 1.0)
    return out


def _br(at_listed) -> Bracket:
    """The cumulative move across a window whose only move is ``at_listed``'s step (the others flat): that step,
    or no usable bar when it cannot be read (a history loaded after the split)."""
    if at_listed is None or not at_listed.prior_served_before:
        return Bracket(None, None, None)
    return Bracket(at_listed.prior, at_listed.session, at_listed.step)


def _stepped(at_listed, s) -> str:
    return stepped(_win(s.effective_date, at_listed), s, through=THROUGH, bracket=_br(at_listed))[0]


def _plain(at_listed, session: date, rf, rt):
    return plain_confirm_why(
        _win(session, at_listed), session, rf, rt, through=THROUGH, bracket=_br(at_listed)
    )


# --- fix 5: the plain Confirm's tape check ---------------------------------------------------------------------


def test_a_plain_confirm_is_refused_only_where_the_price_stays_put():
    """AIRI's x0.94 for a 1-for-5: the machine's no-step rule, refused, pointing to the cited-values form."""
    why, warning = _plain(AIRI_TAPE, AIRI_SESSION, Decimal(5), Decimal(1))
    assert why is not None and '"Confirm with other values"' in why and "x0.94" in why
    assert warning is None


def test_a_plain_confirm_whose_price_stepped_by_another_ratio_is_refused():
    """A 1-for-5 that served x12 (above the band x8.24): the tape contradicts the ratio, so a plain Confirm is
    refused and points to the cited-values form (a flag beats a wrong value confirmed with one click).
    """
    why, warning = _plain(_tape(AIRI_SESSION, 1.0, 12.0), AIRI_SESSION, Decimal(5), Decimal(1))
    assert warning is None and why is not None
    assert (
        "x12" in why and "or the ratio is different" in why and '"Confirm with other values"' in why
    )


def test_a_plain_confirm_works_as_before_where_no_step_is_readable_or_the_factor_is_near_1():
    none = (None, None)
    # no bar
    assert _plain(None, AIRI_SESSION, Decimal(5), Decimal(1)) == none
    # a history loaded after the split: the prior bar was first served after the session
    loaded = replace(AIRI_TAPE, prior_served_before=False)
    assert _plain(loaded, AIRI_SESSION, Decimal(5), Decimal(1)) == none
    # a stock dividend: the tape neither proves nor contradicts it
    session = date(2026, 6, 1)
    assert _plain(_tape(session, 1.0, 0.7), session, Decimal(1), Decimal("1.05")) == none
    # a step that agrees
    assert _plain(_tape(AIRI_SESSION, 1.0, 5.2), AIRI_SESSION, Decimal(5), Decimal(1)) == none


# --- fix 2: the newest filing wins -------------------------------------------------------------------------------

DFNS_SESSION = date(2026, 3, 16)
DFNS_FIRST = _sec("0000000001-26-000001", "8-K", date(2026, 3, 2), 50, 1, DFNS_SESSION)
DFNS_LATER = _sec("0000000001-26-000002", "8-K", date(2026, 3, 11), 125, 1, DFNS_SESSION)


def _row(rf: int, rt: int, d: date, rid: str = "E-1") -> PolygonEvidence:
    return PolygonEvidence(rid, "X", d, Decimal(rf), Decimal(rt), "reverse_split")


def test_dfns_a_later_8k_raising_the_ratio_before_the_session_supersedes_the_first():
    assert supersedes(DFNS_LATER, DFNS_FIRST) and not supersedes(DFNS_FIRST, DFNS_LATER)
    assert current([DFNS_FIRST, DFNS_LATER]) == [DFNS_LATER]
    # Massive.com still lists the superseded 1-for-50: no longer confirmed by the old words
    d = decide(_row(50, 1, DFNS_SESSION), [DFNS_FIRST, DFNS_LATER], asof=date(2026, 3, 20))
    assert d.status == STATUS_NEEDS_REVIEW and d.sec == DFNS_LATER
    assert f"Superseded by a later filing, not read: SEC 8-K {DFNS_FIRST.accession}" in d.note
    # Massive.com lists the 1-for-125: the newest filing confirms it
    d = decide(_row(125, 1, DFNS_SESSION), [DFNS_FIRST, DFNS_LATER], asof=date(2026, 3, 20))
    assert (d.status, d.sec, d.ratio_from) == (STATUS_CONFIRMED, DFNS_LATER, Decimal(125))


NA_FIRST = _sec("0000000002-26-000001", "6-K", date(2026, 4, 1), 10, 1, date(2026, 4, 13))
NA_AMENDED = _sec("0000000002-26-000002", "6-K/A", date(2026, 4, 8), 10, 1, date(2026, 4, 20))


def test_na_an_amendment_moving_the_date_supersedes_the_original():
    assert current([NA_FIRST, NA_AMENDED]) == [NA_AMENDED]
    # Massive.com on the old date: no agreement with the amendment's date
    old = decide(_row(10, 1, date(2026, 4, 13)), [NA_FIRST, NA_AMENDED], asof=date(2026, 4, 30))
    assert old.status == STATUS_NEEDS_REVIEW
    new = decide(_row(10, 1, date(2026, 4, 20)), [NA_FIRST, NA_AMENDED], asof=date(2026, 4, 30))
    assert (new.status, new.sec) == (STATUS_CONFIRMED, NA_AMENDED)


def test_a_restatement_of_the_same_values_or_after_the_split_supersedes_nothing():
    same = replace(NA_FIRST, accession="0000000002-26-000003", filed=date(2026, 4, 6))
    assert current([NA_FIRST, same]) == [NA_FIRST, same]
    # a later 8-K announcing ANOTHER 1-for-10, filed after the first one traded: a serial split, both stand
    later = _sec("0000000002-26-000009", "8-K", date(2026, 7, 1), 10, 1, date(2026, 7, 14))
    assert current([NA_FIRST, later]) == [NA_FIRST, later]
    # a filing with no ratio supersedes nothing and is never superseded
    bare = replace(DFNS_LATER, ratio_from=None, ratio_to=None)
    assert current([DFNS_FIRST, bare]) == [DFNS_FIRST, bare]


# the completion shape: an 8-K filed 09-22 states 1-for-10, first TRADING session 09-29; a completion 8-K filed 09-26
# restates 1-for-10 "effective" 09-26 (a LEGAL date). SYNTHETIC accessions.
TRADE_8K = _sec("0000000003-26-000001", "8-K", date(2026, 9, 22), 10, 1, date(2026, 9, 29))
DONE_8K = _sec(
    "0000000003-26-000002", "8-K", date(2026, 9, 26), 10, 1, date(2026, 9, 26), kind="legal"
)


def test_a_legal_date_never_supersedes_a_trading_date():
    assert not supersedes(DONE_8K, TRADE_8K)
    assert current([TRADE_8K, DONE_8K]) == [TRADE_8K, DONE_8K]
    d = decide(_row(10, 1, date(2026, 9, 29)), [TRADE_8K, DONE_8K], asof=date(2026, 10, 1))
    assert (d.status, d.effective_date, d.sec) == (STATUS_CONFIRMED, date(2026, 9, 29), TRADE_8K)
    # a later TRADING date still moves it
    moved = replace(DONE_8K, effective_date=date(2026, 10, 1), date_kind="trading")
    assert supersedes(moved, TRADE_8K)
    # a later filing may still supersede the RATIO, whatever its date's kind
    reratio = replace(DONE_8K, ratio_from=Decimal(20), effective_date=date(2026, 9, 28))
    assert supersedes(reratio, TRADE_8K)


def test_a_same_ratio_filing_far_off_is_another_event():
    """A proxy filed before the session stating the same ratio for a date months away: two events, not a move."""
    proxy = _sec("0000000003-26-000003", "8-K", date(2026, 9, 24), 10, 1, date(2027, 3, 1))
    assert not supersedes(proxy, TRADE_8K)
    assert current([TRADE_8K, proxy]) == [TRADE_8K, proxy]


# --- fix 3: the vendor-withdrawal run ------------------------------------------------------------------------------


def _d(day: int) -> date:
    return date(2026, 11, day)


def test_withdrawn_takes_n_complete_pulls_in_a_row():
    n = VENDOR_WITHDRAWN_PULLS
    assert n == 3
    absent3 = [(_d(24), False), (_d(23), False), (_d(21), False), (_d(20), True)]
    assert withdrawn_on(absent3, n) == _d(24)
    # a pull that lists it again ends the run
    assert (
        withdrawn_on([(_d(24), False), (_d(23), True), (_d(21), False), (_d(20), False)], n) is None
    )
    # a longer run reached n on its third absence
    assert withdrawn_on([(_d(25), False), *absent3], n) == _d(24)


def test_a_single_failed_or_partial_pull_never_counts():
    """A failed or partial pull writes no mark at all (``SplitDetector.start``): one absence is just one mark."""
    assert withdrawn_on([(_d(24), False), (_d(21), True)], VENDOR_WITHDRAWN_PULLS) is None
    assert withdrawn_on([], VENDOR_WITHDRAWN_PULLS) is None


# --- fix 4: the audit's step read ------------------------------------------------------------------------------------


def _listed(rf: int, rt: int, d: date) -> ListedSplit:
    return ListedSplit(d, d, Decimal(rf), Decimal(rt), STATUS_CONFIRMED)


def test_the_audit_names_airi_whose_price_never_stepped():
    assert _stepped(AIRI_TAPE, _listed(5, 1, AIRI_SESSION)) == STEP_NONE
    assert _stepped(_tape(AIRI_SESSION, 2.0, 10.0), _listed(5, 1, AIRI_SESSION)) == STEP_MATCHED


def test_the_audit_names_a_step_by_another_ratio_without_failing():
    """A 1-for-10 that served x20 (above the band, not the no-step band): STEP_OTHER, named, never a failure."""
    assert _stepped(_tape(AIRI_SESSION, 1.0, 20.0), _listed(10, 1, AIRI_SESSION)) == STEP_OTHER


def test_a_real_split_that_fell_hard_on_day_one_is_named_but_does_not_fail_the_audit():
    """Direct input: a 1-for-10 serving 0.50 then 2.75 (x5.5, a 45% first-day fall). The machine's ``no_step`` band
    reaches x6.07 for k = 10, but the audit fails only under halfway to the factor (x3.16): this one is named
    STEP_OTHER. A 1-for-10 serving x3 (under halfway) is still STEP_NONE."""
    assert _stepped(_tape(AIRI_SESSION, 0.50, 2.75), _listed(10, 1, AIRI_SESSION)) == STEP_OTHER
    assert _stepped(_tape(AIRI_SESSION, 1.0, 3.0), _listed(10, 1, AIRI_SESSION)) == STEP_NONE


def test_the_audit_cannot_check_a_history_loaded_after_the_split():
    loaded = replace(AIRI_TAPE, prior_served_before=False)
    assert _stepped(loaded, _listed(5, 1, AIRI_SESSION)) == STEP_CANNOT_CHECK
    assert _stepped(None, _listed(5, 1, AIRI_SESSION)) == STEP_CANNOT_CHECK
    # a stock dividend the tape cannot tell
    assert _stepped(_tape(_d(2), 1.0, 1.0), _listed(100, 105, _d(2))) == STEP_CANNOT_CHECK


# --- fix 3: the steward's needs-attention marker --------------------------------------------------------------------


def _version(*, author: str, decided: datetime, status: str = STATUS_CONFIRMED) -> SplitVersion:
    return SplitVersion(
        id=uuid4(),
        tenant_id=uuid4(),
        security_id=uuid4(),
        key_date=AIRI_SESSION,
        effective_date=AIRI_SESSION,
        ratio_from=Decimal(5),
        ratio_to=Decimal(1),
        price_factor=Decimal(5),
        status=status,
        value_source="sec",
        action="confirm",
        author=author,
        sec_filed=date(2026, 11, 10),
        valid_from=date(2026, 11, 10),
        polygon_id="E-AIRI-2026-11-20",
        recorded_at=decided,
    )


def test_a_steward_confirmed_split_is_marked_for_a_call_off_filed_after_the_decision():
    before = _version(
        author=split_repo.AUTHOR_OPERATOR, decided=datetime(2026, 11, 18, 15, tzinfo=timezone.utc)
    )
    (said,) = needs_attention_for(before, [airi_8k()], [], demote_forms=FORMS)
    assert said.startswith("Needs your attention: after you decided it (2026-11-18)")
    assert airi_8k().accession in said
    # decided after the call-off was filed: the steward saw it, nothing is raised again (no flapping)
    after = _version(
        author=split_repo.AUTHOR_OPERATOR, decided=datetime(2026, 11, 20, 15, tzinfo=timezone.utc)
    )
    assert needs_attention_for(after, [airi_8k()], [], demote_forms=FORMS) is None
    # with the demote off, a call-off raises no mark (the quiet "called off" line stays)
    assert needs_attention_for(before, [airi_8k()], [], demote_forms=None) is None
    # a system row is demoted instead, never marked
    system = _version(
        author=split_repo.AUTHOR_DETECT, decided=datetime(2026, 11, 18, 15, tzinfo=timezone.utc)
    )
    assert needs_attention_for(system, [airi_8k()], [], demote_forms=FORMS) is None


def test_a_steward_confirmed_split_is_marked_when_massive_withdraws_it_after_the_decision():
    v = _version(
        author=split_repo.AUTHOR_OPERATOR, decided=datetime(2026, 11, 20, 15, tzinfo=timezone.utc)
    )
    marks = [(_d(25), False), (_d(24), False), (_d(23), False), (_d(20), True)]
    (said,) = needs_attention_for(v, [], marks, demote_forms=FORMS)
    assert "Massive.com stopped listing it" in said and "by 2026-11-25" in said
    # the run completed before the steward decided: no mark
    early = [(_d(19), False), (_d(18), False), (_d(17), False)]
    assert needs_attention_for(v, [], early, demote_forms=FORMS) is None


def test_a_demoted_split_says_who_sent_it_back():
    v = _version(
        author=split_repo.AUTHOR_DETECT,
        decided=datetime(2026, 11, 21, 3, tzinfo=timezone.utc),
        status=STATUS_NEEDS_REVIEW,
    ).model_copy(update={"action": split_repo.ACTION_DEMOTE})
    assert _decided_by(v) == DECIDED_DEMOTED


# --- real shapes: a step near, not on, the listed first session (first-served closes from a copy of prod data,
# DIRECT INPUT; every other session in the window is a flat x1.00 stand-in) ----------------------------------------


def _series(listed: date, closes: dict[date, float]) -> dict:
    """The window's first-served steps from a run of closes: a session whose close and the previous session's
    are both given steps between them; any other session is flat."""
    out = {}
    for d in window_sessions(listed, through=THROUGH):
        prev = d - timedelta(days=1)
        while prev.weekday() >= 5:
            prev -= timedelta(days=1)
        if d in closes and prev in closes:
            out[d] = _tape(d, closes[prev], closes[d])
        else:
            out[d] = _tape(d, 1.0, 1.0)
    return out


MDCX = (
    date(2026, 10, 12),
    50,
    {date(2026, 10, 8): 0.102, date(2026, 10, 9): 4.60, date(2026, 10, 12): 3.58},
)
SCAG = (
    date(2026, 10, 27),
    15,
    {date(2026, 10, 23): 0.161, date(2026, 10, 26): 2.4345, date(2026, 10, 27): 2.41},
)
AXG = (
    date(2026, 10, 26),
    200,
    {date(2026, 10, 26): 0.054, date(2026, 10, 27): 0.040, date(2026, 10, 28): 5.68},
)
GNS = (
    date(2026, 11, 20),
    10,
    {
        date(2026, 11, 17): 0.101,
        date(2026, 11, 18): 1.014,
        date(2026, 11, 19): 1.014,
        date(2026, 11, 20): 0.499,
    },
)
AIRI_REAL = (date(2026, 11, 20), 5, {date(2026, 11, 19): 2.27, date(2026, 11, 20): 2.13})


@pytest.mark.parametrize(
    ("shape", "on"),
    [
        (MDCX, date(2026, 10, 9)),  # one session early
        (SCAG, date(2026, 10, 26)),  # one session early
        (AXG, date(2026, 10, 28)),  # two sessions late
        (GNS, date(2026, 11, 18)),  # two sessions early (volume 0 on the early bars)
    ],
    ids=["MDCX", "SCAG", "AXG", "GNS"],
)
def test_a_real_split_that_stepped_near_its_listed_session_is_named_never_failed(shape, on):
    listed, k, closes = shape
    tapes = _series(listed, closes)
    assert stepped(tapes, _listed(k, 1, listed), through=THROUGH) == (STEP_NEAR, on)
    # the plain Confirm goes ahead, with the date in words
    why, warning = plain_confirm_why(tapes, listed, Decimal(k), Decimal(1), through=THROUGH)
    assert why is None
    assert warning.startswith(
        f"The price stepped on {on.isoformat()}, not the listed {listed.isoformat()}"
    )


# AIRI's real rows (bar date: first-served close, the market day it was first served), from a copy of prod data,
# DIRECT INPUT. The 11-20 bar was HELD on split night and first served with 11-23's on 11-24 (03:41 UTC = 11-23 in
# market time), so session 11-23's own step cannot be read: the normal shape of a listed split's night.
AIRI_ROWS = {
    date(2026, 11, 16): (2.59, date(2026, 11, 16)),
    date(2026, 11, 17): (2.44, date(2026, 11, 17)),
    date(2026, 11, 18): (2.46, date(2026, 11, 18)),
    date(2026, 11, 19): (2.27, date(2026, 11, 19)),
    date(2026, 11, 20): (2.13, date(2026, 11, 23)),
    date(2026, 11, 23): (2.15, date(2026, 11, 23)),
    date(2026, 11, 24): (2.14, date(2026, 11, 24)),
    date(2026, 11, 25): (2.22, date(2026, 11, 25)),
    date(2026, 11, 27): (2.09, date(2026, 11, 27)),
}


def _from_rows(rows: dict, listed: date, through: date) -> tuple[dict, Bracket]:
    """The window's per-session steps (``tapes_near``'s reading) and the bracket, from first-served rows."""
    tapes = {}
    for d in window_sessions(listed, through=through):
        priors = [x for x in rows if x < d]
        if d not in rows or not priors:
            tapes[d] = None
            continue
        p = max(priors)
        tapes[d] = TapeEvidence(
            session=d,
            prior=p,
            prior_close=rows[p][0],
            close=rows[d][0],
            prior_volume=1.0,
            volume=1.0,
            prior_served_before=rows[p][1] < d,
        )
    return tapes, bracket(rows, listed, through=through)


def test_airi_real_rows_with_the_held_split_night_still_fail_and_are_refused():
    through = date(2026, 12, 8)
    tapes, br = _from_rows(AIRI_ROWS, AIRI_SESSION, through)
    assert (
        tapes[date(2026, 11, 23)].prior_served_before is False
    )  # the held night: unreadable on its own
    assert (br.start, br.end) == (date(2026, 11, 16), date(2026, 11, 25))
    assert abs(br.ratio - 2.22 / 2.59) < 1e-9
    assert stepped(tapes, _listed(5, 1, AIRI_SESSION), through=through, bracket=br) == (
        STEP_NONE,
        None,
    )
    why, warning = plain_confirm_why(
        tapes, AIRI_SESSION, Decimal(5), Decimal(1), through=through, bracket=br
    )
    assert why is not None and "no session within 3 either side" in why and "x0.857" in why
    assert warning is None


def test_a_history_loaded_after_the_split_is_cannot_check():
    through = date(2026, 12, 8)
    late = {d: (c, date(2026, 12, 1)) for d, (c, _) in AIRI_ROWS.items()}
    tapes, br = _from_rows(late, AIRI_SESSION, through)
    assert br.ratio is None and br.start is None
    assert stepped(tapes, _listed(5, 1, AIRI_SESSION), through=through, bracket=br) == (
        STEP_CANNOT_CHECK,
        None,
    )
    assert plain_confirm_why(
        tapes, AIRI_SESSION, Decimal(5), Decimal(1), through=through, bracket=br
    ) == (None, None)


def test_an_as_of_inside_the_window_is_too_soon_to_tell():
    through = date(2026, 11, 23)  # the window runs to 11-25
    tapes, br = _from_rows(AIRI_ROWS, AIRI_SESSION, through)
    assert br.too_soon
    assert stepped(tapes, _listed(5, 1, AIRI_SESSION), through=through, bracket=br) == (
        STEP_CANNOT_CHECK,
        None,
    )


def test_a_cumulative_step_by_the_ratio_no_single_session_shows_is_a_near_step_without_a_date():
    """The split night held as AIRI's was, but the price DID step x5 across it: named, passing."""
    through = date(2026, 12, 8)
    rows = {d: (c * 5 if d >= AIRI_SESSION else c, served) for d, (c, served) in AIRI_ROWS.items()}
    tapes, br = _from_rows(rows, AIRI_SESSION, through)
    # the 11-20 step itself is readable here (its prior, 11-19, was served on time): drop it to model a held prior
    tapes[AIRI_SESSION] = None
    assert stepped(tapes, _listed(5, 1, AIRI_SESSION), through=through, bracket=br) == (
        STEP_NEAR,
        None,
    )
    why, warning = plain_confirm_why(
        tapes, AIRI_SESSION, Decimal(5), Decimal(1), through=through, bracket=br
    )
    assert why is None and warning.startswith(
        "The price stepped within 3 sessions of the listed 2026-11-20"
    )


def test_the_window_is_three_sessions_either_side_and_never_past_the_as_of():
    assert STEP_WINDOW_SESSIONS == 3
    assert window_sessions(date(2026, 11, 20), through=THROUGH) == [
        date(2026, 11, 20),
        date(2026, 11, 19),
        date(2026, 11, 23),
        date(2026, 11, 18),
        date(2026, 11, 24),
        date(2026, 11, 17),
        date(2026, 11, 25),
    ]
    # Thanksgiving (11-26) is no session; a session after the as-of is not read
    assert window_sessions(date(2026, 11, 20), through=date(2026, 11, 23))[-1] == date(2026, 11, 17)

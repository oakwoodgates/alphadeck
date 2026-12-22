from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from domain.call import TriggerRef
from domain.enums import Grade, Kind, State, Verdict
from replay.schema import CallSnapshot, Episode, MemberRow, Outcome
from scoreboard.replay_snapshot import ThesisMeta, build_snapshot

# The replay-panel flattener â€” PURE (no DB, no duckdb, no clock): the honesty flags mirror the
# forward record (censored_start on the window's first day; matured against the data edge;
# metrics over matured + non-censored only), the WHY comes from the arm-date snapshot's MemberRow
# triggers, and pushing the window over the record is LOUD in the artifact, never silent.

_TID = uuid.UUID(int=0xA1)
_SID = uuid.UUID(int=0xA2)
_PIN = datetime(2026, 7, 12, 3, 0, tzinfo=timezone.utc)

_TRIGGER = TriggerRef(
    label="2 insiders bought open-market", kind=Kind.INSIDER, grade=Grade.CORE, security_id=_SID
)


def _snap(asof: date, *, armed: bool, exit_by: date | None = None) -> CallSnapshot:
    members = (
        [
            MemberRow(
                security_id=_SID,
                tier="armed",
                verdict=Verdict.CORE_ENTRY,
                conviction_grade=Grade.CORE,
                entry_grade=Grade.CORE,
                exit_by=exit_by,
                triggers=[_TRIGGER],
            )
        ]
        if armed
        else []
    )
    return CallSnapshot(
        thesis_id=_TID,
        asof=asof,
        state=State.ARMED if armed else State.WARMING,
        verdict=Verdict.CORE_ENTRY if armed else Verdict.NOT_YET,
        conviction_grade=Grade.CORE,
        armed_security_id=_SID if armed else None,
        exit_by=exit_by,
        members=members,
    )


def _episode(arm: date, *, dearm: date | None, exit_by: date) -> Episode:
    return Episode(
        thesis_id=_TID,
        security_id=_SID,
        is_headline=True,
        arm_date=arm,
        last_armed_date=dearm or arm,
        dearm_date=dearm,
        close_reason="conviction_aged_out" if dearm else "window_end",
        exit_by=exit_by,
        entry_grade=Grade.CORE,
    )


def _outcome(ep: Episode, fwd: float | None) -> Outcome:
    return Outcome(
        thesis_id=ep.thesis_id,
        security_id=ep.security_id,
        is_headline=True,
        close_reason=ep.close_reason,
        arm_date=ep.arm_date,
        exit_by=ep.exit_by,
        forward_return=fwd,
        entry_close=100.0,
        exit_close=None if fwd is None else round(100.0 * (1 + fwd), 4),
    )


def _build(scored, timeline, *, window_end=date(2026, 7, 9), record_began=date(2026, 7, 10)):
    return build_snapshot(
        timeline,
        scored,
        thesis_meta={_TID: ThesisMeta(tenant_id=None, name="T", ticker="DEVCO", basket_size=1)},
        window_start=date(2025, 7, 9),
        window_end=window_end,
        pin=_PIN,
        generated_at=_PIN,
        matured_asof=date(2026, 7, 12),
        record_began=record_began,
    )


def test_flags_censoring_maturity_status_and_triggers():
    """First-replayed-day arm = censored; exit_by past the data edge = immature; an un-dearmed run
    = open; the WHY rides from the arm-date snapshot's MemberRow."""
    timeline = {
        _TID: [
            _snap(date(2026, 6, 1), armed=True, exit_by=date(2026, 6, 20)),  # censored arm
            _snap(date(2026, 6, 25), armed=False),
            _snap(date(2026, 7, 1), armed=True, exit_by=date(2026, 12, 1)),  # fresh, open, immature
        ]
    }
    ep1 = _episode(date(2026, 6, 1), dearm=date(2026, 6, 25), exit_by=date(2026, 6, 20))
    ep2 = _episode(date(2026, 7, 1), dearm=None, exit_by=date(2026, 12, 1))
    snap = _build([(ep1, _outcome(ep1, 0.10)), (ep2, _outcome(ep2, 0.02))], timeline)

    (t,) = snap.theses
    first, second = t.episodes
    assert first.censored_start is True and first.matured is True and first.status == "closed"
    assert second.censored_start is False and second.matured is False and second.status == "open"
    assert [tr.label for tr in first.triggers_at_arm] == ["2 insiders bought open-market"]
    assert snap.n_episodes == 2 and snap.n_censored == 1
    # Slice C degrades to the defaults here BY CONSTRUCTION: CallSnapshot deliberately drops
    # risk_signals/missing, so the replay flattener never composes the new fields
    assert first.dearm_detail is None and first.risk_events == []
    assert first.transitions == []  # C3: replay never populates the record trail


def test_metrics_judge_only_matured_non_censored():
    """A censored matured episode and an immature open one both stay OUT of the metric inputs â€”
    the same eligibility rule as the live summary (the strips must be comparable)."""
    timeline = {
        _TID: [
            _snap(date(2026, 6, 1), armed=True, exit_by=date(2026, 6, 20)),  # censored
            _snap(date(2026, 6, 25), armed=False),
            _snap(date(2026, 6, 28), armed=True, exit_by=date(2026, 7, 5)),  # eligible
            _snap(date(2026, 7, 6), armed=False),
            _snap(date(2026, 7, 8), armed=True, exit_by=date(2026, 12, 1)),  # immature
        ]
    }
    eps = [
        _episode(date(2026, 6, 1), dearm=date(2026, 6, 25), exit_by=date(2026, 6, 20)),
        _episode(date(2026, 6, 28), dearm=date(2026, 7, 6), exit_by=date(2026, 7, 5)),
        _episode(date(2026, 7, 8), dearm=None, exit_by=date(2026, 12, 1)),
    ]
    snap = _build([(e, _outcome(e, r)) for e, r in zip(eps, [0.5, 0.07, 0.01])], timeline)

    assert snap.n_eligible == 1
    arm_timing = next(m for m in snap.metrics if m.name == "arm_timing_forward_return")
    assert arm_timing.n == 1  # only the eligible one â€” the +50% censored outcome never leaks in
    assert arm_timing.summary["median"] == 0.07


def test_nine_eligible_episodes_are_too_small_and_ten_are_not():
    """The replayed section and the backtest ledger gate at the shared cutoff, and the banner says so."""

    def read(n):
        eps = [_episode(date(2026, 6, 2), dearm=None, exit_by=date(2026, 6, 20)) for _ in range(n)]
        snap = _build([(e, _outcome(e, 0.05)) for e in eps], {_TID: []})
        arm = next(m for m in snap.metrics if m.name == "arm_timing_forward_return")
        assert snap.n_eligible == arm.n == n
        assert snap.min_n == 10 and "gate n<10" in snap.banner
        return arm.insufficient_n

    assert read(9) is True
    assert read(10) is False


def test_window_overlap_is_loud_never_silent():
    snap = _build([], {_TID: []}, window_end=date(2026, 7, 15), record_began=date(2026, 7, 10))
    assert snap.window_overlaps_record is True
    assert "overlaps the forward record" in snap.banner

    clean = _build([], {_TID: []})
    assert clean.window_overlaps_record is False
    assert "overlaps" not in clean.banner
    assert "NOT the record" in clean.banner  # the recompute caveat always rides


def test_old_artifact_missing_slice_c_fields_parses_to_defaults():
    """An artifact written BEFORE Slice C lacks the new episode fields entirely â€” it must still
    validate (defaults flow; the endpoint never 500s on an old artifact). Additive-only, proved."""
    from scoreboard.schema import ReplaySnapshot

    timeline = {_TID: [_snap(date(2026, 6, 1), armed=True, exit_by=date(2026, 6, 20))]}
    ep = _episode(date(2026, 6, 1), dearm=None, exit_by=date(2026, 6, 20))
    data = _build([(ep, _outcome(ep, 0.10))], timeline).model_dump(mode="json")
    for t in data["theses"]:
        for e in t["episodes"]:
            for key in ("dearm_detail", "risk_events", "transitions"):
                e.pop(key, None)

    loaded = ReplaySnapshot.model_validate(data)
    (t,) = loaded.theses
    (e,) = t.episodes
    assert e.dearm_detail is None and e.risk_events == [] and e.transitions == []


def test_the_snapshot_round_trips_through_json():
    """The backtest ledger stores this model as JSON and serves it back (the Scoreboard's replay-panel
    artifact reader that used to pin this was retired by editions S8)."""
    from scoreboard.schema import ReplaySnapshot

    snap = _build([], {_TID: []})
    assert ReplaySnapshot.model_validate_json(snap.model_dump_json()) == snap


# --- F4: the roster provenance rides the artifact and the banner --------------------------------------


def test_the_banner_says_ROSTERS_ARE_POINT_IN_TIME_when_nothing_fell_back():
    """The blanket "Baskets are not versioned (REPLAY.md known limitation)" sentence is RETIRED: rosters
    ARE versioned now (`basket_snapshot`, read per session), so a permanent caveat saying otherwise had
    become false. The clean case now says so positively â€” something the blanket sentence could never do.
    """
    snap = _build([], {_TID: []}, record_began=None)

    assert "Rosters are point-in-time." in snap.banner
    assert "Baskets are not versioned" not in snap.banner
    assert "NOT the record" in snap.banner  # the recompute caveat still always rides
    assert snap.roster_fallback_theses == 0 and snap.roster_source_note is None


def test_the_banner_NAMES_the_fallback_when_a_thesis_recomputed_on_todays_basket():
    """The honest residual: a window predating the snapshot table replays on the live roster. That is the
    right behavior (#9 â€” never blank a basket for want of history) but it must be SAID, per run and
    quantitatively, in the F11 voice: a recompute, never the recorded call."""
    note = "2 of 5 replayed theses recomputed on TODAY's basket for 300 session(s) — none existed"
    snap = _build([], {_TID: []}, record_began=None)
    with_fallback = build_snapshot(
        {_TID: []},
        [],
        thesis_meta={_TID: ThesisMeta(tenant_id=None, name="T", ticker="DEVCO", basket_size=1)},
        window_start=date(2025, 7, 9),
        window_end=date(2026, 7, 9),
        pin=_PIN,
        generated_at=_PIN,
        matured_asof=date(2026, 7, 12),
        record_began=None,
        roster_fallback_theses=2,
        roster_source_note=note,
    )

    # this note starts with a DIGIT, so sentence-casing is a no-op and it rides verbatim — the "all N…"
    # shape, which does get cased, is pinned by test_the_roster_clause_is_SENTENCE_cased_* below
    assert note in with_fallback.banner
    assert "Rosters are point-in-time." not in with_fallback.banner  # the clean claim is NOT made
    assert with_fallback.roster_fallback_theses == 2
    assert with_fallback.roster_source_note == note
    assert snap.banner != with_fallback.banner  # the sentence is per-RUN, not boilerplate


def test_an_artifact_written_BEFORE_F4_still_validates():
    """The panel reads whatever `latest.json` is on disk, and the operator's newest one predates this
    change. The two fields are DEFAULTED so an old artifact parses to "nothing to report" â€” the honest
    value for a run that could not have known â€” instead of failing validation and blanking the panel
    (`available:false` is supposed to mean "no artifact", never "a schema moved")."""
    from scoreboard.schema import ReplaySnapshot  # local, matching this file's own convention

    old = _build([], {_TID: []}, record_began=None).model_dump(mode="json")
    del old["roster_fallback_theses"]
    del old["roster_source_note"]

    reparsed = ReplaySnapshot.model_validate(old)

    assert reparsed.roster_fallback_theses == 0
    assert reparsed.roster_source_note is None


def test_the_roster_clause_is_SENTENCE_cased_without_flattening_TODAY():
    """The banner puts the roster note after a full stop, and the note is composed lowercase (it also
    rides a run-report line mid-sentence) — so "…NOT the record. all 10 replayed theses…" read as a broken
    sentence on the staged dev artifact. Sentence-cased on the FIRST CHARACTER ONLY: `str.capitalize()`
    would lowercase the rest and turn "TODAY's basket" into "today's basket", destroying the emphasis that
    is the entire point of the word."""
    note = "all 10 replayed theses recomputed on TODAY's basket for 120 session(s)"
    snap = build_snapshot(
        {_TID: []},
        [],
        thesis_meta={_TID: ThesisMeta(tenant_id=None, name="T", ticker="DEVCO", basket_size=1)},
        window_start=date(2026, 6, 15),
        window_end=date(2026, 7, 9),
        pin=_PIN,
        generated_at=_PIN,
        matured_asof=date(2026, 7, 12),
        record_began=None,
        roster_fallback_theses=10,
        roster_source_note=note,
    )

    assert "NOT the record. All 10 replayed theses" in snap.banner
    assert "TODAY's basket" in snap.banner  # not flattened to "today's"
    assert snap.roster_source_note == note  # the artifact keeps the verbatim, uncased note

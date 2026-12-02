"""Band 03 S5 — the SC 13D activist-stake CONVICTION trigger (pure score + the master switch + the
full-pipeline standing guard). No DB: the pure ``score`` takes fact rows directly; ``detect`` is
exercised through a stub pit; the two-key gate runs the REAL pipeline (``assemble_from_pit`` ->
every registered detector) over a COMPLETE in-memory point-in-time fake.

The REAL instances (test-honesty — cited filings, fixed timestamps, no fitting):

- the GOLDEN: atai's ORIGINAL SC 13D about COMPASS Pathways (CMPS, an answer-key basket member) —
  accession 0001193125-21-171001, filed 2021-05-24, ATAI Life Sciences B.V. (CIK 0001840904);
- the fork-4 proof: the real SCHEDULE 13D/A accession 0001140361-26-005810 (filed 2026-02-17,
  AtaiBeckley Inc., 4.96% — a sell-down BELOW 5%) must NOT fire a fresh CORE at a 2026 asof;
- the negative: MindMed's real tape holds ONLY 13G-family rows — the detector fires nothing.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID

from db.session import DEFAULT_TENANT_ID
from domain.config import DEFAULT_CONFIG
from domain.enums import Grade, Kind, Role, State
from domain.trading_days import next_scheduled_day
from ingest.edgar.submissions import SCHEDULE13_D_FORMS, SCHEDULE13_G_FORMS
from pipeline.core import assemble_from_pit
from signals import activist_stake
from signals.base import window_prices
from tests.calls.factories import ASOF, SID, make_thesis

_ON = DEFAULT_CONFIG.model_copy(update={"activist_stake_enabled": True})
# the holder screen (option A, 2026-10-28) explicitly OFF — for the tests of mechanisms the screen does not touch
# (the switch enrichment on the real 65.1% GEMI 13D, which the screen now sets aside as a control holder)
_NO_SCREEN = DEFAULT_CONFIG.model_copy(update={"activist_affiliate_screen": False})
_LIVENESS = DEFAULT_CONFIG.activist_13d_liveness_days
_KNOWN = datetime(2027, 1, 1, tzinfo=timezone.utc)

# The real CMPS × atai episode (cited; see the module docstring).
_CMPS_13D_ACC = "0001193125-21-171001"
_CMPS_13DA_ACC = "0001140361-26-005810"


def _fact(
    accession="ACC-13D",
    form="SC 13D",
    filed=ASOF,
    filer_cik="0001111111",
    filer_name="Activist Fund LP",
    pct=None,
):
    return {
        "accession": accession,
        "form": form,
        "filer_cik": filer_cik,
        "filer_name": filer_name,
        "pct_owned": pct,
        "filed": filed,
        "source_ref": f"https://www.sec.gov/Archives/edgar/data/1/{accession}-index.htm",
        "valid_from": filed,
    }


def _real_cmps_original(filed=date(2021, 5, 24)):
    return _fact(
        accession=_CMPS_13D_ACC,
        form="SC 13D",
        filed=filed,
        filer_cik="0001840904",
        filer_name="ATAI Life Sciences B.V.",
    )


def _real_cmps_exit_amendment():
    return _fact(
        accession=_CMPS_13DA_ACC,
        form="SCHEDULE 13D/A",
        filed=date(2026, 2, 17),
        filer_cik="0002081043",
        filer_name="AtaiBeckley Inc.",
        pct=4.96,
    )


# --- the pure score ---------------------------------------------------------------------------------


def test_an_evening_13d_fires_the_night_it_appeared_and_its_label_keeps_the_filing_date():
    """F7: a 13D accepted the evening before its filing date fires that night (``asof`` = ``valid_from``) and is
    worded with SEC's filing date (``filed``), in the label and the provenance."""
    evening = ASOF - timedelta(days=1)
    f = {**_fact(pct=5.6), "valid_from": evening}
    e = activist_stake.score([f], SID, evening)
    assert e is not None and e.asof == evening
    assert f"(filed {ASOF.isoformat()})" in e.label and evening.isoformat() not in e.label
    assert e.provenance[0].detail["filed"] == ASOF.isoformat()


def test_13d_original_fires_a_core_conviction_from_the_dials():
    e = activist_stake.score([_fact(pct=5.6)], SID, ASOF)
    assert e is not None and e.fired
    assert e.role is Role.ENTRY_TRIGGER and e.kind is Kind.ACTIVIST_STAKE
    assert e.grade is Grade.CORE  # fixed in the detector — structural, capital-committed intent
    assert e.score == DEFAULT_CONFIG.activist_13d_score  # the [PROPOSED] dial, never hardcoded
    assert e.alpha_liveness_days == _LIVENESS
    assert e.asof == ASOF  # fire date = the ORIGINAL's filing date
    assert "SC 13D" in e.label and "Activist Fund LP" in e.label and "5.6% of class" in e.label
    (p,) = e.provenance
    assert p.source == "schedule13" and p.ref == "ACC-13D"
    assert p.detail["form"] == "SC 13D" and p.detail["filer_name"] == "Activist Fund LP"
    assert p.detail["index_url"].endswith("-index.htm")  # checkable source (#6)


def test_renamed_era_schedule_13d_fires_identically():
    """The rename trap's detector half: a post-2024-12 "SCHEDULE 13D" original is the same event."""
    e = activist_stake.score([_fact(form="SCHEDULE 13D")], SID, ASOF)
    assert e is not None and e.grade is Grade.CORE and "SCHEDULE 13D" in e.label


def test_13g_family_never_fires():
    """FORK 3 (operator-confirmed): 13G = passive — mostly index-fund plumbing (measured ~2
    originals/yr/name). It stays ON the tape (#9) but fires NOTHING, either naming era."""
    for form in ("SC 13G", "SC 13G/A", "SCHEDULE 13G", "SCHEDULE 13G/A"):
        assert activist_stake.score([_fact(form=form)], SID, ASOF) is None, form


def test_amendment_never_fires_or_reanchors():
    """FORK 4 (operator-confirmed): a 13D/A is direction-blind (increase, sell-down, and exit file
    identically) — an amendment alone fires nothing, and a fresh /A must NOT re-anchor a stale
    original back to life."""
    for form in ("SC 13D/A", "SCHEDULE 13D/A"):
        assert activist_stake.score([_fact(form=form)], SID, ASOF) is None, form
    stale_original = _fact(filed=ASOF - timedelta(days=_LIVENESS + 40))
    fresh_amendment = _fact(accession="ACC-A", form="SC 13D/A", filed=ASOF)
    assert activist_stake.score([stale_original, fresh_amendment], SID, ASOF) is None


def test_real_cmps_atai_golden_fires_on_the_original():
    """THE GOLDEN: the real atai SC 13D about CMPS, scored inside its window (asof 2021-06-15) —
    a CORE Key-1 conviction with the real accession + filer in the provenance."""
    e = activist_stake.score([_real_cmps_original()], SID, date(2021, 6, 15))
    assert e is not None and e.fired and e.grade is Grade.CORE
    assert e.asof == date(2021, 5, 24)
    assert "ATAI Life Sciences B.V." in e.label
    assert [p.ref for p in e.provenance] == [_CMPS_13D_ACC]


def test_real_cmps_exit_amendment_must_not_fire_today():
    """FORK 4 ON THE REAL DATA: CMPS's tape today = the 2021 original (long stale) + the real
    2026-02-17 SCHEDULE 13D/A reporting 4.96% — a sell-down BELOW 5%. Latest-wins-including-/A
    would fire a fresh CORE on an exit filing; the original-anchor rule fires NOTHING."""
    tape = [_real_cmps_original(), _real_cmps_exit_amendment()]
    assert activist_stake.score(tape, SID, date(2026, 8, 18)) is None


def test_real_mindmed_13g_tape_fires_nothing():
    """The negative instance: MindMed (CIK 1813814) has NO 13D in its entire submissions history —
    only 13G-family rows (verified live 2026-08-18; the famous FCM MM Holdings campaign was DFAN14A
    proxy material, never a 13D). Two real rows from that tape fire nothing."""
    # real accessions + forms + dates from the live tape; the filers are irrelevant to the fire
    # decision (form type is the whole rule) and unasserted here, so they stay None — no fabricated
    # identity on a real accession.
    tape = [
        _fact(
            accession="0000938206-26-000012",
            form="SCHEDULE 13G",
            filed=date(2026, 2, 17),
            filer_cik=None,
            filer_name=None,
        ),
        _fact(
            accession="0002012383-24-003562",
            form="SC 13G",
            filed=date(2024, 11, 8),
            filer_cik=None,
            filer_name=None,
        ),
    ]
    assert activist_stake.score(tape, SID, date(2026, 8, 18)) is None


def test_liveness_needs_the_next_session_inside_the_horizon():
    """F3: live while the session after the as-of is inside the window; a window ending on the as-of
    itself has no session left, so it is out."""
    at_horizon = _fact(filed=next_scheduled_day(ASOF) - timedelta(days=_LIVENESS))
    assert activist_stake.score([at_horizon], SID, ASOF) is not None
    stale = _fact(filed=ASOF - timedelta(days=_LIVENESS))
    assert activist_stake.score([stale], SID, ASOF) is None


def test_future_filed_fact_is_invisible_no_lookahead():
    """A pure-score honesty re-check (the as-of read already guarantees it live): a filing dated
    after asof contributes nothing."""
    assert activist_stake.score([_fact(filed=ASOF + timedelta(days=1))], SID, ASOF) is None


def test_most_recent_live_original_wins_and_the_episode_rides_provenance():
    """Two live originals: the most recent anchors the fire (accession tiebreak deterministic);
    the fired EPISODE — the anchor + the amendments from it forward — rides the provenance (#6),
    while the older separate episode does not."""
    old = _fact(accession="ACC-OLD", filed=ASOF - timedelta(days=100))
    new = _fact(accession="ACC-NEW", filed=ASOF - timedelta(days=10))
    amendment = _fact(accession="ACC-NEW-A", form="SC 13D/A", filed=ASOF - timedelta(days=5))
    e = activist_stake.score([amendment, old, new], SID, ASOF)
    assert e is not None and e.asof == ASOF - timedelta(days=10)
    assert [p.ref for p in e.provenance] == ["ACC-NEW", "ACC-NEW-A"]  # sorted, episode-scoped


# --- the data-quality screen (measured 2026-08-19: ~9% of live originals are mis-attributed) ---------
# Real, cited instances (test-honesty — no fabricated shapes to force an outcome):
#  - UEC: a SCHEDULE 13D (acc 0001437749-26-024641, filed 2026-07-28) whose filer_cik == URANIUM ENERGY
#    CORP's OWN cik 0001334933 (7.7%) — the ingest fanned a filing onto the wrong subject (self-filed).
#  - GameStop's SCHEDULE 13D (acc 0001193125-26-202465, filer 0001326380, filed 2026-05-04) fanned onto
#    both GME (self) and EBAY at 0.01% of class — statutorily impossible for a 13D (requires >5%).


def test_self_filed_13d_is_screened_from_the_fire():
    """RULE (a) self-filed: the real UEC SCHEDULE 13D whose filer_cik equals the SUBJECT's own cik
    (0001334933) does NOT anchor a fire — a company is never its own 13D subject. pct 7.7 (≥5) is fine,
    so this isolates the self-filed half; and it FIRES when the subject is a different company, proving
    the screen is targeted, not a blanket veto."""
    uec_self = _fact(
        accession="0001437749-26-024641",
        form="SCHEDULE 13D",
        filed=date(2026, 7, 28),
        filer_cik="0001334933",
        filer_name="URANIUM ENERGY CORP",
        pct=7.7,
    )
    asof = date(2026, 8, 18)
    assert activist_stake.score([uec_self], SID, asof, subject_cik="0001334933") is None
    assert activist_stake.score([uec_self], SID, asof, subject_cik="0009999999") is not None


def test_self_filed_screen_is_leading_zero_insensitive():
    """EDGAR pads CIKs to 10 digits inconsistently: a filer '1334933' and a subject '0001334933' are the
    SAME company. The screen normalizes both (the insider issuer-self precedent) so the pad can't smuggle
    a self-filing through."""
    row = _fact(filer_cik="1334933", pct=8.0)
    assert activist_stake.score([row], SID, ASOF, subject_cik="0001334933") is None


def test_sub_five_pct_13d_is_screened_from_the_fire():
    """RULE (b) statutorily-impossible ownership: GameStop's real 13D fanned onto EBAY at 0.01% of class
    — a 13D requires >5%, so a 0.01% cover is a mis-fan, never a real crossing. Screened whether or not a
    (different) subject cik resolves, since rule (b) reads only the fact row."""
    ebay_misfan = _fact(
        accession="0001193125-26-202465",
        form="SCHEDULE 13D",
        filed=date(2026, 5, 4),
        filer_cik="0001326380",
        filer_name="GameStop Corp.",
        pct=0.01,
    )
    asof = date(2026, 6, 1)
    # eBay's cik (≠ the GameStop filer) → rule (a) can't apply; rule (b) screens it.
    assert activist_stake.score([ebay_misfan], SID, asof, subject_cik="0001065088") is None
    # and with NO subject cik resolved (the replay-mirror path), the pure sub-5% half still screens it.
    assert activist_stake.score([ebay_misfan], SID, asof, subject_cik=None) is None


def test_exactly_five_pct_is_kept_the_threshold_is_below_not_at():
    """The screen is ``< 5.0``, not ``<= 5.0``: a 13D reporting EXACTLY 5% (the real LRHC 2026-06-23 at
    5%) is a legitimate crossing and FIRES. Off-by-one honesty on the statutory threshold."""
    e = activist_stake.score([_fact(pct=5.0)], SID, ASOF, subject_cik="0009999999")
    assert e is not None and e.grade is Grade.CORE


def test_null_pct_valid_shape_original_still_fires_recall():
    """RECALL-SACRED (#9): a valid-shape 13D with an UNPARSED pct (NULL), filer ≠ subject, STILL fires a
    CORE. An unparsed value is not an invalid one — the screen never drops a real crossing on absence.
    """
    e = activist_stake.score(
        [_fact(filer_cik="0001111111", pct=None)], SID, ASOF, subject_cik="0009999999"
    )
    assert e is not None and e.grade is Grade.CORE


def test_normal_13d_filer_differs_from_subject_fires_core():
    """The happy path with a subject resolved: filer ≠ subject, pct ≥ 5 → the screen passes it and it
    fires a CORE (the real RLBY shape: 7.01%). Proves the screen doesn't over-reach a clean original.
    """
    e = activist_stake.score(
        [_fact(filer_cik="0001111111", pct=7.01)], SID, ASOF, subject_cik="0009999999"
    )
    assert e is not None and e.grade is Grade.CORE and "7.01% of class" in e.label


def test_detect_resolves_subject_cik_from_the_master_and_screens_self_filed():
    """THE WIRING: detect() resolves the subject's own cik via pit.security_cik (the master read) and
    passes it to the screen. A self-filed tape (filer == the resolved subject cik) fires NOTHING through
    the full detect path with the switch ON; the SAME tape under a different subject cik fires."""
    self_filed = [_fact(filer_cik="0001334933", pct=7.7)]
    pit_self = SimpleNamespace(
        activist_stake_facts=lambda sid: [dict(f) for f in self_filed],
        security_cik=lambda sid: "0001334933",
        insider_txns=lambda sid: [],  # the holder screen's Form 4 read (no rows here)
    )
    assert activist_stake.detect(pit_self, SID, ASOF, _ON) is None

    pit_other = SimpleNamespace(
        activist_stake_facts=lambda sid: [dict(f) for f in self_filed],
        security_cik=lambda sid: "0009999999",
        insider_txns=lambda sid: [],
    )
    assert activist_stake.detect(pit_other, SID, ASOF, _ON) is not None


def test_master_switch_now_defaults_on_but_still_gates_detect():
    """The switch is now LIVE by default (activist_stake_enabled=True, ratified on the 2026-08-20
    clean re-measure: 29 clean warm fires -> 10 arms, <=4/thesis, every survivor a real 13D) —
    ``detect`` FIRES under DEFAULT_CONFIG. Explicitly OFF it still no-ops WITHOUT reading the pit
    (the throwing accessor proves it never runs); the pure ``score`` above ignores the switch
    entirely — it takes no cfg (the insider_sell / share_creep precedent)."""
    assert (
        DEFAULT_CONFIG.activist_stake_enabled is True
    )  # the ratified LIVE default (re-measure 2026-08-20)

    off = DEFAULT_CONFIG.model_copy(update={"activist_stake_enabled": False})
    pit_off = SimpleNamespace(
        activist_stake_facts=lambda sid: (_ for _ in ()).throw(AssertionError("pit read while OFF"))
    )
    assert (
        activist_stake.detect(pit_off, SID, ASOF, off) is None
    )  # OFF -> no-op, never reads the pit

    assert activist_stake.score([_fact()], SID, ASOF) is not None  # score is ungated (takes no cfg)

    pit_on = SimpleNamespace(
        activist_stake_facts=lambda sid: [_fact()],
        security_cik=lambda sid: None,  # detect now also resolves the subject cik for the screen
        insider_txns=lambda sid: [],  # ... and reads the subject's Form 4 rows for the holder screen
    )
    e = activist_stake.detect(pit_on, SID, ASOF, DEFAULT_CONFIG)  # LIVE default -> fires
    assert e is not None and e.kind is Kind.ACTIVIST_STAKE


def test_activist_kind_inherits_conviction_membership():
    """The wiring claim: Kind.ACTIVIST_STAKE ∈ conviction_kinds (co-location arming) AND ∈
    own_conviction_kinds (the is_own ranking) — the derived property inherits it automatically,
    with zero assembler edits."""
    assert Kind.ACTIVIST_STAKE in DEFAULT_CONFIG.conviction_kinds
    assert Kind.ACTIVIST_STAKE in DEFAULT_CONFIG.own_conviction_kinds


def test_detector_13d_forms_match_the_ingest_constant():
    """The drift pin: the detector keeps the 13D-family strings as a LOCAL literal (the share_creep
    no-ingest-import convention) — this asserts it can never drift from the ingest's set."""
    assert activist_stake._13D_FORMS == SCHEDULE13_D_FORMS


def test_detector_13g_forms_match_the_ingest_constant():
    """The 13G drift pin (the switch reads the passive side off the same tape): the detector's local
    ``_13G_FORMS`` literal can never drift from the ingest's ``SCHEDULE13_G_FORMS``."""
    assert activist_stake._13G_FORMS == SCHEDULE13_G_FORMS


# --- the 13G→13D switch enrichment (real, cited: Gemini escalation + QNTM re-classification) ---------
# Gemini (subject CIK 0002055592): Winklevoss Capital Fund LLC (0002085726) filed a passive SCHEDULE
# 13G (0001104659-25-112696, 2025-11-14) then a SCHEDULE 13D (0001193125-26-229103, 2026-05-18, 65.1%)
# — ~185 days later (verified live 2026-08-20). QNTM (subject 0001771885): Malone Wealth Ventures LLC
# (0002072045) filed a SCHEDULE 13G (0002072045-25-000001, 2025-06-11) then a SCHEDULE 13D
# (0002072045-25-000002, 2025-06-12, 14.6%) ONE DAY later — a re-classification, not an escalation.
_GEMI_SUBJECT, _GEMI_FILER = "0002055592", "0002085726"
_QNTM_SUBJECT, _QNTM_FILER = "0001771885", "0002072045"


def _gemi_13g():
    return _fact(
        accession="0001104659-25-112696",
        form="SCHEDULE 13G",
        filed=date(2025, 11, 14),
        filer_cik=_GEMI_FILER,
        filer_name="Winklevoss Capital Fund, LLC",
        pct=None,
    )


def _gemi_13d():
    return _fact(
        accession="0001193125-26-229103",
        form="SCHEDULE 13D",
        filed=date(2026, 5, 18),
        filer_cik=_GEMI_FILER,
        filer_name="Winklevoss Capital Fund, LLC",
        pct=65.1,
    )


def test_13g_to_13d_switch_enriches_the_fire_real_gemi():
    """THE SWITCH on real data: the Winklevoss 13G → 13D escalation enriches the fired CORE — the label
    names the prior 13G's date and the 13G rides AHEAD of the 13D in the provenance (#6). The AFFILIATE
    EDGE (a Winklevoss vehicle → the Winklevoss exchange, 65.1%) used to read as a switch though it is a
    governance reshuffle; the holder screen (ON by default since 2026-10-28) now sets it aside as a
    control holder (``test_the_real_gemi_13d_is_a_control_holder_the_affiliate_edge_handled``), so the
    switch MECHANISM is exercised here with the screen OFF — the enrichment logic itself is unchanged.
    """
    e = activist_stake.score(
        [_gemi_13g(), _gemi_13d()], SID, date(2026, 6, 1), _NO_SCREEN, subject_cik=_GEMI_SUBJECT
    )
    assert e is not None and e.grade is Grade.CORE
    assert e.asof == date(2026, 5, 18)  # the 13D anchors the fire
    assert "65.1% of class" in e.label  # the base fire label is intact
    assert "ESCALATED from a prior 13G passive stake filed 2025-11-14" in e.label
    assert [p.ref for p in e.provenance] == [
        "0001104659-25-112696",  # the prior 13G, first
        "0001193125-26-229103",  # then the firing 13D
    ]


def test_the_real_gemi_13d_is_a_control_holder_the_affiliate_edge_handled():
    """THE AFFILIATE EDGE, HANDLED: the real Winklevoss Capital Fund SCHEDULE 13D about Gemini
    (0001193125-26-229103, 65.1%) is a control holder under the default holder screen — it does not
    anchor, so the 13G→13D switch can no longer enrich a governance reshuffle into the loudest fire.
    """
    assert DEFAULT_CONFIG.activist_affiliate_screen is True  # the operator-approved default
    tape = [_gemi_13g(), _gemi_13d()]
    assert activist_stake.score(tape, SID, date(2026, 6, 1), subject_cik=_GEMI_SUBJECT) is None
    screened = activist_stake.holder_screen(tape, [], date(2026, 6, 1))
    assert screened["0001193125-26-229103"]["holder"] == "control holder"
    assert screened["0001193125-26-229103"]["basis"]["pct_owned"] == 65.1


def test_one_day_reclassification_is_not_a_switch_real_qntm():
    """THE MIN-GAP GUARD on real data: Malone's 13G → 13D ONE DAY apart is a re-classification, not an
    escalation. The 13D still fires CORE (a real >5% stake) but is NOT enriched (gap 1d < min-gap 30),
    and only the 13D rides the provenance."""
    g13 = _fact(
        accession="0002072045-25-000001",
        form="SCHEDULE 13G",
        filed=date(2025, 6, 11),
        filer_cik=_QNTM_FILER,
        filer_name="Malone Wealth Ventures LLC",
        pct=None,
    )
    d13 = _fact(
        accession="0002072045-25-000002",
        form="SCHEDULE 13D",
        filed=date(2025, 6, 12),
        filer_cik=_QNTM_FILER,
        filer_name="Malone Wealth Ventures LLC",
        pct=14.6,
    )
    e = activist_stake.score([g13, d13], SID, date(2025, 7, 1), subject_cik=_QNTM_SUBJECT)
    assert e is not None and e.grade is Grade.CORE  # the 13D still fires normally
    assert "ESCALATED" not in e.label
    assert [p.ref for p in e.provenance] == ["0002072045-25-000002"]  # only the 13D episode


def test_switch_needs_the_same_filer_a_different_filers_13g_does_not_escalate():
    """The escalation must be the SAME party: a prior 13G by a DIFFERENT filer (Gemini's tape also
    carries a Morgan Creek 13G near the Winklevoss 13D) never creates a switch."""
    other_g = _fact(
        accession="0001213900-25-090099",
        form="SCHEDULE 13G",
        filed=date(2025, 9, 22),
        filer_cik="0001878908",
        filer_name="Morgan Creek",
        pct=None,
    )
    e = activist_stake.score(
        [other_g, _gemi_13d()], SID, date(2026, 6, 1), _NO_SCREEN, subject_cik=_GEMI_SUBJECT
    )
    assert e is not None and "ESCALATED" not in e.label
    assert [p.ref for p in e.provenance] == ["0001193125-26-229103"]


def test_switch_min_gap_is_a_dial_not_a_magic_number():
    """The min-gap is a ``CallConfig`` dial, never hardcoded: raise it above the real Gemini gap and the
    SAME escalation stops counting as a switch (config-driven, the no-magic-number discipline)."""
    wide = _NO_SCREEN.model_copy(update={"activist_switch_min_gap_days": 400})
    e = activist_stake.score(
        [_gemi_13g(), _gemi_13d()], SID, date(2026, 6, 1), wide, subject_cik=_GEMI_SUBJECT
    )
    assert e is not None and e.grade is Grade.CORE and "ESCALATED" not in e.label


def test_switch_ignores_a_mis_attributed_prior_13g():
    """The switch reuses ``_is_misattributed`` so a mis-fanned prior 13G can't fabricate a false
    escalation. A SAME-filer 13G/A reporting a sub-5% stake (a sell-down BELOW the >5% threshold — a
    stake-death shape, like the real CMPS 13D/A at 4.96%) is screened, so the clean outside 13D fires
    WITHOUT the switch enrichment even though the filer CIKs match and the gap is wide."""
    sub5_g = _fact(
        accession="ACC-SUB5-G",
        form="SCHEDULE 13G/A",
        filed=date(2025, 11, 14),
        filer_cik=_GEMI_FILER,
        filer_name="Winklevoss Capital Fund, LLC",
        pct=4.0,
    )
    e = activist_stake.score(
        [sub5_g, _gemi_13d()], SID, date(2026, 6, 1), _NO_SCREEN, subject_cik=_GEMI_SUBJECT
    )
    assert e is not None and e.grade is Grade.CORE and "ESCALATED" not in e.label


# --- the activist EXIT termination (Item 4, flag-guarded; LIVE default ON since the 2026-08-21 flip) ---
# THE FIRED HOLDER selling BELOW 5% files a direction-blind /A; when cfg.activist_exit_terminates is ON
# (now the DEFAULT), a SAME-FILER (the anchor's filer) PRESENT sub-5% /A filed AFTER the anchor terminates
# the CORE fire. Screens (mirroring the switch): a DIFFERENT activist's /A, a self-filed (filer==subject)
# /A, and an UNRESOLVED anchor filer never terminate. NULL-safe (#9): only a PRESENT sub-5% pct
# terminates; an unparsed pct or an above-5% /A never does (direction-blindness preserved). The on/off
# configs are pinned EXPLICITLY so each test outlives the default in either direction (the corporate_risk
# / activist_stake_enabled precedent).

_EXIT_ON = DEFAULT_CONFIG.model_copy(update={"activist_exit_terminates": True})
_EXIT_OFF = DEFAULT_CONFIG.model_copy(update={"activist_exit_terminates": False})
_HOLDER = "0001111111"  # the fired holder's filer CIK (the _fact default)
_SUBJECT = "0009999999"  # the subject security's own CIK (a real 13D has filer != subject)


def _live_original(pct=7.0, filer_cik=_HOLDER):
    """A live 13D ORIGINAL (filer ≠ subject, pct ≥ 5) filed 10d before ASOF — inside its liveness window."""
    return _fact(
        accession="ACC-ORIG",
        form="SC 13D",
        filed=ASOF - timedelta(days=10),
        pct=pct,
        filer_cik=filer_cik,
    )


def _amendment(pct, filed=ASOF - timedelta(days=2), filer_cik=_HOLDER):
    return _fact(accession="ACC-A", form="SC 13D/A", filed=filed, pct=pct, filer_cik=filer_cik)


def test_exit_default_now_terminates_a_same_filer_sub5_exit():
    """Item 4 LIVE default (flipped 2026-08-21 after the parse-reliability + prod off-vs-on measures):
    DEFAULT_CONFIG now terminates a same-filer sub-5% exit — the flag defaults ON. Pinned EXPLICITLY on
    DEFAULT_CONFIG so the test outlives the default in either direction (the switch-defaults-on precedent).
    """
    assert DEFAULT_CONFIG.activist_exit_terminates is True  # the ratified LIVE default
    tape = [_live_original(filer_cik=_HOLDER), _amendment(pct=4.0, filer_cik=_HOLDER)]
    assert activist_stake.score(tape, SID, ASOF, DEFAULT_CONFIG, subject_cik=_SUBJECT) is None


def test_exit_flag_explicitly_off_is_byte_identical_a_sub5_amendment_does_not_terminate():
    """Item 4 flag EXPLICITLY OFF (no longer the default since the 2026-08-21 flip — re-pointed at an
    explicit-off config, the corporate_risk / activist_stake_enabled precedent): a same-filer present
    sub-5% /A after the anchor changes NOTHING — the CORE fires exactly as pre-Item-4, and the /A merely
    rides the provenance (an ordinary episode amendment). The guard short-circuits on the flag, so the
    disabled path is byte-identical to pre-flip behavior."""
    tape = [_live_original(), _amendment(pct=4.0)]
    off = activist_stake.score(tape, SID, ASOF, _EXIT_OFF, subject_cik=_SUBJECT)
    assert off is not None and off.grade is Grade.CORE  # still fires with the flag explicitly off
    assert off.asof == ASOF - timedelta(days=10)  # anchored on the original, unchanged
    assert [p.ref for p in off.provenance] == [
        "ACC-ORIG",
        "ACC-A",
    ]  # /A rides provenance as pre-flip


def test_exit_flag_on_same_filer_sub5_amendment_terminates_the_fire():
    """Item 4 flag ON (a): a SAME-FILER (the anchor's filer) PRESENT sub-5% /A filed after the anchor is a
    real sell-below-5% exit — the CORE fire TERMINATES (returns None) instead of staying live the full
    180d liveness window."""
    tape = [_live_original(filer_cik=_HOLDER), _amendment(pct=4.0, filer_cik=_HOLDER)]
    assert activist_stake.score(tape, SID, ASOF, _EXIT_ON, subject_cik=_SUBJECT) is None


def test_exit_flag_on_a_different_filer_sub5_amendment_does_not_terminate():
    """Item 4 flag ON (b): a DIFFERENT activist's sub-5% /A on the same (multi-filer) subject is NOT the
    fired holder selling down — it must not terminate the anchor's fire (the same-filer screen, mirroring
    the 13G→13D switch)."""
    tape = [_live_original(filer_cik=_HOLDER), _amendment(pct=4.0, filer_cik="0002222222")]
    e = activist_stake.score(tape, SID, ASOF, _EXIT_ON, subject_cik=_SUBJECT)
    assert e is not None and e.grade is Grade.CORE  # a different filer's /A never terminates


def test_exit_flag_on_a_self_filed_sub5_amendment_does_not_terminate():
    """Item 4 flag ON (c): a self-filed (filer == subject) sub-5% /A is a mis-attributed row, not the
    holder's exit — the SAME-FILER screen handles it (subject ≠ the legit non-subject anchor filer), so
    it never terminates WITHOUT reusing _is_misattributed (whose sub-5% branch would wrongly screen a
    LEGITIMATE sub-5% exit /A)."""
    tape = [_live_original(filer_cik=_HOLDER), _amendment(pct=4.0, filer_cik=_SUBJECT)]
    e = activist_stake.score(tape, SID, ASOF, _EXIT_ON, subject_cik=_SUBJECT)
    assert e is not None and e.grade is Grade.CORE  # self-filed /A ≠ the anchor's filer -> no exit


def test_exit_flag_on_a_null_filer_anchor_never_terminates_recall():
    """Item 4 flag ON (d): an UNRESOLVED (NULL) anchor filer can't be matched to an exit /A, so the fire
    never terminates (recall-safe #9 — no fabricated exit from an absent CIK, the switch's precedent).
    The original still fires (a NULL filer with pct ≥ 5 is not mis-attributed)."""
    tape = [_live_original(filer_cik=None), _amendment(pct=4.0, filer_cik=_HOLDER)]
    e = activist_stake.score(tape, SID, ASOF, _EXIT_ON, subject_cik=_SUBJECT)
    assert e is not None and e.grade is Grade.CORE  # NULL anchor filer -> can't assert an exit


def test_exit_flag_on_a_null_pct_amendment_never_terminates_recall():
    """Item 4 NULL-SAFE (#9): with the flag ON, a same-filer /A with an UNPARSED (NULL) pct NEVER asserts
    exit — the CORE still fires. Unparsed != exit; the terminate path never drops a real stake on absence.
    """
    tape = [_live_original(), _amendment(pct=None)]
    e = activist_stake.score(tape, SID, ASOF, _EXIT_ON, subject_cik=_SUBJECT)
    assert e is not None and e.grade is Grade.CORE


def test_exit_flag_on_an_above5_amendment_never_terminates_direction_blind():
    """Item 4 direction-blindness preserved on the fire side: with the flag ON, a same-filer /A reporting
    an INCREASE (above 5%) never terminates — only a sub-5% exit does. An add is not an exit."""
    tape = [_live_original(), _amendment(pct=8.0)]
    e = activist_stake.score(tape, SID, ASOF, _EXIT_ON, subject_cik=_SUBJECT)
    assert e is not None and e.grade is Grade.CORE


def test_exit_flag_on_ignores_a_sub5_amendment_that_predates_the_anchor():
    """Item 4 post-date guard: a same-filer sub-5% /A that PRE-dates the fire anchor (amending an older,
    superseded original) never terminates the fresh anchor's fire — only an exit AFTER the crossing does.
    """
    old_amend = _fact(
        accession="ACC-OLD-A",
        form="SC 13D/A",
        filed=ASOF - timedelta(days=40),
        pct=3.0,
        filer_cik=_HOLDER,
    )
    tape = [_live_original(pct=7.0), old_amend]  # the /A (ASOF-40) predates the ASOF-10 anchor
    e = activist_stake.score(tape, SID, ASOF, _EXIT_ON, subject_cik=_SUBJECT)
    assert e is not None and e.grade is Grade.CORE


def test_exit_flag_on_newer_exited_13d_does_not_silence_older_active_activist():
    """A newer 13D whose filer exited < 5% via a 13D/A is excluded before choosing the anchor so an
    earlier, still-active 13D by another activist stays live and the exited episode still rides provenance.
    """
    activist_a = _fact(
        accession="ACC-A-13D",
        form="SC 13D",
        filed=ASOF - timedelta(days=40),
        filer_cik="0001111111",
        filer_name="Activist A LP",
        pct=7.5,
    )
    activist_b = _fact(
        accession="ACC-B-13D",
        form="SC 13D",
        filed=ASOF - timedelta(days=15),
        filer_cik="0002222222",
        filer_name="Activist B LP",
        pct=6.2,
    )
    activist_b_exit = _fact(
        accession="ACC-B-EXIT",
        form="SC 13D/A",
        filed=ASOF - timedelta(days=5),
        filer_cik="0002222222",
        filer_name="Activist B LP",
        pct=4.1,
    )
    e = activist_stake.score(
        [activist_a, activist_b, activist_b_exit], SID, ASOF, _EXIT_ON, subject_cik=_SUBJECT
    )
    assert e is not None and e.grade is Grade.CORE
    assert e.asof == ASOF - timedelta(days=40)
    assert "Activist A LP" in e.label
    assert [p.ref for p in e.provenance] == ["ACC-A-13D", "ACC-B-13D", "ACC-B-EXIT"]


def test_exit_flag_on_same_activist_reentry_still_fires_and_later_exit_returns_none():
    """Same activist exiting an older 13D and re-entering with a newer 13D fires on the newer filing;
    exiting again after the newer filing terminates the fire."""
    old_entry = _fact(
        accession="ACC-A-OLD",
        form="SC 13D",
        filed=ASOF - timedelta(days=60),
        filer_cik=_HOLDER,
        filer_name="Activist A LP",
        pct=6.0,
    )
    old_exit = _fact(
        accession="ACC-A-OLD-EXIT",
        form="SC 13D/A",
        filed=ASOF - timedelta(days=40),
        filer_cik=_HOLDER,
        filer_name="Activist A LP",
        pct=3.5,
    )
    reentry = _fact(
        accession="ACC-A-NEW",
        form="SC 13D",
        filed=ASOF - timedelta(days=10),
        filer_cik=_HOLDER,
        filer_name="Activist A LP",
        pct=7.0,
    )
    e = activist_stake.score(
        [old_entry, old_exit, reentry], SID, ASOF, _EXIT_ON, subject_cik=_SUBJECT
    )
    assert e is not None and e.grade is Grade.CORE
    assert e.asof == ASOF - timedelta(days=10)
    assert [p.ref for p in e.provenance] == ["ACC-A-NEW"]

    new_exit = _fact(
        accession="ACC-A-NEW-EXIT",
        form="SC 13D/A",
        filed=ASOF - timedelta(days=2),
        filer_cik=_HOLDER,
        filer_name="Activist A LP",
        pct=4.2,
    )
    assert (
        activist_stake.score(
            [old_entry, old_exit, reentry, new_exit], SID, ASOF, _EXIT_ON, subject_cik=_SUBJECT
        )
        is None
    )


# --- the two-key gate + the standing guard (the REAL pipeline over a COMPLETE fake) -----------------

# A flat 50.0 base long enough for the 52-week detectors, then one 65.0 close on 3x volume — the
# breakout confirmation bar (the dearm-replay arc's shape). Without the spike the tape is flat and
# NO confirmation exists.
_FLAT = [50.0] * 260
_VOLS = [1000.0] * 260


def _bars(spike: bool):
    closes = _FLAT + ([65.0] if spike else [])
    vols = _VOLS + ([3000.0] if spike else [])
    n = len(closes)
    return [
        {"d": ASOF - timedelta(days=(n - 1 - i)), "close": c, "high": c, "low": c, "volume": v}
        for i, (c, v) in enumerate(zip(closes, vols))
    ]


class _PIT:
    """A COMPLETE ``SignalPointInTimeData`` fake — every protocol accessor implemented. THE
    STANDING GUARD (the corporate_risk-flip lesson): ``assemble_from_pit`` with the switch ON runs
    EVERY registered detector against this fake, so a protocol accessor missing from a test double
    AttributeErrors HERE in CI today, not at the future flip."""

    def __init__(self, asof: date, *, stakes=(), bars=(), subject_cik=None) -> None:
        self.asof = asof
        self.known_at = _KNOWN
        self.tenant_id = DEFAULT_TENANT_ID
        self._stakes = list(stakes)
        self._bars = list(bars)
        self._subject_cik = subject_cik

    def insider_txns(self, security_id: UUID) -> list[dict]:
        return []

    def price_history(self, security_id: UUID, lookback_days: int | None = None) -> list[dict]:
        rows = [dict(b) for b in self._bars if b["d"] <= self.asof]
        return window_prices(rows, self.asof, lookback_days)

    def dilution_facts(self, security_id: UUID) -> list[dict]:
        return []

    def catalyst_facts(self, security_id: UUID) -> list[dict]:
        return []

    def fundamentals_facts(self, security_id: UUID) -> list[dict]:
        return []

    def corporate_event_facts(self, security_id: UUID) -> list[dict]:
        return []

    def activist_stake_facts(self, security_id: UUID) -> list[dict]:
        return [dict(f) for f in self._stakes if f["valid_from"] <= self.asof]

    def thesis_catalyst_facts(self, thesis_id: UUID) -> list[dict]:
        return []

    def security_name(self, security_id: UUID) -> str | None:
        return None

    def security_cik(self, security_id: UUID) -> str | None:
        return self._subject_cik

    def split_events(self, security_id: UUID) -> list[dict]:
        return []  # no split listed (S2)


def test_two_key_gate_a_13d_alone_warms_and_arms_only_with_a_colocated_breakout():
    """The two-key gate through the REAL pipeline: a live 13D conviction alone WARMS (never arms);
    with a co-located volume-backed breakout it ARMS (``_ON`` now equals the live DEFAULT_CONFIG —
    the switch defaults ON since the 2026-08-20 flip). And the INERT proof, re-pointed at an
    EXPLICITLY-OFF config now that OFF is no longer the default: the same stake tape contributes
    nothing — flat tape reads INCUBATING, breakout tape reads exactly what a no-stake basket reads.
    """
    thesis = make_thesis()
    stakes = [_fact(filed=ASOF - timedelta(days=10))]

    # Key 1 alone — a live 13D on a flat tape: WARMING, never armed.
    warm = assemble_from_pit(_PIT(ASOF, stakes=stakes, bars=_bars(spike=False)), thesis, ASOF, _ON)
    assert warm.state is State.WARMING
    assert Kind.ACTIVIST_STAKE in {t.kind for t in warm.triggers_fired}

    # Key 1 + a co-located Key 2 (the breakout bar): ARMED.
    armed = assemble_from_pit(_PIT(ASOF, stakes=stakes, bars=_bars(spike=True)), thesis, ASOF, _ON)
    assert armed.state is State.ARMED
    assert Kind.ACTIVIST_STAKE in {t.kind for t in armed.triggers_fired}

    # INERT when EXPLICITLY OFF: with the detector disabled the stake tape changes NOTHING (the
    # switch now defaults ON, so the disabled proof runs against an explicit-off config) — the flat
    # card reads INCUBATING (no trigger at all), and the breakout card equals the card a stake-free
    # basket produces (state AND fired-trigger kinds identical; the detector is genuinely gated).
    off = DEFAULT_CONFIG.model_copy(update={"activist_stake_enabled": False})
    off_flat = assemble_from_pit(
        _PIT(ASOF, stakes=stakes, bars=_bars(spike=False)), thesis, ASOF, off
    )
    assert off_flat.state is State.INCUBATING
    off_spike = assemble_from_pit(
        _PIT(ASOF, stakes=stakes, bars=_bars(spike=True)), thesis, ASOF, off
    )
    no_stakes = assemble_from_pit(_PIT(ASOF, stakes=(), bars=_bars(spike=True)), thesis, ASOF, off)
    assert off_spike.state is no_stakes.state
    assert {t.kind for t in off_spike.triggers_fired} == {t.kind for t in no_stakes.triggers_fired}
    assert Kind.ACTIVIST_STAKE not in {t.kind for t in off_spike.triggers_fired}


# --- the HOLDER SCREEN (option A — operator-approved 2026-10-28): control holders + insiders do not fire --------
# MEASURED on prod (read-only, all 54 cards at asof 2026-10-28): 20 of the 68 live 13D triggers came from filers
# who are not outside parties — WISeSat (SAIQ) armed two cards on its own parent WISeQey's 88.5% 13D. The
# instances below are real-SHAPED (the measured percentages and roles); the CIKs and accessions are labeled
# test values, never a real filing's. The on/off configs are pinned explicitly so each test outlives the default.

_SCREEN_ON = DEFAULT_CONFIG.model_copy(update={"activist_affiliate_screen": True})
_SCREEN_OFF = _NO_SCREEN
_SUBJ = "0009990001"  # the subject security's own CIK (never a filer here)
_CEO_CIK = "0001900001"  # the 13D filer who is also the subject's officer (Form 4 rpt_owner_cik, unpadded below)


def _form4(
    owner_cik=_CEO_CIK.lstrip("0"),
    role="Chairman and CEO",
    d=ASOF - timedelta(days=20),
    code="A",
    accession="0001900001-26-000004",
    accepted=None,
    name="Wood John B",
):
    """One Form 4 row on the SUBJECT's insider tape as the ingest stores it (``rpt_owner_cik`` unpadded, the
    role = the officer title, else the checked boxes)."""
    return {
        "insider_name": name,
        "insider_role": role,
        "rpt_owner_cik": owner_cik,
        "issuer_cik": _SUBJ.lstrip("0"),
        "txn_code": code,
        "shares": 1000.0,
        "price": 0.0,
        "usd": 0.0,
        "accession": accession,
        "valid_from": d,
        "txn_seq": 0,
        "accepted": accepted,
    }


def _insider_13d(pct=9.1, filed=ASOF - timedelta(days=10), filer_cik=_CEO_CIK):
    return _fact(
        accession="0001900001-26-000013",
        form="SCHEDULE 13D",
        filed=filed,
        filer_cik=filer_cik,
        filer_name="John B. Wood",
        pct=pct,
    )


def _parent_13d(pct=88.5):
    """The SAIQ shape: the subject's own PARENT files a 13D for its majority stake."""
    return _fact(
        accession="0009990002-26-000001",
        form="SCHEDULE 13D",
        filed=ASOF - timedelta(days=12),
        filer_cik="0009990002",
        filer_name="WISeQey AG",
        pct=pct,
    )


def test_control_holder_at_88_5_pct_does_not_fire():
    e = activist_stake.score([_parent_13d(88.5)], SID, ASOF, _SCREEN_ON, subject_cik=_SUBJ)
    assert e is None
    (entry,) = activist_stake.holder_screen([_parent_13d(88.5)], [], ASOF, _SCREEN_ON).values()
    assert entry["holder"] == "control holder"
    assert entry["basis"] == {
        "filer_cik": "0009990002",
        "filer_name": "WISeQey AG",
        "pct_owned": 88.5,
        "control_pct": 50.0,
    }


def test_control_threshold_is_at_not_above_and_49_9_still_fires():
    assert activist_stake.score([_parent_13d(50.0)], SID, ASOF, _SCREEN_ON) is None  # >= 50
    e = activist_stake.score([_parent_13d(49.9)], SID, ASOF, _SCREEN_ON, subject_cik=_SUBJ)
    assert e is not None and e.grade is Grade.CORE and "49.9% of class" in e.label


def test_control_threshold_is_a_dial():
    lower = _SCREEN_ON.model_copy(update={"activist_control_pct": 40.0})
    assert activist_stake.score([_parent_13d(45.0)], SID, ASOF, lower) is None
    assert activist_stake.score([_parent_13d(45.0)], SID, ASOF, _SCREEN_ON) is not None


def test_null_pct_never_makes_a_control_holder_recall():
    """NULL-safe (#9): an unparsed percent is never "a majority owner" — the filing still fires."""
    e = activist_stake.score([_parent_13d(None)], SID, ASOF, _SCREEN_ON, subject_cik=_SUBJ)
    assert e is not None and e.fired


def test_chairman_and_ceo_filer_with_a_prior_form4_does_not_fire():
    """The TLS shape: the subject's chairman and CEO files a 9.1% 13D; his Form 4 (a code-A award, dated
    before the 13D) names him an officer — an insider, not an outside party."""
    tape, form4s = [_insider_13d()], [_form4()]
    assert (
        activist_stake.score(tape, SID, ASOF, _SCREEN_ON, subject_cik=_SUBJ, insider_rows=form4s)
        is None
    )
    (entry,) = activist_stake.holder_screen(tape, form4s, ASOF, _SCREEN_ON).values()
    assert entry["holder"] == "insider"
    assert entry["basis"] == {
        "filer_cik": _CEO_CIK,
        "filer_name": "John B. Wood",
        "form4_accession": "0001900001-26-000004",
        "form4_role": "Chairman and CEO",
        "form4_txn_date": (ASOF - timedelta(days=20)).isoformat(),
    }


def test_director_boxes_screen_and_ten_pct_owner_only_fires():
    """The GEMI shape (a fund whose Form 4 checks the director box) screens; a "10% owner"-only filer keeps
    firing — that group mixes founders with real outside funds (the operator's choice)."""
    tape = [_insider_13d()]
    for role in (
        "Director",
        "Director, 10% owner",
        "Officer",
        "EVP, General Counsel",
        "Executive Chairman",
    ):
        assert (
            activist_stake.score(tape, SID, ASOF, _SCREEN_ON, insider_rows=[_form4(role=role)])
            is None
        ), role
    for role in ("10% owner", None, ""):
        e = activist_stake.score(tape, SID, ASOF, _SCREEN_ON, insider_rows=[_form4(role=role)])
        assert e is not None and e.fired, role


def test_the_role_screen_reads_roles_never_codes():
    """An award, a conversion, a purchase, a sale — the same role on any code screens the same."""
    tape = [_insider_13d()]
    for code in ("A", "C", "P", "S", "M", "F", "G", "J"):
        assert (
            activist_stake.score(tape, SID, ASOF, _SCREEN_ON, insider_rows=[_form4(code=code)])
            is None
        )


def test_an_unresolved_cik_never_matches_recall():
    """NULL-safe (#9): a 13D with no filer CIK, or a Form 4 with no owner CIK, never makes an insider."""
    no_filer = [_insider_13d(filer_cik=None)]
    assert (
        activist_stake.score(no_filer, SID, ASOF, _SCREEN_ON, insider_rows=[_form4()]) is not None
    )
    no_owner = [_form4(owner_cik=None)]
    assert (
        activist_stake.score([_insider_13d()], SID, ASOF, _SCREEN_ON, insider_rows=no_owner)
        is not None
    )


def test_a_different_persons_officer_form4_does_not_screen():
    other = [_form4(owner_cik="1900999", name="Someone Else")]
    e = activist_stake.score([_insider_13d()], SID, ASOF, _SCREEN_ON, insider_rows=other)
    assert e is not None and e.fired


def test_the_insider_window_opens_lookback_days_before_the_13d_and_never_closes():
    """A Form 4 dated more than ``activist_insider_lookback_days`` before the 13D is too old to say who the
    filer is now; one dated after the 13D always counts. Anchored on the 13D, so the answer never flips back
    as asof advances through the 13D's liveness window."""
    filed = ASOF - timedelta(days=10)
    lookback = _SCREEN_ON.activist_insider_lookback_days
    edge = [_form4(d=filed - timedelta(days=lookback))]
    stale = [_form4(d=filed - timedelta(days=lookback + 1))]
    assert activist_stake.score([_insider_13d()], SID, ASOF, _SCREEN_ON, insider_rows=edge) is None
    assert (
        activist_stake.score([_insider_13d()], SID, ASOF, _SCREEN_ON, insider_rows=stale)
        is not None
    )
    after = [_form4(d=filed + timedelta(days=5))]
    for asof in (ASOF, filed + timedelta(days=_LIVENESS)):  # through the last live day
        assert (
            activist_stake.score([_insider_13d()], SID, asof, _SCREEN_ON, insider_rows=after)
            is None
        )


def test_a_joint_filing_with_one_majority_member_is_screened():
    """Joint filings carry several filer rows per accession (the Symbotic shape: the label's lead names a
    7.9% holder, the same filing carries a 58.2% holder). The screen reads ANY filer row of the filing.
    """
    lead = _fact(
        accession="JOINT-13D",
        form="SCHEDULE 13D",
        filer_cik="0001111111",
        filer_name="Lead Holder LP",
        pct=7.9,
    )
    member = _fact(
        accession="JOINT-13D",
        form="SCHEDULE 13D",
        filer_cik="0001111112",
        filer_name="Founder Trust",
        pct=58.2,
    )
    assert activist_stake.score([lead, member], SID, ASOF, _SCREEN_ON) is None
    assert (
        activist_stake.holder_screen([lead, member], [], ASOF)["JOINT-13D"]["basis"]["pct_owned"]
        == 58.2
    )
    # ... and a joint member who is an officer screens it too
    officer = _fact(
        accession="JOINT-13D",
        form="SCHEDULE 13D",
        filer_cik=_CEO_CIK,
        filer_name="John B. Wood",
        pct=6.0,
    )
    assert (
        activist_stake.score([lead, officer], SID, ASOF, _SCREEN_ON, insider_rows=[_form4()])
        is None
    )
    # the lead alone (a different accession for the member) still fires
    alone = activist_stake.score([lead], SID, ASOF, _SCREEN_ON)
    assert alone is not None and alone.fired


def test_a_real_outside_activist_still_fires():
    """No Form 4 on the subject's tape, under 50%: an outside party committing capital — unchanged."""
    e = activist_stake.score(
        [_fact(pct=7.3)], SID, ASOF, _SCREEN_ON, subject_cik=_SUBJ, insider_rows=[_form4()]
    )
    assert e is not None and e.grade is Grade.CORE and e.score == DEFAULT_CONFIG.activist_13d_score
    assert "not counted" not in e.label
    assert all("holder" not in p.detail for p in e.provenance)  # an unscreened detail is unchanged


def test_a_screened_13d_does_not_shadow_a_real_activist_and_rides_its_evidence_labeled():
    """Visible, never dropped (#6/#9): an outside activist's 13D fires; a later control-holder 13D on the
    same subject does not anchor (it would have, being the most recent), and rides the fired episode's
    provenance labeled "control holder" with its basis — the label names it."""
    outside = _fact(accession="OUT-13D", filed=ASOF - timedelta(days=30), pct=8.0)
    e = activist_stake.score([outside, _parent_13d()], SID, ASOF, _SCREEN_ON, subject_cik=_SUBJ)
    assert e is not None and e.asof == ASOF - timedelta(days=30)  # the outside 13D anchors
    assert "Activist Fund LP disclosed" in e.label
    assert e.label.endswith("; 1 13D not counted — WISeQey AG (control holder)")
    by_ref = {p.ref: p.detail for p in e.provenance}
    assert "holder" not in by_ref["OUT-13D"]
    assert by_ref["0009990002-26-000001"]["holder"] == "control holder"
    assert by_ref["0009990002-26-000001"]["holder_basis"]["pct_owned"] == 88.5


class _AcceptedPIT:
    """A minimal view whose Form 4 read is gated on SEC ACCEPTANCE — what the real point-in-time view does on
    a history view (the public clock): a Form 4 counts only once ``accepted <= known_at``."""

    def __init__(self, known_at, stakes, form4s):
        self.known_at = known_at
        self._stakes, self._form4s = stakes, form4s

    def activist_stake_facts(self, sid):
        return [dict(f) for f in self._stakes]

    def insider_txns(self, sid):
        return [dict(t) for t in self._form4s if t["accepted"] <= self.known_at]

    def security_cik(self, sid):
        return _SUBJ


def test_a_ceo_whose_first_form4_is_public_after_the_13d_fires_then_stops():
    """#1, the public clock: the 13D is filed first; his first Form 4 (an award dated after the 13D) is
    accepted days later. Until that Form 4 is public the platform could not know he is the CEO — the 13D
    fires; once it is public, the 13D stops firing, and stays stopped."""
    filed = ASOF - timedelta(days=10)
    accepted = datetime(filed.year, filed.month, filed.day, 21, tzinfo=timezone.utc) + timedelta(
        days=4
    )
    form4 = _form4(d=filed + timedelta(days=2), accepted=accepted)
    tape = [_insider_13d(filed=filed)]
    before = _AcceptedPIT(accepted - timedelta(minutes=1), tape, [form4])
    at = _AcceptedPIT(accepted, tape, [form4])
    later = _AcceptedPIT(accepted + timedelta(days=30), tape, [form4])
    fired = activist_stake.detect(before, SID, ASOF, _SCREEN_ON)
    assert fired is not None and fired.fired and fired.asof == filed
    assert activist_stake.detect(at, SID, ASOF, _SCREEN_ON) is None
    assert activist_stake.detect(later, SID, ASOF, _SCREEN_ON) is None


def test_dial_off_is_byte_identical_and_reads_no_form4():
    """OFF = before the screen, byte for byte: the detector never reads the Form 4 tape, and every output
    (fire, label, provenance) equals the screen-on output on the same tape with nothing to screen.
    """
    pit = SimpleNamespace(
        activist_stake_facts=lambda sid: [_parent_13d(), _insider_13d()],
        security_cik=lambda sid: _SUBJ,
        insider_txns=lambda sid: (_ for _ in ()).throw(AssertionError("Form 4 read while OFF")),
    )
    off = activist_stake.detect(pit, SID, ASOF, _SCREEN_OFF)
    assert (
        off is not None and off.fired
    )  # the CEO's (most recent) 13D anchors, exactly as before the screen
    assert "John B. Wood disclosed a >5% activist stake, 9.1% of class" in off.label
    assert "not counted" not in off.label
    assert all("holder" not in p.detail for p in off.provenance)
    # the same tape with the screened rows reshaped to pass (pct < 50, no Form 4) — identical bytes ON and OFF
    clean = [_parent_13d(49.0), _insider_13d()]
    on = activist_stake.score(clean, SID, ASOF, _SCREEN_ON, subject_cik=_SUBJ, insider_rows=[])
    assert on is not None
    assert (
        on.model_dump_json()
        == activist_stake.score(clean, SID, ASOF, _SCREEN_OFF, subject_cik=_SUBJ).model_dump_json()
    )


def test_horizons_declare_the_form4_role_read_only_with_the_screen_on():
    assert activist_stake.horizons(_SCREEN_ON) == {
        "fact_activist_stake": None,
        "fact_insider_txn": 210,
    }
    assert activist_stake.horizons(_SCREEN_OFF) == {"fact_activist_stake": None}
    assert activist_stake.DETECTOR.reads_insider_roles and not activist_stake.DETECTOR.txn_codes


class _SaiqPIT(_PIT):
    """The full-pipeline fake plus a Form 4 tape — the SAIQ golden's view."""

    def __init__(self, asof, *, form4s=(), **kw):
        super().__init__(asof, **kw)
        self._form4s = list(form4s)

    def insider_txns(self, security_id):
        return [dict(t) for t in self._form4s]


def test_golden_a_card_whose_only_conviction_is_a_screened_13d_is_not_armed():
    """THE GOLDEN (the SAIQ de-arm through the REAL pipeline): a parent's 88.5% 13D + a co-located volume
    breakout ARMED the card before the screen; with the screen it is not armed — the 13D is not a conviction,
    so the breakout has no key to turn. The same for the insider shape (a CEO's 13D). Screen OFF: armed, as
    before."""
    thesis = make_thesis()
    for stakes, form4s in (([_parent_13d()], []), ([_insider_13d()], [_form4()])):
        on = assemble_from_pit(
            _SaiqPIT(ASOF, stakes=stakes, bars=_bars(spike=True), form4s=form4s),
            thesis,
            ASOF,
            _SCREEN_ON,
        )
        assert on.state is not State.ARMED and on.armed_security_id is None
        assert Kind.ACTIVIST_STAKE not in {t.kind for t in on.triggers_fired}
        off = assemble_from_pit(
            _SaiqPIT(ASOF, stakes=stakes, bars=_bars(spike=True), form4s=form4s),
            thesis,
            ASOF,
            _SCREEN_OFF,
        )
        assert off.state is State.ARMED
        assert Kind.ACTIVIST_STAKE in {t.kind for t in off.triggers_fired}

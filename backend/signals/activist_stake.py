"""SC 13D activist-stake trigger: an ENTRY conviction (``Kind.ACTIVIST_STAKE``, grade CORE).

A 13D-family ORIGINAL filed about a security fires; the form type is the decision (invariant #3).
Amendments ride the provenance and 13G rows only enrich a 13G-to-13D switch; neither fires.
Three structured screens stop an original from anchoring: a mis-attributed row
(``_is_misattributed``), a holder who exited below 5% (``_stake_exited``), and a control holder or
insider filer (``holder_screen``). A screened filing stays visible in the provenance. See
docs/DETECTORS.md (activist_stake).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from uuid import UUID

from domain.config import DEFAULT_CONFIG, CallConfig
from domain.enums import Grade, Kind, Role
from domain.signal import SignalEvent
from signals.base import Detector, SignalPointInTimeData
from signals.common import entry_signal_is_live, fired_signal, source_provenance
from signals.corporate_events import filed_date
from signals.registry import register_detector

DETECTOR_NAME = "activist_stake"

# The 13D-family form strings, BOTH naming eras (the rename trap: EDGAR moved from "SC 13D" to
# "SCHEDULE 13D" at the ~2024-12 structured-XML cutover). Kept a LITERAL here so the pure detector
# needs no ingest import (the share_creep metric-key convention); a test pins equality with the
# ingest's ``submissions.SCHEDULE13_D_FORMS`` so the two can never drift.
_13D_FORMS: frozenset[str] = frozenset({"SC 13D", "SC 13D/A", "SCHEDULE 13D", "SCHEDULE 13D/A"})
# The 13G-family strings (both eras) — the PASSIVE side. Fires nothing on its own (Fork 3), but the
# 13G→13D SWITCH reads them off the SAME subject tape to detect a passive holder going activist. Same
# no-ingest-import literal convention + drift-pin test as ``_13D_FORMS``.
_13G_FORMS: frozenset[str] = frozenset({"SC 13G", "SC 13G/A", "SCHEDULE 13G", "SCHEDULE 13G/A"})


def is_13d_original(form: str) -> bool:
    """A 13D-family ORIGINAL, either naming era — the only filing that can anchor a fire (amendments and the
    13G family never do)."""
    return form in _13D_FORMS and not form.endswith("/A")


# The HOLDER SCREEN's two labels — what a screened 13D is called instead of "activist" (the wire values the
# provenance ``holder`` key and the Scoreboard drawer's ``ActivistStakeOut.holder`` carry).
CONTROL_HOLDER = "control holder"
INSIDER = "insider"


def _provenance_detail(
    fact: dict[str, Any], screen: dict[str, Any] | None = None
) -> dict[str, Any]:
    """One filing's evidence surface (#6): the form, dates, the activist's identity, and the
    structured %-owned where the tape has them — shown beside the call. A filing the HOLDER SCREEN set
    aside (``screen``, one ``holder_screen`` entry) also carries its label and the basis for it; an
    unscreened filing's detail is exactly what it always was (no new key)."""
    detail = {
        "form": fact["form"],
        "filed": filed_date(
            fact
        ).isoformat(),  # SEC's filing date (F7 dates the fire by the acceptance)
        "filer_cik": fact.get("filer_cik"),
        "filer_name": fact.get("filer_name"),
        "pct_owned": None if fact.get("pct_owned") is None else float(fact["pct_owned"]),
        "index_url": fact["source_ref"],
    }
    if screen is not None:
        detail["holder"] = screen["holder"]
        detail["holder_basis"] = dict(screen["basis"])
    return detail


def _norm_cik(cik: Any) -> str:
    """Leading-zero-insensitive CIK for equality (the insider issuer-self precedent: EDGAR pads CIKs to
    10 digits inconsistently, so ``0001334933`` and ``1334933`` are the SAME filer). Empty when absent.
    """
    if not cik:
        return ""
    return str(cik).strip().lstrip("0")


def _is_misattributed(fact: dict[str, Any], subject_cik: str | None) -> bool:
    """True when a 13D-family row is plainly mis-attributed and must not anchor a fire: self-filed
    (``filer_cik`` equals ``subject_cik``) or a PRESENT ``pct_owned`` below 5.0, impossible for a
    13D. A missing CIK or pct never screens (invariant #9)."""
    fc, sc = _norm_cik(fact.get("filer_cik")), _norm_cik(subject_cik)
    if fc and sc and fc == sc:
        return True  # (a) self-filed — the filer IS the subject company
    pct = fact.get("pct_owned")
    if pct is not None and float(pct) < 5.0:
        return True  # (b) sub-5% — statutorily impossible for a 13D original
    return False


def _names_officer_or_director(role: Any, keywords: frozenset[str]) -> bool:
    """Does a Form 4 ``insider_role`` name an OFFICER or DIRECTOR role? Case-insensitive substring match on
    ``keywords`` (the ``_is_senior`` matching). The Form 4 parser stores the officer title when one is given,
    else the checked boxes joined ("Director", "Officer", "10% owner"), so "Director, 10% owner" names one and
    a bare "10% owner" names none. An absent role names none (NULL-safe, #9)."""
    if not role:
        return False
    r = str(role).lower()
    return any(k in r for k in keywords)


def holder_screen(
    facts: list[dict[str, Any]],
    insider_rows: list[dict[str, Any]],
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> dict[str, dict[str, Any]]:
    """Pure: ``{accession: {"holder", "basis"}}`` for each 13D-family original (``valid_from <=
    asof``) whose filer is not an outside party. Control holder: any row of the accession has
    ``pct_owned >= cfg.activist_control_pct`` (wins over insider). Insider: a filer's CIK is an
    officer or director on ``insider_rows`` no earlier than ``cfg.activist_insider_lookback_days``
    before the 13D. A NULL pct or CIK never screens.
    """
    originals: dict[str, list[dict[str, Any]]] = {}
    for f in facts:
        if is_13d_original(f["form"]) and f["valid_from"] <= asof:
            originals.setdefault(f["accession"], []).append(f)
    if not originals:
        return {}
    officer_rows: dict[str, list[dict[str, Any]]] = {}
    for t in insider_rows:
        owner = _norm_cik(t.get("rpt_owner_cik"))
        if (
            owner
            and t["valid_from"] <= asof
            and _names_officer_or_director(
                t.get("insider_role"), cfg.activist_insider_role_keywords
            )
        ):
            officer_rows.setdefault(owner, []).append(t)
    out: dict[str, dict[str, Any]] = {}
    for accession in sorted(originals):
        group = originals[accession]
        control = [
            r
            for r in group
            if r.get("pct_owned") is not None and float(r["pct_owned"]) >= cfg.activist_control_pct
        ]
        if control:
            top = max(control, key=lambda r: (float(r["pct_owned"]), _norm_cik(r.get("filer_cik"))))
            out[accession] = {
                "holder": CONTROL_HOLDER,
                "basis": {
                    "filer_cik": top.get("filer_cik"),
                    "filer_name": top.get("filer_name"),
                    "pct_owned": float(top["pct_owned"]),
                    "control_pct": float(cfg.activist_control_pct),
                },
            }
            continue  # quiet: settled as a control holder, which wins over insider
        floor = min(r["valid_from"] for r in group) - timedelta(
            days=cfg.activist_insider_lookback_days
        )
        best: tuple[tuple[Any, ...], dict[str, Any], dict[str, Any]] | None = None
        for r in group:
            for t in officer_rows.get(_norm_cik(r.get("filer_cik")), ()):
                if t["valid_from"] < floor:
                    continue  # quiet: a Form 4 older than the lookback does not make the filer an insider
                key = (t["valid_from"], str(t.get("accession")), t.get("txn_seq") or 0)
                if best is None or key < best[0]:
                    best = (key, r, t)
        if best is not None:
            _, r, t = best
            out[accession] = {
                "holder": INSIDER,
                "basis": {
                    "filer_cik": r.get("filer_cik"),
                    "filer_name": r.get("filer_name"),
                    "form4_accession": t.get("accession"),
                    "form4_role": t.get("insider_role"),
                    "form4_txn_date": t["valid_from"].isoformat(),
                },
            }
    return out


def _screened_note(rows: list[dict[str, Any]], screened: dict[str, dict[str, Any]]) -> str | None:
    """``"1 13D not counted — <filer> (control holder)"`` for the screened originals among ``rows``
    (a fired episode's), else ``None`` — the screen named on the label, never a silent set-aside
    (#6).
    """
    parts: list[str] = []
    seen: set[str] = set()
    for f in rows:
        s = screened.get(f["accession"])
        if s is None or f["accession"] in seen:
            continue  # quiet: not screened, or this filing is already named
        seen.add(f["accession"])
        parts.append(f"{f.get('filer_name') or 'filer unresolved'} ({s['holder']})")
    if not parts:
        return None
    n = len(parts)
    return f"{n} 13D{'s' if n != 1 else ''} not counted — {', '.join(parts)}"


def _stake_exited(d_family: list[dict[str, Any]], anchor: dict[str, Any]) -> bool:
    """True when the ``anchor`` filer's stake exited: a later 13D-family /A by the SAME filer, filed
    strictly after the anchor, with a PRESENT ``pct_owned`` below 5.0. ``_is_misattributed`` is not
    reused because a real exit /A is sub-5% by design. An unresolved anchor filer or a NULL pct
    never asserts an exit (invariant #9).
    """
    anchor_filer = _norm_cik(anchor.get("filer_cik"))
    if not anchor_filer:
        return (
            False  # an unresolved anchor filer can't be matched to an exit /A (no fabricated exit)
        )
    for f in d_family:
        if not f["form"].endswith("/A"):
            continue  # quiet: an original, never an exit
        if f["valid_from"] <= anchor["valid_from"]:
            continue  # quiet: must strictly POST-DATE the fire anchor (a give-back after the crossing)
        if _norm_cik(f.get("filer_cik")) != anchor_filer:
            continue  # quiet: only the FIRED HOLDER's OWN sell-down is an exit; the ingest counts an unresolved filer
        pct = f.get("pct_owned")
        if pct is not None and float(pct) < 5.0:
            return True  # the anchor's filer dropped below 5% on a later /A = a real exit
    return False


def _switch_from_13g(
    facts: list[dict[str, Any]],
    anchor: dict[str, Any],
    asof: date,
    cfg: CallConfig,
    subject_cik: str | None,
) -> dict[str, Any] | None:
    """The 13G-to-13D switch, a passive holder going activist: the EARLIEST prior 13G-family filing
    by the anchor's filer (not mis-attributed) that predates the 13D by at least
    ``cfg.activist_switch_min_gap_days`` (a closer pair is a re-classification), or ``None``. An
    unresolved filer never matches. Enriches the label and provenance only, never the fire."""
    anchor_filer = _norm_cik(anchor.get("filer_cik"))
    if not anchor_filer:
        return (
            None  # an unresolved 13D filer can't be matched to a prior 13G (no fabricated switch)
        )
    priors = [
        g
        for g in facts
        if g["form"] in _13G_FORMS
        and g["valid_from"] <= asof
        and g["valid_from"] < anchor["valid_from"]
        and _norm_cik(g.get("filer_cik")) == anchor_filer
        and not _is_misattributed(g, subject_cik)
    ]
    if not priors:
        return None
    # the EARLIEST prior 13G = when they first went passive (the accession tail makes a same-day tie
    # deterministic, live/replay byte-parity).
    earliest = min(priors, key=lambda g: (g["valid_from"], g["accession"]))
    if (anchor["valid_from"] - earliest["valid_from"]).days < cfg.activist_switch_min_gap_days:
        return None  # too close to the 13D — a re-classification, not an escalation
    return earliest


def score(
    facts: list[dict[str, Any]],
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
    subject_cik: str | None = None,
    insider_rows: list[dict[str, Any]] | None = None,
) -> SignalEvent | None:
    """Pure: the most recent live, unscreened 13D-family original -> a CORE conviction SignalEvent,
    or None. ``subject_cik`` is the security's own CIK (``None``: only the sub-5% screen applies);
    ``insider_rows`` are its Form 4 rows (``None``: only the control half of the holder screen
    applies). Ungated by ``cfg.activist_stake_enabled``; ``detect`` holds the gate."""
    d_family = [f for f in facts if f["form"] in _13D_FORMS and f["valid_from"] <= asof]
    # the holder screen (flag-guarded: OFF computes nothing, so every output is byte-identical to before it)
    screened = (
        holder_screen(d_family, insider_rows or [], asof, cfg)
        if cfg.activist_affiliate_screen
        else {}
    )
    live_originals = [
        f
        for f in d_family
        if not f["form"].endswith("/A")
        and entry_signal_is_live(f["valid_from"], cfg.activist_13d_liveness_days, asof)
        and not _is_misattributed(f, subject_cik)
        and f["accession"] not in screened
    ]
    # Exit termination: drop exited originals BEFORE choosing the anchor so a newer 13D whose filer
    # exited below 5% cannot silence an earlier, still-active 13D by another activist.
    if cfg.activist_exit_terminates:
        live_originals = [f for f in live_originals if not _stake_exited(d_family, f)]
    if not live_originals:
        return None
    # the FIRE ANCHOR: the most recent live original; the accession tail makes a same-day tie
    # deterministic (live/replay byte-parity).
    anchor = max(live_originals, key=lambda f: (f["valid_from"], f["accession"]))
    # the fired episode's evidence: the anchor + every 13D-family filing (amendments included)
    # from the anchor to asof, sorted — the operator sees the whole episode, nothing hidden (#6).
    episode = sorted(
        (f for f in d_family if f["valid_from"] >= anchor["valid_from"]),
        key=lambda f: (f["valid_from"], f["accession"]),
    )
    filer = anchor.get("filer_name") or "filer unresolved"
    pct = anchor.get("pct_owned")
    pct_note = f", {float(pct):g}% of class" if pct is not None else ""
    label = (
        f"{anchor['form']} — {filer} disclosed a >5% activist stake"
        f"{pct_note} (filed {filed_date(anchor).isoformat()})"
    )
    provenance = [
        source_provenance(
            "schedule13",
            f["accession"],
            detail=_provenance_detail(f, screened.get(f["accession"])),
        )
        for f in episode
    ]
    # The 13G→13D SWITCH enrichment: a passive holder (a prior same-filer 13G) going activist is a
    # stronger tell. ENRICH only — the label + provenance; the fire, grade (CORE), and score are
    # untouched, so a switch can never flood or re-grade. The prior 13G rides AHEAD of the episode so
    # the chronology reads 13G → 13D → amendments (#6).
    switch = _switch_from_13g(facts, anchor, asof, cfg, subject_cik)
    if switch is not None:
        label += (
            " — ESCALATED from a prior 13G passive stake filed " f"{filed_date(switch).isoformat()}"
        )
        provenance = [
            source_provenance("schedule13", switch["accession"], detail=_provenance_detail(switch))
        ] + provenance
    # a control-holder / insider original filed inside the episode rides it labeled (#6/#9) — named here too
    screened_note = _screened_note(episode, screened)
    if screened_note is not None:
        label += f"; {screened_note}"
    return fired_signal(
        detector=DETECTOR_NAME,
        security_id=security_id,
        role=Role.ENTRY_TRIGGER,
        kind=Kind.ACTIVIST_STAKE,
        grade=Grade.CORE,  # fixed: a 13D is structural, capital-committed intent (R6/R9 precedent)
        score=cfg.activist_13d_score,
        label=label,
        alpha_liveness_days=cfg.activist_13d_liveness_days,
        provenance=provenance,
        asof=anchor["valid_from"],
    )


def detect(
    pit: SignalPointInTimeData,
    security_id: UUID,
    asof: date,
    cfg: CallConfig = DEFAULT_CONFIG,
) -> SignalEvent | None:
    """SC 13D activist-stake conviction from the point-in-time view, with the subject's CIK and
    (when the holder screen is on) its Form 4 rows. No-ops when ``cfg.activist_stake_enabled`` is
    False."""
    if not cfg.activist_stake_enabled:
        return None
    return score(
        pit.activist_stake_facts(security_id),
        security_id,
        asof,
        cfg,
        subject_cik=pit.security_cik(security_id),
        insider_rows=pit.insider_txns(security_id) if cfg.activist_affiliate_screen else None,
    )


def horizons(cfg: CallConfig) -> dict[str, int | None]:
    """Read horizons (``signals/horizons.py``): ``fact_activist_stake`` unbounded (the detector
    filters the full tape itself); with the holder screen on, ``fact_insider_txn`` back to liveness
    plus the insider lookback, the oldest Form 4 row a live original can match.
    """
    h: dict[str, int | None] = {"fact_activist_stake": None}
    if cfg.activist_affiliate_screen:
        h["fact_insider_txn"] = cfg.activist_13d_liveness_days + cfg.activist_insider_lookback_days
    return h


# ``reads_insider_roles``: the holder screen reads WHO a Form 4 names (``rpt_owner_cik`` + ``insider_role``), on
# rows of any code, never a code's trade — so it declares no ``txn_codes`` and adds none to the amendment
# classifier's signal code set (``signals.horizons.insider_signal_codes``; the code-blind probe in
# ``tests/signals/test_insider_signal_codes.py`` holds it to that).
DETECTOR = register_detector(
    Detector(name=DETECTOR_NAME, detect=detect, horizons=horizons, reads_insider_roles=True)
)

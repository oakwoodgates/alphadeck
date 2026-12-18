# Recall answer-key — INVARIANT #9 ground truth
#
# PROVENANCE: this is the ~29-name psychedelic-thesis ground truth used to
# score discovery recall for INVARIANT #9 ("recall is sacred"). It was the
# hand-verified set of companies that SHOULD be discovered for the psychedelic
# thesis, established during the discovery bake-off — the reference the EDGAR-
# first discovery re-score is measured against.
#
# CURRENT RESULT (2026-09-01 live re-score — the draft-scope gate, PR #303):
# RECALL HOLDS 31/31 placeable (all of ANSWER below), on a clean 201/201-page
# full-scope run. ATAI — the historical miss (the dual-CIK redomicile) — has
# been RECALLED since 2026-07-06 (both CIKs surface, off-universe; the
# identity bridge was therefore DROPPED by operator decision: identity-MERGE
# logic is subtle-bug-prone and the remaining value — collapsing a duplicate
# row — is cosmetic; see DISCOVERY.md).
#
# THE PRTG RULING v2 (operator, 2026-09-01 — SUPERSEDES 2026-07-06): PRTG
# (Portage Biotech) DELISTED and dropped out of SEC company_tickers entirely —
# no master row, structurally unplaceable, and NOT reliably surfaced: its only
# path onto a draft is the stochastic organizer/tail-sweep corner, and it has
# surfaced in ZERO recorded dev runs since 2026-07-31 (the 2026-07-06
# surfacing that ruling v1 counted on was one lucky Opus pass; verified
# against the data/draft_runs artifacts during the #303 gate). Ruling: the
# HARD BAR is 31/31 on ANSWER (the placeable set); PRTG moves to
# SURFACED_ONLY_CANARY below — a re-score still CHECKS and REPORTS whether it
# surfaced shown-not-placed (the canary's value: it marks the corner EFTS
# structurally can't see), but its absence no longer fails the gate. Ruling
# v1's principle stands unchanged for any FUTURE delisted-but-surfaceable
# name: #9 tests SILENT DROPS, not placeability — a name the operator can see
# and judge was never dropped.
#
# THE ATAI RULING (operator, 2026-10-23 — the PRTG precedent, applied): ATAI
# (AtaiBeckley Inc., CIK 0002081043) DELISTED. MEASURED 2026-10-23: SEC's
# submissions record for the CIK lists NO ticker and NO exchange; SEC's
# company_tickers_exchange map has no ATAI row; prod's price tape ends
# 2026-09-11, and the stopped-feed classifier marks it CLOSED at 2026-09-11 (a
# delisting-type filing near its last bar). The 2026-10-23 re-score (the EFTS
# error-body fix, a clean 256/256-page full-scope run, zero error replies) found
# it — "AtaiBeckley Inc.", 20 matched terms, the correct CIK as its ONE
# candidate — and the inactive-listing gate correctly held it as AMBIGUOUS (one
# click re-places it): visible, never dropped. Ruling: ATAI moves to
# SURFACED_ONLY_CANARY; the HARD BAR is now 30/30 on ANSWER. That run: 30/30,
# ATAI surfaced (ambiguous), PRTG absent.
#
# WHY IT'S COMMITTED: #9 is a standing invariant. Its guarantee ("no name
# silently dropped") is only testable if this ground truth is committed — it
# previously lived only in gitignored temp scripts, meaning the recall gate
# couldn't actually be re-run after a discovery change. This fixture makes the
# #9 recall re-score reproducible.
#
# THE BUILD STUDIO RULING (operator, 2026-12-18): the baseline is now a Build
# Studio discovery run (POST /build/theses/{id}/discover), not the retired
# Workbench chain draft. The results above were measured on the chain draft;
# the first clean Build Studio re-score is the new baseline.
#
# THE BUILD STUDIO BASELINE (2026-12-18 live re-score on dev, main 2244712b):
# RECALL HOLDS 30/30 on ANSWER, on a 262/262-page whole-card run with no failed
# term, no failed net, no unread ETF and the tail sweep run fresh; 10 of the 45
# terms were capped. Canaries: ATAI is in the file, PRTG is not.
#
# THE CAPPED-TERMS RULING (operator, 2026-12-18): a capped term does not void a
# re-score. Every saved run of this card since 2026-07 carried capped terms (5
# to 13 of them), the chain-draft results above included, and a retry does not
# clear them: the cap is the per-term backstop on a very common word. The
# capped terms are REPORTED with the score; the bar stays 30/30 on ANSWER.
#
# HOW TO USE (the recall-rescore skill has the steps): run Build Studio's
# discovery on this card, whole card, tail sweep on, and score THAT RUN'S OWN
# saved file (data/draft_runs/<card>/<stamp>-<job_id>.json), never the Inbox,
# which holds earlier runs. Every candidate in the file counts as surfaced,
# whatever its state or tier. Score AT CIK LEVEL: each bound candidate carries
# its `cik`; a CIK carries several master ticker rows (common + warrants, e.g.
# KTTAW/PBMWW), so compare a company's ticker GROUP against ALL tickers of
# each surfaced CIK, or ticker-string scoring miscounts. An unresolved row
# has no `cik`: match its ticker. A clean run, from the file's `report`: every
# page read (efts_pages_ok == efts_pages_attempted), no efts_failed_terms, no
# failed_nets, no etf_unread, tail_sweep_status "ran", and scope_segment null
# (capped_terms are reported, per the ruling above). The bar is 30/30 on ANSWER. Separately, CHECK and REPORT
# (never assume, never count) whether each SURFACED_ONLY_CANARY name appears
# anywhere in the file, any state: a canary with no master row reaches a run
# only through the tail sweep, as an unresolved row; one that keeps its master
# row binds by CIK like any company (an inactive or ticker-less listing is
# sorted to Inbox sub-tier 3b, still in the run). A name in ANSWER
# that does NOT appear in the run is a #9 failure (a silent drop) and must be
# investigated, never waved through.
#
# MAINTENANCE: this is a reference fixture, not a live-data snapshot. It changes
# only if the ground-truth membership genuinely changes (a company delists,
# renames, or a real omission is found) — NOT to make a failing test pass.
# Editing this to match broken output defeats the invariant.

# The operator's canonical seed compounds — the recall GUARANTOR (a hit on one
# of these PLACES a name; the deterministic guard keeps 3-letter collision
# tokens like MDMA/DMT/LSD and broad "ketamine" as BROAD). esketamine covers the
# ketamine-adjacent bracket (J&J Spravato).
SEEDS: list[str] = [
    "psilocybin",
    "psilocin",
    "ibogaine",
    "noribogaine",
    "esketamine",
    "arketamine",
    "mescaline",
    "5-MeO-DMT",
    "mebufotenin",
    "lysergic acid",
    "neuroplastogen",
]

# The ground truth — one set of ACCEPTABLE tickers per company (a set handles
# rebrands / dual tickers on one CIK, e.g. Cybin CYBN/HELP, MindMed→Definium
# MNMD/DFTX). 30 placeable companies: the CORE psychedelic developers + the
# ADJACENT CNS bracket (esketamine/ketamine names — NBIX/ALKS/AXSM/ANRO/…). A
# company is "recalled" if ANY ticker in its set matches a ticker of a CIK the
# run surfaced, any state (HOW TO USE above). (PRTG and ATAI moved to
# SURFACED_ONLY_CANARY — the rulings above.)
ANSWER: list[set[str]] = [
    {"CMPS"},
    {"CYBN", "HELP"},
    {"MNMD", "DFTX"},
    {"GHRS"},
    {"DRUG"},
    {"ENVB"},
    {"CMND"},
    {"SILO"},
    {"PBM"},
    {"OPTH"},
    {"MIRA"},
    {"NRXP"},
    {"RLMD"},
    {"IXHL"},
    {"SPRC"},
    {"JUNS"},
    {"KTTA"},
    {"TNXP"},
    {"VTGN"},
    {"PLRZ"},
    {"XTLB"},
    {"ANRO"},
    {"AXSM"},
    {"ALKS"},
    {"JNJ"},
    {"BHVN"},
    {"NMRA"},
    {"NERV"},
    {"SUPN"},
    {"XENE"},
]

# SURFACED-ONLY canaries (ruling v2, 2026-09-01; ATAI 2026-10-23) — real on-thesis
# names that DELISTED, so they are not auto-placeable: PRTG left company_tickers
# (no master row) and reaches a draft only through the stochastic
# organizer/tail-sweep corner; ATAI keeps its master row but SEC lists no ticker
# for it, so the inactive-listing gate holds it AMBIGUOUS. NOT counted toward the
# recall bar; a re-score CHECKS and REPORTS each (surfaced at any status, or
# absent) so their behavior stays on the record. A future mechanism that surfaces
# these RELIABLY would be measured against this list — and a canary that RELISTS
# moves back into ANSWER.
SURFACED_ONLY_CANARY: list[set[str]] = [
    {"PRTG"},  # Portage Biotech — delisted; last recorded surfacing 2026-07-06
    {"ATAI"},  # AtaiBeckley — delisted (closed 2026-09-11); surfaced AMBIGUOUS 2026-10-23
]

# The named collision "junk" the OLD (LLM-tiered) draft wrongly PLACED — miners /
# utilities / retail that hit only a 3-letter collision token. It must be GONE
# from PLACED (a nuisance in VERIFY is deletable; junk auto-placed is the failure
# the SIGNAL/BROAD guard exists to prevent).
JUNK: set[str] = {
    "VRSN",
    "ED",
    "PCG",
    "EIX",
    "META",
    "NOC",
    "UNH",
    "CI",
    "GT",
    "LEVI",
    "SO",
    "DUK",
    "D",
    "AEP",
}

# The demo tenant's persisted "psychedelic therapy" thesis this key scores against.
PSYCHEDELIC_THESIS_ID = "e7aa7aa2-b61f-46e3-b745-7b66ac95b2ed"

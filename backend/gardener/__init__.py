"""10-Year Thesis Gardener Engine (`backend/gardener/`).

100% deterministic, zero-LLM, quiet maintenance detectors (Invariants #3 & #7):
lifecycle events (bankruptcy / delisting / deregistration / merger close), 10-K mention
drops, new entrants/IPOs from SEC business profiles, and SPAC/Fund Radar Inbox matches.
"""

from gardener.detectors import (
    EVENT_BANKRUPTCY_8K,
    EVENT_DELISTING_FORM25,
    EVENT_DEREGISTRATION_FORM15,
    EVENT_MERGER_CLOSE_8K,
    EntrantSignal,
    LifecycleSignal,
    MentionDropSignal,
    ProfileSnapshot,
    RadarInboxSignal,
    ScopedTerm,
    detect_lifecycle_events,
    detect_mention_drop,
    detect_new_entrants_from_profiles,
    detect_radar_matches,
    make_form25_checker,
)

__all__ = [
    "EVENT_BANKRUPTCY_8K",
    "EVENT_DELISTING_FORM25",
    "EVENT_DEREGISTRATION_FORM15",
    "EVENT_MERGER_CLOSE_8K",
    "EntrantSignal",
    "LifecycleSignal",
    "MentionDropSignal",
    "ProfileSnapshot",
    "RadarInboxSignal",
    "ScopedTerm",
    "detect_lifecycle_events",
    "detect_mention_drop",
    "detect_new_entrants_from_profiles",
    "detect_radar_matches",
    "make_form25_checker",
]

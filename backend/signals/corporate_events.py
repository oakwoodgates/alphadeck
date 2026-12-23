"""Shared helpers for the 8-K item-code tape, used by ``corporate_catalyst`` and ``corporate_risk``.

Both sides read ``fact_corporate_event`` through ``CallConfig.corporate_event_items``; this module
holds the one item-matching walk and the display labels so the sides cannot drift. Succession
reports (8-K12B / 8-K12G3 / 8-K15D5) stay stored but are never read: their items describe the
reorganization itself. ``event_facts`` drops them by form, and every reader of this tape must go
through it. Deterministic (invariant #3).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from domain.config import CallConfig, CorporateEventItemPolicy
from domain.edgar_forms import is_succession_8k
from domain.enums import Role
from signals.common import entry_signal_is_live

# Display names for the SEC's 8-K item codes — PRESENTATION strings for labels (#6 "show the work"),
# never policy: firing/grading/scoring read only the policy map. Codes outside this dict label as
# the bare code (honest, never a guess).
ITEM_LABELS: dict[str, str] = {
    "1.01": "material definitive agreement",  # a stored tape item; not in the default policy map
    "5.02": "officer/director departure or appointment",
    "3.01": "listing-deficiency notice",
    "3.02": "unregistered equity sales (dilution)",
    "4.01": "auditor change",
    "4.02": "non-reliance on prior financials (restatement)",
    "1.03": "bankruptcy or receivership",
}


def item_label(item: str) -> str:
    return ITEM_LABELS.get(item, "corporate event")


def filed_date(fact: dict[str, Any]) -> date:
    """The date a card's "(filed …)" words show for a filing fact: SEC's filing date (the ``filed``
    column), never ``valid_from``, which is the acceptance's market day. Falls back to
    ``valid_from`` when ``filed`` is absent."""
    return fact.get("filed") or fact["valid_from"]


def event_facts(facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tape rows an event detector may read: every row EXCEPT a succession report (by form —
    ``domain.edgar_forms.is_succession_8k``). Order-preserving; the dropped rows stay on the tape (#9)
    and on the display surfaces, they just never fire, arm, veto or ride a signal's provenance."""
    return [f for f in facts if not is_succession_8k(f.get("form"))]


def live_policy_items(
    facts: list[dict[str, Any]],
    asof: date,
    cfg: CallConfig,
    role: Role,
) -> list[tuple[dict[str, Any], str, CorporateEventItemPolicy]]:
    """The live (fact, item, policy) triples for ``role``: one per policy-mapped item whose liveness
    window, anchored on ``valid_from``, covers ``asof``. Unmapped items and succession reports
    contribute nothing. ``valid_from <= asof`` is re-checked for callers passing raw rows. Output
    keeps the input fact order.
    """
    out: list[tuple[dict[str, Any], str, CorporateEventItemPolicy]] = []
    for f in event_facts(facts):
        if f["valid_from"] > asof:
            continue  # quiet: filed after the as-of, so not knowable yet
        for item in f.get("items") or []:
            policy = cfg.corporate_event_items.get(item)
            if policy is None or policy.role is not role:
                continue  # quiet: the policy gives this item no part in this role; the filing stays on the tape
            if entry_signal_is_live(f["valid_from"], policy.liveness_days, asof):
                out.append((f, item, policy))
    return out

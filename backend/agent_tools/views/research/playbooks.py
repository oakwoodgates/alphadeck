"""``get_playbooks``: Umbrella Playbooks index and roll-up detail (``GET /playbooks`` and
``GET /playbooks/{id}``, dated; live display-only read).

Without ``playbook``, pages the workspace index. With ``playbook`` (UUID or exact name), the reply
carries its metadata, sibling cards, counts and one paged ``universe`` list in the API's order;
``section`` reads one company or pages ``etfs`` or ``catalysts``. Every value is copied from the
API's JSON; nothing is computed, ranked or written.
"""

from __future__ import annotations

from typing import Any

from ...budget import TrimRule, fit
from .common import BUDGET, ResearchRequest, ViewError, header, pick, put_cut

SECTIONS = (
    ("company", "t"),
    ("etfs", None),
    ("catalysts", None),
)
SECTION_NEEDS_PLAYBOOK_RULE = (
    "section requires playbook (a playbook id or exact name from get_playbooks())."
)
T_RULE = "t goes with playbook and section=company only."

# Fields copied from the API's wire models (drift-guarded in tests/agent_tools/test_research.py).
LIST_ITEM_KEYS = (
    "id",
    "name",
    "narrative",
    "archived",
    "created_at",
    "updated_at",
    "total_inbox_count",
    "total_unseen_inbox",
    "cards",
)
DETAIL_KEYS = (
    "id",
    "name",
    "narrative",
    "archived",
    "asof",
    "created_at",
    "updated_at",
    "total_inbox_count",
    "total_unseen_inbox",
    "cards",
    "universe",
    "etf_sleeves",
    "catalysts",
    "left_out",
)
LEFT_OUT_KEYS = ("thesis_id", "thesis_name", "ticker")
CARD_KEYS = (
    "thesis_id",
    "name",
    "state",
    "verdict",
    "grade",
    "position",
    "role_note",
    "voting_count",
    "silent_count",
    "etf_count",
    "inbox_count",
    "inbox_unseen_count",
    "return_1w",
    "return_1m",
    "armed_count",
    "archived",
    "unmatched_count",
    "unpriced_1w_count",
    "unpriced_1m_count",
)
GAP_COUNT_KEYS = ("unmatched_count", "unpriced_1w_count", "unpriced_1m_count")
BADGE_KEYS = ("thesis_id", "thesis_name", "segment", "silent")
UNIVERSE_KEYS = (
    "security_id",
    "ticker",
    "name",
    "sector",
    "business_type",
    "instrument_kind",
    "latest_price",
    "return_1w",
    "return_1m",
    "confirmed_purity_pct",
    "cards",
)
ETF_KEYS = (
    "security_id",
    "ticker",
    "name",
    "latest_price",
    "return_1w",
    "return_1m",
    "cards",
)
CATALYST_KEYS = (
    "catalyst_id",
    "thesis_id",
    "thesis_name",
    "label",
    "kind",
    "when_date",
    "when_label",
    "counts",
    "grade",
)

NARRATIVE_INDEX_CUT = 160
NARRATIVE_DETAIL_CUT = 300
ROLE_NOTE_CUT = 100
NAME_CUT = 40
LABEL_CUT = 120
LEFT_OUT_MAX = 10
LEFT_OUT_WHY = (
    "matched to no company in the company list, so in neither the universe nor the ETF sleeves"
)


def _card_row(c: dict[str, Any]) -> dict[str, Any]:
    out = pick(
        c,
        (
            "thesis_id",
            "name",
            "state",
            "verdict",
            "grade",
            "position",
            "voting_count",
            "silent_count",
            "etf_count",
            "inbox_count",
            "inbox_unseen_count",
            "return_1w",
            "return_1m",
            "armed_count",
            "archived",
        ),
    )
    # present only when the card leaves a member out of its counts or of a median return
    for key in GAP_COUNT_KEYS:
        if c.get(key):
            out[key] = c[key]
    if c.get("role_note") is not None:
        put_cut(out, "role_note", c.get("role_note"), ROLE_NOTE_CUT)
    else:
        out["role_note"] = None
    return out


def _badge(b: dict[str, Any]) -> dict[str, Any]:
    return pick(b, BADGE_KEYS)


def _index_row(pb: dict[str, Any]) -> dict[str, Any]:
    out = pick(
        pb,
        (
            "id",
            "name",
            "archived",
            "created_at",
            "updated_at",
            "total_inbox_count",
            "total_unseen_inbox",
        ),
    )
    put_cut(out, "narrative", pb.get("narrative"), NARRATIVE_INDEX_CUT)
    out["cards"] = [_card_row(c) for c in pb.get("cards") or []]
    return out


def _universe_row(u: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"ticker": u.get("ticker")}
    put_cut(out, "name", u.get("name"), NAME_CUT)
    out.update(
        {
            "sector": u.get("sector"),
            "business_type": u.get("business_type"),
            "latest_price": u.get("latest_price"),
            "return_1w": u.get("return_1w"),
            "return_1m": u.get("return_1m"),
            "confirmed_purity_pct": u.get("confirmed_purity_pct"),
            "cards": [_badge(b) for b in u.get("cards") or []],
        }
    )
    if u.get("instrument_kind") not in (None, "equity"):
        out["instrument_kind"] = u.get("instrument_kind")
    return out


def _universe_full(u: dict[str, Any]) -> dict[str, Any]:
    out = pick(u, UNIVERSE_KEYS)
    out["cards"] = [_badge(b) for b in u.get("cards") or []]
    return out


def _etf_row(e: dict[str, Any]) -> dict[str, Any]:
    out = pick(e, ("security_id", "ticker", "latest_price", "return_1w", "return_1m"))
    put_cut(out, "name", e.get("name"), NAME_CUT)
    out["cards"] = [_badge(b) for b in e.get("cards") or []]
    return out


def _catalyst_row(c: dict[str, Any]) -> dict[str, Any]:
    out = pick(
        c,
        (
            "catalyst_id",
            "thesis_id",
            "thesis_name",
            "kind",
            "when_date",
            "when_label",
            "counts",
            "grade",
        ),
    )
    put_cut(out, "label", c.get("label"), LABEL_CUT)
    return out


def view_index(playbooks: list[dict[str, Any]], req: ResearchRequest) -> dict[str, Any]:
    """Shape ``GET /playbooks`` (workspace playbook index) within ``BUDGET``."""
    reply = header(req)
    reply["include_archived"] = bool(req.include_archived)
    reply["playbooks_total"] = len(playbooks)
    reply["playbooks"] = [_index_row(pb) for pb in playbooks[req.cursor :]]
    reply["sections"] = dict(SECTIONS)
    return fit(
        reply, BUDGET, [TrimRule(("playbooks",), min_keep=1, start=req.cursor, hint="cursor")]
    )


def view_detail(payload: dict[str, Any], req: ResearchRequest) -> dict[str, Any]:
    """Shape ``GET /playbooks/{id}`` (one playbook roll-up) within ``BUDGET``."""
    reply = header(req)
    reply["id"] = payload.get("id")
    reply["name"] = payload.get("name")
    reply["archived"] = bool(payload.get("archived"))
    reply["sections"] = dict(SECTIONS)

    cards = payload.get("cards") or []
    universe = payload.get("universe") or []
    etf_sleeves = payload.get("etf_sleeves") or []
    catalysts = payload.get("catalysts") or []

    if req.section is None:
        if req.cursor == 0:
            put_cut(reply, "narrative", payload.get("narrative"), NARRATIVE_DETAIL_CUT)
            reply["total_inbox_count"] = payload.get("total_inbox_count", 0)
            reply["total_unseen_inbox"] = payload.get("total_unseen_inbox", 0)
            reply["cards"] = [_card_row(c) for c in cards]
            reply["universe_count"] = len(universe)
            reply["etf_sleeves_count"] = len(etf_sleeves)
            reply["catalysts_count"] = len(catalysts)
            if left_out := payload.get("left_out"):
                reply["left_out_count"] = len(left_out)
                reply["left_out"] = [pick(m, LEFT_OUT_KEYS) for m in left_out[:LEFT_OUT_MAX]]
                reply["left_out_why"] = LEFT_OUT_WHY
        reply["universe_total"] = len(universe)
        reply["universe"] = [_universe_row(u) for u in universe[req.cursor :]]
        return fit(
            reply, BUDGET, [TrimRule(("universe",), min_keep=1, start=req.cursor, hint="cursor")]
        )

    reply["section"] = req.section
    if req.section == "company":
        wanted = (req.t or "").strip().casefold()
        found = [
            u
            for u in universe
            if (u.get("ticker") or "").strip().casefold() == wanted
            or (u.get("name") or "").strip().casefold() == wanted
        ]
        if not found:
            raise ViewError(
                f"No company with ticker or name {req.t!r} in this playbook's universe.",
                code="unknown_ticker",
            )
        reply["companies_total"] = len(found)
        reply["companies"] = [_universe_full(u) for u in found[req.cursor :]]
        return fit(
            reply, BUDGET, [TrimRule(("companies",), min_keep=1, start=req.cursor, hint="cursor")]
        )

    if req.section == "etfs":
        reply["etf_sleeves_total"] = len(etf_sleeves)
        reply["etf_sleeves"] = [_etf_row(e) for e in etf_sleeves[req.cursor :]]
        return fit(
            reply, BUDGET, [TrimRule(("etf_sleeves",), min_keep=1, start=req.cursor, hint="cursor")]
        )

    if req.section == "catalysts":
        reply["catalysts_total"] = len(catalysts)
        reply["catalysts"] = [_catalyst_row(c) for c in catalysts[req.cursor :]]
        return fit(
            reply, BUDGET, [TrimRule(("catalysts",), min_keep=1, start=req.cursor, hint="cursor")]
        )

    raise ViewError(f"Unknown section {req.section!r}.")

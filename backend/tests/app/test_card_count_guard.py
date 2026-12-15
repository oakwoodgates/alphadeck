"""V2 W4a: the GREP GUARD on the cross-workspace card count (``platform_values.cards.card_counts`` and its twin
with no id list, ``live_card_counts``).

The card count is the one W4 read that looks into every workspace's baskets. It answers two numbers per company,
and it may run only behind the steward or in the pipeline: its callers are the steward-only routers
``app/routers/admin_platform_values.py`` and ``app/routers/admin_stale_companies.py`` (mounted with
``require_super_admin``) and the extraction work order. A new caller (W3's backfill, for
its order) is added to ``ALLOWED`` in the same change, with the reason it is steward-side.
"""

from __future__ import annotations

import re
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[2]
_DEFINED_IN = "platform_values/cards.py"
ALLOWED: dict[str, str] = {
    # ``card_counts`` orders the queue; ``live_card_counts`` is Fact Coverage's row set (a count per company)
    "app/routers/admin_platform_values.py": "the steward's queue and Fact Coverage (require_super_admin)",
    # the Stale companies tab: the same rule as the queue's aged count (listed while a live card holds the company)
    # and the order of its "to decide" list; a number per company only (require_super_admin)
    "app/routers/admin_stale_companies.py": "the Stale companies tab (require_super_admin)",
    # V2 W3a: the background extraction's work order (most cards first, pen-only last). Pipeline-side: it runs in
    # the nightly, the onboarding job and the backfill CLI, never behind a user's request, and keeps only the two
    # numbers per company for sorting (nothing of another workspace is served or logged).
    "platform_values/extraction.py": "the background extraction's order (pipeline-side, never served)",
    # the share-count audit's must-see rows (``open_must_see``): whether each company is on a card outside a
    # Discovered pen, the queue's own owed rule; called only by the steward routes (the queue and
    # ``app/routers/admin_share_audit.py``), a number per company only
    "platform_values/audit_artifact.py": "the share-count audit's owed rule (steward routes only)",
}
# both names: the id-list read and ``live_card_counts`` (every company on a live card)
_NAMES = ("card_counts", "live_card_counts")
_NAME = re.compile(r"\b(?:" + "|".join(_NAMES) + r")\b")


def _product_files() -> list[Path]:
    out = []
    for path in _BACKEND.rglob("*.py"):
        rel = path.relative_to(_BACKEND).as_posix()
        if rel.startswith(("tests/", ".venv/", "build/")) or "/site-packages/" in rel:
            continue
        out.append(path)
    return out


def test_the_card_count_is_defined_once_and_called_only_by_the_steward_router():
    users = {
        path.relative_to(_BACKEND).as_posix()
        for path in _product_files()
        if _NAME.search(path.read_text(encoding="utf-8"))
    }
    assert _DEFINED_IN in users, "the card count moved: update this guard"
    assert users - {_DEFINED_IN} == set(ALLOWED), (
        "card_counts reads every workspace's baskets; only a steward-only caller may use it: "
        f"{sorted(users - {_DEFINED_IN} - set(ALLOWED))}"
    )


def test_the_guard_sees_both_names():
    """``live_card_counts`` is not matched by a ``card_counts`` word search (no boundary inside it), so the guard
    names it: a file calling only the new read is still caught."""
    assert _NAME.fullmatch("card_counts") and _NAME.fullmatch("live_card_counts")
    assert _NAME.search("rows = live_card_counts(conn)") is not None
    text = (_BACKEND / _DEFINED_IN).read_text(encoding="utf-8")
    assert all(f"def {name}(" in text for name in _NAMES)


def test_the_card_count_module_logs_nothing():
    """Nothing it reads may reach a log: the module imports no logger and prints nothing."""
    text = (_BACKEND / _DEFINED_IN).read_text(encoding="utf-8")
    assert "logging" not in text and "print(" not in text and "_log" not in text

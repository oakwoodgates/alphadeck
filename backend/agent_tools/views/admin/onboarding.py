"""``get_admin_onboarding``: the steward's Onboarding panel (``GET /admin/onboarding``, read live).

The route answers the same ``OnboardingReadoutOut`` as the per-card read, for the whole shared
queue, so this module re-exports the research view and its sections. This read changes nothing;
the reply carries no thesis.
"""

from __future__ import annotations

from ..research.onboarding import SECTIONS, view

__all__ = ["SECTIONS", "view"]

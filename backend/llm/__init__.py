"""The LLM seam (M4b).

CLAUDE.md: *all* LLM calls go through this module — no scattered API calls; prompts and structured-output
schemas live here; responses are grounded in evidence the operator can see. The LLM **augments, never
sources**: it explains located evidence in plain English; it never invents a trigger, fires a call, or is
the authority for a number (INVARIANT #3).

The provider layer (``llm/providers/``) holds each model API's wire format behind one contract; the seam table
(``llm/seams.py``) names each seam and the Settings dials it runs on.
"""

from llm.client import LLMClient, LLMConfigError, LLMUnavailable, ToolSpec

__all__ = ["LLMClient", "LLMConfigError", "LLMUnavailable", "ToolSpec"]

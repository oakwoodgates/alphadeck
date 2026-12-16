"""The LLM seam: every LLM call goes through this package.

Prompts and structured-output schemas live here, and responses are grounded in evidence a person
can see. The model augments and never sources a number or a firing (invariant #3). Each model API's
wire format sits behind one contract in ``llm/providers/``; ``llm/seams.py`` names each seam and
the Settings dials it runs on.
"""

from llm.client import LLMClient, LLMConfigError, LLMUnavailable, ToolSpec

__all__ = ["LLMClient", "LLMConfigError", "LLMUnavailable", "ToolSpec"]

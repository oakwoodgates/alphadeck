"""Which provider, model and prompt text produced a run: the ``llm`` block a run log records per
seam.

The provider and model come from the client object the run used (``None`` when a test fake lacks
them); with no client, they resolve from the seam's setting. A prompt hash is the SHA-256 of
``load_prompt(name)``'s output. Nothing here sources a number (invariant #3).
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from domain.settings import get_settings
from llm.prompt_loader import load_prompt
from llm.providers import DEFAULT_PROVIDER, split_model_setting
from llm.seams import SEAMS

_log = logging.getLogger("alphadeck.llm")


def prompt_sha256(name: str) -> str:
    """SHA-256 hex of the system prompt ``name`` exactly as ``load_prompt`` returns it (newline-normalized)."""
    return hashlib.sha256(load_prompt(name).encode("utf-8")).hexdigest()


def seam_provenance(seam: str, client: Any | None, prompt_names: Sequence[str]) -> dict[str, Any]:
    """One seam's block: resolved provider and model, plus a hash per system prompt the run used.

    ``client`` is the object the run really used. Present: its ``provider`` / ``model`` attributes, ``None``
    where it has none. Absent: resolved from the seam's model setting and the default provider."""
    if client is not None:
        provider = getattr(client, "provider", None)
        model = getattr(client, "model", None)
    else:
        prefixed, model = split_model_setting(getattr(get_settings(), SEAMS[seam].model))
        provider = prefixed or DEFAULT_PROVIDER
    return {
        "provider": provider,
        "model": model,
        "prompts": {name: prompt_sha256(name) for name in prompt_names},
    }


def run_provenance(
    seams: Mapping[str, tuple[Any | None, Sequence[str]]],
) -> dict[str, Any] | None:
    """``{seam: block}`` for ``{seam: (client, prompt names)}``; ``None`` on any fault, logged as a warning,
    which the caller records as not known.

    Fail-open: provenance is bookkeeping and must never fail the run it describes."""
    try:
        return {seam: seam_provenance(seam, c, names) for seam, (c, names) in seams.items()}
    except Exception:  # noqa: BLE001  # quiet: the run record then carries an empty ``llm``
        _log.warning("run provenance could not be computed (fail-open)", exc_info=True)
        return None

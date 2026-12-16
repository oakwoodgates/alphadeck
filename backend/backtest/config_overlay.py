"""Config as data: a run's dials come from a JSON overlay, never from a code edit.

An overlay is a flat JSON object of ``{dial: value}`` applied to ``DEFAULT_CONFIG``; the resulting
``CallConfig`` is what the run is threaded with and what the manifest fingerprints.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from domain.config import DEFAULT_CONFIG, CallConfig, _canonical_config, config_hash


class OverlayError(ValueError):
    """An overlay that cannot be applied — an unknown dial or a value the model rejects."""


def apply_overlay(raw: dict[str, Any], *, base: CallConfig = DEFAULT_CONFIG) -> CallConfig:
    """``base`` with ``raw``'s dials applied, validated; raises ``OverlayError``.

    An unknown dial fails by name, so a typo cannot ride into a run and look inert. The result goes
    through ``model_validate`` rather than ``model_copy``, so values are coerced and checked as if
    written by hand; only the constraints declared on ``CallConfig`` are enforced.
    """
    unknown = sorted(set(raw) - set(CallConfig.model_fields))
    if unknown:
        raise OverlayError(
            f"unknown dial(s) in overlay: {unknown}. "
            f"An overlay may only set fields declared on CallConfig."
        )
    merged = base.model_dump()
    merged.update(raw)
    try:
        return CallConfig.model_validate(merged)
    except (
        Exception
    ) as exc:  # pydantic.ValidationError, kept broad so the message is the useful part
        raise OverlayError(f"overlay produced an invalid CallConfig: {exc}") from exc


def load_overlay(path: str | Path, *, base: CallConfig = DEFAULT_CONFIG) -> CallConfig:
    """Read an overlay JSON file and apply it. The file must hold a flat JSON object."""
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise OverlayError(f"overlay {p} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise OverlayError(
            f"overlay {p} must be a JSON object of {{dial: value}}, got {type(raw).__name__}"
        )
    return apply_overlay(raw, base=base)


def load_overlay_ladder(path: str | Path) -> list[dict[str, Any]]:
    """Read an overlay ladder (a JSON array of flat overlays, one per point of one curve) and
    validate every point before any work.

    For dials that must move together. Refused, naming the file and point: an empty ladder, a point
    that is not a non-empty object, a point ``apply_overlay`` rejects, and two points with one
    config.
    """
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise OverlayError(f"overlay ladder {p} is not valid JSON: {exc}") from exc
    if not isinstance(raw, list) or not raw:
        raise OverlayError(
            f"overlay ladder {p} must be a non-empty JSON array of {{dial: value}} objects"
        )
    seen: dict[str, int] = {}
    for i, point in enumerate(raw):
        if not isinstance(point, dict) or not point:
            raise OverlayError(
                f"overlay ladder {p} point {i} must be a non-empty JSON object of {{dial: value}}"
            )
        try:
            h = config_hash(apply_overlay(point))
        except OverlayError as exc:
            raise OverlayError(f"overlay ladder {p} point {i}: {exc}") from exc
        if h in seen:
            raise OverlayError(
                f"overlay ladder {p} points {seen[h]} and {i} resolve to the same config; a curve that "
                "draws one measurement twice reads as two"
            )
        seen[h] = i
    return raw


def overlay_diff(
    cfg: CallConfig, *, base: CallConfig = DEFAULT_CONFIG
) -> dict[str, dict[str, Any]]:
    """Every dial on which ``cfg`` differs from ``base``, as ``{dial: {"default": x, "run": y}}``.

    Compared on the canonical form, so a ``frozenset`` dial's iteration order cannot report a
    spurious difference, and the diff is JSON-serializable for the manifest.
    """
    out: dict[str, dict[str, Any]] = {}
    for name in sorted(CallConfig.model_fields):
        run_v = _canonical_config(getattr(cfg, name))
        base_v = _canonical_config(getattr(base, name))
        if run_v != base_v:
            out[name] = {"default": base_v, "run": run_v}
    return out

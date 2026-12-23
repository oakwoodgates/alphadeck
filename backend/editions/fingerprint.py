"""The engine fingerprint: which rules produced an edition, independent of the image's ``code_sha``.

It hashes the ``CallConfig``, the logic of every module in ``ENGINE_SOURCES`` (the AST with bare
string statements dropped, serialized by ``_canon`` so it is stable across Python versions) and the
values of ``ENGINE_SETTINGS``. Comments and docstrings never move it. ``fingerprint_version`` is
stored beside it; ``editions.cut`` treats a version mismatch as a possible rule change.
"""

from __future__ import annotations

import ast
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from domain.config import CallConfig, config_hash
from domain.settings import get_settings

_ROOT = Path(__file__).resolve().parent.parent  # backend/

FINGERPRINT_VERSION = 2

ENGINE_SOURCES: tuple[str, ...] = (
    "signals",
    "calls",
    "domain",
    "replay",
    "editions",
    "pipeline/core.py",
    "db/bitemporal.py",
    "db/public_clock.py",
    "db/set_aside.py",
    "db/insider_resolution.py",
    "repositories/thesis_repo.py",
    "repositories/decisions_repo.py",
    "repositories/mappers.py",
    # the call imports this store's pure ``counting`` / ``members_of``
    # (``signals/thesis_catalyst.py``)
    "repositories/thesis_catalyst_repo.py",
)

# inside ENGINE_SOURCES but not logic: the settings the engine reads are hashed by value instead,
# and the rule log records declared changes, so appending an entry must not start a trial by itself
EXCLUDED_SOURCES: frozenset[str] = frozenset({"domain/settings.py", "domain/rule_log.py"})

# the Settings fields the engine's output reads, hashed by value (catches an environment override)
ENGINE_SETTINGS: tuple[str, ...] = ("market_tz", "price_settle_time")


# --- the normalized form ------------------------------------------------------------------------------------


def _is_bare_string(node: ast.AST) -> bool:
    """A statement that is only a string literal: a docstring, or any other no-op string statement."""
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _canon(node: Any) -> Any:
    """A version-stable serialization of an AST: ``[type, [[field, value], ...]]``,
    fields in ``_fields`` order, a ``None`` or empty-list field skipped, positions never included (they are
    attributes, not fields), and a bare string statement dropped from every statement list."""
    if isinstance(node, ast.AST):
        fields = []
        for name in node._fields:
            value = getattr(node, name, None)
            if isinstance(value, list):
                value = [v for v in value if not _is_bare_string(v)]
            if value is None or (isinstance(value, list) and not value):
                continue  # quiet: an empty field is left out so the hash holds across Python versions
            if name == "kind" and isinstance(node, ast.Constant):
                continue  # quiet: the u"" prefix marker, not logic
            fields.append([name, _canon(value)])
        return [type(node).__name__, fields]
    if isinstance(node, list):
        return [_canon(v) for v in node]
    # a constant: its type and its repr (a float's repr is exact and stable across versions)
    return [type(node).__name__, repr(node)]


def normalized_source(text: str) -> str:
    """The logic of one Python file, as a canonical string: comments gone (the AST never sees them), every
    bare string statement (docstrings) removed, serialized by ``_canon``."""
    tree = ast.parse(text)
    return json.dumps(_canon(tree), separators=(",", ":"), ensure_ascii=True)


def engine_files(root: Path = _ROOT, sources: tuple[str, ...] = ENGINE_SOURCES) -> list[Path]:
    files: list[Path] = []
    for s in sources:
        p = root / s
        files.extend(sorted(p.rglob("*.py")) if p.is_dir() else ([p] if p.is_file() else []))
    out = []
    for f in sorted(set(files), key=lambda x: x.relative_to(root).as_posix()):
        rel = f.relative_to(root).as_posix()
        if "__pycache__" in f.parts or rel in EXCLUDED_SOURCES:
            continue  # quiet: not engine logic; settings are hashed by value and the rule log is declared
        out.append(f)
    return out


def source_hash(root: Path = _ROOT, sources: tuple[str, ...] = ENGINE_SOURCES) -> str:
    """sha256 over ``(relative path, normalized logic)`` of every engine ``.py`` file, sorted by path."""
    h = hashlib.sha256()
    for f in engine_files(root, sources):
        h.update(f.relative_to(root).as_posix().encode())
        h.update(b"\0")
        h.update(normalized_source(f.read_text(encoding="utf-8")).encode())
        h.update(b"\0")
    return h.hexdigest()


def settings_values(settings: Any | None = None) -> dict[str, str]:
    s = settings or get_settings()
    out = {}
    for name in ENGINE_SETTINGS:
        v = getattr(s, name)
        out[name] = v.isoformat() if hasattr(v, "isoformat") else str(v)
    return out


def settings_hash(settings: Any | None = None) -> str:
    return hashlib.sha256(
        json.dumps(settings_values(settings), sort_keys=True).encode()
    ).hexdigest()


def engine_fingerprint(cfg: CallConfig) -> dict[str, Any]:
    """``{fingerprint, fingerprint_version, config_hash, source_hash, settings_hash, code_sha}`` —
    ``fingerprint`` (with its version) is the value compared; ``code_sha`` is reported, never compared.
    """
    ch, sh, seth = config_hash(cfg), source_hash(), settings_hash()
    return {
        "fingerprint": hashlib.sha256(
            f"v{FINGERPRINT_VERSION}:{ch}:{sh}:{seth}".encode()
        ).hexdigest(),
        "fingerprint_version": FINGERPRINT_VERSION,
        "config_hash": ch,
        "source_hash": sh,
        "settings_hash": seth,
        "code_sha": get_settings().image_sha,
    }


def fingerprint_version(engine: Mapping[str, Any] | None) -> int:
    """The version a stored engine dict was made by; one without the key is version 1."""
    if not engine:
        return 1
    return int(engine.get("fingerprint_version") or 1)

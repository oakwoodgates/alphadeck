"""The dial partition: which dials change the event stream, and which change only its composition.

A dial read under ``signals/`` changes what fired; one read under ``calls/`` changes only what a
firing means. Read off the AST, never hand-listed: a mis-filed dial serves a stale cache.

    DETECTOR = read under signals/ only      ASSEMBLER = read under calls/ only
    BOTH     = read under both               UNUSED    = read under neither

Property reads resolve through ``_PROPERTY_READS``; nested sub-model fields are not modeled.
"""

from __future__ import annotations

import ast
import inspect
import textwrap
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from domain.config import CallConfig

_BACKEND = Path(__file__).resolve().parents[1]
_DETECTOR_ROOTS = ("signals",)
_ASSEMBLER_ROOTS = ("calls",)
# `signals/display/` is structurally barred from importing CallConfig (display signals can never reach the
# call), so scanning it would only add noise.
_SKIP = ("signals/display",)

# A `@property` on CallConfig -> the FIELDS its body reads. Without this, a read of the property is
# invisible to the field-level partition, and the field would be misfiled.
_PROPERTY_READS: dict[str, frozenset[str]] = {
    "own_conviction_kinds": frozenset({"conviction_kinds"}),
}


@dataclass(frozen=True)
class Partition:
    """The four sets, plus the union that a cache key is built from."""

    detector: frozenset[str]
    assembler: frozenset[str]
    both: frozenset[str]
    unused: frozenset[str]

    @property
    def event_layer(self) -> frozenset[str]:
        """The dials a cached event stream must be keyed on: DETECTOR plus BOTH.

        BOTH is included deliberately. Over-invalidating costs a re-run; under-invalidating serves a stale
        stream and reports it as a measurement, and only one of those is recoverable."""
        return self.detector | self.both


def _modules(roots: tuple[str, ...]) -> list[Path]:
    out: list[Path] = []
    for root in roots:
        for p in sorted((_BACKEND / root).rglob("*.py")):
            rel = p.relative_to(_BACKEND).as_posix()
            if not any(rel.startswith(s) for s in _SKIP):
                out.append(p)
    return out


def _cfg_bindings(tree: ast.AST) -> set[str]:
    """Names bound to a ``CallConfig`` in this module — every parameter annotated with it, plus the
    module-level default. Verified complete by a test: every ``CallConfig``-typed parameter in the repo is
    literally named ``cfg``, but the scan does not rely on that."""
    names = {"DEFAULT_CONFIG"}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
                ann = getattr(a, "annotation", None)
                if ann is not None and "CallConfig" in ast.unparse(ann):
                    names.add(a.arg)
    return names


def _reads(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    bound = _cfg_bindings(tree)
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id in bound:
                found.add(node.attr)
    # a property read stands for the fields its body reads
    resolved: set[str] = set()
    for name in found:
        resolved |= _PROPERTY_READS.get(name, frozenset({name}))
    return resolved


@lru_cache(maxsize=1)
def partition() -> Partition:
    """The partition over ``CallConfig``'s declared fields. Cached: it parses the signal and call trees."""
    fields = set(CallConfig.model_fields)
    det: set[str] = set()
    asm: set[str] = set()
    for p in _modules(_DETECTOR_ROOTS):
        det |= _reads(p)
    for p in _modules(_ASSEMBLER_ROOTS):
        asm |= _reads(p)
    det &= fields
    asm &= fields
    both = det & asm
    return Partition(
        detector=frozenset(det - both),
        assembler=frozenset(asm - both),
        both=frozenset(both),
        unused=frozenset(fields - det - asm),
    )


def property_body_reads(name: str) -> frozenset[str]:
    """The ``CallConfig`` fields a named ``@property`` actually reads off ``self`` — read from its SOURCE,
    so ``_PROPERTY_READS`` cannot quietly drift away from the property it describes."""
    prop = getattr(CallConfig, name)
    # dedent, not strip: the source comes back at class-body indentation and the DECORATOR line sits
    # above the def, so a bare strip leaves the body indented under nothing and ast.parse raises.
    tree = ast.parse(textwrap.dedent(inspect.getsource(prop.fget)))
    return frozenset(
        n.attr
        for n in ast.walk(tree)
        if isinstance(n, ast.Attribute)
        and isinstance(n.value, ast.Name)
        and n.value.id == "self"
        and n.attr in CallConfig.model_fields
    )

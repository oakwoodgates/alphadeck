"""The indicator kernel: technical indicators over stored daily bars, stdlib only.

A leaf package: it imports nothing from the call path, the database or the app, and nothing on the
call path imports it (``tests/indicators/test_imports.py``). No indicator value reaches a call, a
detector or the ``calls`` log (invariants #3 and #5). Modules: ``kernel`` (the math), ``catalog``
(the specs), ``resample`` (daily to weekly) and ``serve`` (the one pure entry point). Every string
states the tape literally.
"""

from indicators.catalog import CATALOG, BoundSpec, Indicator, SpecError, parse_spec
from indicators.kernel import SEED_EFOLDS
from indicators.serve import serve

__all__ = [
    "CATALOG",
    "SEED_EFOLDS",
    "BoundSpec",
    "Indicator",
    "SpecError",
    "parse_spec",
    "serve",
]

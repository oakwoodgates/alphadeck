"""The pytest plugin that keeps every run of this checkout's venv off the real databases, and two runs off each
other's.

``tests/conftest.py`` is loaded only for files under ``tests/``. A test file anywhere else would otherwise run with
``db.session``'s default, which is prod. This module is registered as an installed plugin (``pytest11`` in
``pyproject.toml``), so pytest loads it for every run, before any conftest or test file is imported. Nothing outside
pytest imports it."""

from __future__ import annotations

import pytest

from db.run_lock import claim
from db.testdb import pin_process


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests():
    pin_process()


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    claim(config)  # before tests/conftest.py makes its database

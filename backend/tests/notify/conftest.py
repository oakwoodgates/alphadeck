"""No test under ``tests/notify`` sleeps through ``post_text``'s one retry: the module's wait is a no-op here. A test
that asserts the wait passes its own ``sleep`` (``test_fanout.py``)."""

from __future__ import annotations

import pytest

import notify


@pytest.fixture(autouse=True)
def _no_retry_sleep(monkeypatch):
    monkeypatch.setattr(notify, "_sleep", lambda seconds: None)

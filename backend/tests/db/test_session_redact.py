"""``db.session.mask_password`` / ``host_and_db``: how a CLI names its target database. Pure."""

from __future__ import annotations

import pytest

from db.session import DEFAULT_DATABASE_URL, host_and_db, mask_password


def test_mask_password_hides_only_the_password():
    assert (
        mask_password("postgresql://alphadeck:s3cret@db.internal:5544/alphadeck?sslmode=require")
        == "postgresql://alphadeck:***@db.internal:5544/alphadeck?sslmode=require"
    )
    assert "alphadeck:***@localhost:5544/alphadeck" in mask_password(DEFAULT_DATABASE_URL)


@pytest.mark.parametrize(
    "url", ["postgresql://localhost:5544/alphadeck", "postgresql://user@localhost/alphadeck"]
)
def test_mask_password_leaves_a_url_with_no_password_alone(url):
    assert mask_password(url) == url


def test_mask_password_does_not_reach_a_password_in_the_query():
    """The stated limit (the docstring's): the reason a new tool should print ``host_and_db``."""
    url = "postgresql://localhost:5544/alphadeck?password=s3cret"
    assert mask_password(url) == url
    assert host_and_db(url) == "localhost:5544/alphadeck"


def test_host_and_db_prints_no_user_password_or_query():
    assert (
        host_and_db("postgresql://alphadeck:s3cret@db.internal:5544/alphadeck?sslmode=require")
        == "db.internal:5544/alphadeck"
    )
    assert host_and_db("postgresql://u:p@db.internal/alphadeck") == "db.internal:None/alphadeck"


@pytest.mark.parametrize(
    "module",
    [
        "backfill_accepted",
        "backfill_aff10b5_1",
        "dedup_identical_versions",
        "repair_activist_misattribution",
        "repair_adr_insider_misattribution",
        "repair_catalyst_dates",
        "repair_impossible_txn_dates",
        "repair_insider_ownership",
    ],
)
def test_no_cli_keeps_its_own_copy(module):
    import importlib

    assert not hasattr(importlib.import_module(f"pipeline.{module}"), "_redact")

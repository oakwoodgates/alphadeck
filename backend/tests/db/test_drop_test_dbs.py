"""``db.drop_test_dbs``: which names it may drop, and on which server. Nothing is dropped and no run of the tool
connects here: ``main`` runs against a fake connection."""

from __future__ import annotations

import hashlib

import psycopg
import pytest

from db import drop_test_dbs, testdb


@pytest.mark.parametrize(
    "name",
    ["alphadeck_test_0a1b2c3d", "alphadeck_test_deadbeef_gw0", "alphadeck_test_deadbeef_gw11"],
)
def test_a_derived_name_is_droppable(name):
    assert drop_test_dbs.is_derived_test_db(name)


@pytest.mark.parametrize(
    "name",
    [
        "alphadeck",  # prod
        "alphadeck_dev",
        "alphadeck_sig",
        "alphadeck_testbed",  # an old fork's real database: a prefix match, not the form
        "alphadeckxtest_deadbeef",  # what LIKE's `_` wildcard would have matched
        "alphadeck_test",  # the bare legacy name: the operator's call
        "alphadeck_test_feature",  # a hand-pinned name: the operator's call
        "alphadeck_test_DEADBEEF",
        "alphadeck_test_deadbee",
        "alphadeck_test_deadbeef0",
        "alphadeck_test_deadbeef_gw",
        "alphadeck_test_deadbeef_gw1_x",
        "alphadeck_test_deadbeef\n",
        "x_alphadeck_test_deadbeef",
    ],
)
def test_any_other_name_is_not(name):
    assert not drop_test_dbs.is_derived_test_db(name)


def test_what_the_hook_derives_is_droppable(monkeypatch):
    """The form is the hook's own: a derived name, with and without a worker suffix, fits it."""
    monkeypatch.delenv("ALPHADECK_TEST_DB", raising=False)
    monkeypatch.setattr(testdb, "_worktree_root", lambda: "/some/root")
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    plain = testdb.resolve_test_db_name()
    assert plain == "alphadeck_test_" + hashlib.sha1(b"/some/root").hexdigest()[:8]
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw5")
    assert drop_test_dbs.is_derived_test_db(plain)
    assert drop_test_dbs.is_derived_test_db(testdb.resolve_test_db_name())


def test_split_names_keeps_every_name_visible():
    names = [
        "alphadeck_test",
        "alphadeck_test_0a1b2c3d",
        "alphadeck_test_0a1b2c3d_gw2",
        "alphadeck_testbed",
    ]
    assert drop_test_dbs.split_names(names) == (
        ["alphadeck_test_0a1b2c3d", "alphadeck_test_0a1b2c3d_gw2"],
        ["alphadeck_test", "alphadeck_testbed"],
    )


def test_the_drop_itself_refuses_a_name_outside_the_form():
    """The second line: ``_drop`` raises before it touches the connection (``None`` here: never used)."""
    for name in ("alphadeck", "alphadeck_testbed", "alphadeck_test"):
        with pytest.raises(ValueError, match="refusing to drop"):
            drop_test_dbs._drop(None, name)


def test_the_prefix_is_defined_once():
    assert drop_test_dbs.TEST_DB_PREFIX is testdb.TEST_DB_PREFIX == "alphadeck_test"
    assert not hasattr(drop_test_dbs, "_TEST_DB_PREFIX") and not hasattr(testdb, "_TEST_DB_PREFIX")


def test_the_list_query_runs_and_returns_only_prefixed_names(db):
    """The one statement the tool reads with, on the suite's own connection (a catalog read; nothing dropped)."""
    names = drop_test_dbs._list_prefixed_dbs(db)
    db.rollback()
    assert testdb.assert_test_database(db) in names
    assert all(n.startswith(testdb.TEST_DB_PREFIX) for n in names)


class _FakeServer:
    """Stands in for ``psycopg.connect``: records the URL and the statements, and answers the name query."""

    def __init__(self, names, in_use=()):
        self.names, self.in_use = names, in_use
        self.urls, self.dropped = [], []

    def connect(self, url, **kwargs):
        self.urls.append(url)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self

    def execute(self, query, params=None):
        if params is None:
            name = query.as_string(None).removeprefix('DROP DATABASE "').removesuffix('"')
            if name in self.in_use:
                raise psycopg.errors.ObjectInUse("is being accessed by other users")
            self.dropped.append(name)

    def fetchall(self):
        return [{"datname": n} for n in self.names]


_LIVE = ["alphadeck_test_0a1b2c3d", "alphadeck_test_0a1b2c3d_gw2", "alphadeck_test_maint"]


@pytest.mark.parametrize("ambient", [None, "postgresql://u:p@h:5544/alphadeck"])
def test_by_default_it_works_on_the_tests_server_whatever_the_environment_says(
    monkeypatch, ambient
):
    monkeypatch.delenv("DATABASE_URL")
    if ambient:
        monkeypatch.setenv("DATABASE_URL", ambient)
    server = _FakeServer(_LIVE, in_use=["alphadeck_test_0a1b2c3d_gw2"])
    monkeypatch.setattr(drop_test_dbs.psycopg, "connect", server.connect)
    assert drop_test_dbs.main([]) == 0
    assert server.urls == [testdb.TEST_SERVER_URL]
    # the one in use and the maintenance database are left alone
    assert server.dropped == ["alphadeck_test_0a1b2c3d"]


def test_only_the_operators_flag_reaches_the_other_server(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:5544/alphadeck")
    server = _FakeServer(["alphadeck_test_0a1b2c3d", "alphadeck_testbed"])
    monkeypatch.setattr(drop_test_dbs.psycopg, "connect", server.connect)
    assert drop_test_dbs.main(["--prod-server", "--dry-run"]) == 0
    assert server.urls == ["postgresql://u:p@h:5544/postgres"]
    assert server.dropped == []
    assert drop_test_dbs.main(["--prod-server"]) == 0
    assert server.dropped == ["alphadeck_test_0a1b2c3d"]  # the same exact-name pattern

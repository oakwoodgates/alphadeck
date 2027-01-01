"""Sign-in and access events in the steward's issue log (``app/access_issues.py``, area ``access``).

What each writer reports and when (a pause once, when it trips; a limit when it fills; an account change once it
is committed), what it never stores (typed text, a token, an address), that a report only enqueues and takes one
path for a known and an unknown address, and the flooding bound: thousands of failed sign-ins, across two writers
standing in for two backend processes, stay a bounded number of rows in the table (``count(*)``, never the read).

Most tests read the suite's in-memory sink (``ops_issue_sink``); the bound and the Admin read run through the REAL
writer (``@pytest.mark.ops_issue_db``) on this worktree's test database. DB-backed: they need the tests' Postgres.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest

pytest.importorskip("mcp")

from fastapi.testclient import TestClient  # noqa: E402
from starlette.applications import Starlette  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402

from agent_tools.hosted import build_hosted  # noqa: E402
from app import access_issues, auth  # noqa: E402
from app.main import app  # noqa: E402
from app.oauth import store  # noqa: E402
from app.oauth.server import (  # noqa: E402
    RegistrationThrottle,
    _RegistrationThrottle,
    _TokenFailures,
)
from db import ops_issue  # noqa: E402
from db.session import connect  # noqa: E402
from domain.settings import get_settings  # noqa: E402
from pipeline import users as users_cli  # noqa: E402
from tests.app import test_auth_gate as _gate  # noqa: E402
from tests.app import test_oauth as _oauth  # noqa: E402
from tests.app.test_auth_gate import (  # noqa: E402
    _login,
    _signed_in,
    _user,
)
from tests.app.test_oauth import (  # noqa: E402
    INIT,
    MCP_HEADERS,
    ORIGIN,
    _authorize_query,
    _pkce,
)

# the two suites' fixtures, used by name
anon = _gate.anon
ow = _oauth.ow

# Stands for typed text and a bearer: it must never reach a report, a row or the Admin read. SHORTER than the
# writer's 24-character redaction and with no "@", so the writer would keep it: a regression that put it in a
# subject or a message fails these tests instead of being hidden by the redaction.
MARKER = "ZqMk7Typed"
assert len(MARKER) < 24 and "@" not in MARKER


def _of(sink, kind: str) -> list[ops_issue.Report]:
    return [r for r in sink.reports if r.kind == kind]


def _stored_text(sink) -> str:
    return json.dumps([r.__dict__ for r in sink.reports], default=str)


# --- sign-in pauses ----------------------------------------------------------------------------------------------


def test_a_pause_on_an_unknown_address_is_reported_once_as_unknown_address(anon, ops_issue_sink):
    typed = MARKER  # an address field holding a password: no "@", short
    limit = get_settings().login_max_failures
    for _ in range(limit):
        assert _login(anon, typed, "wrong-password-1").status_code == 401
    for _ in range(25):  # hammering a paused address reports nothing more
        assert _login(anon, typed, "wrong-password-1").status_code == 429
    [rep] = _of(ops_issue_sink, "signin_paused")
    assert rep.area == "access" and rep.user_id is None
    assert rep.subject == access_issues.UNKNOWN_ADDRESS
    assert MARKER not in _stored_text(ops_issue_sink)
    assert "testclient" not in _stored_text(ops_issue_sink)  # never the client address


def test_a_pause_on_a_known_address_names_the_account_by_id(anon, db, ops_issue_sink):
    email = f"known-{uuid.uuid4().hex[:6]}@access.test"
    uid = _user(db, email)
    for _ in range(get_settings().login_max_failures):
        assert _login(anon, email, f"{MARKER}-wrong").status_code == 401
    [rep] = _of(ops_issue_sink, "signin_paused")
    assert rep.user_id == uid and rep.subject is None
    assert email not in _stored_text(ops_issue_sink)
    assert MARKER not in _stored_text(ops_issue_sink)


class _SpySink:
    """Which sink method a report used: ``submit`` only enqueues; ``submit_now`` would write in the request."""

    def __init__(self) -> None:
        self.submitted: list[ops_issue.Report] = []
        self.written_now = 0

    def submit(self, rep: ops_issue.Report) -> None:
        self.submitted.append(rep)

    def submit_now(self, rep: ops_issue.Report) -> None:
        self.written_now += 1

    def flush(self, timeout_s: float) -> bool:
        return True


def test_known_and_unknown_addresses_take_one_path_and_only_enqueue(anon, db, monkeypatch):
    email = f"path-{uuid.uuid4().hex[:6]}@access.test"
    uid = _user(db, email)
    calls: list[dict] = []
    real = auth.record_failure

    def spy(key, attempt=None, **kw):
        calls.append(kw)
        return real(key, attempt, **kw)

    monkeypatch.setattr(auth, "record_failure", spy)
    sink = _SpySink()
    previous = ops_issue.set_sink(sink)
    try:
        limit = get_settings().login_max_failures
        for _ in range(limit):
            assert _login(anon, "nobody@nowhere.test", "x" * 12).status_code == 401
        auth.reset_throttle()
        for _ in range(limit):
            assert _login(anon, email, "x" * 12).status_code == 401
    finally:
        ops_issue.set_sink(previous)
    # every failure, known or unknown, made the same one call; only the user id differs
    assert calls == [{"user_id": None}] * limit + [{"user_id": uid}] * limit
    assert [r.user_id for r in sink.submitted] == [None, uid]
    assert sink.written_now == 0  # never a write inside the request


def test_a_change_password_pause_is_reported_once_for_the_user(anon, db, ops_issue_sink):
    email = f"chg-{uuid.uuid4().hex[:6]}@access.test"
    c = _signed_in(db, email)
    uid = auth.find_user_by_email(db, email)["id"]
    db.rollback()
    body = {"current": f"{MARKER}-wrong-current", "new": "a-new-long-password-2"}
    for _ in range(get_settings().login_max_failures):
        assert c.post("/auth/change-password", json=body).status_code == 400
    assert c.post("/auth/change-password", json=body).status_code == 429
    [rep] = _of(ops_issue_sink, "password_change_paused")
    assert rep.user_id == uid
    assert MARKER not in _stored_text(ops_issue_sink)


def test_the_throttle_says_true_only_for_the_failure_that_starts_the_pause():
    from app.throttle import FailureLockout

    lock = FailureLockout(clock=lambda: 0.0)
    got = [lock.fail("k", max_failures=3, window_s=60, lockout_s=60, now=0.0) for _ in range(3)]
    assert got == [False, False, True]


# --- the flooding bound (the real writer, two processes' worth) -------------------------------------------------


def _count(db) -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n, coalesce(sum(n), 0) AS total FROM ops_issue")
        row = cur.fetchone()
    db.rollback()
    return row["n"], row["total"]


def _away_from_the_hour_edge() -> None:
    import time

    now = datetime.now(timezone.utc)
    if now.minute == 59 and now.second >= 50:
        time.sleep(61 - now.second)


@pytest.mark.ops_issue_db
def test_thousands_of_failed_signins_stay_a_bounded_number_of_rows(db):
    """5,000 failed sign-ins from 1,000 addresses, each address paused once (1,000 pauses), half naming one known
    account and half an unknown one, reported through TWO writers (two backend processes, each with its own
    memory): the table holds TWO rows, counting all 1,000 pauses between them. A memory-only limiter could not
    give this: the bound is the writer's (kind, dedupe key, hour) upsert, held by the database."""
    _away_from_the_hour_edge()
    auth.reset_throttle()
    uid = _user(db, f"flood-{uuid.uuid4().hex[:6]}@access.test")
    first = ops_issue.get_sink()
    second = ops_issue.DatabaseSink()
    limit = get_settings().login_max_failures
    failures = 5000
    try:
        for i in range(failures):
            address = i // limit
            ops_issue.set_sink(first if address % 2 else second)
            auth.record_failure(
                f"198.51.{address // 256}.{address % 256}",
                user_id=uid if address % 4 < 2 else None,
                now=1000.0,
            )
            if i % 500 == 499:  # keep each bounded queue below its cap: nothing is dropped
                assert first.flush(30) and second.flush(30)
        assert first.flush(30) and second.flush(30)
    finally:
        ops_issue.set_sink(first)
        second.stop()
        auth.reset_throttle()
    rows, total = _count(db)
    assert rows == 2  # "unknown address", and the one account
    assert total == failures // limit  # every pause counted, exactly, across both writers
    assert first.stats()["dropped"] == 0 and second.stats()["dropped"] == 0


@pytest.mark.ops_issue_db
def test_the_admin_read_shows_a_pause_without_the_typed_text(anon, db):
    for _ in range(get_settings().login_max_failures):
        assert _login(anon, f"{MARKER}@nowhere.test", "x" * 12).status_code == 401
    assert ops_issue.flush(10)
    auth.reset_throttle()  # the steward signs in from the same test address
    steward = _signed_in(db, f"st-{uuid.uuid4().hex[:6]}@access.test", role="super_admin")
    got = steward.get("/admin/issues")
    assert got.status_code == 200, got.text
    [item] = [i for i in got.json()["recent"] if i["kind"] == "signin_paused"]
    assert item["area"] == "access" and item["subject"] == access_issues.UNKNOWN_ADDRESS
    assert item["label"] == ops_issue.KINDS["signin_paused"].label
    assert got.json()["open"] == [] or all(i["area"] != "access" for i in got.json()["open"])
    assert MARKER not in got.text


# --- account events: a steward and the CLI ----------------------------------------------------------------------


def test_a_stewards_disable_and_enable_are_events_once_committed(anon, db, ops_issue_sink):
    steward = _signed_in(db, f"st-{uuid.uuid4().hex[:6]}@access.test", role="super_admin")
    uid = _user(db, f"tgt-{uuid.uuid4().hex[:6]}@access.test")
    assert steward.post(f"/admin/users/{uid}/disable").status_code == 200
    assert steward.post(f"/admin/users/{uid}/disable").status_code == 200  # a no-op: no event
    assert steward.post(f"/admin/users/{uid}/enable").status_code == 200
    got = [(r.kind, r.user_id, r.subject) for r in ops_issue_sink.reports if r.area == "access"]
    assert got == [
        ("account_disabled", uid, access_issues.BY_STEWARD),
        ("account_enabled", uid, access_issues.BY_STEWARD),
    ]


def test_the_cli_reports_a_reset_and_a_disable_by_id_never_the_email(anon, db, ops_issue_sink):
    email = f"cli-{uuid.uuid4().hex[:6]}@access.test"
    uid = _user(db, email)
    out: list[str] = []
    assert users_cli.run(["disable", "--email", email], db, emit=out.append) == 0
    assert users_cli.run(["enable", "--email", email], db, emit=out.append) == 0
    assert users_cli.run(["enable", "--email", email], db, emit=out.append) == 0  # no change
    assert users_cli.run(["reset-password", "--email", email], db, emit=out.append) == 0
    got = [(r.kind, r.user_id, r.subject) for r in ops_issue_sink.reports]
    assert got == [
        ("account_disabled", uid, access_issues.BY_CLI),
        ("account_enabled", uid, access_issues.BY_CLI),
        ("password_reset", uid, access_issues.BY_CLI),
    ]
    assert email not in _stored_text(ops_issue_sink)


# --- OAuth: limits, the token route, the consent page -----------------------------------------------------------


def test_the_authorize_address_limit_is_reported_when_it_fills_not_on_each_refusal(
    ow, monkeypatch, ops_issue_sink
):
    monkeypatch.setenv("ALPHADECK_OAUTH_AUTHORIZE_PER_ADDRESS_HOUR", "3")
    get_settings.cache_clear()
    ow.rebuild()
    for _ in range(3):
        assert "/oauth/consent/" in _authorize_query(ow).headers["location"]
    assert [r.subject for r in _of(ops_issue_sink, "app_signin_limit")] == [
        access_issues.AUTHORIZE_PER_ADDRESS
    ]
    for _ in range(5):
        assert "temporarily_unavailable" in _authorize_query(ow).headers["location"]
    assert len(_of(ops_issue_sink, "app_signin_limit")) == 1


def test_the_hourly_total_is_reported_when_it_fills(ow, monkeypatch, ops_issue_sink):
    monkeypatch.setenv("ALPHADECK_OAUTH_AUTHORIZE_PER_HOUR", "2")
    get_settings.cache_clear()
    ow.rebuild()
    for _ in range(2):
        assert "/oauth/consent/" in _authorize_query(ow).headers["location"]
    assert "temporarily_unavailable" in _authorize_query(ow).headers["location"]
    assert [r.subject for r in _of(ops_issue_sink, "app_signin_limit")] == [
        access_issues.AUTHORIZE_PER_HOUR
    ]


def test_the_registration_limits_are_reported_when_they_fill(ops_issue_sink):
    async def created(scope, receive, send):
        await JSONResponse({"client_id": "x"}, status_code=201)(scope, receive, send)

    throttle = RegistrationThrottle(per_address_hour=2, per_day=3)
    c = TestClient(_RegistrationThrottle(created, throttle), base_url=ORIGIN)
    codes = [c.post("/register", json={}).status_code for _ in range(3)]
    assert codes == [201, 201, 429]
    assert [r.subject for r in _of(ops_issue_sink, "app_signin_limit")] == [
        access_issues.REGISTER_PER_ADDRESS
    ]
    throttle._by_address.reset()  # a new hour for this address: the day's total fills next
    assert c.post("/register", json={}).status_code == 201
    assert [r.subject for r in _of(ops_issue_sink, "app_signin_limit")] == [
        access_issues.REGISTER_PER_ADDRESS,
        access_issues.REGISTER_PER_DAY,
    ]


@pytest.mark.parametrize(
    "body,expected",
    [
        ({"error": "invalid_grant", "error_description": MARKER}, "invalid_grant"),
        ({"error": f"made_up_{MARKER}"}, "other"),
        ("not json", "other"),
    ],
)
def test_a_token_error_is_reported_by_its_standard_code_only(ops_issue_sink, body, expected):
    async def failing(scope, receive, send):
        if isinstance(body, dict):
            await JSONResponse(body, status_code=400)(scope, receive, send)
            return
        await send({"type": "http.response.start", "status": 400, "headers": []})
        await send({"type": "http.response.body", "body": body.encode()})

    c = TestClient(_TokenFailures(failing), base_url=ORIGIN)
    assert c.post("/token", data={"code": MARKER}).status_code == 400
    [rep] = _of(ops_issue_sink, "app_token_failed")
    assert rep.subject == expected
    assert MARKER not in _stored_text(ops_issue_sink)


def test_a_failed_code_exchange_through_the_real_route_is_reported(ow, ops_issue_sink):
    verifier, _ = _pkce()
    r = ow.token(
        grant_type="authorization_code",
        code=f"{MARKER}-no-such-code",
        code_verifier=verifier,
        client_id="https://claude.ai/oauth/claude-code-client-metadata",
        redirect_uri="http://localhost:54321/callback",
    )
    assert r.status_code == 400
    [rep] = _of(ops_issue_sink, "app_token_failed")
    assert rep.subject == "invalid_grant"
    assert MARKER not in _stored_text(ops_issue_sink)


def test_consent_failures_name_the_user_and_a_fixed_phrase(ow, ops_issue_sink):
    _, challenge = _pkce()
    cid = ow.consent_id(
        "https://claude.ai/oauth/claude-code-client-metadata",
        "http://localhost:54321/callback",
        challenge,
    )
    assert ow.decide("a", cid).status_code == 200
    assert ow.decide("a", cid).status_code == 409
    assert ow.decide("a", str(uuid.uuid4())).status_code == 404
    got = [(r.subject, r.user_id) for r in _of(ops_issue_sink, "app_consent_failed")]
    assert got == [
        (access_issues.CONSENT_ANSWERED, ow.users["a"]),
        (access_issues.CONSENT_UNKNOWN, ow.users["a"]),
    ]


# --- /mcp: a refused bearer and why ------------------------------------------------------------------------------


def _hosted_client(reporter) -> TestClient:
    hosted = build_hosted(app, public_origin=ORIGIN, on_refused=reporter)
    return TestClient(
        Starlette(routes=hosted.routes, lifespan=lambda _: hosted.lifespan()), base_url=ORIGIN
    )


def _mcp_status(token: str, reporter) -> int:
    with _hosted_client(reporter) as c:
        return c.post(
            "/mcp", json=INIT, headers={**MCP_HEADERS, "authorization": f"Bearer {token}"}
        ).status_code


def test_a_refused_bearer_at_mcp_names_why_and_whose(ow, ops_issue_sink):
    db = ow.db
    a = ow.users["a"]
    reporter = access_issues.RefusalReporter(connect)
    assert _mcp_status(ow.pats["a"], reporter) == 200
    assert reporter.flush(10)
    assert _of(ops_issue_sink, "mcp_token_refused") == []  # an accepted bearer reports nothing

    unknown = MARKER  # a junk bearer short enough that the writer would keep it
    assert _mcp_status(unknown, reporter) == 401

    oauth_token = ow.connect("a")["access_token"]
    with db.cursor() as cur:
        cur.execute(
            "UPDATE oauth_access_token SET resource = %s WHERE token_hash = %s",
            ("https://elsewhere.example/mcp", store.hash_secret(oauth_token)),
        )
    db.commit()
    assert _mcp_status(oauth_token, reporter) == 401

    expired = ow.connect("b")["access_token"]
    with db.cursor() as cur:
        cur.execute(
            "UPDATE oauth_access_token SET expires_at = now() - interval '1 minute' "
            "WHERE token_hash = %s",
            (store.hash_secret(expired),),
        )
        cur.execute("UPDATE api_token SET revoked_at = now() WHERE user_id = %s", (a,))
    db.commit()
    assert _mcp_status(expired, reporter) == 401
    assert _mcp_status(ow.pats["a"], reporter) == 401

    with db.cursor() as cur:
        cur.execute("UPDATE app_user SET disabled_at = now() WHERE id = %s", (ow.users["s"],))
    db.commit()
    assert _mcp_status(ow.pats["s"], reporter) == 401
    assert reporter.flush(10)

    got = [(r.subject, r.user_id) for r in _of(ops_issue_sink, "mcp_token_refused")]
    assert got == [
        (access_issues.UNKNOWN_TOKEN, None),
        (access_issues.WRONG_AUDIENCE, a),
        (access_issues.EXPIRED, ow.users["b"]),
        (access_issues.REVOKED, a),
        (access_issues.ACCOUNT_DISABLED, ow.users["s"]),
    ]
    text = _stored_text(ops_issue_sink)
    for secret in (MARKER, store.hash_secret(MARKER), oauth_token, expired, ow.pats["a"]):
        assert secret not in text


def test_a_refused_mcp_request_opens_no_connection_and_makes_no_thread_call(ow, monkeypatch):
    """The 401 goes back before any lookup: the reporter's worker is not started, so the request path itself is
    all that ran. No connection is opened for the report and the reporter is never sent to the thread pool.
    """
    import anyio.to_thread

    opened: list[int] = []

    def counting_connect():
        opened.append(1)
        return connect()

    reporter = access_issues.RefusalReporter(counting_connect, autostart=False)
    real_run_sync = anyio.to_thread.run_sync
    sent: list[object] = []

    async def spy_run_sync(func, *args, **kwargs):
        sent.append(func)
        return await real_run_sync(func, *args, **kwargs)

    monkeypatch.setattr(anyio.to_thread, "run_sync", spy_run_sync)
    assert _mcp_status(MARKER, reporter) == 401
    assert opened == []  # nothing looked up on the request path
    assert all(f is not reporter and getattr(f, "__self__", None) is not reporter for f in sent)
    assert reporter._q.qsize() == 1  # the refusal waits for the worker: a hash, a reason, no bearer
    [(queued_hash, reason, subject)] = list(reporter._q.queue)
    assert queued_hash == store.hash_secret(MARKER) and MARKER not in queued_hash
    assert reason == "not_verified" and subject is None
    assert reporter.flush(10)  # the worker now does the one lookup
    assert opened == [1]


@pytest.fixture(autouse=True)
def _stop_reporters(monkeypatch):
    """Every ``RefusalReporter`` a test makes is stopped at its end: no worker thread outlives its test."""
    made: list[access_issues.RefusalReporter] = []
    real = access_issues.RefusalReporter.__init__

    def init(self, *args, **kwargs):
        real(self, *args, **kwargs)
        made.append(self)

    monkeypatch.setattr(access_issues.RefusalReporter, "__init__", init)
    yield
    for r in made:
        r.stop()
        assert r._thread is None or not r._thread.is_alive()


@pytest.mark.ops_issue_db
def test_five_thousand_junk_bearers_make_bounded_lookups_and_rows(db):
    opened: list[int] = []

    def counting_connect():
        opened.append(1)
        return connect()

    # the bucket's clock stands still: only the burst is ever available
    reporter = access_issues.RefusalReporter(counting_connect, monotonic=lambda: 0.0)
    for i in range(5000):
        reporter(store.hash_secret(f"junk-{i}"), "not_verified", None)
        if i % 500 == 499:
            assert reporter.flush(30)
    assert reporter.flush(30) and ops_issue.flush(30)
    assert reporter.dropped == 0
    assert len(opened) == reporter.lookups == access_issues.LOOKUP_BURST
    rows, total = _count(db)
    # "unknown token" (the burst's lookups) and "not looked up (lookup budget spent)" (the rest, reported at 1,
    # 10, 100, 1000 within the hour): two rows
    assert rows == 2 and total == 5


def test_a_real_token_after_a_junk_burst_is_still_explained_a_refill_later(ow, ops_issue_sink):
    now = [0.0]
    reporter = access_issues.RefusalReporter(connect, monotonic=lambda: now[0])
    for i in range(access_issues.LOOKUP_BURST):  # junk empties the bucket
        reporter(store.hash_secret(f"junk-{i}"), "not_verified", None)
    reporter(store.hash_secret("junk-while-empty"), "not_verified", None)
    assert reporter.flush(10)
    with ow.db.cursor() as cur:
        cur.execute("UPDATE api_token SET revoked_at = now() WHERE user_id = %s", (ow.users["a"],))
    ow.db.commit()
    now[0] += access_issues.LOOKUP_REFILL_S  # one refill later
    reporter(store.hash_secret(ow.pats["a"]), "not_verified", None)
    assert reporter.flush(10)
    got = [(r.subject, r.user_id) for r in _of(ops_issue_sink, "mcp_token_refused")]
    assert got == [
        (access_issues.UNKNOWN_TOKEN, None),
        (access_issues.LOOKUP_SKIPPED, None),  # the budget phrase, never "not accepted"
        (access_issues.REVOKED, ow.users["a"]),
    ]
    assert reporter.lookups == access_issues.LOOKUP_BURST + 1


def test_each_case_has_its_own_phrase():
    phrases = [
        access_issues.WRONG_AUDIENCE,
        access_issues.REVOKED,
        access_issues.EXPIRED,
        access_issues.ACCOUNT_DISABLED,
        access_issues.UNKNOWN_TOKEN,
        access_issues.NOT_VERIFIED,
        access_issues.LOOKUP_SKIPPED,
        access_issues.LOOKUP_FAILED,
    ]
    assert len(set(phrases)) == len(phrases)


def test_no_bearer_at_all_is_a_client_discovering_sign_in_not_a_refusal(ow, ops_issue_sink):
    reporter = access_issues.RefusalReporter(connect)
    with _hosted_client(reporter) as c:
        assert c.post("/mcp", json=INIT, headers=MCP_HEADERS).status_code == 401
    assert reporter.flush(10)
    assert _of(ops_issue_sink, "mcp_token_refused") == []


def test_a_failed_lookup_says_so_and_is_counted(ops_issue_sink):
    def broken():
        raise RuntimeError("no database")

    reporter = access_issues.RefusalReporter(broken)
    reporter(store.hash_secret("some-token"), "not_verified", None)
    assert reporter.flush(10)
    [rep] = _of(ops_issue_sink, "mcp_token_refused")
    assert rep.subject == access_issues.LOOKUP_FAILED and rep.user_id is None
    assert reporter.lookup_failures == 1


def test_a_report_or_a_worker_start_that_raises_is_counted(monkeypatch):
    def broken_clock():
        raise RuntimeError("no clock")

    reporter = access_issues.RefusalReporter(lambda: None, clock=broken_clock)
    reporter("h", "wrong_audience", None)
    assert reporter.flush(10)
    assert reporter.report_failures == 1
    reporter.stop()

    stuck = access_issues.RefusalReporter(lambda: None)

    def no_thread():
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(stuck, "start", no_thread)
    stuck("h", "wrong_audience", None)  # never raises into the request
    assert stuck.report_failures == 1


def _wait_for(pred, timeout_s: float = 10.0) -> bool:
    import time

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.02)
    return pred()


def test_refusals_are_coalesced_and_the_hours_total_is_reported_when_it_ends(ops_issue_sink):
    hour = [datetime(2026, 12, 15, 10, 5, tzinfo=timezone.utc)]
    reporter = access_issues.RefusalReporter(lambda: None, clock=lambda: hour[0], idle_s=0.05)
    uid = str(uuid.uuid4())
    for _ in range(99):
        reporter("h", "wrong_audience", uid)
    assert reporter.flush(10)
    phrase = access_issues.WRONG_AUDIENCE
    assert [r.message for r in _of(ops_issue_sink, "mcp_token_refused")] == [
        f"refused: {phrase} (1 refusal this hour so far)",
        f"refused: {phrase} (10 refusals this hour so far)",
    ]
    # the hour ends and NO refusal arrives: the idle worker still reports the real total, once
    hour[0] = datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc)
    assert _wait_for(lambda: len(_of(ops_issue_sink, "mcp_token_refused")) == 3)
    assert _of(ops_issue_sink, "mcp_token_refused")[-1].message == (
        f"refused: {phrase} (99 refusals in the hour)"
    )
    reporter("h", "wrong_audience", uid)  # the new hour starts its counts over
    assert reporter.flush(10)
    assert len(_of(ops_issue_sink, "mcp_token_refused")) == 4


def test_an_hour_whose_last_report_was_its_total_is_not_reported_again(ops_issue_sink):
    hour = [datetime(2026, 12, 15, 10, 5, tzinfo=timezone.utc)]
    reporter = access_issues.RefusalReporter(lambda: None, clock=lambda: hour[0], idle_s=0.05)
    for _ in range(10):
        reporter("h", "wrong_audience", None)
    assert reporter.flush(10)
    hour[0] = datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc)
    reporter("h2", "wrong_audience", None)  # a refusal in the new hour makes the roll happen now
    assert reporter.flush(10)
    msgs = [r.message for r in _of(ops_issue_sink, "mcp_token_refused")]
    assert len(msgs) == 3 and not any("in the hour" in m for m in msgs)


def test_the_reporters_losses_show_on_the_issues_tab(client, db, monkeypatch):
    reporter = access_issues.RefusalReporter(lambda: None, autostart=False)
    reporter.dropped, reporter.lookup_failures, reporter.report_failures = 4, 1, 2
    monkeypatch.setattr(access_issues, "_active", reporter)
    got = client.get("/admin/issues").json()
    [fact] = [f for f in got["facts"] if f["kind"] == "issue_log_dropped"]
    assert fact["detail"].startswith(
        "the /mcp refusal reporter dropped 4 refusals; 1 refusal lookup failed; 2 refusal reports failed "
        "since this process started ("
    )
    assert got["read_error"] is False

    def boom():
        raise RuntimeError("unreadable")

    monkeypatch.setattr(access_issues, "reporter_losses", boom)  # fail-open: no fact, no 500
    got = client.get("/admin/issues")
    assert got.status_code == 200
    assert [f for f in got.json()["facts"] if f["kind"] == "issue_log_dropped"] == []


def test_every_access_kind_is_registered_in_the_access_area():
    kinds = {
        "signin_paused",
        "password_change_paused",
        "app_signin_limit",
        "mcp_token_refused",
        "app_token_failed",
        "app_consent_failed",
        "password_reset",
        "account_disabled",
        "account_enabled",
    }
    assert {k for k, spec in ops_issue.KINDS.items() if spec.area == "access"} == kinds
    assert all(not ops_issue.KINDS[k].workspace_sourced for k in kinds)


# --- every new kind: the dedupe key holds nothing the caller supplies --------------------------------------------


def _drive_discovery_degraded(uid, i):
    from workbench import discovery_issues
    from workbench.discovery_v2 import MultiNetRunReport

    report = MultiNetRunReport(
        efts_pages_ok=i,
        efts_pages_attempted=i + 3,
        efts_failed_terms=[f"{MARKER}{i}"],
        capped_terms=[f"{MARKER}c{i}"] * (i % 3),
        tail_sweep_status="failed",
    )
    discovery_issues.report_degraded(discovery_issues.BUILD_STUDIO, uid, report)


def _drive_discovery_failed(uid, i):
    from ingest.edgar.fulltext import DiscoveryDegraded
    from workbench import discovery_issues

    discovery_issues.report_failed(discovery_issues.BUILD_STUDIO, uid, DiscoveryDegraded(i, i + 9))


# each driver gets the account and a varying index, and feeds the index into whatever caller input the kind takes
_DRIVERS = {
    "signin_paused": lambda uid, i: access_issues.signin_paused(uid),
    "password_change_paused": lambda uid, i: access_issues.password_change_paused(uid),
    "app_signin_limit": lambda uid, i: access_issues.app_signin_limit(
        access_issues.AUTHORIZE_PER_ADDRESS
    ),
    "mcp_token_refused": lambda uid, i: access_issues.mcp_token_refused(
        access_issues.REVOKED, uid, seen=10**i
    ),
    "app_token_failed": lambda uid, i: access_issues.app_token_failed(f"{MARKER}_{i}"),
    "app_consent_failed": lambda uid, i: access_issues.app_consent_failed(
        access_issues.CONSENT_GONE, uid
    ),
    "password_reset": lambda uid, i: access_issues.account_event(
        "password_reset", uid, access_issues.BY_CLI
    ),
    "account_disabled": lambda uid, i: access_issues.account_event(
        "account_disabled", uid, access_issues.BY_STEWARD
    ),
    "account_enabled": lambda uid, i: access_issues.account_event(
        "account_enabled", uid, access_issues.BY_STEWARD
    ),
    "discovery_degraded": _drive_discovery_degraded,
    "discovery_failed": _drive_discovery_failed,
}


def test_the_drivers_cover_every_new_kind():
    new = {k for k, spec in ops_issue.KINDS.items() if spec.area in ("access", "discovery")}
    assert set(_DRIVERS) == new


@pytest.mark.ops_issue_db
@pytest.mark.parametrize("kind", sorted(_DRIVERS))
def test_varied_caller_input_is_one_row_per_kind_and_account(db, kind):
    _away_from_the_hour_edge()
    uids = [_user(db, f"dk-{uuid.uuid4().hex[:6]}@access.test") for _ in range(2)]
    for uid in uids:
        for i in range(1, 6):
            _DRIVERS[kind](uid, i)
    assert ops_issue.flush(30)
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT dedupe_key, user_id, n FROM ops_issue WHERE kind = %s", (kind,))
        rows = cur.fetchall()
    db.rollback()
    by_user = {r["user_id"] for r in rows}
    # one row per account (a kind that names no account: one row in all)
    assert len(rows) == len(by_user) and len(rows) in (1, 2)
    assert sum(r["n"] for r in rows) == 10
    for r in rows:
        assert MARKER not in r["dedupe_key"]
        # the key is the kind, a fixed phrase and at most the account id: no digit of the caller's index
        tail = r["dedupe_key"].replace(str(r["user_id"]), "") if r["user_id"] else r["dedupe_key"]
        assert not any(ch.isdigit() for ch in tail), r["dedupe_key"]

"""The two password throttles under a parallel burst, and the change-password pause (``app/auth.py``,
``app/throttle.py``; docs/AUTH.md "Sign-in protections").

The limit on failed password checks is taken BEFORE the argon2 check, so N requests fired at once get no more
guesses than ``login_max_failures``. Each burst here is real threads against the real routes; the slow step (the
argon2 check) is replaced by a gate that holds every request that reached it until the test has seen how many did,
so nothing depends on timing.
"""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import auth, client_address
from app.deps import get_conn
from app.main import app
from domain.scopes import FOUNDING_WORKSPACE_ID
from domain.settings import get_settings
from tests.auth_fixtures import sign_out

PASSWORD = "correct horse battery"
NEW = "a brand new passphrase"
WRONG = "not the password at all"
TOO_MANY_CURRENT = "Too many current-password attempts from your network. Try again in a minute."
BURST = 12


class Gate:
    """Stands in for the slow password check: counts the callers that reached it and holds each one until
    ``open`` is set. Answers ``result`` (a wrong password by default)."""

    def __init__(self, result: object = False) -> None:
        self.result = result
        self.arrived = 0
        self.open = threading.Event()
        self._lock = threading.Lock()

    def __call__(self, *args: object, **kwargs: object) -> object:
        with self._lock:
            self.arrived += 1
        assert self.open.wait(30), "the test never opened the gate"
        return self.result


def _burst(gate: Gate, send, n: int = BURST) -> tuple[int, list[int]]:
    """Fire ``n`` requests at once. Returns how many reached the gate before any was let through, and every
    status code. The gate opens only once each request has either reached it or been answered."""
    codes: list[int] = []
    lock = threading.Lock()

    def run(i: int) -> None:
        code = send(i)
        with lock:
            codes.append(code)

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with lock:
            answered = len(codes)
        if gate.arrived + answered >= n:
            break
        time.sleep(0.005)
    reached = gate.arrived
    gate.open.set()
    for t in threads:
        t.join(30)
    assert len(codes) == n
    return reached, codes


@pytest.fixture
def world(db, monkeypatch):
    """No signed-in override, the test's connection, a trusted proxy (so ``X-Real-IP`` names the address)."""
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    with db.cursor() as cur:
        cur.execute("TRUNCATE app_user CASCADE")
    db.commit()
    auth.reset_throttle()
    monkeypatch.delenv("ALPHADECK_SYSTEM_TOKEN", raising=False)
    get_settings.cache_clear()
    client_address.reset_cache()
    monkeypatch.setattr(client_address, "_resolve", lambda name: frozenset({"testclient"}))
    ids = {}
    for who in ("owner", "other"):
        ids[who] = auth.create_user(
            db,
            email=f"{who}@burst.invalid",
            display_name=who,
            password=PASSWORD,
            workspace_id=FOUNDING_WORKSPACE_ID,
        )
    db.commit()
    yield ids
    app.dependency_overrides.clear()
    auth.reset_throttle()
    get_settings.cache_clear()
    client_address.reset_cache()


def _client() -> TestClient:
    return TestClient(app, base_url="https://testserver", raise_server_exceptions=False)


def _login(c: TestClient, who: str = "owner", password: str = PASSWORD, *, ip: str = "203.0.113.5"):
    return c.post(
        "/auth/login",
        json={"email": f"{who}@burst.invalid", "password": password},
        headers={"X-Real-IP": ip},
    )


def _change(c: TestClient, current: str, new: str = NEW, *, ip: str = "203.0.113.5", **kw):
    return c.post(
        "/auth/change-password",
        json={"current": current, "new": new},
        headers={"X-Real-IP": ip, **kw.pop("headers", {})},
        **kw,
    )


# --- sign-in -----------------------------------------------------------------------------------------------------


def test_a_parallel_burst_of_sign_ins_gets_no_more_guesses_than_the_limit(world, monkeypatch):
    limit = get_settings().login_max_failures
    gate = Gate()
    monkeypatch.setattr(auth, "_dummy_verify", gate)  # an unknown email spends the throwaway check

    def send(i: int) -> int:
        return _login(_client(), f"guess{i}", WRONG, ip="198.51.100.9").status_code

    reached, codes = _burst(gate, send)
    assert reached == limit  # the old order let all twelve reach the check
    assert sorted(codes) == [401] * limit + [429] * (BURST - limit)
    assert _login(_client(), ip="198.51.100.9").status_code == 429  # and the address is now paused
    assert _login(_client(), ip="198.51.100.10").status_code == 200  # nobody else is


def test_a_success_gives_its_attempt_back(world):
    """D3: a success neither clears the address's count nor adds to it."""
    limit = get_settings().login_max_failures
    for _ in range(limit + 3):
        assert _login(_client()).status_code == 200
    for _ in range(limit - 1):
        assert _login(_client(), password=WRONG).status_code == 401
    for _ in range(limit + 3):
        assert _login(_client()).status_code == 200  # one short of the limit, and it stays there
    assert _login(_client(), password=WRONG).status_code == 401
    assert _login(_client()).status_code == 429


def test_a_burst_of_right_passwords_pauses_nobody(world, monkeypatch):
    """Attempts in flight hold a place, so some of a burst may be told to wait; none is a failure."""
    gate = Gate(result=True)
    monkeypatch.setattr(auth, "verify_password", gate)
    reached, codes = _burst(gate, lambda i: _login(_client(), ip="198.51.100.30").status_code)
    assert reached == get_settings().login_max_failures
    assert set(codes) <= {200, 429} and codes.count(200) == reached
    assert not auth.is_locked_out(auth.throttle_key("198.51.100.30"))
    assert _login(_client(), ip="198.51.100.30").status_code == 200


# --- change-password ---------------------------------------------------------------------------------------------


def _signed_in(who: str = "owner", *, ip: str = "203.0.113.5") -> TestClient:
    c = _client()
    assert _login(c, who, ip=ip).status_code == 200
    return c


def test_wrong_current_passwords_pause_change_password(world):
    limit = get_settings().login_max_failures
    c = _signed_in()
    assert [_change(c, WRONG).status_code for _ in range(limit)] == [400] * limit
    paused = _change(c, PASSWORD)  # even the RIGHT current password
    assert paused.status_code == 429
    assert paused.json()["detail"] == TOO_MANY_CURRENT
    assert (
        _login(_client()).status_code == 200
    )  # the password did not change, and sign-in is not paused
    key = auth.password_change_key(world["owner"], "203.0.113.5")
    assert not auth._password_changes.is_locked_out(key, now=10**12)  # the pause ends
    assert _change(c, PASSWORD).status_code == 204


def test_the_pause_is_per_user_and_address(world):
    """Whoever holds a stolen session cannot keep the owner from changing the password somewhere else, and one
    user's wrong guesses never pause another user behind the same address."""
    limit = get_settings().login_max_failures
    thief = _signed_in()
    for _ in range(limit):
        assert _change(thief, WRONG, ip="198.51.100.66").status_code == 400
    assert _change(thief, PASSWORD, ip="198.51.100.66").status_code == 429
    neighbor = _signed_in("other", ip="198.51.100.66")
    assert _change(neighbor, PASSWORD, ip="198.51.100.66").status_code == 204
    owner = _signed_in(ip="192.0.2.44")
    assert _change(owner, PASSWORD, ip="192.0.2.44").status_code == 204
    assert thief.get("/auth/me").status_code == 401  # the owner's change signed the thief out


def test_only_a_wrong_current_password_counts(world):
    limit = get_settings().login_max_failures
    c = _signed_in()
    for _ in range(limit - 1):
        assert _change(c, WRONG).status_code == 400
    for _ in range(limit + 2):  # a refused NEW password is not a guess at the current one
        assert _change(c, PASSWORD, "x" * 1025).status_code == 422
    assert _change(c, PASSWORD).status_code == 204  # a success gives its attempt back
    for _ in range(
        limit - 2
    ):  # the earlier count is still there: one short of the limit, then the limit
        assert _change(c, NEW, PASSWORD).status_code == 204
        assert _change(c, PASSWORD, NEW).status_code == 204
    assert _change(c, WRONG).status_code == 400
    assert _change(c, NEW).status_code == 429


def test_failed_sign_ins_and_wrong_current_passwords_are_counted_apart(world):
    limit = get_settings().login_max_failures
    c = _signed_in()
    for _ in range(limit):
        assert _login(_client(), password=WRONG).status_code == 401
    assert _login(_client()).status_code == 429
    assert _change(c, PASSWORD).status_code == 204


def test_a_parallel_burst_of_wrong_current_passwords_gets_no_more_guesses_than_the_limit(
    world, monkeypatch
):
    limit = get_settings().login_max_failures
    cookie = _signed_in().cookies.get(auth.SESSION_COOKIE)
    gate = Gate()
    monkeypatch.setattr(auth, "verify_password", gate)

    def send(i: int) -> int:
        return _change(
            _client(), WRONG, headers={"cookie": f"{auth.SESSION_COOKIE}={cookie}"}
        ).status_code

    reached, codes = _burst(gate, send)
    assert reached == limit  # the old code checked every one of the twelve
    assert sorted(codes) == [400] * limit + [429] * (BURST - limit)

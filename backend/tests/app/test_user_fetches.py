"""Bounded user-triggered fetches (security hardening PR 1b, docs/AUTH.md §User-triggered fetches).

A plain user's click may still pull server-sourced data (SEC, the price vendor), but only:

- for a company on one of their OWN cards: extract and etf-holdings answer 404 with a fixed message for any other
  security, before any fetch;
- never pulling prices on demand (V2 W7b): the price pull is the steward's (403 for a plain user, nothing counted or
  fetched), and the old get-data auto-confirm route is gone; a new company's prices arrive through the promote's lane,
  which a fund or SPAC attach now starts too (``start_member_load``);
- within a per-user DAILY ALLOWANCE (``app/allowance.py``, table ``user_action_count``): over it is 429 with a
  fixed message naming the reset; it resets on the next market day; a steward is not limited; 0 = no limit; the
  count is one atomic upsert, so racing requests cannot pass the limit;
- never changing the shared security master: the OTC price-symbol resolve and the draft's identity enrichment run
  for a steward only (a plain user's draft still SEES the identity, computed for the response);
- never holding the company write lock across the vendor fetch (that test lives in
  ``test_workbench_write_lock.py``).

Built WITHOUT the suite's signed-in override: a real plain user and a real steward, each on their own workspace,
signed in through ``POST /auth/login`` (the PR 1a pattern). No test reaches SEC, OpenFIGI or a price vendor: every
fetch seam is faked, and the vendor entry points raise if called.
"""

from __future__ import annotations

import threading
import uuid
from datetime import date, datetime, timedelta

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import allowance, auth
from app.deps import get_conn
from app.main import app
from db.session import connect
from domain.extraction import ExtractionResult
from domain.market_time import market_now
from domain.settings import get_settings
from repositories import thesis_repo
from tests.app.test_workbench_api import (
    _decomp,
    _efts_page,
    _FakeEfts,
    _FakeLLM,
    _subs,
)
from tests.auth_fixtures import sign_out
from tests.ingest.test_extract_newest_filing import OKLO, FakeClient, _companyfacts, _text
from tests.ingest.test_extract_newest_filing import _subs as _efsubs
from tests.thread_support import BARRIER_TIMEOUT_S, join_all

PASSWORD = "correct horse battery"
NOT_ON_YOUR_CARDS = "This company is not on any of your cards. Add it to a card first."
DATA = "00000000-0000-0000-0000-000000000001"


def _workspace(db, label: str) -> uuid.UUID:
    wid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, name, kind) VALUES (%s, %s, 'workspace')", (wid, label)
        )
    return wid


def _client(email: str) -> TestClient:
    c = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    r = c.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return c


def _security(db, ticker: str, *, cik: str | None, exchange: str | None = None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, exchange, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, '2026-01-01')",
            (sid, DATA, ticker, f"{ticker} Inc", cik, exchange),
        )
    db.commit()
    return sid


def _master_rows(db) -> list[tuple]:
    """Every master row, every column, in a stable order: the before/after proof that nothing changed."""
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT * FROM security_master ORDER BY id")
        rows = [tuple(sorted((k, str(v)) for k, v in r.items())) for r in cur.fetchall()]
    db.rollback()
    return rows


def _promote(c: TestClient, db, *security_ids: uuid.UUID) -> uuid.UUID:
    with db.cursor() as cur:
        cur.execute(
            "SELECT id, ticker FROM security_master WHERE id = ANY(%s)", (list(security_ids),)
        )
        ticker = {r["id"]: r["ticker"] for r in cur.fetchall()}
    db.rollback()
    r = c.post(
        "/workbench/theses",
        json={
            "name": f"Fetch card {uuid.uuid4().hex[:8]}",
            "narrative": "a synthetic narrative for the bounded-fetch proof",
            "basket": [
                {"ticker": ticker[sid], "role": "the name", "security_id": str(sid)}
                for sid in security_ids
            ],
            "segments": [],
        },
    )
    assert r.status_code == 200, r.text
    return uuid.UUID(r.json()["id"])


def _bar(d: date, close: float) -> dict:
    return {"d": d, "open": close, "high": close, "low": close, "close": close, "volume": 1000}


class _FakeSource:
    requested: list[str] = []

    def get_bars(self, ticker, *, allow_live=True, force_refresh=False):
        _FakeSource.requested.append(ticker)
        return [_bar(date(2026, 7, 1), 10.0)]


@pytest.fixture
def fakes(monkeypatch):
    """Every fetch seam faked; the vendor entry points raise. Returns the call log."""
    from app.routers import workbench as wb
    from ingest.prices import ingest_security as price_leg

    calls: dict[str, list] = {"extract": [], "resolve": [], "fund": []}

    def boom(*a, **kw):
        raise AssertionError("a vendor was called")

    monkeypatch.setattr("securities.figi._fetch_live", boom)
    monkeypatch.setattr("securities.sec_tickers.cik_for", boom)

    def fake_extract(client, cik):
        calls["extract"].append(cik)
        return ExtractionResult(facts=[])

    def fake_fund(ticker, **kw):
        calls["fund"].append(ticker)
        return None  # "not in the SEC fund file": a 404 after the checks, with no SEC traffic

    monkeypatch.setattr(wb, "extract_with_annual_fallback", fake_extract)
    # a plain user's extract (W7a): purity only, through its own entry
    monkeypatch.setattr(wb, "extract_purity_for_security", fake_extract, raising=False)
    monkeypatch.setattr(wb.fund_tickers, "resolve", fake_fund)
    _FakeSource.requested = []
    monkeypatch.setattr(price_leg, "YahooPriceSource", _FakeSource)
    return calls


@pytest.fixture
def people(db, security_id, monkeypatch, fakes):
    """A plain user P and a steward S, each on their own workspace. P's card holds DEVCO (``security_id``) and
    an OTC name; ``other`` is on nobody's card."""
    sign_out(app)
    app.dependency_overrides[get_conn] = lambda: db
    with db.cursor() as cur:
        cur.execute("TRUNCATE app_user CASCADE")
    auth.reset_throttle()
    monkeypatch.delenv("ALPHADECK_SYSTEM_TOKEN", raising=False)
    monkeypatch.delenv("ALPHADECK_COOKIE_SECURE", raising=False)
    get_settings.cache_clear()
    w_p, w_s = (_workspace(db, f"fetches {x}") for x in ("P", "S"))
    auth.create_user(db, email="p@uf.test", display_name="P", password=PASSWORD, workspace_id=w_p)
    auth.create_user(
        db,
        email="s@uf.test",
        display_name="S",
        password=PASSWORD,
        role="super_admin",
        workspace_id=w_s,
    )
    db.commit()
    otc = _security(db, "OTCX", cik="0007770001", exchange="OTC")
    other = _security(db, "OTHR", cik="0009990001")
    p, s = _client("p@uf.test"), _client("s@uf.test")
    p_card = _promote(p, db, security_id, otc)
    with (
        db.cursor() as cur
    ):  # the card's own promote may have spent fast-lane price pulls: start each test at 0
        cur.execute("DELETE FROM user_action_count")
    db.commit()
    yield {
        "p": p,
        "s": s,
        "p_card": p_card,
        "own": security_id,
        "otc": otc,
        "other": other,
        "p_id": auth_user_id(db, "p@uf.test"),
        "calls": fakes,
    }
    app.dependency_overrides.clear()
    auth.reset_throttle()
    get_settings.cache_clear()


def auth_user_id(db, email: str) -> uuid.UUID:
    with db.cursor() as cur:
        cur.execute("SELECT id FROM app_user WHERE lower(email) = lower(%s)", (email,))
        return cur.fetchone()["id"]


@pytest.fixture
def limits(monkeypatch):
    """Set allowance limits for one test: ``limits(extract=2, price_pull=1)``."""

    def set_(**per_action: int) -> None:
        for action, n in per_action.items():
            monkeypatch.setenv(f"ALPHADECK_ALLOWANCE_{action.upper()}_PER_DAY", str(n))
        get_settings.cache_clear()

    yield set_
    get_settings.cache_clear()


# --- the four fetch routes, by name ------------------------------------------------------------------------------


def _extract(c, sid):
    return c.get(f"/workbench/securities/{sid}/extract")


def _pull(c, sid):
    return c.post(f"/workbench/securities/{sid}/ingest-prices")


def _holdings(c, sid):
    return c.get(f"/workbench/securities/{sid}/etf-holdings")


FETCHES = {"extract": _extract, "holdings": _holdings}


# --- own cards only ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("action", list(FETCHES))
def test_a_plain_users_fetch_of_a_security_on_none_of_their_cards_is_404(people, db, action):
    before = _master_rows(db)
    r = FETCHES[action](people["p"], people["other"])
    assert r.status_code == 404, r.text
    assert r.json()["detail"] == NOT_ON_YOUR_CARDS
    assert people["calls"] == {"extract": [], "resolve": [], "fund": []}
    assert _FakeSource.requested == []  # nothing fetched
    assert _master_rows(db) == before
    assert allowance.used(db, people["p_id"], action) == 0  # a refused request spends nothing


def test_a_security_on_another_users_card_is_404_to_a_plain_user(people, db):
    s_card_member = _security(db, "STEW", cik="0008880001")
    _promote(people["s"], db, s_card_member)
    assert _extract(people["p"], s_card_member).status_code == 404


@pytest.mark.parametrize("action", list(FETCHES))
def test_a_plain_users_fetch_on_their_own_card_passes_the_check(people, action):
    r = FETCHES[action](people["p"], people["own"])
    # holdings: the faked fund file has no such fund (404 with ITS message, after the checks)
    if action == "holdings":
        assert r.status_code == 404 and r.json()["detail"] != NOT_ON_YOUR_CARDS
        assert people["calls"]["fund"] == ["DEVCO"]
    else:
        assert r.status_code == 200, r.text


def test_a_steward_may_fetch_any_security(people):
    assert _extract(people["s"], people["other"]).status_code == 200
    assert _pull(people["s"], people["other"]).status_code == 200


# --- a plain user's extract is purity only (W7a, docs/PLATFORM_VALUES.md) ------------------------------------------
#
# A share count and cash/burn are platform values the steward decides; a plain user never sees an unverified
# extracted number. These run the REAL extractor entries over a recording fake SEC client serving the repo's
# extractor fixtures, so the response AND every request it made are checked.


class _RecordingSec(FakeClient):
    """``FakeClient`` that records every request URL and answers an unknown read with an empty one (so today's
    annual path runs to its end instead of failing on a missing fixture)."""

    urls: list[str] = []

    def get_json(self, url: str, cache_key: str, **kw):
        _RecordingSec.urls.append(url)
        if cache_key.startswith(("companyfacts/", "submissions/")):
            return super().get_json(url, cache_key, **kw)
        return {}

    def get_text(self, url: str, cache_key: str, **kw):
        _RecordingSec.urls.append(url)
        return self._docs.get(cache_key.split("/")[1], "")


@pytest.fixture
def sec(monkeypatch):
    """Point the extract route at the real extractor entries and a recording fake SEC client. Call it with the
    submissions rows to serve; returns the list of request URLs."""
    from app.routers import workbench as wb
    from ingest.edgar import extract as ex

    monkeypatch.setattr(wb, "extract_with_annual_fallback", ex.extract_with_annual_fallback)
    if hasattr(ex, "extract_purity_for_security"):
        monkeypatch.setattr(wb, "extract_purity_for_security", ex.extract_purity_for_security)

    def serve(*rows) -> list[str]:
        docs = {
            OKLO["new_tenq"][1]: _text(OKLO["new_tenq_text"]),
            OKLO["tenk"][1]: _text(OKLO["tenk_text"]),
        }
        client = _RecordingSec(_companyfacts(OKLO["cik"]), _efsubs(*rows), docs)
        _RecordingSec.urls = []
        monkeypatch.setattr(wb, "EdgarClient", lambda **kw: client)
        return _RecordingSec.urls

    return serve


_SHARE_OR_CASH = ("share", "cash", "burn", "investments")


def _share_or_cash_figures(body, path: str = "") -> list[str]:
    """Every place in a JSON body that carries a share-count or cash figure: a candidate of any type but purity,
    or a number under a share / cash / burn key. Walks the whole body, not only ``facts``."""
    found: list[str] = []
    if isinstance(body, dict):
        if "fact_type" in body and body["fact_type"] != "revenue_mix":
            found.append(f"{path} is a {body['fact_type']} candidate")
        for k, v in body.items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                if any(w in k.lower() for w in _SHARE_OR_CASH):
                    found.append(f"{path}.{k}={v}")
            found += _share_or_cash_figures(v, f"{path}.{k}")
    elif isinstance(body, list):
        for i, v in enumerate(body):
            found += _share_or_cash_figures(v, f"{path}[{i}]")
    return found


def _doc_requested(urls: list[str], row) -> bool:
    return any(row[1].replace("-", "") in u for u in urls)


def test_a_plain_users_extract_is_purity_only_and_never_reads_the_values_filing(people, sec):
    urls = sec(OKLO["new_tenq"], OKLO["tenk"])  # the newer 10-Q is the values filing
    r = _extract(people["p"], people["own"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert [f["fact_type"] for f in body["facts"]] == ["revenue_mix"]
    assert body["facts"][0]["value"] is None
    assert _share_or_cash_figures(body) == []
    assert not _doc_requested(
        urls, OKLO["new_tenq"]
    )  # the share-count / cash document is never fetched
    assert _doc_requested(urls, OKLO["tenk"])  # purity's own document is


def test_a_plain_users_extract_of_an_annual_filer_reads_purity_not_covered_and_fetches_only_submissions(
    people, sec
):
    twenty_f = ("20-F", "0001628280-26-099001", "x-20f.htm", "2026-04-20", "2025-12-31")
    urls = sec(twenty_f, OKLO["old_tenq"])
    r = _extract(people["p"], people["own"])
    assert r.status_code == 200, r.text
    assert r.json() == {
        "facts": [],
        "empty_reason": "purity-not-covered",
        "runway_empty_reason": None,
    }
    assert len(urls) == 1 and "/submissions/" in urls[0], urls


def test_a_stewards_extract_still_returns_all_three(people, sec):
    urls = sec(OKLO["new_tenq"], OKLO["tenk"])
    r = _extract(people["s"], people["own"])
    assert r.status_code == 200, r.text
    assert sorted(f["fact_type"] for f in r.json()["facts"]) == [
        "cash_burn",
        "revenue_mix",
        "shares_outstanding",
    ]
    assert _doc_requested(urls, OKLO["new_tenq"]) and _doc_requested(urls, OKLO["tenk"])


def test_a_plain_users_purity_estimate_still_attaches(people, db, sec):
    """The thesis-aware purity estimate (SURFACE 1b) still runs on a plain user's purity-only extract."""
    from app.deps import get_purity_client
    from llm.purity_estimate import PurityProposal

    sec(OKLO["new_tenq"], OKLO["tenk"])
    app.dependency_overrides[get_purity_client] = lambda: object()
    from app.routers import workbench as wb

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            wb,
            "propose_purity",
            lambda llm, narrative, c: PurityProposal(pct=0.4, reason="r", segment="seg"),
        )
        r = people["p"].get(
            f"/workbench/securities/{people['own']}/extract",
            params={"thesis_id": str(people["p_card"])},
        )
    assert r.status_code == 200, r.text
    (pu,) = r.json()["facts"]
    assert pu["fact_type"] == "revenue_mix" and pu["value"] == 0.4
    assert pu["estimate_source"] == "llm_proposed"
    assert _share_or_cash_figures(r.json()) == []


# --- no shared-master write on a plain user's click ---------------------------------------------------------------


def _auto_resolver(monkeypatch, calls):
    from app.routers import workbench as wb
    from securities.price_symbol import PriceSymbolProposal

    def fake(sec, **kw):
        calls.append(sec.ticker)
        return PriceSymbolProposal(tier="AUTO", proposed_symbol="OTCXD", why="251 vs 16")

    monkeypatch.setattr(wb, "resolve_price_symbol", fake)


def test_a_plain_users_otc_pull_is_refused_and_never_resolves_or_writes_the_price_symbol(
    people, db, monkeypatch
):
    calls: list[str] = []
    _auto_resolver(monkeypatch, calls)
    before = _master_rows(db)
    r = _pull(people["p"], people["otc"])
    assert r.status_code == 403, r.text  # the price pull is the steward's (W7b)
    assert calls == []  # the resolver never ran for a plain user
    assert _FakeSource.requested == []  # nothing fetched
    assert _master_rows(db) == before


def test_a_stewards_otc_pull_still_resolves_and_writes_the_price_symbol(people, db, monkeypatch):
    calls: list[str] = []
    _auto_resolver(monkeypatch, calls)
    r = _pull(people["s"], people["otc"])
    assert r.status_code == 200, r.text
    assert calls == ["OTCX"] and _FakeSource.requested == ["OTCXD"]
    with db.cursor() as cur:
        cur.execute("SELECT price_symbol FROM security_master WHERE id = %s", (people["otc"],))
        assert cur.fetchone()["price_symbol"] == "OTCXD"


@pytest.fixture
def inline_drafts(monkeypatch):
    from workbench import draft_jobs

    draft_jobs.reset_state()
    monkeypatch.setattr(
        draft_jobs, "_DEFAULT_EXECUTOR", lambda job, run: draft_jobs._run_job(job, run)
    )
    yield
    draft_jobs.reset_state()


def _draft_as(c: TestClient, db, card: uuid.UUID) -> dict:
    from app.deps import get_decompose_client, get_edgar_client, get_research_client
    from domain.enums import TermTier
    from domain.thesis import TermSetEntry

    thesis_repo.set_term_set(db, card, [TermSetEntry(term="nuclear", tier=TermTier.SIGNAL)])
    db.commit()
    edgar = _FakeEfts(
        {
            "efts/nuclear_0.json": _efts_page(
                ("0001849056", "Oklo Inc.  (OKLO)  (CIK 0001849056)"),
                ("0001849057", "Gone Corp  (GONE)  (CIK 0001849057)"),
            ),
            "submissions/CIK0001849056.json": _subs("1849056"),
            # no current listing -> 'inactive' -> the status gate downgrades it
            "submissions/CIK0001849057.json": _subs("1849057", exchanges=(), tickers=()),
        }
    )
    app.dependency_overrides[get_edgar_client] = lambda: edgar
    app.dependency_overrides[get_research_client] = lambda: _FakeLLM(research_returns=None)
    app.dependency_overrides[get_decompose_client] = lambda: _FakeLLM(
        returns=_decomp(("Oklo Inc.", "OKLO"), ("Gone Corp", "GONE"))
    )
    started = c.post(f"/workbench/theses/{card}/draft-chain")
    assert started.status_code == 202, started.text
    polled = c.get(f"/workbench/theses/{card}/draft-chain/jobs/{started.json()['job_id']}")
    assert polled.status_code == 200 and polled.json()["status"] == "done", polled.text
    return {p["name"]: p for p in polled.json()["result"]["placements"]}


def test_a_plain_users_draft_writes_no_master_row_and_still_carries_identity(
    people, db, inline_drafts
):
    oklo = _security(db, "OKLO", cik="0001849056")
    gone = _security(db, "GONE", cik="0001849057")
    before = _master_rows(db)
    by_name = _draft_as(people["p"], db, people["p_card"])
    assert _master_rows(db) == before  # the shared master is unchanged
    # ...and the draft reads exactly as an enriched one would (computed for the response, never stored)
    p = by_name["OKLO Inc"]
    assert p["status"] == "placed" and p["security_id"] == str(oklo)
    assert (p["sector"], p["exchange"], p["listing_status"]) == (
        "Electric Services",
        "Nasdaq",
        "active",
    )
    assert p["business_type"] == "utilities"
    g = by_name["GONE Inc"]
    assert (
        g["status"] == "ambiguous" and g["listing_status"] == "inactive"
    )  # the status gate still works
    assert [c["security_id"] for c in g["candidates"]] == [str(gone)]


def test_a_stewards_draft_still_stores_the_identity(people, db, inline_drafts):
    oklo = _security(db, "OKLO", cik="0001849056")
    _security(db, "GONE", cik="0001849057")
    s_card = _promote(people["s"], db, people["own"])
    _draft_as(people["s"], db, s_card)
    with db.cursor() as cur:
        cur.execute("SELECT sector, status FROM security_master WHERE id = %s", (oklo,))
        row = cur.fetchone()
    assert (row["sector"], row["status"]) == ("Electric Services", "active")


# --- the daily allowance ------------------------------------------------------------------------------------------

LIMIT_MSG_START = "Daily allowance reached:"


def test_the_allowance_answers_429_at_the_limit_with_a_fixed_message(people, db, limits):
    limits(extract=2)
    assert _extract(people["p"], people["own"]).status_code == 200
    assert _extract(people["p"], people["own"]).status_code == 200
    r = _extract(people["p"], people["own"])
    assert r.status_code == 429
    assert r.json()["detail"] == (
        "Daily allowance reached: 2 extracts a day. It resets at midnight America/New_York time."
    )
    assert len(people["calls"]["extract"]) == 2  # the refused request fetched nothing
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM user_action_count")
        assert cur.fetchone()["n"] == 1  # one row per (user, action, market day)
    assert allowance.used(db, people["p_id"], "extract") == 2  # a refusal is not counted


def test_each_action_has_its_own_allowance(people, limits):
    limits(extract=1, holdings=1)
    assert _extract(people["p"], people["own"]).status_code == 200
    assert _extract(people["p"], people["own"]).status_code == 429
    assert (
        _holdings(people["p"], people["own"]).status_code == 404
    )  # the faked fund file, after the count
    assert _holdings(people["p"], people["own"]).status_code == 429


def test_the_holdings_allowance(people, limits):
    limits(holdings=1)
    assert (
        _holdings(people["p"], people["own"]).status_code == 404
    )  # the faked fund file, after the count
    r = _holdings(people["p"], people["own"])
    assert r.status_code == 429 and r.json()["detail"].startswith(LIMIT_MSG_START)


def test_the_allowance_resets_on_the_next_market_day(people, limits, pin_market_clock):
    limits(extract=1)
    today = market_now()
    pin_market_clock(today)
    assert _extract(people["p"], people["own"]).status_code == 200
    assert _extract(people["p"], people["own"]).status_code == 429
    pin_market_clock(today + timedelta(days=1))
    assert _extract(people["p"], people["own"]).status_code == 200


def test_a_steward_is_not_limited(people, db, limits):
    limits(extract=1, price_pull=1)
    for _ in range(3):
        assert _extract(people["s"], people["other"]).status_code == 200
        assert _pull(people["s"], people["other"]).status_code == 200
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM user_action_count")
        assert cur.fetchone()["n"] == 0  # a steward is never counted


def test_zero_means_no_limit(people, db, limits):
    limits(extract=0)
    for _ in range(3):
        assert _extract(people["p"], people["own"]).status_code == 200


def test_the_draft_and_term_allowances(people, limits, inline_drafts):
    limits(chain_draft=1, term_run=1)
    card = people["p_card"]
    from app.deps import (
        get_decompose_client,
        get_edgar_client,
        get_keyword_client,
        get_research_client,
        get_tier_rec_client,
    )

    app.dependency_overrides[get_keyword_client] = lambda: _FakeLLM(returns=None)
    app.dependency_overrides[get_tier_rec_client] = lambda: _FakeLLM(returns=None)
    app.dependency_overrides[get_edgar_client] = lambda: _FakeEfts({})
    app.dependency_overrides[get_research_client] = lambda: _FakeLLM(research_returns=None)
    app.dependency_overrides[get_decompose_client] = lambda: _FakeLLM(returns=None)
    # the first term run passes the allowance (whatever the fake model answers), the second is refused
    assert people["p"].post(f"/workbench/theses/{card}/recommend-tiers").status_code != 429
    r = people["p"].post(f"/workbench/theses/{card}/terms", json={})
    assert r.status_code == 429 and "term or tier runs" in r.json()["detail"]
    assert people["p"].post(f"/workbench/theses/{card}/draft-chain").status_code != 429
    r = people["p"].post(f"/workbench/theses/{card}/draft-chain")
    assert r.status_code == 429 and "chain drafts" in r.json()["detail"]


def test_the_count_is_atomic_under_concurrent_requests(people, limits):
    """Twenty racing consumers on their own connections, a limit of five: exactly five pass."""
    limits(price_pull=5)
    uid = people["p_id"]
    results: list[bool] = []
    lock = threading.Lock()
    barrier = threading.Barrier(20, timeout=BARRIER_TIMEOUT_S)
    errors: list[str] = []

    def worker():
        try:
            conn = connect()
            try:
                barrier.wait()
                ok = allowance.consume(conn, uid, "price_pull")
                with lock:
                    results.append(ok)
            finally:
                conn.close()
        except Exception as exc:  # a dropped connection or a broken barrier: report it, never hang
            barrier.abort()  # release the others at once instead of making them wait out the timeout
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    join_all(threads, what="racing consumers")
    assert not errors, f"{len(errors)} of 20 racing consumers failed: {sorted(set(errors))}"
    assert results.count(True) == 5
    conn = connect()
    try:
        assert allowance.used(conn, uid, "price_pull") == 5
    finally:
        conn.close()


def test_consume_refuses_a_batch_larger_than_what_is_left(people, db, limits):
    limits(price_pull=3)
    assert allowance.consume(db, people["p_id"], "price_pull", n=2) is True
    assert (
        allowance.consume(db, people["p_id"], "price_pull", n=2) is False
    )  # 2 + 2 > 3: nothing counted
    assert allowance.used(db, people["p_id"], "price_pull") == 2
    assert allowance.consume(db, people["p_id"], "price_pull", n=1) is True
    assert allowance.consume(db, people["p_id"], "price_pull", n=5) is False


def test_the_settings_defaults(monkeypatch):
    """The reviewed defaults (V2 W7b): ceilings sized to one person's real day. ``price_pull`` now counts only the
    new names a promote's or an attach's fast lane loads at once. The auto-confirm allowance is retired with its
    route."""
    for action in ("EXTRACT", "PRICE_PULL", "HOLDINGS", "CHAIN_DRAFT", "TERM_RUN", "FLAG"):
        monkeypatch.delenv(f"ALPHADECK_ALLOWANCE_{action}_PER_DAY", raising=False)
    get_settings.cache_clear()
    s = get_settings()
    assert (
        s.allowance_extract_per_day,
        s.allowance_price_pull_per_day,
        s.allowance_holdings_per_day,
        s.allowance_chain_draft_per_day,
        s.allowance_term_run_per_day,
        s.allowance_flag_per_day,
    ) == (300, 200, 200, 20, 50, 50)
    assert not hasattr(s, "allowance_auto_confirm_per_day")
    assert "auto_confirm" not in allowance.LABELS
    get_settings.cache_clear()


# --- the promote's fast lane spends price pulls -------------------------------------------------------------------


@pytest.fixture
def lane(monkeypatch):
    """The fast lane taken for any promote (outside the window, few cold names); record the kicks."""
    from app.routers import workbench as wb
    from pipeline import onboarding

    kicks: list[set] = []
    monkeypatch.setattr(
        wb,
        "_plan_lane",
        lambda conn, tid, tenant, ids: onboarding.PromotePlan(frozenset(ids), True),
    )
    monkeypatch.setattr(
        wb, "_kick_member_ingest", lambda tid, ids, tenant_id=None: kicks.append(set(ids))
    )
    return kicks


def test_a_plain_users_fast_lane_counts_its_new_names_as_price_pulls(people, db, limits, lane):
    limits(price_pull=10)
    a, b = _security(db, "AAAA", cik="0005550001"), _security(db, "BBBB", cik="0005550002")
    before = allowance.used(db, people["p_id"], "price_pull")
    r = people["p"].post(
        "/workbench/theses",
        json={
            "name": "lane card",
            "narrative": "the fast lane spends price pulls",
            "basket": [
                {"ticker": "AAAA", "role": "x", "security_id": str(a)},
                {"ticker": "BBBB", "role": "x", "security_id": str(b)},
            ],
            "segments": [],
        },
    )
    assert r.status_code == 200, r.text
    assert lane[-1] == {a, b}
    assert allowance.used(db, people["p_id"], "price_pull") == before + 2  # one per new name


def test_a_spent_allowance_sends_the_fast_lane_to_the_queue(people, db, limits, lane):
    limits(price_pull=1)
    lane.clear()
    a, b = _security(db, "AAAA", cik="0005550001"), _security(db, "BBBB", cik="0005550002")
    r = people["p"].post(
        "/workbench/theses",
        json={
            "name": "lane card",
            "narrative": "the fast lane spends price pulls",
            "basket": [
                {"ticker": "AAAA", "role": "x", "security_id": str(a)},
                {"ticker": "BBBB", "role": "x", "security_id": str(b)},
            ],
            "segments": [],
        },
    )
    assert r.status_code == 200, r.text  # the promote itself never fails over the allowance
    assert lane == []  # no fast-lane ingest
    body = r.json()
    assert body["ingest"] is None
    assert body["onboarding"]["new_members"] == 2
    assert "today's limit on loading new names at once is used up" in body["onboarding"]["reason"]


def test_a_stewards_fast_lane_is_not_counted(people, db, limits, lane):
    limits(price_pull=1)
    a = _security(db, "AAAA", cik="0005550001")
    _promote(people["s"], db, a, people["own"])
    assert lane[-1] == {a, people["own"]}


# --- every fetch route carries its allowance ----------------------------------------------------------------------

_CHARGED = {
    ("GET", "/workbench/securities/{security_id}/extract"): "extract",
    ("GET", "/workbench/securities/{security_id}/etf-holdings"): "holdings",
    ("POST", "/workbench/theses/{thesis_id}/draft-chain"): "chain_draft",
    ("POST", "/workbench/theses/{thesis_id}/terms"): "term_run",
    ("POST", "/workbench/theses/{thesis_id}/recommend-tiers"): "term_run",
    ("POST", "/build/blueprint"): "term_run",
    ("POST", "/build/theses/{thesis_id}/discover"): "chain_draft",
    ("POST", "/build/theses/{thesis_id}/candidates/{candidate_id}/extract-purity"): "extract",
}


def test_each_fetch_route_carries_its_allowance_dependency():
    seen = {}
    for r in app.routes:
        if not isinstance(r, APIRoute):
            continue
        for method in r.methods:
            for dep in r.dependant.dependencies:
                action = getattr(dep.call, "allowance_action", None)
                if action is not None:
                    seen[(method, r.path)] = action
    assert seen == _CHARGED


def test_the_flag_explainer_is_steward_only(people, db, monkeypatch):
    """``POST /workbench/facts/explain`` is steward-only (W7a): a plain user never holds a FLAG candidate (a share
    count and cash are the steward's), so a user's call is the steward-only 403 and counts nothing; the steward's
    is answered and never counted."""
    from app.deps import get_llm_client
    from tests.app.test_workbench_api import _flag_candidate

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    app.dependency_overrides[get_llm_client] = lambda: _FakeLLM(returns=None)
    p, s = people["p"], people["s"]
    r = p.post("/workbench/facts/explain", json=_flag_candidate())
    assert r.status_code == 403, r.text
    assert allowance.used(db, people["p_id"], "extract") == 0
    assert s.post("/workbench/facts/explain", json=_flag_candidate()).status_code == 200
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM user_action_count")
        assert cur.fetchone()["n"] == 0  # nobody spent anything


# --- the price pull is the steward's; the auto-confirm route is gone (V2 W7b) ----------------------------------


def test_the_auto_confirm_route_is_gone():
    paths = {r.path for r in app.routes if isinstance(r, APIRoute)}
    assert "/workbench/facts/auto-confirm" not in paths
    assert not any("auto-confirm" in p for p in app.openapi()["paths"])


def test_the_price_pull_is_steward_only(people, db, limits):
    """A plain user's pull on a company on their own card is the steward-only 403: nothing fetched, nothing
    counted. The steward's pull still runs (and is never counted)."""
    limits(price_pull=10)
    r = _pull(people["p"], people["own"])
    assert r.status_code == 403, r.text
    assert _FakeSource.requested == []
    assert allowance.used(db, people["p_id"], "price_pull") == 0
    s = _pull(people["s"], people["own"])
    assert s.status_code == 200, s.text
    assert _FakeSource.requested == ["DEVCO"]
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM user_action_count")
        assert cur.fetchone()["n"] == 0


# --- a fund or SPAC attach loads its new company the way a promote does (V2 W7b) --------------------------------


class _Job:
    def __init__(self, job_id: str) -> None:
        self.job_id = job_id


@pytest.fixture
def kicked(monkeypatch):
    """The fast lane taken (outside the window, few cold names); every kick recorded and answered with a job."""
    from app.routers import workbench as wb
    from pipeline import onboarding

    kicks: list[set] = []
    monkeypatch.setattr(
        wb,
        "_plan_lane",
        lambda conn, tid, tenant, ids: onboarding.PromotePlan(frozenset(ids), True),
    )

    def kick(tid, ids, tenant_id=None):
        kicks.append(set(ids))
        return _Job(f"job-{len(kicks)}")

    monkeypatch.setattr(wb, "_kick_member_ingest", kick)
    return kicks


def _fund(db, ticker: str = "FNDX") -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, instrument_kind, valid_from) "
            "VALUES (%s, %s, %s, %s, 'etf', '2026-01-01')",
            (sid, DATA, ticker, f"{ticker} Test ETF"),
        )
    db.commit()
    return sid


def _attach_fund(c: TestClient, card: uuid.UUID, symbol: str = "FNDX"):
    return c.post("/radar/funds/attach", json={"thesis_id": str(card), "symbol": symbol})


def _attach_spac(c: TestClient, card: uuid.UUID, cik: str):
    return c.post("/radar/spac/attach", json={"thesis_id": str(card), "cik": cik})


def test_a_plain_users_fund_attach_starts_the_new_member_load(people, db, limits, kicked):
    limits(price_pull=10)
    fund = _fund(db)
    r = _attach_fund(people["p"], people["p_card"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["added"] is True
    assert kicked == [{fund}]  # the promote's fast lane, for the one new company
    assert body["ingest"] == {"job_id": "job-1", "new_members": 1}
    assert body["onboarding"] is None
    assert (
        allowance.used(db, people["p_id"], "price_pull") == 1
    )  # one unit per new name, as a promote


def test_a_plain_users_spac_attach_starts_the_new_member_load(people, db, limits, kicked):
    limits(price_pull=10)
    sid = _security(db, "SPCX", cik="0004440001")
    r = _attach_spac(people["p"], people["p_card"], "0004440001")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["added"] is True
    assert kicked == [{sid}]
    assert body["ingest"] == {"job_id": "job-1", "new_members": 1}
    assert body["onboarding"] is None
    assert allowance.used(db, people["p_id"], "price_pull") == 1


def test_a_cold_attached_fund_is_queued_for_onboarding(people, db):
    """The REAL lane (no plan stub): a company no live card held is queued for the staged onboarding job, and the
    answer carries the fast-lane job or the queue (which one depends on the clock: inside the nightly window the
    lane queues)."""
    fund = _fund(db)
    r = _attach_fund(people["p"], people["p_card"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["ingest"] is None) != (body["onboarding"] is None)
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM security_onboarding WHERE security_id = %s", (fund,))
        assert cur.fetchone()["n"] == 1


def test_a_spent_allowance_sends_an_attach_to_the_queue(people, db, limits, kicked):
    from app.routers.workbench import FAST_LANE_ALLOWANCE_SPENT

    limits(price_pull=1)
    assert allowance.consume(db, people["p_id"], "price_pull")  # today's one unit is gone
    _fund(db)
    body = _attach_fund(people["p"], people["p_card"]).json()
    assert kicked == []
    assert body["ingest"] is None
    assert body["onboarding"] == {
        "queued": 1,
        "new_members": 1,
        "reason": FAST_LANE_ALLOWANCE_SPENT,
    }
    assert allowance.used(db, people["p_id"], "price_pull") == 1


def test_an_attach_at_the_global_ingest_cap_queues_and_spends_nothing(
    people, db, limits, kicked, monkeypatch
):
    from app.routers.workbench import INGEST_AT_CAPACITY
    from workbench import ingest_jobs

    limits(price_pull=10)
    monkeypatch.setattr(ingest_jobs, "has_room", lambda thesis_id: False)
    _fund(db)
    body = _attach_fund(people["p"], people["p_card"]).json()
    assert kicked == []
    assert body["onboarding"]["reason"] == INGEST_AT_CAPACITY
    assert (
        allowance.used(db, people["p_id"], "price_pull") == 0
    )  # the cap is checked before the allowance


def test_an_already_attached_fund_starts_nothing(people, db, limits, kicked):
    limits(price_pull=10)
    _fund(db)
    assert _attach_fund(people["p"], people["p_card"]).json()["added"] is True
    kicked.clear()
    again = _attach_fund(people["p"], people["p_card"]).json()
    assert again["already"] is True
    assert kicked == []
    assert again["ingest"] is None and again["onboarding"] is None
    assert allowance.used(db, people["p_id"], "price_pull") == 1  # only the first attach spent


def test_an_already_attached_spac_starts_nothing(people, db, limits, kicked):
    limits(price_pull=10)
    _security(db, "SPCX", cik="0004440001")
    assert _attach_spac(people["p"], people["p_card"], "0004440001").json()["added"] is True
    kicked.clear()
    again = _attach_spac(people["p"], people["p_card"], "0004440001").json()
    assert again["already"] is True and kicked == []
    assert again["ingest"] is None and again["onboarding"] is None


def test_a_stewards_attach_is_not_counted(people, db, limits, kicked):
    limits(price_pull=1)
    s_card = _promote(people["s"], db, people["own"])
    kicked.clear()
    fund = _fund(db)
    body = _attach_fund(people["s"], s_card).json()
    assert kicked == [{fund}] and body["ingest"] is not None
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM user_action_count")
        assert cur.fetchone()["n"] == 0


def test_the_day_is_the_market_day(monkeypatch):
    from domain import market_time

    instant = datetime(2026, 11, 12, 23, 30, tzinfo=market_time.market_tz())
    monkeypatch.setattr(market_time, "market_now", lambda tz=None: instant)
    assert allowance.market_day() == date(2026, 11, 12)

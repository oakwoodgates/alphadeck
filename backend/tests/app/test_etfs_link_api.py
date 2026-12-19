"""The ETFs link on a stored card: funds only, and every fund there.

ETFs is the third fixed silent link (Context, ETFs, Bench). A fund is a member whose master row is
``instrument_kind='etf'``. The refusal rules (``domain.thesis.fund_conflicts`` / ``silent_conflicts``) are unit-tested
in ``tests/domain/test_silent_links.py`` and at the candidate write in ``tests/repositories/test_candidate_repo.py``.
Here: a stored fund reads back in ETFs, a whole-card write that re-sends the card (the wipe-trap) keeps the ETFs rows
and their context role, and the company search says which matches are funds. Tickers here are made up (the funds
are the repo's fixture funds).
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from db.session import DEFAULT_TENANT_ID
from tests.cards import save_card

_SEGS = [{"label": "Reactors"}, {"label": "Discovered"}]


def _security(db, ticker: str, *, kind: str = "equity", cik: str | None = None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, instrument_kind, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, kind, date(2026, 1, 1)),
        )
    db.commit()
    return sid


def _row(ticker: str, sid: uuid.UUID | None, segment: str | None, **kw) -> dict:
    d = {
        "ticker": ticker,
        "role": "r",
        "security_id": str(sid) if sid is not None else None,
        "segment": segment,
        "authored_by": "system_drafted",
    }
    d.update(kw)
    return d


def _count(db, tid: str, table: str = "basket_member") -> int:
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table} WHERE thesis_id = %s", (tid,))
        return cur.fetchone()["n"]


@pytest.fixture
def ids(db) -> dict[str, uuid.UUID]:
    return {
        "URA": _security(db, "URA", kind="etf"),
        "LIT": _security(db, "LIT", kind="etf"),
        "QZRA": _security(db, "QZRA", cik="0009990001"),
        "QZRB": _security(db, "QZRB", cik="0009990002"),
    }


def _saved(client, db, ids) -> str:
    """A saved card: one company in a real link, one fund in ETFs (with a context role)."""
    return str(
        save_card(
            db,
            DEFAULT_TENANT_ID,
            {
                "name": "ETFs link",
                "narrative": "x",
                "segments": _SEGS,
                "basket": [
                    _row("QZRA", ids["QZRA"], "Reactors"),
                    _row("URA", ids["URA"], "ETFs", context_role="benchmark"),
                ],
            },
        )
    )


def test_a_fund_in_etfs_reads_back_in_the_fixed_link(client, db, ids):
    tid = _saved(client, db, ids)
    got = {m["ticker"]: m for m in client.get(f"/theses/{tid}").json()["basket"]}
    assert got["URA"]["segment"] == "ETFs" and got["URA"]["context_role"] == "benchmark"
    assert got["QZRA"]["segment"] == "Reactors"
    assert [s["label"] for s in client.get(f"/theses/{tid}").json()["segments"]][-3:] == [
        "Context",
        "ETFs",
        "Bench",
    ]


def test_the_wipe_trap_a_whole_card_write_keeps_the_etfs_rows_and_their_role(client, db, ids):
    """A narrative edit through Build Studio's commit re-writes the card from its stored basket: the ETFs row
    and its context role survive, and COUNT THE TABLE — no row appears or vanishes, and an unchanged roster
    appends no snapshot."""
    tid = _saved(client, db, ids)
    before = (_count(db, tid), _count(db, tid, "basket_snapshot"))
    stored = client.get(f"/theses/{tid}").json()
    again = client.post(
        "/build/commit-blueprint",
        json={
            "existing_thesis_id": tid,
            "name": stored["name"],
            "narrative": "an edited narrative",
        },
    )
    assert again.status_code == 200, again.text
    assert (_count(db, tid), _count(db, tid, "basket_snapshot")) == before
    got = {m["ticker"]: m for m in client.get(f"/theses/{tid}").json()["basket"]}
    assert got["URA"]["segment"] == "ETFs" and got["URA"]["context_role"] == "benchmark"


def test_the_company_search_says_which_matches_are_funds(client, db, ids):
    """The Add-a-name typeahead carries each match's ``instrument_kind`` (the field was already on the wire,
    always "equity"), so the editor can file a picked fund into ETFs."""
    hits = {h["ticker"]: h for h in client.get("/workbench/securities", params={"q": "URA"}).json()}
    assert hits["URA"]["instrument_kind"] == "etf"
    hits = {h["ticker"]: h for h in client.get("/workbench/securities", params={"q": "QZR"}).json()}
    assert {t: h["instrument_kind"] for t, h in hits.items()} == {
        "QZRA": "equity",
        "QZRB": "equity",
    }

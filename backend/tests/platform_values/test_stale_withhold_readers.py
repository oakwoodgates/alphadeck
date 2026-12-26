"""A share count the steward WITHHELD on the Stale companies tab (``platform_values.stale``) reaches every reader that
picks over the point-in-time view itself, from real rows (``docs/STALE_COMPANIES.md``, "Contracts").

One rule (``stale.withhold_rows`` + ``stale.withholds``), asked after each live ``pick_current`` on share counts: the
Workbench market cap (the scored read and Ticker Lookup's), the dashboards' caps (Hot Board, Insider Tracker, Theme
Leaderboard, Peer Table, Ticker Lookup, Market Map), the filing rows, Build Studio and the data flags. For each:
before any decision the cap is the count times the close; withheld, the count reads as none (blank cap, said as
withheld); a history view (the public clock) still reads it (invariant 1); reopened it is back; a newer count written
after the decision ends it by itself. A guard holds every share-count reader to the rule (or a stated reason).

DB-backed (the shared ``db`` fixture; skips when Postgres is unreachable). A steward action commits on its own
connection and must start with no open transaction, so every seed is committed first.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from db.bitemporal import append_fact
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID
from ingest.shares import ingest_shares_outstanding
from platform_values import stale, steward
from tests.session_days import last_session_through

STEWARD = "steward@withhold.test"
OLD_REF = "https://www.sec.gov/Archives/edgar/data/8/000000000824000001/q.htm"
NEW_REF = "https://www.sec.gov/Archives/edgar/data/8/000000000826000002/q.htm"
OLD_COUNT, NEW_COUNT, CLOSE = 12_000_000.0, 13_000_000.0, 2.0
HISTORY_KNOWN = datetime(2100, 1, 1, tzinfo=timezone.utc)

# a view: (known_at, clock). LIVE is what ``serve_view`` gives today's as-of; HISTORY a public-clock view
LIVE: tuple[datetime | None, str] = (None, "record")
HISTORY: tuple[datetime | None, str] = (HISTORY_KNOWN, "public")


def _commit_read(db, fn: Callable[[], Any]) -> Any:
    db.rollback()
    try:
        return fn()
    finally:
        db.rollback()


def _count(db, sid: UUID, d: date, n: float, ref: str, **ads: Any) -> UUID:
    """A machine-applied cover count, public from its filing's acceptance a few days after the cover date (so a
    public-clock view of a past as-of sees it exactly as it was filed)."""
    fid = ingest_shares_outstanding(
        db,
        sid,
        shares=n,
        source="cover",
        source_ref=ref,
        event_date=d,
        ratified_by="auto",
        tenant_id=DATA_TENANT_ID,
        filing_accepted=datetime.combine(d + timedelta(days=5), time(16), tzinfo=timezone.utc),
        **ads,
    )
    db.commit()
    return fid


@pytest.fixture
def gone(db):
    """A company whose last share count is 700 days old (past the age limit), with a close on the last
    market session before today."""
    today = market_today()
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, "GONE", "GONE Corp", "0000000008", date(2020, 1, 1)),
        )
    db.commit()
    fid = _count(db, sid, today - timedelta(days=700), OLD_COUNT, OLD_REF)
    bar = last_session_through(today - timedelta(days=1))
    append_fact(
        db,
        "fact_price_eod",
        {
            "tenant_id": DATA_TENANT_ID,
            "security_id": sid,
            "d": bar,
            "close": CLOSE,
            "volume": 1000.0,
            "valid_from": bar,
        },
    )
    db.commit()
    return {"sid": sid, "fid": fid, "today": today}


def _pit(db, sid: UUID, asof: date, view):
    from signals.base import PointInTimeData

    known_at, clock = view
    return PointInTimeData(
        db, asof=asof, known_at=known_at, workspace=DATA_TENANT_ID, basket=[sid], clock=clock
    )


def _held(db, sid: UUID, view) -> dict | None:
    return stale.withhold_rows(db, [sid], live=view[1] == "record").get(sid)


# --- each seam: (the cap's value, whether it says the count is withheld) ----------------------------------------


def _hot_board(db, sid, asof, view):
    from app.routers.dashboards.hot_board import read_tape

    c = read_tape(
        _pit(db, sid, asof, view), sid, asof, {}, None, None, None, _held(db, sid, view)
    ).cap
    return c.value, c.gap == "withheld"


def _insider_tracker(db, sid, asof, view):
    from app.routers.dashboards.insider_tracker import read_tape

    c = read_tape(_pit(db, sid, asof, view), sid, None, _held(db, sid, view)).cap
    return c.value, c.gap == "withheld"


def _theme_leaderboard(db, sid, asof, view):
    from app.routers.dashboards.theme_leaderboard import read_tape

    c = read_tape(_pit(db, sid, asof, view), sid, asof, {}, None, _held(db, sid, view)).cap
    return c.value, c.gap == "withheld"


def _peer_table(db, sid, asof, view):
    from app.routers.dashboards.peer_table import read_reads
    from dashboards.market_cap import cap_cell

    reads, _ = read_reads(db, [sid], asof, view[0], view[1], workspace=DATA_TENANT_ID)
    c = cap_cell(reads[sid])
    return c.value, c.gap == "withheld"


def _ticker_lookup(db, sid, asof, view):
    from app.routers.dashboards.ticker_lookup import read_company
    from dashboards.ticker_lookup import cap_of

    r = read_company(_pit(db, sid, asof, view), sid, asof, False, _held(db, sid, view))
    c = cap_of(None, r.close, r.shares, r.splits, withheld=r.shares_withheld)
    return c.value, c.gap == "withheld"


def _market_map(db, sid, asof, view):
    from app.routers.dashboards.market_map import _readings

    c = _readings(db, [sid], asof, view[0], view[1], workspace=DATA_TENANT_ID)[sid].cap.cell
    return c.value, c.gap == "withheld"


def _scored(fig) -> tuple[float | None, bool]:
    from workbench.scoring import WITHHELD_SHARES_REF

    refs = [p.ref for p in fig.provenance]
    if WITHHELD_SHARES_REF in refs:
        assert not any(
            p.detail.get("shares") for p in fig.provenance
        )  # no count in the provenance either
    return fig.value, WITHHELD_SHARES_REF in refs


def _workbench(db, sid, asof, view):
    from app.routers.workbench import read_scored_member
    from domain.thesis import BasketMember, Thesis

    member = BasketMember(ticker="GONE", role="", security_id=sid)
    thesis = Thesis(
        id=uuid4(),
        tenant_id=DATA_TENANT_ID,
        name="withhold",
        narrative="x",
        segments=[],
        basket=[member],
    )
    out = read_scored_member(db, thesis, member, asof, view=view)
    return _scored(out.market_cap)


def _ticker_lookup_scored(db, sid, asof, view):
    from app.routers.dashboards.ticker_lookup import read_company_extras

    scored, _, _ = read_company_extras(
        db, sid, asof, view[0], view[1], workspace=DATA_TENANT_ID, user_id=uuid4()
    )
    return _scored(scored.market_cap)


SEAMS = {
    "hot_board": _hot_board,
    "insider_tracker": _insider_tracker,
    "theme_leaderboard": _theme_leaderboard,
    "peer_table": _peer_table,
    "ticker_lookup": _ticker_lookup,
    "market_map": _market_map,
    "workbench": _workbench,
    "ticker_lookup_scored": _ticker_lookup_scored,
}


@pytest.mark.parametrize("seam", sorted(SEAMS))
def test_a_withheld_count_blanks_the_cap_on_a_live_view_only_until_reopened_or_a_newer_count(
    db, gone, seam
):
    sid, today = gone["sid"], gone["today"]
    read = SEAMS[seam]

    def cap(view=LIVE):
        return _commit_read(db, lambda: read(db, sid, today, view))

    # not withheld: the count times the close, on both clocks
    assert cap() == (OLD_COUNT * CLOSE, False)
    assert cap(HISTORY) == (OLD_COUNT * CLOSE, False)

    out = steward.stale_decide(
        db, sid, action="withhold", reason="deregistered", note="too old to use", by=STEWARD
    )
    assert cap() == (None, True)  # blank, and it says why
    assert cap(HISTORY) == (
        OLD_COUNT * CLOSE,
        False,
    )  # a decision made today never rewrites history

    steward.stale_reopen(db, out.decision_id, by=STEWARD, note="reconsidered")
    assert cap() == (OLD_COUNT * CLOSE, False)  # reopened: back

    steward.stale_decide(
        db, sid, action="withhold", reason="deregistered", note="again", by=STEWARD
    )
    assert cap() == (None, True)
    _count(db, sid, today - timedelta(days=20), NEW_COUNT, NEW_REF)
    assert cap() == (NEW_COUNT * CLOSE, False)  # a newer count ends the decision by itself


def test_the_peer_table_still_counts_a_withheld_count_as_a_workbench_fact(db, gone):
    """The "with a Workbench fact" filter keeps a company whose only Workbench fact is a withheld count: withholding
    blanks the cap, it never makes the name vanish (WB#2)."""
    from app.routers.dashboards.peer_table import read_reads
    from dashboards.peer_table import has_workbench_fact

    sid, today = gone["sid"], gone["today"]

    def reads():
        got, _ = read_reads(db, [sid], today, None, "record", workspace=DATA_TENANT_ID)
        return got[sid]

    before = _commit_read(db, reads)
    assert before.shares is not None and not (before.cash_burn or before.mix or before.dilution)
    assert has_workbench_fact(before)
    steward.stale_decide(
        db, sid, action="withhold", reason="deregistered", note="too old", by=STEWARD
    )
    after = _commit_read(db, reads)
    assert after.shares is None and after.shares_withheld
    assert has_workbench_fact(after)


def test_a_keep_decision_changes_no_cap(db, gone):
    sid, today = gone["sid"], gone["today"]
    steward.stale_decide(db, sid, action="keep", reason="deregistered", note="final", by=STEWARD)
    for seam in SEAMS.values():
        assert _commit_read(db, lambda s=seam: s(db, sid, today, LIVE)) == (
            OLD_COUNT * CLOSE,
            False,
        )


def test_the_market_map_puts_no_filing_cover_count_in_place_of_a_withheld_one(db, gone):
    """A recent 10-Q cover count would stand in for a missing Workbench count; it never stands in for a withheld
    one: the steward withheld the company's count, not one source of it."""
    sid, today = gone["sid"], gone["today"]
    filed = today - timedelta(days=30)
    append_fact(
        db,
        "fact_fundamentals",
        {
            "tenant_id": DATA_TENANT_ID,
            "security_id": sid,
            "metric_key": "shares_out_cover_xbrl",
            "fiscal_period": "Q2",
            "period_end": filed - timedelta(days=10),
            "value": 50_000_000.0,
            "unit": "shares",
            "basis": "native",
            "accession": "0000000008-26-000003",
            "valid_from": filed,
        },
    )
    db.commit()
    steward.stale_decide(
        db, sid, action="withhold", reason="deregistered", note="too old", by=STEWARD
    )
    assert _commit_read(db, lambda: _market_map(db, sid, today, LIVE)) == (None, True)


def test_the_filing_row_of_a_withheld_count_stays_and_shows_no_figure(db, gone):
    from dashboards.filings import SHARES_WITHHELD_LINE, read_filing_rows

    sid, today = gone["sid"], gone["today"]

    def headlines(view=LIVE) -> list[str]:
        rows = _commit_read(
            db,
            lambda: read_filing_rows(
                db,
                [sid],
                today,
                view[0],
                view[1],
                days=1000,
                kinds={"ratified"},
                workspace=DATA_TENANT_ID,
            ),
        )[sid]
        return [r.headline for r in rows]

    def shows_figure(lines: list[str]) -> bool:
        return any("shares outstanding 12" in h for h in lines)

    assert shows_figure(headlines()) and not any(SHARES_WITHHELD_LINE in h for h in headlines())
    out = steward.stale_decide(
        db, sid, action="withhold", reason="deregistered", note="too old", by=STEWARD
    )
    live = headlines()
    assert len(live) == 1 and SHARES_WITHHELD_LINE in live[0] and not shows_figure(live)
    assert shows_figure(headlines(HISTORY))
    steward.stale_reopen(db, out.decision_id, by=STEWARD)
    assert shows_figure(headlines())


def test_build_studio_reads_a_withheld_count_as_none_on_a_live_view_only(db, gone):
    from app.routers.build_studio import _batch_shares

    sid, today = gone["sid"], gone["today"]

    def picked(asof: date) -> float | None:
        row = _commit_read(db, lambda: _batch_shares(db, [sid], asof)).get(sid)
        return None if row is None else float(row["shares"])

    past = today - timedelta(days=30)  # a past as-of: ``serve_view`` gives the public clock
    assert picked(today) == OLD_COUNT and picked(past) == OLD_COUNT
    out = steward.stale_decide(
        db, sid, action="withhold", reason="deregistered", note="too old", by=STEWARD
    )
    assert picked(today) is None
    assert picked(past) == OLD_COUNT
    steward.stale_reopen(db, out.decision_id, by=STEWARD)
    assert picked(today) == OLD_COUNT
    steward.stale_decide(db, sid, action="withhold", reason="deregistered", note="x", by=STEWARD)
    _count(db, sid, today - timedelta(days=20), NEW_COUNT, NEW_REF)
    assert picked(today) == NEW_COUNT


def test_the_market_cap_flag_reads_a_withheld_count_as_none_on_a_live_view_only(db, tmp_path: Path):
    """The count's ADS ratio is unread, so the market cap's flag fires while the flags read it. Withheld, the cap is
    blank by the steward's decision, not a data fault: the live view raises nothing; a history view still does.
    """
    from pipeline.data_flags import read_flags

    today = market_today()
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, "ADRX", "ADRX plc", "0000000009", date(2020, 1, 1)),
        )
    db.commit()
    _count(db, sid, today - timedelta(days=700), OLD_COUNT, OLD_REF, ads_ratio_status="unread")
    bar = last_session_through(today - timedelta(days=1))
    append_fact(
        db,
        "fact_price_eod",
        {
            "tenant_id": DATA_TENANT_ID,
            "security_id": sid,
            "d": bar,
            "close": CLOSE,
            "volume": 1000.0,
            "valid_from": bar,
        },
    )
    db.commit()

    def flagged(view=LIVE) -> bool:
        got = _commit_read(
            db,
            lambda: read_flags(
                db,
                tenant_id=DATA_TENANT_ID,
                security_ids=[sid],
                tickers={sid: "ADRX"},
                asof=today,
                known_at=view[0],
                clock=view[1],
                stale_days=30,
                edgar_cache_dir=tmp_path,
            ),
        )
        return "market_cap_share_count" in {f.kind for f in got[sid].flags}

    assert flagged() and flagged(HISTORY)
    out = steward.stale_decide(
        db, sid, action="withhold", reason="deregistered", note="too old", by=STEWARD
    )
    assert not flagged()
    assert flagged(HISTORY)
    steward.stale_reopen(db, out.decision_id, by=STEWARD)
    assert flagged()
    steward.stale_decide(db, sid, action="withhold", reason="deregistered", note="x", by=STEWARD)
    _count(db, sid, today - timedelta(days=20), NEW_COUNT, NEW_REF, ads_ratio_status="unread")
    assert flagged()  # the newer count ended the decision: its own unread ratio flags again


def test_a_history_view_reads_no_withhold_rows_and_an_empty_set_reads_nothing(db, monkeypatch):
    calls: list[object] = []
    monkeypatch.setattr(stale.repo, "standing", lambda conn, ids: calls.append(ids) or {})
    assert stale.withhold_rows(db, [uuid4()], live=False) == {}
    assert stale.withhold_rows(db, [], live=True) == {}
    assert calls == []
    stale.withhold_rows(db, [uuid4(), uuid4()], live=True)
    assert len(calls) == 1  # one read for the whole batch


# --- the guard: every share-count reader asks the one rule, or says why it need not --------------------------------

_BACKEND = Path(__file__).resolve().parents[2]
# the rule's names: ``platform_values.stale.withhold_rows`` / ``withholds`` and ``dashboards.market_cap.workbench_shares``
_RULE = frozenset({"withhold_rows", "withholds", "workbench_shares"})
# a raw read of the table: ``FROM`` or ``JOIN`` it in a string that is not a docstring
_SQL = re.compile(r"\b(?:FROM|JOIN)\s+fact_shares_outstanding\b", re.IGNORECASE)
# a share-count reader that does not ask the rule, with its reason
_EXEMPT: dict[str, str] = {
    "signals/base.py": "the accessor's own definition",
    "app/routers/dashboards/track_record.py": "a cap AT an arm date: history, judged on the counts public then",
    "app/routers/admin.py": "the steward's health count of rows outside the data tenant; shows no count",
    "platform_values/steward.py": "the steward writer: it must see the count it decides on",
    "repositories/platform_value_repo.py": "the steward's store reads; read_states applies the rule on top",
    "repositories/stale_company_repo.py": "last_count_write, an input of the rule itself",
    "pipeline/platform_repair_guard.py": "the repair CLIs' guard (writers' side): lists facts a decision names",
    "pipeline/repair_filing_dates.py": "an operator repair CLI over stored versions; shows no user a count",
}


def _name(call: ast.Call) -> str | None:
    return getattr(call.func, "id", None) or getattr(call.func, "attr", None)


def _why_a_reader(tree: ast.AST, text: str) -> list[str]:
    """How a module reads share counts: the point-in-time accessor, an as-of read naming the table, or raw SQL
    naming it (docstrings left out)."""
    docs = {
        id(n.value)
        for n in ast.walk(tree)
        if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)
    }
    why: set[str] = set()
    if "shares_outstanding_facts(" in text:
        why.add("accessor")
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and _name(n) in ("as_of", "as_of_many"):
            args = [*n.args, *(k.value for k in n.keywords)]
            if any(
                isinstance(a, ast.Constant) and a.value == "fact_shares_outstanding" for a in args
            ):
                why.add("as_of")
        if (
            isinstance(n, ast.Constant)
            and isinstance(n.value, str)
            and id(n) not in docs
            and _SQL.search(n.value)
        ):
            why.add("sql")
    return sorted(why)


def _asks_the_rule(tree: ast.AST) -> bool:
    """A real import of the rule (one of its names, or the ``platform_values.stale`` module) AND a call of one of
    its names: a comment or a docstring naming it does not count."""
    imported = any(
        isinstance(n, ast.ImportFrom)
        and (
            any(a.name in _RULE for a in n.names)
            or (n.module == "platform_values" and any(a.name == "stale" for a in n.names))
        )
        for n in ast.walk(tree)
    )
    called = any(isinstance(n, ast.Call) and _name(n) in _RULE for n in ast.walk(tree))
    return imported and called


def _readers() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for d in sorted(_BACKEND.iterdir()):
        if not d.is_dir() or d.name.startswith(".") or d.name in ("tests", "__pycache__"):
            continue
        for p in sorted(d.rglob("*.py")):
            text = p.read_text(encoding="utf-8")
            if "fact_shares_outstanding" not in text and "shares_outstanding_facts(" not in text:
                continue
            why = _why_a_reader(ast.parse(text), text)
            if why:
                out[p.relative_to(_BACKEND).as_posix()] = why
    return out


def test_every_share_count_reader_asks_the_withhold_rule():
    readers = _readers()
    assert (
        "workbench/scoring.py" in readers and "app/routers/build_studio.py" in readers
    ), "the reader detection moved: re-pin this guard"
    assert (
        sorted(set(_EXEMPT) - set(readers)) == []
    ), "an exempt file no longer reads the table: drop it"
    missing = {
        r: why
        for r, why in readers.items()
        if r not in _EXEMPT
        and not _asks_the_rule(ast.parse((_BACKEND / r).read_text(encoding="utf-8")))
    }
    assert missing == {}, (
        f"{missing} read share counts: import and call platform_values.stale.withhold_rows / withholds (or "
        "dashboards.market_cap.workbench_shares) on a live view, or name the file in _EXEMPT with the reason"
    )


def test_the_guard_does_not_count_a_comment_or_a_docstring_as_asking():
    text = (
        '"""Calls withholds(row, picked) and workbench_shares(facts)."""\n'
        "# withhold_rows(conn, ids)\n"
        "def f(pit, sid):\n"
        "    return pit.shares_outstanding_facts(sid)\n"
    )
    tree = ast.parse(text)
    assert _why_a_reader(tree, text) == ["accessor"]
    assert not _asks_the_rule(tree)
    sql = (
        'def g(cur):\n    cur.execute("SELECT shares FROM fact_shares_outstanding WHERE id = %s")\n'
    )
    assert _why_a_reader(ast.parse(sql), sql) == ["sql"]


# --- a value flag on a withheld count records what the user saw ------------------------------------------------


def test_a_flag_on_a_withheld_count_records_withheld_and_the_steward_message_says_so(db, gone):
    """The user saw no count, so the flag records ``withheld`` (0233), still naming the count (``seen_fact_id``) for
    the steward; the steward's Slack text says the count is withheld from users, with the count on file. A reopen
    copies it. Before the decision, and after its reopen, the same flag reads ``value``."""
    from notify.flags import flag_message
    from platform_values import flags
    from repositories import value_flag_repo
    from tests.workspaces import new_workspace

    sid, fid = gone["sid"], gone["fid"]
    uid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
            "VALUES (%s, %s, 'u', 'x', 'user', %s)",
            (uid, f"{uid.hex}@example.test", new_workspace(db, "withhold-flags")),
        )
    db.commit()

    def raise_one():
        raised = flags.raise_flag(
            db,
            user_id=uid,
            security_id=sid,
            value_type="shares_outstanding",
            note="looks old",
            charge=lambda: True,
        )
        db.commit()
        return raised

    def message(raised) -> str:
        return flag_message(
            security_id=sid,
            ticker="GONE",
            name="GONE Corp",
            value_type="shares_outstanding",
            state=raised.state,
            note=None,
            origin="user",
        )

    shown = raise_one()
    assert (shown.flag["seen_fact_id"], flags.seen_word(shown.flag)) == (fid, "value")
    assert "withheld" not in message(shown)
    flags.withdraw(db, shown.flag["id"], user_id=uid)
    db.commit()

    out = steward.stale_decide(
        db, sid, action="withhold", reason="deregistered", note="too old", by=STEWARD
    )
    held = raise_one()
    assert held.flag["seen_fact_id"] == fid and held.flag["seen_withheld"] is True
    assert flags.seen_word(held.flag) == "withheld"
    text = message(held)
    assert "withheld from users" in text and "12,000,000 shares" in text
    # the steward's list reads the stored column
    (listed,) = _commit_read(db, lambda: value_flag_repo.company_open(db, sid))
    assert flags.seen_word(listed) == "withheld"
    # closed and reopened, the new row copies what the user saw
    flags.close(
        db, held.flag["id"], outcome="kept", note="known", decision_id=None, closed_by=STEWARD
    )
    db.commit()
    again = flags.reopen(db, held.flag["id"], reopened_by=STEWARD)
    db.commit()
    assert again["seen_withheld"] is True and flags.seen_word(again) == "withheld"
    flags.withdraw(db, again["id"], user_id=uid)
    db.commit()

    steward.stale_reopen(db, out.decision_id, by=STEWARD)
    back = raise_one()
    assert back.flag["seen_withheld"] is False and flags.seen_word(back.flag) == "value"

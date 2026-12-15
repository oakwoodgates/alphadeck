"""The verify kit's snapshot, answer key and compare on the pytest database (``platform_values.verify``,
``python -m pipeline.verify_values``).

The EDGAR cache is a ``tmp_path`` laid out from the repo's real 20-F / 40-F fixtures (TSM, CAJPY, CRLBF, GLAS,
SHMD; GLAS, CRLBF and CAJPY carry a cached companyfacts 404, the cover-only path). No SEC request anywhere. What is
pinned:

- a snapshot's rows equal the extractor's own output for every company (the fact, field by field, and the machine's
  plan), ``live_fetches`` is 0, and EVERY table's ``count(*)`` is unchanged (read-only);
- a removed document gives ``not-cached``; a raising extractor gives ``error:<Class>``, listed in the header; an ETF
  on a card is excluded and named; a company with a stored value but on no card is in the universe;
- the ``today=`` seam: ``extract_with_annual_fallback`` with no ``today`` reads exactly what it reads with today's
  market date (the default is unchanged);
- the answer key, built through the REAL writers (the machine, then the steward's approve / correct / dismiss /
  undo): only standing decisions, a correct over an approve of the same filing (the approve kept and labeled
  superseded), a dismissal, an undone decision gone;
- compare end to end through the CLI: two snapshots, one branch-like change, the LOUD row and every output file.
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from db.session import connect
from domain.extraction import ExtractedFact, ExtractionResult, Tier
from domain.market_time import market_today
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest.edgar import extract as edgar_extract
from ingest.edgar.client import EdgarClient
from ingest.shares import ingest_shares_outstanding
from pipeline import verify_values as cli
from platform_values import machine, steward
from platform_values import verify as v
from tests.workspaces import new_workspace

_FX = Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor" / "annual"
TODAY = date(2026, 7, 23)  # the annual oracle's measurement date: ages and flags are deterministic
STEWARD = "steward@example.test"

# (ticker, cik, form, document, fixture texts joined into the primary document, companyfacts fixture or None for a
# cached 404, period of report)
COMPANIES: list[tuple[str, int, str, str, list[str], str | None, str]] = [
    ("TSM", 9000001, "20-F", "tsm-20f.htm", ["TSM-20f.txt", "TSM-20f-fin.txt"], "cf-TSM.json", "2025-12-31"),
    ("CAJPY", 9000002, "20-F", "cajpy-20f.htm", ["CAJPY-20f.txt"], None, "2022-12-31"),
    ("CRLBF", 9000003, "40-F", "crlbf-40f.htm", ["CRLBF-40f.txt"], None, "2025-12-31"),
    ("GLAS", 9000004, "40-F", "glas-40f.htm", ["GLAS-40f.txt"], None, "2025-12-31"),
    ("SHMD", 9000005, "20-F", "shmd-20f.htm", ["SHMD-20f-fin.txt"], "cf-runway-SHMD.json", "2025-12-31"),
]  # fmt: skip


def acc_of(cik: int) -> str:
    return f"{cik:010d}-26-000001"


def _put(cache: Path, key: str, text: str) -> None:
    p = cache / key
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def build_cache(cache: Path) -> None:
    """Each company: its submissions index, its primary document, the exhibit hunt's empty listing, and its
    companyfacts (or a cached 404)."""
    for _t, cik, form, doc, texts, cf, report in COMPANIES:
        acc = acc_of(cik)
        subs = {
            "filings": {
                "recent": {
                    "form": [form],
                    "accessionNumber": [acc],
                    "primaryDocument": [doc],
                    "filingDate": [f"{int(report[:4]) + 1}-03-30"],
                    "reportDate": [report],
                    "acceptanceDateTime": [f"{int(report[:4]) + 1}-03-30T20:00:00.000Z"],
                }
            }
        }
        _put(cache, f"submissions/CIK{cik:010d}.json", json.dumps(subs))
        body = "\n".join((_FX / t).read_text(encoding="utf-8") for t in texts)
        _put(cache, f"forms/{acc}/{doc}", body)
        _put(cache, f"forms/{acc}/{acc}-index-headers.html", "<html></html>")
        _put(cache, f"filing-index/{acc}.json", json.dumps({"directory": {"item": []}}))
        if cf is None:
            _put(cache, f"companyfacts/CIK{cik:010d}.json.404", "url")
        else:
            _put(cache, f"companyfacts/CIK{cik:010d}.json", (_FX / cf).read_text(encoding="utf-8"))


def company(db, ticker: str, cik: int | None, kind: str = "equity") -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, instrument_kind, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp", str(cik) if cik else None, kind,
             date(2026, 1, 1)),
        )  # fmt: skip
    return sid


def card(db, sids: list[UUID]) -> None:
    w = new_workspace(db, "verify")
    tid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO thesis (id, tenant_id, name, narrative) VALUES (%s, %s, %s, 'n')",
            (tid, w, f"card {tid.hex[:6]}"),
        )
        for i, sid in enumerate(sids):
            cur.execute(
                "INSERT INTO basket_member (tenant_id, thesis_id, ordinal, ticker, role, security_id, segment) "
                "VALUES (%s, %s, %s, 'T', 'the name', %s, 'Fuel')",
                (w, tid, i, sid),
            )


def world(db) -> dict[str, UUID]:
    ids = {t: company(db, t, cik) for t, cik, *_ in COMPANIES}
    ids["FUND"] = company(db, "FUND", 9000099, kind="etf")
    card(db, list(ids.values()))
    db.commit()
    return ids


def all_counts(db) -> dict[str, int]:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_type = 'BASE TABLE' ORDER BY table_name"
        )
        names = [r["table_name"] for r in cur.fetchall()]
        out = {}
        for n in names:
            cur.execute(f'SELECT count(*) AS n FROM "{n}"')  # noqa: S608 — names from the catalog
            out[n] = cur.fetchone()["n"]
    db.rollback()
    return out


class _Cf404(Exception):
    def __init__(self) -> None:
        super().__init__("404")
        self.response = type("R", (), {"status_code": 404})()


class PlainClient(EdgarClient):
    """The reference reading: a plain cache-only client whose missing companyfacts is a 404 (cover-only)."""

    def get_json(self, url: str, cache_key: str, **kw: Any) -> dict:
        if cache_key.startswith("companyfacts/") and not (self.cache_dir / cache_key).exists():
            raise _Cf404()
        return super().get_json(url, cache_key, **kw)


def take(db, cache: Path, **kw: Any) -> dict:
    conn = connect()
    conn.read_only = True
    try:
        return v.snapshot(conn, label=kw.pop("label", "t"), today=TODAY, cache_dir=cache, **kw)
    finally:
        conn.close()


# --- the snapshot ------------------------------------------------------------------------------------------------


def test_a_snapshot_is_the_extractors_own_reading_and_writes_nothing(db, tmp_path):
    cache = tmp_path / "edgar_cache"
    build_cache(cache)
    world(db)
    offcard = company(db, "OFFC", None)  # a stored value, on no card, no CIK
    ingest_shares_outstanding(
        db, offcard, shares=5_000_000, source="ratified", source_ref="https://example.test/x",
        event_date=date(2026, 3, 31), ratified_by=STEWARD, tenant_id=DATA_TENANT_ID,
    )  # fmt: skip
    db.commit()
    before = all_counts(db)

    doc = take(db, cache)

    assert all_counts(db) == before  # read-only: every table's count(*)
    assert doc["live_fetches"] == 0 and doc["today"] == TODAY.isoformat()
    assert doc["universe"]["etf_excluded"] == ["FUND"]
    assert doc["universe"]["stored_only"] == 1
    rows = {r["ticker"]: r for r in doc["companies"]}
    assert set(rows) == {"TSM", "CAJPY", "CRLBF", "GLAS", "SHMD", "OFFC"}
    assert rows["OFFC"]["status"] == v.NO_CIK
    for t, cik, *_ in COMPANIES:
        assert rows[t]["status"] == v.OK, (t, rows[t]["error"])
        ref = edgar_extract.extract_with_annual_fallback(
            PlainClient(cache_dir=cache, allow_live=False), str(cik), values_only=True, today=TODAY
        )
        assert rows[t]["empty_reason"] == ref.empty_reason
        assert rows[t]["runway_empty_reason"] == ref.runway_empty_reason
        for ft in ("shares_outstanding", "cash_burn"):
            p = machine.plan(ref, ft, cache_dir=cache, cik=str(cik), today=TODAY)
            got = rows[t]["values"][ft]
            assert got["machine_kind"] == p.kind and got["nothing_reason"] == p.reason, (t, ft)
            want = v._json_safe(v._dump_fact(p.fact)) if p.fact is not None else None
            assert got["fact"] == want, (t, ft)
        assert {r["status"] for r in rows[t]["reads"]} <= {"hit", "404-marker"}
        assert any(r["key"].startswith("forms/") and r["size"] for r in rows[t]["reads"])
    # the cover-only names (GLAS and CRLBF have no companyfacts) ride through untouched: the snapshot's share count is
    # the extractor's own reading of the same cache, whatever the extractor reads (W1 weighs classes by the filing's
    # words, so GLAS's cover-only text, with no class terms, now gives no value)
    for t in ("GLAS", "CRLBF"):
        cik = next(c for name, c, *_ in COMPANIES if name == t)
        ref = edgar_extract.extract_with_annual_fallback(
            PlainClient(cache_dir=cache, allow_live=False), str(cik), values_only=True, today=TODAY
        )
        want = next((f.value for f in ref.facts if f.fact_type == "shares_outstanding"), None)
        got = rows[t]["values"]["shares_outstanding"]["fact"] or {}
        assert got.get("value") == want, t


def test_a_missing_document_is_not_cached_and_a_raising_extractor_is_an_error(db, tmp_path):
    cache = tmp_path / "edgar_cache"
    build_cache(cache)
    world(db)
    os.remove(cache / f"forms/{acc_of(9000001)}/tsm-20f.htm")
    real = edgar_extract.extract_with_annual_fallback

    def flaky(client, cik, *, values_only, today=None):
        if cik == "9000002":
            raise ValueError("boom")
        return real(client, cik, values_only=values_only, today=today)

    doc = take(db, cache, extract=flaky)
    rows = {r["ticker"]: r for r in doc["companies"]}
    assert rows["TSM"]["status"] == v.NOT_CACHED and rows["TSM"]["error"] == "not cached"
    assert any(r["status"] == "missing" for r in rows["TSM"]["reads"])
    assert rows["CAJPY"]["status"] == "error:ValueError"
    assert doc["errors"] == ["CAJPY: error:ValueError (extraction failed (ValueError))"]
    assert doc["coverage"] == {"ok": 3, "not-cached": 1, "error": 1}
    assert doc["live_fetches"] == 0


def test_code_without_the_today_seam_fails_at_start(db, tmp_path):
    world(db)

    def old(client, cik, *, values_only):  # a branch that predates the seam
        raise AssertionError("never called")

    with pytest.raises(v.VerifyRefused, match="today="):
        take(db, tmp_path, extract=old)


def test_the_today_seam_defaults_to_todays_market_date(tmp_path, monkeypatch):
    """The additive kwarg: no ``today`` reads exactly what today's market date reads, and the default reaches the
    annual path as None (its own default), so every production caller is unchanged."""
    cache = tmp_path / "edgar_cache"
    build_cache(cache)
    for _t, cik, *_ in COMPANIES:
        c = PlainClient(cache_dir=cache, allow_live=False)
        a = edgar_extract.extract_with_annual_fallback(c, str(cik), values_only=True)
        b = edgar_extract.extract_with_annual_fallback(
            c, str(cik), values_only=True, today=market_today()
        )
        assert a == b
    seen: list[Any] = []

    import ingest.edgar.annual_runway as ar

    monkeypatch.setattr(
        ar,
        "annual_facts_for_security",
        lambda client, cik, *, cfg, today=None: seen.append(today) or ExtractionResult(),
    )
    edgar_extract.extract_with_annual_fallback(PlainClient(cache_dir=cache), "9000004")
    edgar_extract.extract_with_annual_fallback(PlainClient(cache_dir=cache), "9000004", today=TODAY)
    assert seen == [None, TODAY]  # no today: called exactly as before, the annual path defaults it


# --- the answer key ----------------------------------------------------------------------------------------------


def _ref(cik: int, acc: str) -> str:
    return f"{get_settings().sec_archives_base}/{cik}/{acc.replace('-', '')}/doc.htm"


def _flag_result(cik: int, acc: str, shares: float, day: date) -> ExtractionResult:
    return ExtractionResult(
        facts=[
            ExtractedFact(
                fact_type="shares_outstanding",
                tier=Tier.FLAG,
                value=shares,
                source="10-q-cover",
                source_ref=_ref(cik, acc),
                event_date=day,
                flags=["dual-class"],
                note="test",
            )
        ]
    )


def _candidate(db, sid: UUID, cik: int, acc: str, shares: float, day: date) -> UUID:
    out = machine.record_extraction(
        db, sid, _flag_result(cik, acc, shares, day), wait_s=0, cache_dir=None, cik=str(cik)
    )
    return out["shares_outstanding"].candidate_id


def test_the_answer_key_is_the_standing_decisions_through_the_real_writers(db, tmp_path):
    x, y, z = (company(db, t, c) for t, c in (("XX", 7001), ("YY", 7002), ("ZZ", 7003)))
    db.commit()
    d = date(2026, 6, 30)
    acc = "0000007001-26-000001"
    cx = _candidate(db, x, 7001, acc, 100, d)
    steward.approve(
        db,
        cx,
        by=STEWARD,
        wait_s=0,
        cache_dir=tmp_path,
        note="test: the filing cover states this count; vendor agrees",
    )
    steward.correct(
        db, x, "shares_outstanding", {"shares": 110}, source_ref=_ref(7001, acc), event_date=d,
        by=STEWARD, wait_s=0, cache_dir=tmp_path, note="test: the filing cover states this count; vendor agrees",
    )  # fmt: skip
    cy = _candidate(db, y, 7002, "0000007002-26-000001", 50, d)
    steward.dismiss(db, cy, by=STEWARD, reason="not the cover", wait_s=0)
    cz = _candidate(db, z, 7003, "0000007003-26-000001", 70, d)
    approved = steward.approve(
        db,
        cz,
        by=STEWARD,
        wait_s=0,
        cache_dir=tmp_path,
        note="test: the filing cover states this count; vendor agrees",
    )
    steward.undo(db, approved.decision_id, by=STEWARD, wait_s=0)

    db.rollback()
    key = v.load_answer_key(db, [x, y, z], market_today())
    db.rollback()

    kx = key[(str(x), "shares_outstanding")]
    assert [(a.action, a.shown, a.values["shares"]) for a in kx.answers] == [
        ("approve", False, 100.0),
        ("correct", True, 110.0),
    ]
    assert kx.current.action == "correct" and kx.answers[0].label == "superseded"
    assert kx.current.accession == acc and kx.current.event_date == d.isoformat()
    assert [w.action for w in kx.worked] == ["approve"] and kx.worked[0].flags == ("dual-class",)
    ky = key[(str(y), "shares_outstanding")]
    assert ky.answers == [] and [dd.accession for dd in ky.dismissals] == ["0000007002-26-000001"]
    assert (str(z), "shares_outstanding") not in key  # the undone approve is not standing
    # a B reading of X's filing at the corrected value is a MATCH against the correct
    b_fact = {"source_ref": _ref(7001, acc), "event_date": d.isoformat()}
    hit = v.match_answer(kx, b_fact)
    assert hit is not None and hit[0].action == "correct" and hit[1] == "accession"


# --- compare, end to end through the CLI -------------------------------------------------------------------------


def test_compare_end_to_end_flags_a_branch_that_applies_a_wrong_number(db, tmp_path):
    cache = tmp_path / "edgar_cache"
    build_cache(cache)
    ids = world(db)
    out = tmp_path / "out"
    real = edgar_extract.extract_with_annual_fallback
    a_path, b_path = out / "main.json", out / "branch.json"
    assert cli.run_snapshot(label="main", today=TODAY, out=a_path, cache_dir=cache) == 0
    a = json.loads(a_path.read_text(encoding="utf-8"))
    tsm = {r["ticker"]: r for r in a["companies"]}["TSM"]
    fact = tsm["values"]["shares_outstanding"]["fact"]
    # the steward verified TSM's count from this filing (a correction citing it)
    steward.correct(
        db, ids["TSM"], "shares_outstanding",
        {"shares": fact["value"], "ads_ratio": fact["ads_ratio"], "ads_ratio_status": fact["ads_ratio_status"]},
        source_ref=fact["source_ref"], event_date=date.fromisoformat(fact["event_date"]), by=STEWARD,
        wait_s=0, cache_dir=cache, note="test: the filing cover states this count; vendor agrees",
    )  # fmt: skip

    def branch(client, cik, *, values_only, today=None):
        res = real(client, cik, values_only=values_only, today=today)
        if cik != "9000001":
            return res
        f = next(x for x in res.facts if x.fact_type == "shares_outstanding")
        wrong = f.model_copy(update={"tier": Tier.AUTO, "value": f.value + 1, "flags": []})
        return res.model_copy(update={"facts": [wrong if x is f else x for x in res.facts]})

    assert (
        cli.run_snapshot(label="branch", today=TODAY, out=b_path, cache_dir=cache, extract=branch)
        == 0
    )
    lines: list[str] = []
    before = all_counts(db)
    rc = cli.run_compare(a_path=a_path, b_path=b_path, out=out / "compare", echo=lines.append)
    assert all_counts(db) == before
    assert rc == cli.EXIT_LOUD
    rep = json.loads((out / "compare.json").read_text(encoding="utf-8"))
    loud = [(r["ticker"], r["fact_type"], r["class"]) for r in rep["loud"]]
    assert ("TSM", "shares_outstanding", v.DIFFERS_AUTO) in loud
    assert loud[0][2] == v.DIFFERS_AUTO
    # the change rode in through the extract seam, so both ran the same files: the header says so
    assert rep["header"]["warnings"] and "SAME" in rep["header"]["warnings"][0]
    md = (out / "compare.md").read_text(encoding="utf-8")
    assert md.startswith("# Verify compare: main (A) vs branch (B)") and "DIFFERS-AUTO" in md
    csv_rows = (out / "compare.csv").read_text(encoding="utf-8").strip().splitlines()
    assert len(csv_rows) == 1 + len(rep["rows"])


def test_compare_exits_loud_on_a_value_applied_where_none_was(db, tmp_path):
    """NOTHING-TO-AUTO is LOUD, so the CLI exits 3 on it alone (it used to be the quiet MOVED, exit 0). The answer key
    is read from the pytest database: an unknown company has none."""
    sid = str(uuid4())

    def snap(label: str, row: dict[str, Any], code: str) -> dict[str, Any]:
        return {
            "kind": v.SNAPSHOT_KIND, "format": v.SNAPSHOT_FORMAT, "label": label, "today": TODAY.isoformat(),
            "database": "test", "code": {"extractor": code, "machine": "m"},
            "universe": {"companies": 1, "etf_excluded": []}, "coverage": {"ok": 1}, "errors": [],
            "live_fetches": 0,
            "companies": [{"security_id": sid, "ticker": "NEW", "status": "ok", "error": None, "reads": [],
                           "values": {"shares_outstanding": row}}],
        }  # fmt: skip

    nothing = {"machine_kind": "nothing", "nothing_reason": "cover-not-located", "fact": None}
    auto = {
        "machine_kind": "auto",
        "nothing_reason": None,
        "fact": {"fact_type": "shares_outstanding", "tier": "auto", "value": 5, "flags": [],
                 "source_ref": "https://www.sec.gov/Archives/edgar/data/7/000000000726000001/a.htm",
                 "event_date": "2026-06-30"},
    }  # fmt: skip
    a_path, b_path = tmp_path / "a.json", tmp_path / "b.json"
    a_path.write_text(json.dumps(snap("main", nothing, "x")), encoding="utf-8")
    b_path.write_text(json.dumps(snap("branch", auto, "y")), encoding="utf-8")
    lines: list[str] = []
    rc = cli.run_compare(a_path=a_path, b_path=b_path, out=tmp_path / "compare", echo=lines.append)
    assert rc == cli.EXIT_LOUD
    rep = json.loads((tmp_path / "compare.json").read_text(encoding="utf-8"))
    assert [(r["ticker"], r["class"]) for r in rep["loud"]] == [("NEW", v.NOTHING_TO_AUTO)]


def test_compare_refuses_snapshots_of_two_days(tmp_path):
    a = {"kind": v.SNAPSHOT_KIND, "format": v.SNAPSHOT_FORMAT, "today": "2026-11-30", "live_fetches": 0,
         "companies": []}  # fmt: skip
    b = dict(a, today="2026-11-29")
    (tmp_path / "a.json").write_text(json.dumps(a), encoding="utf-8")
    (tmp_path / "b.json").write_text(json.dumps(b), encoding="utf-8")
    out: list[str] = []

    def no_db():
        raise AssertionError("a refused compare opens no database")

    rc = cli.run_compare(
        a_path=tmp_path / "a.json",
        b_path=tmp_path / "b.json",
        out=tmp_path / "c",
        connect_fn=no_db,
        echo=out.append,
    )
    assert rc == cli.EXIT_USAGE and "different days" in out[0]
    assert not (tmp_path / "c.md").exists()


def test_nothing_on_the_call_path_imports_the_kit():
    root = Path(__file__).resolve().parents[2]
    for pkg in ("calls", "signals", "editions", "backtest", "replay", "domain"):
        for p in (root / pkg).rglob("*.py"):
            text = p.read_text(encoding="utf-8")
            assert "platform_values.verify" not in text and "verify_values" not in text, p

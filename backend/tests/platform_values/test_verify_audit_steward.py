"""The audit's STEWARD CHECK (``platform_values.audit``, module docstring): every steward-set share count re-read by
today's extractor (``extract_with_annual_fallback`` then ``machine.plan``, cache only) and judged against the
steward's value; and the keep rule (a value the steward kept after an audit flag is not raised again until the value
or a finding changes).

Real filings only. Each filing text and companyfacts is a committed cut of a SEC EDGAR document (the READMEs beside
them): GOOGL's and META's 10-Qs and companyfacts (``inline/``), TIGR's, SGBAF's, GLAS's and LAES's annual covers
(``annual/steward-2026-11-30/``), LAES's submissions index and half-year 6-K exhibit (``steward_w3/interim/``).
For GOOGL, META, TIGR, SGBAF and GLAS no submissions index is committed: each gets the minimal stub index the snapshot
test uses (one row naming the real document; GOOGL's, TIGR's, SGBAF's and META's real accessions, GLAS's the snapshot test's
stand-in), an empty exhibit listing, and a cached companyfacts 404 where none is committed (the cover-only path).
The steward values are the test's inputs, each a value an early build would have stored: the filing's own reading
(GOOGL, META, TIGR, LAES), an unweighted class sum (SGBAF's 371,457,600 A + 185,728,800 B; GLAS's 75,282,908 + 4,754,979;
LAES's 191,525,129 + 1,499,800), or the first class alone (SGBAF's 371,457,600).

What is pinned:

- the classes on the real readings: CONFIRMED (GOOGL, planned auto; META was, until the broad equal guard left its
  classes undecided), CONFIRMED-FLAGGED (TIGR: the same count, the extractor still flags it), DIFFERS (SGBAF, HIGH),
  UNCONFIRMED (GLAS and META: no value, ``class-economics-unread``; and a steward document newer than the extractor's
  reading), NEWER (LAES's 6-K, no candidate) and NEWER-IN-QUEUE (the
  machine writer's candidate of that 6-K pending), UNCHECKED (nothing cached: listed UNAUDITED, never confirmed);
- the audit stays read-only (every table counted) and makes no live fetch;
- ``--apply`` raises one flag per loud steward value, once (the table counted); a flag closed ``kept`` stops the
  next run from raising it; a new reading class (LAES: DIFFERS, then NEWER once its 6-K is cached) or a new fact
  (SGBAF's second correction) raises it again;
- the key in the note, and a note written before the key, matched by its check names.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from db.session import connect
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest.edgar.extract import extract_with_annual_fallback
from pipeline import verify_values as cli
from platform_values import audit as au
from platform_values import flags, machine, steward
from platform_values.verify import RecordingClient
from tests.workspaces import new_workspace

_SEC = Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor"
_STEWARD_FX = _SEC / "annual" / "steward-2026-11-30"
_INTERIM = _SEC / "steward_w3" / "interim"
TODAY = date(2026, 11, 30)  # after every filing here (LAES's 6-K was filed 2026-09-14)
STEWARD = "steward@example.test"

# (ticker, cik, form, accession, document, fixture, companyfacts fixture or None for a cached 404, period, filed)
STUBBED: list[tuple[str, int, str, str, str, Path, Path | None, str, str]] = [
    ("GOOGL", 1652044, "10-Q", "0001652044-26-000084", "goog-20260930.htm", _SEC / "inline" / "GOOGL-10q.htm",
     _SEC / "inline" / "GOOGL-cf.json", "2026-09-30", "2026-10-29"),
    ("META", 1326801, "10-Q", "0001628280-26-066773", "meta-20260930.htm", _SEC / "inline" / "META-10q.htm",
     _SEC / "inline" / "META-cf.json", "2026-09-30", "2026-10-22"),
    ("TIGR", 9000007, "20-F", "0001193125-26-174855", "tigr-20251231.htm", _STEWARD_FX / "TIGR-20f.txt", None,
     "2025-12-31", "2026-04-24"),
    ("SGBAF", 9000006, "20-F", "0001193125-26-138166", "d33769d20f.htm", _STEWARD_FX / "SGBAF-20f.txt", None,
     "2025-12-31", "2026-04-01"),
    ("GLAS", 9000004, "40-F", "0009000004-26-000001", "glas-40f.htm", _STEWARD_FX / "GLAS-40f.txt", None,
     "2025-12-31", "2026-03-30"),
]  # fmt: skip
LAES_CIK = 1951222
LAES_20F = ("0001104659-26-037706", "laes-20251231x20f.htm")
LAES_6K = ("0001213900-26-099476", "ea030513901ex99-1.htm")


def _put(cache: Path, key: str, text: str) -> None:
    p = cache / key
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _no_exhibits(cache: Path, acc: str) -> None:
    _put(cache, f"forms/{acc}/{acc}-index-headers.html", "<html></html>")
    _put(cache, f"filing-index/{acc}.json", json.dumps({"directory": {"item": []}}))


def put_laes_6k(cache: Path) -> None:
    """LAES's half-year 6-K: its document list and its EX-99.1 (the interim reader's two documents)."""
    acc, ex99 = LAES_6K
    _put(
        cache,
        f"forms/{acc}/{acc}-index-headers.html",
        (_INTERIM / "LAES-6k-documents.txt").read_text(encoding="utf-8"),
    )
    _put(
        cache, f"forms/{acc}/{ex99}", (_INTERIM / "LAES-6k-ex99-1.htm").read_text(encoding="utf-8")
    )


def build_cache(cache: Path, *, laes_6k: bool = True) -> None:
    for _t, cik, form, acc, doc, text, cf, period, filed in STUBBED:
        subs = {
            "filings": {
                "recent": {
                    "form": [form],
                    "accessionNumber": [acc],
                    "primaryDocument": [doc],
                    "filingDate": [filed],
                    "reportDate": [period],
                    "acceptanceDateTime": [f"{filed}T20:00:00.000Z"],
                }
            }
        }
        _put(cache, f"submissions/CIK{cik:010d}.json", json.dumps(subs))
        _put(cache, f"forms/{acc}/{doc}", text.read_text(encoding="utf-8"))
        _no_exhibits(cache, acc)
        if cf is None:
            _put(cache, f"companyfacts/CIK{cik:010d}.json.404", "url")
        else:
            _put(cache, f"companyfacts/CIK{cik:010d}.json", cf.read_text(encoding="utf-8"))
    # LAES: its real submissions index (the 20-F and every 6-K), the 20-F cover, companyfacts not committed (a 404)
    _put(
        cache,
        f"submissions/CIK{LAES_CIK:010d}.json",
        (_INTERIM / "subs-LAES.json").read_text(encoding="utf-8"),
    )
    acc, doc = LAES_20F
    _put(cache, f"forms/{acc}/{doc}", (_STEWARD_FX / "LAES-20f.txt").read_text(encoding="utf-8"))
    _no_exhibits(cache, acc)
    _put(cache, f"companyfacts/CIK{LAES_CIK:010d}.json.404", "url")
    if laes_6k:
        put_laes_6k(cache)


def _ref(cik: int, acc: str, doc: str) -> str:
    return f"{get_settings().sec_archives_base}/{cik}/{acc.replace('-', '')}/{doc}"


def _stubbed_ref(ticker: str) -> str:
    _t, cik, _f, acc, doc, *_ = next(s for s in STUBBED if s[0] == ticker)
    return _ref(cik, acc, doc)


LAES_REF = _ref(LAES_CIK, *LAES_20F)


def _reading(cache: Path, cik: int) -> dict:
    client = RecordingClient(cache_dir=cache)
    result = extract_with_annual_fallback(client, str(cik), values_only=True, today=TODAY)
    assert client.live_fetches == 0
    return au.reading_summary(
        machine.plan(result, "shares_outstanding", cache_dir=cache, cik=str(cik), today=TODAY)
    )


# --- the steward check, pure, on the real readings ------------------------------------------------------------------


@pytest.fixture(scope="module")
def readings(tmp_path_factory) -> dict[str, dict]:
    cache = tmp_path_factory.mktemp("steward_check") / "edgar_cache"
    build_cache(cache)
    out = {t: _reading(cache, cik) for t, cik, *_ in STUBBED}
    out["LAES"] = _reading(cache, LAES_CIK)
    return out


def _steward(shares: float, valid_from: date, source_ref: str, **ads) -> dict:
    return {"shares": shares, "valid_from": valid_from, "source_ref": source_ref, **ads}


def test_the_real_readings_today(readings):
    """What today's extractor reads from each cut (the facts the classes below rest on)."""
    got = {
        t: (r["kind"], (r["fact"] or {}).get("value"), (r["fact"] or {}).get("event_date"))
        for t, r in readings.items()
    }
    assert got == {
        "GOOGL": ("auto", 12_294_000_000, "2026-10-21"),
        # the broad equal guard: META's equal sentence runs on from "The following tables summarize ...", so its
        # classes are undecided and no value is read (it was AUTO 2,556,241,253)
        "META": ("flag", None, "2026-10-16"),
        "TIGR": ("flag", 2_845_490_043, "2025-12-31"),
        "SGBAF": ("flag", 445_749_120, "2026-03-19"),  # 371,457,600 A + 185,728,800 B x 0.4
        "GLAS": ("flag", None, "2025-12-31"),  # the cover alone states no class's economics
        "LAES": ("flag", 230_929_764, "2026-06-30"),  # the half-year 6-K replaces the 20-F's count
    }
    assert "class-economics-unread" in readings["GLAS"]["fact"]["flags"]
    assert "class-economics-unread" in readings["META"]["fact"]["flags"]
    assert readings["LAES"]["fact"]["flags"] == ["interim-6k", "class-weighted"]


def test_the_classes(readings):
    googl = _steward(12_294_000_000, date(2026, 10, 21), _stubbed_ref("GOOGL"))
    cls, f, _ = au.steward_check(googl, readings["GOOGL"])
    assert (cls, f.severity) == (au.CONFIRMED, au.INFO) and "matched by accession" in f.detail

    # META's own reading, once CONFIRMED: today's extractor reaches no value
    meta = _steward(2_556_241_253, date(2026, 10, 16), _stubbed_ref("META"))
    cls, f, _ = au.steward_check(meta, readings["META"])
    assert (cls, f.severity) == (au.UNCONFIRMED, au.NORMAL)
    assert "reaches no value" in f.detail and "class-economics-unread" in f.detail

    tigr = _steward(2_845_490_043, date(2025, 12, 31), _stubbed_ref("TIGR"))
    cls, f, _ = au.steward_check(tigr, readings["TIGR"])
    assert (cls, f.severity) == (au.CONFIRMED_FLAGGED, au.INFO)
    assert "still flags it" in f.detail and "cover-unconfirmed" in f.detail

    sgbaf = _steward(557_186_400, date(2026, 3, 19), _stubbed_ref("SGBAF"))
    cls, f, _ = au.steward_check(sgbaf, readings["SGBAF"])
    assert (cls, f.severity) == (au.DIFFERS, au.HIGH)
    assert "445,749,120" in f.detail and "557,186,400" in f.detail and "class-weighted" in f.detail

    glas = _steward(80_037_887, date(2025, 12, 31), _stubbed_ref("GLAS"))
    cls, f, material = au.steward_check(glas, readings["GLAS"])
    assert (cls, f.severity) == (au.UNCONFIRMED, au.NORMAL)
    assert "reaches no value" in f.detail and "class-economics-unread" in f.detail
    assert material.startswith(au.UNCONFIRMED)

    laes = _steward(199_024_129, date(2025, 12, 31), LAES_REF)
    cls, f, _ = au.steward_check(laes, readings["LAES"])
    assert (cls, f.severity) == (au.NEWER, au.NORMAL) and "no candidate" in f.detail
    read = readings["LAES"]["fact"]
    pending = {
        "source_ref": read["source_ref"],
        "event_date": date(2026, 6, 30),
        # the candidate's own figures, as the queue shows them: today's reading's
        "shares": read["value"],
        "ads_ratio": read["ads_ratio"],
        "ads_shares_per_ads": read["ads_shares_per_ads"],
        "ads_ratio_status": read["ads_ratio_status"],
        "count_basis_date": read["count_basis_date"],
    }
    cls, f, _ = au.steward_check(laes, readings["LAES"], pending=pending)
    assert (cls, f.severity) == (au.NEWER_IN_QUEUE, au.INFO)
    # the queued candidate of that filing is an OLDER reading with another count, ADS ratio or basis: the queue
    # shows the steward the old figure, so it is LOUD and says so
    for change in (
        {"shares": float(read["value"]) + 1},
        {"ads_ratio": 2, "ads_shares_per_ads": 2, "ads_ratio_status": "known"},
        {"count_basis_date": date(2026, 6, 30)},
        {"shares": None},
    ):
        cls, f, _ = au.steward_check(laes, readings["LAES"], pending={**pending, **change})
        assert (cls, f.severity) == (au.NEWER, au.NORMAL), change
        assert "not today's reading" in f.detail, change
    other = {
        "source_ref": LAES_REF,
        "event_date": date(2025, 12, 31),
    }  # a candidate of another filing
    assert au.steward_check(laes, readings["LAES"], pending=other)[0] == au.NEWER


def test_a_steward_document_newer_than_the_extractor_reads_is_unconfirmed_and_says_so(readings):
    """The steward set GOOGL's count from a document dated after the 10-Q cover the extractor reads: not confirmed,
    and the detail names why."""
    later = _steward(12_294_000_000, date(2026, 11, 5), "https://example.test/googl-release")
    cls, f, _ = au.steward_check(later, readings["GOOGL"])
    assert (cls, f.severity) == (au.UNCONFIRMED, au.NORMAL)
    assert "the steward's cited document is newer than what today's extractor reads" in f.detail


def test_the_divisor_must_match_too(readings):
    googl = _steward(
        12_294_000_000,
        date(2026, 10, 21),
        _stubbed_ref("GOOGL"),
        ads_ratio=5,
        ads_ratio_status="known",
    )
    assert au.steward_check(googl, readings["GOOGL"])[0] == au.DIFFERS


def test_the_share_basis_must_match_too_and_keeps_its_old_key_when_unset(readings):
    """0229: a steward value on another share basis than the reading is not confirmed; a value and a reading with no
    basis keep the material key they had before the basis existed (a keep still covers them)."""
    googl = _steward(12_294_000_000, date(2026, 10, 21), _stubbed_ref("GOOGL"))
    cls, _, key = au.steward_check(googl, readings["GOOGL"])
    assert (
        cls == au.CONFIRMED and key.count("|") == 3
    )  # CONFIRMED|accession|count|divisor, as before
    based = {**googl, "count_basis_date": date(2026, 10, 20)}
    assert au.steward_check(based, readings["GOOGL"])[0] == au.DIFFERS


def test_the_key_in_the_note_and_a_note_from_before_it():
    def row(*checks: str, steward_key: str = "") -> au.AuditRow:
        r = au.AuditRow(
            security_id=uuid4(), ticker="X", fact_id=uuid4(), value=5, valid_from=date(2025, 12, 31),
            source="annual-cover", source_ref=None, ratified_by="auto", ads_ratio=None, ads_ratio_status=None,
        )  # fmt: skip
        r.findings = [au.Finding(c, au.NORMAL, "a | detail") for c in checks]
        r.steward_key = steward_key
        return r

    r = row("no-statement-crosscheck", "stale-18m")
    assert r.note().startswith(f"Audit: [key {r.material_key()}] no-statement-crosscheck: ")
    assert au.kept_match(r, r.note())
    assert not au.kept_match(r, "Audit: [key 000000000000] x")  # another key
    legacy = "Audit: no-statement-crosscheck: no row | stale-18m: as of 2024-01-31"
    assert au.kept_match(r, legacy)
    assert not au.kept_match(row("no-statement-crosscheck"), legacy)  # a check dropped is a change
    s1 = row(au.STEWARD_CHECK, steward_key="DIFFERS|a|1|1")
    s2 = row(au.STEWARD_CHECK, steward_key="NEWER|b|2|1")
    assert s1.material_key() != s2.material_key()  # the reading's class and filing are in the key
    assert not au.kept_match(
        s1, f"Audit: {au.STEWARD_CHECK}: x"
    )  # legacy notes had no steward check
    assert not au.kept_match(s1, "a user's own words")


# --- on the database ------------------------------------------------------------------------------------------------


def _company(db, ticker: str, cik: int) -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp", str(cik), date(2026, 1, 1)),
        )
    db.commit()
    return sid


def _set(db, sid: UUID, shares: float, ref: str, day: date, cache: Path) -> None:
    """The steward's own value, through the steward's writer (a correction citing the filing)."""
    steward.correct(
        db, sid, "shares_outstanding", {"shares": shares}, source_ref=ref, event_date=day, by=STEWARD,
        wait_s=0, cache_dir=cache, note="test: the filing cover states this count; vendor agrees",
    )  # fmt: skip


def _user(db, role: str) -> str:
    email = f"{uuid4().hex}@example.test"
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
            "VALUES (%s, %s, 'u', 'x', %s, %s)",
            (uuid4(), email, role, new_workspace(db, "audit")),
        )
    db.commit()
    return email


def _count(db, table: str) -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table}")  # noqa: S608 — fixed names
        n = cur.fetchone()["n"]
    db.rollback()
    return n


def _audit(cache: Path) -> au.AuditReport:
    conn = connect()
    conn.read_only = True
    try:
        return au.audit(conn, today=TODAY, cache_dir=cache)
    finally:
        conn.close()


def test_the_audit_judges_every_steward_value_and_writes_nothing(db, tmp_path):
    cache = tmp_path / "edgar_cache"
    build_cache(cache)
    ids = {t: _company(db, t, cik) for t, cik, *_ in STUBBED}
    ids["LAES"] = _company(db, "LAES", LAES_CIK)
    ids["NOCACHE"] = _company(db, "NOCACHE", 9000008)  # nothing of it is cached
    _set(db, ids["GOOGL"], 12_294_000_000, _stubbed_ref("GOOGL"), date(2026, 10, 21), cache)
    _set(db, ids["META"], 2_556_241_253, _stubbed_ref("META"), date(2026, 10, 16), cache)
    _set(db, ids["TIGR"], 2_845_490_043, _stubbed_ref("TIGR"), date(2025, 12, 31), cache)
    _set(db, ids["SGBAF"], 557_186_400, _stubbed_ref("SGBAF"), date(2026, 3, 19), cache)
    _set(db, ids["GLAS"], 80_037_887, _stubbed_ref("GLAS"), date(2025, 12, 31), cache)
    _set(db, ids["LAES"], 199_024_129, LAES_REF, date(2025, 12, 31), cache)
    _set(db, ids["NOCACHE"], 1_000_000, _ref(9000008, "0009000008-26-000001", "x-10q.htm"),
         date(2026, 9, 30), cache)  # fmt: skip
    tables = (
        "fact_shares_outstanding",
        "value_flag",
        "extraction_candidate",
        "platform_value_decision",
    )
    before = {t: _count(db, t) for t in tables}

    rep = _audit(cache)

    assert {t: _count(db, t) for t in tables} == before  # read-only
    assert rep.counts["live_fetches"] == 0
    rows = {r.ticker: r for r in rep.rows}
    assert {t: r.steward_check for t, r in rows.items()} == {
        "GOOGL": au.CONFIRMED,
        "META": au.UNCONFIRMED,  # CONFIRMED until the broad equal guard
        "TIGR": au.CONFIRMED_FLAGGED,
        "SGBAF": au.DIFFERS,
        "GLAS": au.UNCONFIRMED,
        "LAES": au.NEWER,
        "NOCACHE": au.UNCHECKED,
    }
    assert {r.ticker for r in rep.loud} == {"SGBAF", "GLAS", "LAES", "META"}
    assert rows["SGBAF"].high and rep.loud[0].ticker == "SGBAF"  # HIGH first
    # TIGR's structural finding is quiet under the extractor's confirmation; it is listed, flags and all
    assert rows["TIGR"].reviewed and not rows["TIGR"].loud
    assert "today's extractor: not cached" in rows["NOCACHE"].unaudited and not rows["NOCACHE"].loud
    assert rep.counts["steward_values"] == 7 and rep.counts[f"steward:{au.UNCHECKED}"] == 1
    md = au.render_markdown(rep)
    assert (
        "## Steward values today's extractor does not confirm (each also LOUD unless kept) (4)"
        in md
    )
    flagged = md.split("## Confirmed by the extractor, which still flags it (1)")[1].split(
        "## Newer"
    )[0]
    assert "TIGR" in flagged and "cover-unconfirmed" in flagged
    assert "NOCACHE: " in md.split("## UNAUDITED")[1]
    csv_head = au.render_csv(rep).splitlines()[0]
    assert csv_head.endswith(
        "steward_check,extractor_kind,extractor_value,extractor_filing,extractor_flags,kept_after_audit,"
        "attention,must_see_reason,needs_reader_reason,split_settled"
    )
    doc = au.to_json(rep)
    laes = next(r for r in doc["rows"] if r["ticker"] == "LAES")
    assert laes["extractor"]["fact"]["value"] == 230_929_764 and laes["steward_check"] == au.NEWER


def test_a_newer_filing_already_in_the_queue_is_listed_not_loud(db, tmp_path):
    """LAES's 6-K reading, written as a candidate by the machine writer, waits for the steward beside the steward's
    20-F value: NEWER-IN-QUEUE, quiet."""
    cache = tmp_path / "edgar_cache"
    build_cache(cache)
    sid = _company(db, "LAES", LAES_CIK)
    _set(db, sid, 199_024_129, LAES_REF, date(2025, 12, 31), cache)
    result = extract_with_annual_fallback(
        RecordingClient(cache_dir=cache), str(LAES_CIK), values_only=True, today=TODAY
    )
    machine.record_extraction(db, sid, result, wait_s=0, cache_dir=cache, cik=str(LAES_CIK))
    rep = _audit(cache)
    [row] = rep.rows
    assert row.steward_check == au.NEWER_IN_QUEUE and not row.loud
    assert "## Newer filing, already in the steward's queue (1)" in au.render_markdown(rep)


def test_apply_raises_once_keeps_a_kept_value_quiet_and_raises_again_on_a_change(
    db, tmp_path, monkeypatch
):
    monkeypatch.setattr(cli, "market_today", lambda: TODAY)
    cache = tmp_path / "edgar_cache"
    build_cache(
        cache, laes_6k=False
    )  # the 6-K's documents are not cached yet: the 20-F stands (interim-unread)
    sgbaf = _company(db, "SGBAF", 9000006)
    laes = _company(db, "LAES", LAES_CIK)
    _set(db, sgbaf, 557_186_400, _stubbed_ref("SGBAF"), date(2026, 3, 19), cache)
    _set(db, laes, 193_024_929, LAES_REF, date(2025, 12, 31), cache)  # the unweighted 20-F sum
    steward_email = _user(db, "super_admin")

    def apply() -> str:
        out: list[str] = []
        rc = cli.run_audit(
            today=None,
            out=None,
            cache_dir=cache,
            apply=True,
            as_email=steward_email,
            echo=out.append,
        )
        assert rc == 0, out
        return out[-1]

    last = apply()
    assert "2 audit findings raised" in last and _count(db, "value_flag") == 2
    assert {r.steward_check for r in _audit(cache).rows} == {au.DIFFERS}
    last = apply()  # each already has an open flag
    assert "0 audit findings raised" in last and _count(db, "value_flag") == 2

    # the steward keeps both
    db.rollback()
    with db.cursor() as cur:
        cur.execute("SELECT id, note FROM value_flag ORDER BY opened_at")
        raised = [dict(r) for r in cur.fetchall()]
    db.rollback()
    assert all(r["note"].startswith("Audit: [key ") for r in raised)
    for r in raised:
        flags.steward_close(
            db, r["id"], outcome="kept", note="checked against the filing", decision_id=None,
            by=steward_email, wait_s=0,
        )  # fmt: skip
    last = apply()
    assert "0 audit findings raised" in last and "2 kept after an audit" in last
    assert _count(db, "value_flag") == 2
    assert "## Kept after an audit" in au.render_markdown(_audit(cache))

    # LAES's 6-K reaches the cache: the reading moves from DIFFERS to NEWER, a material change, raised again
    put_laes_6k(cache)
    last = apply()
    assert "1 audit findings raised" in last and "1 kept after an audit" in last
    assert _count(db, "value_flag") == 3
    # SGBAF: the steward stores another value (the first class alone): a new fact, raised again
    _set(db, sgbaf, 371_457_600, _stubbed_ref("SGBAF"), date(2026, 3, 19), cache)
    last = apply()
    assert "1 audit findings raised" in last and _count(db, "value_flag") == 4
    last = apply()  # and once only
    assert "0 audit findings raised" in last and _count(db, "value_flag") == 4
    assert (
        _count(db, "fact_shares_outstanding") == 3
    )  # the audit changed no value (three steward writes)

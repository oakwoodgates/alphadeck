"""The verify kit's audit of standing share counts (``platform_values.audit``, ``python -m pipeline.verify_values
audit``).

What is pinned:

- the ADS sentence check over the filing sentences quoted in the issue log: Genmab's "one-tenth of one ordinary
  share" (today's parser reads it as 1; the audit says HIGH, a fraction word) and LGHL's ratio change, verbatim as
  the log quotes it (the parser reads the registration-table row as 1; the audit says HIGH, a ratio-change sentence
  and a table row only); the repo's real 20-F covers as controls (TSM's "five (5)" under a stored 1 is HIGH; ARM's
  genuine one-for-one is the plain, not HIGH, finding);
- every other check from direct input (first of a multi-class cover, a class sum, the statement cross-check, a
  value the cover does not print, 18 months old, a carried V1 value, an OTC ADR's shape), and ``single-source-auto``
  counted but never LOUD;
- on the database: the audit reads every standing count read-only (every table's count unchanged), lists a value
  whose filing is not cached as UNAUDITED; ``--apply`` refuses inside the nightly window and for an account that is
  not an active steward, raises ONE flag per LOUD value as the steward (note opening "Audit:", ``seen_fact_id`` the
  value shown, no allowance charged), and a second run writes none (the table is counted).
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from domain.market_time import market_today
from domain.platform_values import ratifier_kind
from domain.scopes import DATA_TENANT_ID
from domain.settings import get_settings
from ingest.edgar import annual_shares as ann
from ingest.edgar import class_economics as ce
from ingest.edgar.converts import clean_filing_text
from ingest.shares import ingest_shares_outstanding
from pipeline import verify_values as cli
from platform_values import audit as au
from tests.workspaces import new_workspace

_FX = Path(__file__).resolve().parent.parent / "fixtures" / "sec_extractor" / "annual"
CFG = ann.DEFAULT_EXTRACTOR_CONFIG
COVER = (
    "Indicate the number of outstanding shares of each of the issuer's classes of capital or common stock as of "
    "the close of the period covered by the annual report: 64,000,000 ordinary shares."
)
# Genmab's ADS wording, as the issue log quotes it (S16)
GMAB = (
    "Securities registered or to be registered pursuant to Section 12(b) of the Act. Title of each class: "
    "American Depositary Shares, each representing one-tenth of one ordinary share. Name of each exchange on "
    "which registered: The Nasdaq Stock Market LLC. " + COVER
)
# LGHL's ratio change, VERBATIM as the issue log quotes it (S17, its ellipsis included), after a registration table
# whose ADS row is a separate cell from its "each representing" text
LGHL_QUOTE = (
    "Effective from November 26, 2025, the ratio ... changed from one (1) ADS representing one (1) Class A "
    "ordinary shares to one (1) ADS representing thirty two thousand and five hundred (32,500)"
)
LGHL = (
    "Securities registered or to be registered pursuant to Section 12(b) of the Act: Title of each class "
    "American Depositary Shares   each representing one (1) Class A ordinary share   LGHL   Nasdaq. "
    + COVER
    + " Item 12. Description of securities other than equity securities. "
    + LGHL_QUOTE
    + ". Our ADSs trade on Nasdaq."
)


def _text(name: str) -> str:
    return (_FX / name).read_text(encoding="utf-8")


# --- the ADS sentence check --------------------------------------------------------------------------------------


def test_genmabs_one_tenth_is_read_as_one_today_and_the_audit_says_HIGH():
    m = ann._COVER_INSTRUCTION_RE.search(GMAB)
    r = ann._detect_ads_ratio(GMAB, m.start(), False, CFG, date(2025, 12, 31))
    assert (r.status, r.ratio) == ("known", Fraction(1, 10))  # the defect (read as 1), fixed by W4
    f = au.ads_one_findings(GMAB, has_f6=False)
    assert f.check == "ads-one-unproven" and f.severity == au.HIGH
    assert "a fraction word" in f.detail and "one-tenth of one ordinary share" in f.detail


def test_lghls_ratio_change_is_read_from_the_table_row_and_the_audit_says_HIGH():
    m = ann._COVER_INSTRUCTION_RE.search(LGHL)
    r = ann._detect_ads_ratio(LGHL, m.start(), False, CFG, date(2025, 12, 31))
    # the defect (read as 1): W4 withholds it — this cut quote states no shares noun after (32,500), so its change
    # cannot be ordered or dated, and an unreadable change never leaves the stale row standing (the real 20-F reads
    # 32,500: tests/ingest/test_ads_ratio.py)
    assert (r.status, r.ratio) == ("unread", None)
    f = au.ads_one_findings(LGHL, has_f6=False)
    assert f.severity == au.HIGH
    assert "a ratio-change sentence" in f.detail and "thirty two thousand" in f.detail
    assert "only a registration-table row states it" in f.detail


def test_the_real_20F_covers_as_controls():
    tsm = au.ads_one_findings(_text("TSM-20f.txt"), has_f6=False)  # five (5) under a stored 1
    assert tsm.severity == au.HIGH and "parenthesized 5" in tsm.detail
    arm = au.ads_one_findings(_text("ARM-20f.txt"), has_f6=False)  # a genuine one-for-one in prose
    assert arm.severity == au.NORMAL and "each representing one Ordinary Share" in arm.detail
    none = au.ads_one_findings(COVER, has_f6=False)
    assert none.severity == au.HIGH and "no ratio statement" in none.detail
    assert au.ads_one_findings(None, has_f6=False).severity == au.NORMAL  # not cached: still listed


# --- the other checks, from direct input -------------------------------------------------------------------------


def _row(value: float, **kw) -> au.AuditRow:
    base = dict(
        security_id=uuid4(),
        ticker="ACME",
        fact_id=uuid4(),
        value=value,
        valid_from=date(2025, 12, 31),
        source="annual-cover",
        source_ref="https://www.sec.gov/Archives/edgar/data/7/000000000726000001/a.htm",
        ratified_by="auto",
        ads_ratio=None,
        ads_ratio_status=None,
    )
    base.update(kw)
    return au.AuditRow(**base)


def _checks(row: au.AuditRow, **kw) -> dict[str, au.Finding]:
    args = dict(
        text=None,
        companyfacts=None,
        companyfacts_known=False,
        annual=False,
        has_f6=False,
        exchange=None,
        note=None,
        decision=None,
        has_candidate=False,
        today=date(2026, 7, 23),
    )
    args.update(kw)
    return {f.check: f for f in au.audit_value(row, **args)}


def _cf(on: str, value: float) -> dict:
    return {
        "facts": {
            "ifrs-full": {
                "NumberOfSharesOutstanding": {"units": {"shares": [{"end": on, "val": value}]}}
            }
        }
    }


def test_first_of_a_multi_class_cover_and_a_value_the_cover_does_not_print():
    crlbf = clean_filing_text(_text("CRLBF-40f.txt"))
    printed = au.cover_counts(crlbf)
    assert printed and len(printed) == 4
    got = _checks(_row(printed[0]), text=crlbf, annual=True, companyfacts_known=True)
    assert (
        "first-of-multi-class" in got and f"{printed[3]:,.0f}" in got["first-of-multi-class"].detail
    )
    got = _checks(_row(12_345), text=crlbf, annual=True, companyfacts_known=True)
    assert "value-not-in-passage" in got and "first-of-multi-class" not in got
    note = (
        "companyfacts count 9 as of 2026-01-19 (10 days old) — CHOSEN over the 20-F cover count 8"
    )
    assert "value-not-in-passage" in _checks(_row(9), annual=True, note=note)


def test_the_statement_cross_check():
    on = "2025-12-31"
    got = _checks(_row(100), annual=True, companyfacts=_cf(on, 100), companyfacts_known=True)
    assert "no-statement-crosscheck" not in got and "statement-disagrees" not in got
    got = _checks(_row(100), annual=True, companyfacts=_cf(on, 90), companyfacts_known=True)
    assert "+10" in got["statement-disagrees"].detail
    got = _checks(
        _row(100), annual=True, companyfacts=_cf("2025-06-30", 100), companyfacts_known=True
    )
    assert "no-statement-crosscheck" in got
    got = _checks(
        _row(100), annual=True, companyfacts=None, companyfacts_known=True
    )  # a cached 404
    assert "no companyfacts" in got["no-statement-crosscheck"].detail
    assert "no-statement-crosscheck" not in _checks(
        _row(100), annual=True
    )  # not cached: UNAUDITED instead


def test_class_sum_unweighted_is_a_check_on_rows_stored_before_class_weighting():
    """``class-sum-unweighted`` keys on the old writers' notes, which no writer produces any more: an old-wording row
    raises it; a row today's writer weighted (``class_economics.describe``, even with every weight 1) does not.
    """
    for old in (
        "Multiple share classes observed (dual-class); their sum is offered.",
        "The cover prints each class; their SUM is offered (D5).",
    ):
        assert "class-sum-unweighted" in _checks(_row(110), note=old), old
    ev = ce.Evidence("Class A and Class B shares share equally in dividends.", 0, "equal")
    weighted = ce.Weighting(
        (
            ce.ClassWeight(ce.ShareClass("Class A", 100, letter="A"), 1.0, "equal", (ev,)),
            ce.ClassWeight(ce.ShareClass("Class B", 10, letter="B"), 1.0, "equal", (ev,)),
        )
    )
    note = ce.describe(weighted)
    assert note.startswith("Share classes, each weighted by the filing's own words:")
    assert "class-sum-unweighted" not in _checks(_row(110), note=note)


def test_stale_18m_is_the_extractors_one_age_limit():
    """The audit has no age limit of its own: ``stale-18m`` is ``share_age.past_age_limit`` at
    ``ExtractorConfig.shares_max_age_days`` (548, strictly greater), and follows the config it is given.
    """
    today = date(2026, 7, 23)
    assert not hasattr(au, "STALE_DAYS")
    limit = CFG.shares_max_age_days
    at_limit = date.fromordinal(today.toordinal() - limit)
    assert "stale-18m" not in _checks(_row(5, valid_from=at_limit), today=today)
    past = date.fromordinal(at_limit.toordinal() - 1)
    assert "stale-18m" in _checks(_row(5, valid_from=past), today=today)
    tighter = CFG.model_copy(update={"shares_max_age_days": limit - 1})
    assert "stale-18m" in _checks(_row(5, valid_from=at_limit), today=today, cfg=tighter)


def test_class_sum_stale_carried_otc_shape_and_single_source():
    assert "class-sum-unweighted" in _checks(_row(5), note="Multiple share classes observed — ...")
    today = date(2026, 7, 23)
    assert "stale-18m" in _checks(_row(5, valid_from=date(2025, 1, 20)), today=today)  # 549 days
    assert "stale-18m" not in _checks(_row(5, valid_from=date(2025, 1, 21)), today=today)  # 548
    carried = _row(5, ratified_by="operator")
    assert "carried-v1" in _checks(carried)
    assert "carried-v1" not in _checks(carried, decision="approve")
    assert "carried-v1" not in _checks(carried, has_candidate=True)
    otc = _checks(_row(5, ticker="ABCDY"), exchange="OTC")
    assert otc["adr-suspected-1to1"].detail.startswith("HEURISTIC")
    assert "adr-suspected-1to1" not in _checks(_row(5, ticker="ABCDY"), exchange="Nasdaq")
    single = _row(5, source="10-q-cover")
    got = au.audit_value(
        single,
        text=None,
        companyfacts=None,
        companyfacts_known=False,
        annual=False,
        has_f6=False,
        exchange=None,
        note="Cover-page shares outstanding as of 2026-06-30 (single class).",
        decision=None,
        has_candidate=False,
        today=today,
    )
    single.findings = got
    assert [f.check for f in got] == ["single-source-auto"] and not single.loud


def test_a_source_link_to_another_filing_than_the_publication_is_listed_never_loud():
    """S41: VTGN cites its 10-Q (0001628280-26-007718) while the count and its ``filing_accession`` are the 10-K's
    (0001628280-26-043271). ALP and ZENA cite an original 20-F and are dated by the 20-F/A, legitimately: an INFO
    finding, so never LOUD and never a flag."""
    ref = "https://www.sec.gov/Archives/edgar/data/1411685/000162828026007718/vtgn-20251231.htm"
    row = _row(41_032_453, source="10-q-cover", source_ref=ref)
    row.filing_accession = "0001628280-26-043271"
    got = _checks(row)
    f = got[au.SOURCE_REF_OTHER_FILING]
    assert f.severity == au.INFO
    assert "0001628280-26-007718" in f.detail and "0001628280-26-043271" in f.detail
    row.findings = list(got.values())
    assert not row.loud and au.SOURCE_REF_OTHER_FILING not in row.note()
    # the same filing, no stored filing, or a link that names no filing: nothing
    for acc, link in (
        ("0001628280-26-007718", ref),
        (None, ref),
        ("0001628280-26-043271", "a free-text reference"),
    ):
        other = _row(1, source="10-q-cover", source_ref=link)
        other.filing_accession = acc
        assert au.SOURCE_REF_OTHER_FILING not in _checks(other)


# --- on the database ---------------------------------------------------------------------------------------------


def _company(db, ticker: str, cik: int) -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp", str(cik), date(2026, 1, 1)),
        )
    return sid


def _user(db, role: str) -> str:
    email = f"{uuid4().hex}@example.test"
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO app_user (id, email, display_name, password_hash, role, workspace_id) "
            "VALUES (%s, %s, 'u', 'x', %s, %s)",
            (uuid4(), email, role, new_workspace(db, "audit")),
        )
    return email


def _count(db, table: str) -> int:
    db.rollback()
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table}")  # noqa: S608 — fixed names
        n = cur.fetchone()["n"]
    db.rollback()
    return n


def _world(db, cache: Path) -> dict[str, UUID]:
    """GENMAB: an annual count stored at ADS 1 known, its filing cached; OLDV1: a carried V1 count 18+ months old
    citing no filing; CLEAN: a recent single-source periodic AUTO whose filing is not cached."""
    base = get_settings().sec_archives_base
    acc = "0000000801-26-000001"
    ref = f"{base}/801/{acc.replace('-', '')}/gmab-20f.htm"
    (cache / "forms" / acc).mkdir(parents=True)
    (cache / "forms" / acc / "gmab-20f.htm").write_text(GMAB, encoding="utf-8")
    (cache / "submissions").mkdir(parents=True)
    subs = {"filings": {"recent": {"form": ["20-F"], "accessionNumber": [acc]}}}
    (cache / "submissions" / "CIK0000000801.json").write_text(json.dumps(subs), encoding="utf-8")
    (cache / "companyfacts").mkdir(parents=True)
    (cache / "companyfacts" / "CIK0000000801.json").write_text('{"facts": {}}', encoding="utf-8")
    ids = {"GENMAB": _company(db, "GENMAB", 801), "OLDV1": _company(db, "OLDV1", 802),
           "CLEAN": _company(db, "CLEAN", 803)}  # fmt: skip
    common = dict(tenant_id=DATA_TENANT_ID)
    ingest_shares_outstanding(
        db, ids["GENMAB"], shares=64_000_000, source="annual-cover", source_ref=ref,
        event_date=date(2025, 12, 31), ratified_by="auto", ads_ratio=1, ads_ratio_status="known", **common,
    )  # fmt: skip
    ingest_shares_outstanding(
        db, ids["OLDV1"], shares=9_000_000, source="10-q-cover", source_ref="https://example.test/v1",
        event_date=date(2024, 1, 31), ratified_by="operator", **common,
    )  # fmt: skip
    ingest_shares_outstanding(
        db, ids["CLEAN"], shares=7_000_000, source="10-q-cover",
        source_ref=f"{base}/803/000000080326000002/c-10q.htm", event_date=market_today(),
        ratified_by="auto", note=f"Cover-page shares outstanding as of {market_today()} (single class).",
        **common,
    )  # fmt: skip
    db.commit()
    return ids


def test_the_audit_reads_every_standing_count_and_writes_nothing(db, tmp_path):
    cache = tmp_path / "edgar_cache"
    ids = _world(db, cache)
    tables = (
        "fact_shares_outstanding",
        "value_flag",
        "extraction_candidate",
        "platform_value_decision",
    )
    before = {t: _count(db, t) for t in tables}
    lines: list[str] = []
    rc = cli.run_audit(today=None, out=tmp_path / "audit", cache_dir=cache, echo=lines.append)
    assert {t: _count(db, t) for t in tables} == before
    assert rc == cli.EXIT_LOUD
    doc = json.loads((tmp_path / "audit.json").read_text(encoding="utf-8"))
    rows = {r["ticker"]: r for r in doc["rows"]}
    assert set(rows) == set(ids)
    gm = {f["check"]: f for f in rows["GENMAB"]["findings"]}
    assert gm["ads-one-unproven"]["severity"] == "high" and "no-statement-crosscheck" in gm
    assert {f["check"] for f in rows["OLDV1"]["findings"]} == {"stale-18m", "carried-v1"}
    assert "the value cites no EDGAR filing document" in rows["OLDV1"]["unaudited"]
    assert [f["check"] for f in rows["CLEAN"]["findings"]] == ["single-source-auto"]
    assert (
        not rows["CLEAN"]["loud"] and rows["CLEAN"]["unaudited"]
    )  # listed UNAUDITED, never skipped
    assert doc["counts"]["single-source-auto"] == 1 and doc["counts"]["live_fetches"] == 0
    md = (tmp_path / "audit.md").read_text(encoding="utf-8")
    # no LOUD table: each loud value is listed once, by what it needs (MUST SEE first), and the header counts them
    assert "## LOUD (" not in md and "LOUD: 2;" in md
    must = md.split("## MUST SEE")[1].split("## Needs a reader")[0]
    quiet = md.split("## Quiet: loud, nothing")[1].split("## Steward values")[0]
    assert "GENMAB" in must and "OLDV1" not in must  # a HIGH ADS finding may mean a wrong number
    assert "OLDV1" in quiet and "CLEAN" not in must + quiet


def test_apply_refuses_in_the_window_and_for_a_non_steward(db, tmp_path, monkeypatch):
    cache = tmp_path / "edgar_cache"
    _world(db, cache)
    steward, plain = _user(db, "super_admin"), _user(db, "user")
    db.commit()
    out: list[str] = []
    rc = cli.run_audit(
        today=None, out=None, cache_dir=cache, apply=True, as_email=plain, echo=out.append
    )
    assert rc == cli.EXIT_USAGE and "not an active steward" in out[-1]
    monkeypatch.setattr(
        cli, "_window_now", lambda now: (datetime(2026, 1, 1, 22), datetime(2026, 1, 1, 23))
    )
    rc = cli.run_audit(
        today=None, out=None, cache_dir=cache, apply=True, as_email=steward, echo=out.append
    )
    assert rc == 75 and "nightly window" in out[-1]
    assert _count(db, "value_flag") == 0


def test_apply_refuses_or_stops_when_the_pass_lock_cannot_be_read(
    db, tmp_path, monkeypatch, unreadable_lock
):
    from pipeline.run_lock import UNKNOWN_HOLDER

    monkeypatch.setattr(cli, "_window_now", lambda now: None)
    cache = tmp_path / "edgar_cache"
    _world(db, cache)
    steward = _user(db, "super_admin")
    db.commit()
    out: list[str] = []

    def apply() -> int:
        return cli.run_audit(
            today=None, out=None, cache_dir=cache, apply=True, as_email=steward, echo=out.append
        )

    assert apply() == 75 and f"REFUSED: {UNKNOWN_HOLDER}" in out[-1]
    assert _count(db, "value_flag") == 0

    unreadable_lock.broken = False
    real = cli.audit_mod.apply_flags

    def then_unreadable(*a, **kw):
        unreadable_lock.broken = True
        return real(*a, **kw)

    monkeypatch.setattr(cli.audit_mod, "apply_flags", then_unreadable)
    assert apply() == 75 and f"STOPPED: {UNKNOWN_HOLDER}" in out[-1]
    assert _count(db, "value_flag") == 0
    assert unreadable_lock.reported() == [("share audit findings", "DivisionByZero")]


def test_apply_raises_one_flag_per_loud_value_once(db, tmp_path):
    cache = tmp_path / "edgar_cache"
    ids = _world(db, cache)
    steward = _user(db, "super_admin")
    db.commit()
    allowance = _count(db, "user_action_count")
    out: list[str] = []
    rc = cli.run_audit(
        today=None, out=None, cache_dir=cache, apply=True, as_email=steward, echo=out.append
    )
    assert rc == 0 and "2 audit findings raised" in out[-1]
    db.rollback()
    with db.cursor() as cur:
        cur.execute(
            "SELECT f.*, u.email FROM value_flag f JOIN app_user u ON u.id = f.user_id ORDER BY f.opened_at"
        )
        flags = [dict(r) for r in cur.fetchall()]
        cur.execute(
            "SELECT security_id, id FROM fact_shares_outstanding WHERE security_id = ANY(%s)",
            ([ids["GENMAB"], ids["OLDV1"]],),
        )
        facts = {r["security_id"]: r["id"] for r in cur.fetchall()}
    db.rollback()
    assert {f["security_id"] for f in flags} == {ids["GENMAB"], ids["OLDV1"]}  # never CLEAN
    for f in flags:
        assert f["origin"] == "audit"  # an audit finding, never a user's flag (0228)
        assert f["email"] == steward and f["value_type"] == "shares_outstanding"
        assert f["note"].startswith("Audit:") and len(f["note"]) <= au.NOTE_MAX
        assert f["seen_fact_id"] == facts[f["security_id"]] and f["closed_at"] is None
    assert _count(db, "user_action_count") == allowance  # no allowance charged
    assert _count(db, "fact_shares_outstanding") == 3  # no value changed
    # a second run writes none: every loud value already has an open flag
    rc = cli.run_audit(
        today=None, out=None, cache_dir=cache, apply=True, as_email=steward, echo=out.append
    )
    assert rc == 0 and _count(db, "value_flag") == 2
    assert (
        "0 audit findings raised" in out[-1]
        and "2 skipped (an open flag or finding already)" in out[-1]
    )
    # each skipped company is named, with why
    skipped = [line for line in out if line.startswith(f"{cli.NAME}: skipped ")]
    assert len(skipped) == 2 and all(line.endswith(f": {au.SKIP_FINDING}") for line in skipped)
    assert any(f"GENMAB ({ids['GENMAB']})" in line for line in skipped)


def test_apply_skips_a_value_with_a_users_open_flag_and_says_so(db, tmp_path):
    """Decision 4 (2026-12-04): the audit still skips a company with ANY open share-count flag, and names it."""
    from platform_values import flags as value_flags

    cache = tmp_path / "edgar_cache"
    ids = _world(db, cache)
    steward = _user(db, "super_admin")
    plain = _user(db, "user")
    with db.cursor() as cur:
        cur.execute("SELECT id FROM app_user WHERE email = %s", (plain,))
        plain_id = cur.fetchone()["id"]
    value_flags.raise_flag(
        db,
        user_id=plain_id,
        security_id=ids["GENMAB"],
        value_type="shares_outstanding",
        note="the count looks off",
        charge=lambda: True,
    )
    db.commit()
    out: list[str] = []
    rc = cli.run_audit(
        today=None, out=None, cache_dir=cache, apply=True, as_email=steward, echo=out.append
    )
    assert rc == 0 and "1 audit findings raised" in out[-1]
    assert f"{cli.NAME}: skipped GENMAB ({ids['GENMAB']}): {au.SKIP_USER_FLAG}" in out
    assert _count(db, "value_flag") == 2


# --- the tightening pass: the false positives a dev run found --------------------------------------------------------
# The phrases below are quoted as the dev run reported them (ARGX, ARM, BTI, BVN, GRFS, HSAI, MOLN, NVS, OPRA, RDY,
# SCAG); the words around each are this test's, so each sits in a sentence.
NOT_A_RATIO_CHANGE = (
    " Our effective tax rate may change from year to year."
    " We recognize the effective portion of changes in fair value in other comprehensive income."
    " Future transitions among our executive leadership could change how our ADSs trade."
    " Each ADS represents one ordinary share."
)


def test_a_ratio_change_needs_the_depositary_and_a_ratio_in_one_sentence():
    arm = _text("ARM-20f.txt") + NOT_A_RATIO_CHANGE
    assert au.ratio_change_sentence(arm) is None
    f = au.ads_one_findings(arm, has_f6=False)
    assert f.severity == au.NORMAL and "ratio-change" not in f.detail
    # BWAY's real 20-F: a ratio change still hits, quoted whole
    bway = _text("BWAY-20f.txt")
    sentence = au.ratio_change_sentence(bway)
    assert sentence is not None
    assert sentence.startswith("Effective as of March 3, 2026, we effected a change")
    assert "from one ADS representing two ordinary shares" in sentence
    f = au.ads_one_findings(bway, has_f6=False)
    assert f.severity == au.HIGH and "a ratio-change sentence" in f.detail
    assert au.ratio_change_sentence(LGHL) is not None  # the issue log's quote, ellipsis and all


def test_a_statement_figure_is_compared_at_its_rounding():
    on = "2025-12-31"
    # ARM: 1,064,000,000 (millions) vs 1,064,055,252; NVS: 1,908,152,000 (thousands) vs 1,908,151,679
    for value, figure in ((1_064_055_252, 1_064_000_000), (1_908_151_679, 1_908_152_000)):
        got = _checks(
            _row(value), annual=True, companyfacts=_cf(on, figure), companyfacts_known=True
        )
        assert "statement-disagrees" not in got and "no-statement-crosscheck" not in got, value
    # beyond the rounding it still disagrees, and says the precision
    got = _checks(
        _row(1_064_600_000),
        annual=True,
        companyfacts=_cf(on, 1_064_000_000),
        companyfacts_known=True,
    )
    assert "rounded at 1,000,000" in got["statement-disagrees"].detail
    # a stated decimals wins over the zeros: -3 is thousands, INF exact
    assert au.statement_precision(1_064_000_000, -3) == 1_000
    assert au.statement_precision(1_064_000_000, "INF") == 1
    assert au.statement_precision(2_293_277) == 1


def test_a_round_statement_figure_agrees_no_more_loosely_than_the_extractor_applies():
    """The trailing zeros of an EXACT round figure are not rounding at its last nonzero place: the audit reads a figure
    with no ``decimals`` by the extractor's own rule (``cover_statements.companyfacts_precision`` and
    ``CF_ROUNDED_MAX_GAP``, 0.1%), so 10,000,000 never "agrees" with 14,900,000. ARM's real rounding still agrees.
    """
    on = "2025-12-31"

    def disagrees(value: float, figure: float) -> bool:
        got = _checks(
            _row(value), annual=True, companyfacts=_cf(on, figure), companyfacts_known=True
        )
        assert "no-statement-crosscheck" not in got
        return "statement-disagrees" in got

    assert not disagrees(1_064_300_000, 1_064_000_000)  # rounded at the million, 0.03% apart
    for value, figure in (
        (14_900_000, 10_000_000),  # inside half a ten million, 49% apart
        (5_400_000, 5_000_000),  # inside half a million, 8% apart
        (150_000_000, 100_000_000),  # exactly half a hundred million, 50% apart
    ):
        assert disagrees(value, figure), (value, figure)
    got = _checks(
        _row(14_900_000), annual=True, companyfacts=_cf(on, 10_000_000), companyfacts_known=True
    )
    # 14,900,000 rounds half up to 10,000,000 but is 49% away: the detail names the 0.1% bound as the cause
    assert (
        "rounded at 10,000,000 (read from its zeros; the value rounds to it but sits more than 0.1% away, "
        "the extractor's bound)"
    ) in got["statement-disagrees"].detail
    # an EXACT half-unit tie (150,000,000 against 100,000,000) rounds half UP, away from the figure: the cause is the
    # rounding, never "at most 0.1% apart"
    tie = _checks(
        _row(150_000_000),
        annual=True,
        companyfacts=_cf(on, 100_000_000),
        companyfacts_known=True,
    )["statement-disagrees"].detail
    assert (
        "rounded at 100,000,000 (read from its zeros; the value does not round half up to it)"
        in tie
    )
    assert "0.1%" not in tie
    # the pure rule, both ways
    assert au.statement_agrees(1_064_300_000, 1_064_000_000, 1_000_000)
    assert not au.statement_agrees(5_400_000, 5_000_000, 1_000_000)
    # a row that STATES its decimals keeps its own rounding: -7 is the ten million, whatever the gap
    assert au.statement_agrees(14_900_000, 10_000_000, 10_000_000, stated=True)
    stated = _cf(on, 10_000_000)
    stated["facts"]["ifrs-full"]["NumberOfSharesOutstanding"]["units"]["shares"][0]["decimals"] = -7
    got = _checks(_row(14_900_000), annual=True, companyfacts=stated, companyfacts_known=True)
    assert "statement-disagrees" not in got


def test_a_first_count_that_is_the_total_of_the_rest_is_not_a_class_taken_alone():
    hsai = COVER.replace(
        "64,000,000 ordinary shares.",
        "156,145,167 ordinary shares, comprising 129,146,306 Class A ordinary shares and 26,998,861 Class B "
        "ordinary shares.",
    )
    assert au.cover_counts(hsai) == [156_145_167, 129_146_306, 26_998_861]
    assert "first-of-multi-class" not in _checks(_row(156_145_167), text=hsai, annual=True)


def test_value_not_in_passage_is_never_raised_on_a_steward_correction():
    crlbf = clean_filing_text(_text("CRLBF-40f.txt"))
    steward = _row(12_345, ratified_by="steward@example.test")
    got = _checks(steward, text=crlbf, annual=True, decision="correct")
    assert "value-not-in-passage" not in got
    got = _checks(steward, text=crlbf, annual=True, decision="approve")
    assert "value-not-in-passage" in got


_W2 = _FX / "steward-w2"
_CHOSEN = "companyfacts count 8,952,353,648 as of 2026-03-13 — CHOSEN over the 20-F cover count 8,952,353,648"


def test_a_companyfacts_winner_the_cover_prints_at_its_date_is_not_value_not_in_passage():
    """S43: HLN's cover prints "8,952,353,648 ordinary shares ... as of 13 March, 2026" (the real 20-F's cover, cut to
    its text), and the stored value is that count at that date. The note's "CHOSEN over the" words alone no longer
    raise the finding; the same count stored at another date, or another count, still does."""
    hln = (_W2 / "HLN-20f-cover.txt").read_text(encoding="utf-8")
    on = date(2026, 3, 13)
    assert au.cover_prints(hln, 8_952_353_648, on, date(2026, 12, 4))
    got = _checks(_row(8_952_353_648, valid_from=on), text=hln, annual=True, note=_CHOSEN)
    assert "value-not-in-passage" not in got
    got = _checks(
        _row(8_952_353_648, valid_from=date(2025, 12, 31)), text=hln, annual=True, note=_CHOSEN
    )
    assert "value-not-in-passage" in got
    got = _checks(_row(8_952_000_000, valid_from=on), text=hln, annual=True, note=_CHOSEN)
    assert "value-not-in-passage" in got
    # a cover that is not cached: nothing to read, the finding stands
    assert "value-not-in-passage" in _checks(
        _row(8_952_353_648, valid_from=on), annual=True, note=_CHOSEN
    )


def test_cover_prints_reads_classes_that_sum_to_the_value():
    cover = COVER.replace(
        "64,000,000 ordinary shares.",
        "As of March 8, 2026: 40,000,000 Class A ordinary shares and 24,000,000 Class B ordinary shares.",
    )
    assert au.cover_prints(cover, 64_000_000, date(2026, 3, 8), date(2026, 12, 4))
    assert au.cover_prints(cover, 40_000_000, date(2026, 3, 8), date(2026, 12, 4))
    assert not au.cover_prints(cover, 64_000_000, date(2025, 12, 31), date(2026, 12, 4))


@pytest.mark.parametrize(
    "name,on,value,checks",
    [
        ("MOLN", date(2025, 12, 31), 40_374_641, ["own-shares-held"]),
        ("GSK", date(2025, 12, 31), 4_315_445_026, ["own-shares-held"]),
        ("RDY", date(2026, 3, 31), 834_656_970, ["statements-recheck-disagrees"]),
        (
            "PHG",
            date(2025, 12, 31),
            962_920_132,
            [],
        ),  # reconciled: the steward's queue offers the net
        ("MOLN", date(2025, 12, 31), 40_000_000, []),  # not the cover's own count: not rechecked
        ("MOLN", date(2025, 6, 30), 40_374_641, []),  # no cover tagged at that date
    ],
)
def test_the_recheck_of_a_stored_annual_cover_only_finds(name, on, value, checks):
    """S38: a stored annual cover is run through today's statements check again (real 20-F cuts). It produces
    findings only, never a value."""
    raw = (_W2 / f"{name}-20f-shares.htm").read_text(encoding="utf-8")
    got = au.recheck_annual_cover(raw, value, on, f"https://example.invalid/{name}")
    assert [f.check for f in got] == checks
    assert all(f.severity == au.NORMAL for f in got)
    # wired into the audit: an annual-cover value with its raw document carries the same findings
    row = _row(value, valid_from=on)
    found = _checks(row, raw=raw, annual=True, today=date(2026, 12, 4))
    assert all(c in found for c in checks)


def test_a_steward_value_with_only_structural_findings_is_quiet_only_when_the_extractor_confirms_it():
    """Structural findings on a steward value are quiet only under a confirming steward check (CONFIRMED,
    CONFIRMED-FLAGGED, or a newer filing already in the queue); an unconfirmed or unchecked steward value keeps them
    loud (the steward check itself: ``test_verify_audit_steward.py``)."""

    def rated(by: str, *findings: tuple[str, str], check: str | None = au.CONFIRMED) -> au.AuditRow:
        r = _row(5, ratified_by=by, ticker=f"T{len(findings)}{by[:2].upper()}{check or ''}")
        r.findings = [au.Finding(c, sev, "x") for c, sev in findings]
        r.steward_check = check if ratifier_kind(by) == "steward" else None
        return r

    s = "steward@example.test"
    pair = (("class-sum-unweighted", au.NORMAL), ("no-statement-crosscheck", au.NORMAL))
    structural = rated(s, *pair)
    assert structural.reviewed and not structural.loud
    for quiet in (au.CONFIRMED_FLAGGED, au.NEWER_IN_QUEUE):
        assert rated(s, *pair, check=quiet).reviewed
    for loud in (au.UNCHECKED, None):  # never confirmed: the structural findings stay loud
        r = rated(s, *pair, check=loud)
        assert r.loud and not r.reviewed
    assert rated(s, ("class-sum-unweighted", au.NORMAL), ("stale-18m", au.NORMAL)).loud
    assert rated(s, ("first-of-multi-class", au.NORMAL), ("ads-one-unproven", au.HIGH)).loud
    assert rated(s, ("statement-disagrees", au.NORMAL)).loud  # not structural
    machine = rated("auto", ("class-sum-unweighted", au.NORMAL))
    assert machine.loud and not machine.reviewed  # auto keeps today's loudness
    assert rated("operator", ("carried-v1", au.NORMAL)).loud
    rep = au.AuditReport(
        today=date(2026, 7, 23), rows=[structural, machine], database="d", cache_dir="c"
    )
    md = au.render_markdown(rep)
    assert "## LOUD (" not in md
    assert "## Quiet: loud, nothing that may mean a wrong number (1)" in md
    assert "## Confirmed by the extractor; structural findings (1)" in md
    reviewed_table = md.split("## Confirmed by the extractor; structural")[1].split("## Kept")[0]
    assert structural.ticker in reviewed_table and machine.ticker not in reviewed_table


# --- a count stored with no basis while its split was already listed (``split-listed-at-acceptance``) ------------


def _split(effective: date, first_listed_at: datetime | None):
    from domain.splits import ListedSplit

    return ListedSplit(effective, effective, 10, 1, "confirmed", first_listed_at=first_listed_at)


def test_a_count_stored_with_no_basis_after_its_split_was_listed_is_HIGH():
    """A row stored before the writers held such a count (``basis.split_listed_at_acceptance``): the audit raises it
    HIGH and says what the steward does. Never on a stated basis, a split before the count's date, a split first
    listed after the acceptance (in force since), or a count with no acceptance (``open_basis_split``'s).
    """
    from datetime import timezone

    accepted = datetime(2026, 2, 10, 21, 0, tzinfo=timezone.utc)
    listed_before = datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc)
    listed_after = datetime(2026, 2, 20, 12, 0, tzinfo=timezone.utc)
    in_force = date(2026, 3, 2)  # before the audit's today (2026-07-23): the split is in force

    def check(row, splits):
        return _checks(row, splits=splits).get("split-listed-at-acceptance")

    hit = check(_row(30_000_000, filing_accepted=accepted), [_split(in_force, listed_before)])
    assert hit is not None and hit.severity == au.HIGH
    assert (
        in_force.isoformat() in hit.detail and "Fix the value stating the count basis" in hit.detail
    )
    # the row is LOUD and HIGH (listed first)
    row = _row(30_000_000, filing_accepted=accepted)
    row.findings = au.audit_value(
        row,
        text=None,
        companyfacts=None,
        companyfacts_known=False,
        annual=False,
        has_f6=False,
        exchange=None,
        note=None,
        decision=None,
        has_candidate=False,
        today=date(2026, 7, 23),
        splits=[_split(in_force, listed_before)],
    )
    assert row.loud and row.high
    # a split whose first listing is unknown counts as listed (a hold, never a pass)
    assert check(_row(30_000_000, filing_accepted=accepted), [_split(in_force, None)]) is not None
    # never on: a count that states its basis
    assert (
        check(
            _row(30_000_000, filing_accepted=accepted, count_basis_date=in_force),
            [_split(in_force, listed_before)],
        )
        is None
    )
    # an old split before the count's date
    assert (
        check(_row(30_000_000, filing_accepted=accepted), [_split(date(2025, 6, 2), listed_before)])
        is None
    )
    # a split first listed after the acceptance and already in force
    assert (
        check(_row(30_000_000, filing_accepted=accepted), [_split(in_force, listed_after)]) is None
    )
    # no acceptance: not this rule's count
    assert check(_row(30_000_000), [_split(in_force, listed_before)]) is None
    # no split at all
    assert check(_row(30_000_000, filing_accepted=accepted), []) is None
    # the row's own stated ADS ratio change on the split's day is exempt
    assert (
        check(
            _row(
                30_000_000,
                filing_accepted=accepted,
                ads_ratio=2,
                ads_ratio_status="known",
                ads_ratio_changes_on=in_force,
            ),
            [_split(in_force, listed_before)],
        )
        is None
    )


def test_the_audit_reads_the_stored_basis_acceptance_and_split_list(db, tmp_path, pinned_today):
    """On the database: a count stored with no basis, its filing accepted when its split was listed, is raised by
    ``audit``; the same count with its basis stated is not. The acceptance is the split's own first listing (read
    back from the split table), so the count is public on the audit's day."""
    from repositories import split_repo

    counted, in_force = pinned_today - timedelta(days=120), pinned_today - timedelta(days=30)
    ids = {t: _company(db, t, cik) for t, cik in (("NOBASIS", 811), ("BASIS", 812))}
    listed: dict[str, datetime] = {}
    for t, sid in ids.items():
        split_repo.append_version(
            db,
            tenant_id=DATA_TENANT_ID,
            security_id=sid,
            key_date=in_force,
            values={
                "effective_date": in_force,
                "ratio_from": 10,
                "ratio_to": 1,
                "status": "confirmed",
                "confirmed_via": "auto:sec+polygon",
                "value_source": "sec",
                "valid_from": in_force,
            },
            action=split_repo.ACTION_DETECT,
            author=split_repo.AUTHOR_DETECT,
        )
        db.commit()
        with db.cursor() as cur:
            cur.execute(
                "SELECT min(recorded_at) AS at FROM security_split WHERE security_id = %s", (sid,)
            )
            listed[t] = cur.fetchone()["at"]
        ingest_shares_outstanding(
            db,
            sid,
            shares=30_000_000,
            source="10-q-cover",
            source_ref=f"https://example.test/{t}",
            event_date=counted,
            ratified_by="auto",
            tenant_id=DATA_TENANT_ID,
            filing_accession=f"0000000{ids[t].int % 1000:03d}-26-000001",
            filing_accepted=listed[t],
            count_basis_date=counted if t == "BASIS" else None,
        )
        db.commit()
    rep = au.audit(db, today=pinned_today, cache_dir=tmp_path / "cache", tickers=list(ids))
    found = {r.ticker: {f.check: f for f in r.findings} for r in rep.rows}
    assert set(found) == set(ids)
    assert found["NOBASIS"]["split-listed-at-acceptance"].severity == au.HIGH
    assert "split-listed-at-acceptance" not in found["BASIS"]


def test_the_kits_accession_reader_is_the_writers_one():
    """``verify.accession_of`` is ``domain.filing_refs.filing_accession`` (one reader of an EDGAR archive path), and
    reads every URL form of the archive the same way: dashes or none, a document or the index, the inline viewer.
    """
    from domain.filing_refs import filing_accession
    from platform_values import verify

    assert verify.accession_of is filing_accession
    for url, want in (
        (
            "https://www.sec.gov/Archives/edgar/data/7/000000000726000001/a.htm",
            "0000000007-26-000001",
        ),
        (
            "https://www.sec.gov/Archives/edgar/data/0000000007/0000000007-26-000001/",
            "0000000007-26-000001",
        ),
        (
            "https://www.sec.gov/ix?doc=/Archives/edgar/data/7/000000000726000001/a.htm",
            "0000000007-26-000001",
        ),
        ("https://example.test/v1", None),
        (None, None),
        ("", None),
    ):
        assert verify.accession_of(url) == want, url

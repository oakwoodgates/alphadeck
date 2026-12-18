from __future__ import annotations

import uuid
from datetime import date, datetime, time, timezone

from app.main import app
from app.routers import workbench as workbench_router
from db.session import DEFAULT_TENANT_ID
from domain.extraction import ExtractionResult
from domain.market_time import known_at_for_asof, market_today
from domain.thesis import BasketMember, Segment, Thesis
from ingest.cash_burn import ingest_cash_burn
from ingest.revenue_mix import ingest_revenue_mix
from repositories import thesis_repo
from securities import master
from signals.base import PointInTimeData
from tests.auth_fixtures import TEST_STEWARD

# The measured serve-path leak's shape (the 2026-09-09 audit, fixed by #336): facts dated
# in the past, INGESTED long after (the 2026-09-01 thaw). Any instant after the June as-of's day-end works.
_THAW = datetime(2026, 9, 1, 18, 13, 31, tzinfo=timezone.utc)


def _knowable_on(d: date) -> datetime:
    """A scoring fact's honest ``recorded_at``: its own event date (a filed 10-K/10-Q figure is knowable
    from its filing; the fixture dates the fact at the period end, so that is the earliest honest stamp).
    Leaving the column at the DB default ``now()`` would make a 2025 figure "learned today", and a
    2026-06-02 scored view must NOT see that — the serve-path leak the router now closes."""
    return datetime.combine(d, time.min, tzinfo=timezone.utc)


def _scored_thesis(db, security_id, *, recorded_at: datetime | None = None) -> uuid.UUID:
    """The scored fixture. Each fact is knowable on its own event date unless ``recorded_at`` stamps them
    all at one instant (the leak test's thaw shape)."""
    ingest_revenue_mix(
        db,
        security_id,
        segment_label="reactors",
        mix_pct=100,
        source="10-k-business-description",
        source_ref="10-K-biz",
        event_date=date(2025, 12, 31),
        recorded_at=recorded_at or _knowable_on(date(2025, 12, 31)),
    )
    ingest_cash_burn(
        db,
        security_id,
        cash_usd=500_000_000,
        quarterly_burn_usd=25_000_000,
        source="10-q",
        source_ref="10-Q",
        event_date=date(2026, 3, 31),
        recorded_at=recorded_at or _knowable_on(date(2026, 3, 31)),
    )
    thesis = Thesis(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        name="Small-scale nuclear",
        narrative="AI power demand + the SMR build-out.",
        segments=[Segment(label="reactors", descriptor="catalyst-rich")],
        basket=[
            BasketMember(
                ticker="DEVCO",
                role="the name",
                security_id=security_id,
                segment="reactors",
            )
        ],
    )
    thesis_repo.upsert(db, thesis)
    db.commit()
    return thesis.id


def test_scored_endpoint_serves_meters_on_real_data(client, db, security_id):
    tid = _scored_thesis(db, security_id)
    r = client.get(f"/workbench/theses/{tid}/scored", params={"asof": "2026-06-02"})

    assert r.status_code == 200
    body = r.json()
    assert body["thesis_id"] == str(tid)
    assert [s["label"] for s in body["segments"]] == [
        "reactors",
        "Context",
        "ETFs",
        "Bench",
    ]  # fixed links last
    assert len(body["members"]) == 1
    m = body["members"][0]
    assert m["ticker"] == "DEVCO" and m["segment"] == "reactors"
    assert m["purity"]["pips"] == 4 and m["purity"]["value"] == 100.0  # pure-play
    assert m["runway"]["pips"] == 4  # 500M / (25M/3) = 60 months
    assert m["dilution"]["pips"] is None  # no convert fact -> "—", not a fake 0
    assert m["fit"] == "pure-play"
    assert (
        m["purity"]["provenance"][0]["ref"] == "10-K-biz"
    )  # "behind the scores" traces to the filing


def test_scored_flags_thin_price_history_including_the_zero_bar_blind_spot(client, db, security_id):
    """#1 thin-history flag: a name with < 200 stored bar-dates in the trailing year reads
    thin_price_history=True — including a genuinely-uncovered name with ZERO bars (the resolver's blind
    spot). Derive-on-read, display-only."""
    from ingest.prices.eod_loader import ingest_prices

    tid = _scored_thesis(db, security_id)
    # zero bars ingested for DEVCO -> the blind-spot case flags starved
    m = client.get(f"/workbench/theses/{tid}/scored", params={"asof": "2026-06-02"}).json()[
        "members"
    ][0]
    assert m["thin_price_history"] is True

    # a handful of bars is still far under the threshold -> still starved
    ingest_prices(db, security_id, [_bar(date(2026, 5, d), 10.0) for d in (26, 27, 28)])
    db.commit()
    m2 = client.get(f"/workbench/theses/{tid}/scored", params={"asof": "2026-06-02"}).json()[
        "members"
    ][0]
    assert m2["thin_price_history"] is True


def test_scored_healthy_history_is_not_flagged(client, db, security_id):
    """A full year of tape (>= 200 bar-dates in the trailing year) reads thin_price_history=False — the
    healthy common case shows no flag (honest loudness)."""
    from datetime import timedelta

    from ingest.prices.eod_loader import ingest_prices

    tid = _scored_thesis(db, security_id)
    base = date(2026, 6, 1)
    ingest_prices(db, security_id, [_bar(base - timedelta(days=i), 10.0) for i in range(200)])
    db.commit()
    m = client.get(f"/workbench/theses/{tid}/scored", params={"asof": "2026-06-02"}).json()[
        "members"
    ][0]
    assert m["thin_price_history"] is False


def test_scored_carries_the_operators_FEED_LIMITATION_note_only_while_marked(
    client, db, security_id
):
    """0056: a name whose price feed the operator marked "the vendor serves no history" carries the mark's
    reason as ``price_feed_limitation`` (the name panel's quiet data note); unmarked = ``None`` (the common
    case renders nothing), and an Undo takes it away. Display-only — the meters are untouched by it.
    """
    from repositories import price_feed_repo

    tid = _scored_thesis(db, security_id)

    def _member() -> dict:
        r = client.get(f"/workbench/theses/{tid}/scored", params={"asof": "2026-06-02"})
        return r.json()["members"][0]

    before = _member()
    assert before["price_feed_limitation"] is None
    mark, _ = price_feed_repo.mark_limited_history(
        db, security_id, reason="vendor serves one bar", basis="operator:limited-history"
    )
    db.commit()
    marked = _member()
    assert marked["price_feed_limitation"] == "vendor serves one bar"
    assert {k: v for k, v in marked.items() if k != "price_feed_limitation"} == {
        k: v for k, v in before.items() if k != "price_feed_limitation"
    }
    price_feed_repo.revoke(
        db, mark.id, reason="undone", basis="operator:revoke", action="limited_history"
    )
    db.commit()
    assert _member()["price_feed_limitation"] is None


def _bar(d, close):
    return {"d": d, "open": close, "high": close, "low": close, "close": close, "volume": 1000}


def _insert_otc(db, *, ticker, name, cik):
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, name, exchange, valid_from)"
            " VALUES (%s, %s, %s, %s, %s, 'OTC', %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, name, "2026-01-01"),
        )
    db.commit()
    return sid


def test_company_search_ranks_the_exact_ticker_before_the_cap(client, db):
    """The Admin / Workbench company search: nine names sort before SPIR, a cap of 9 used to cut it off."""
    for t, n in [
        ("AGCC", "Agencia Comercial Spirits"),
        ("ASBP", "Aspire-Lakewood"),
        ("ASBPW", "Aspire-Lakewood Warrant"),
        ("AWHL", "Aspira Women's Health"),
        ("BRSP", "BrightSpire"),
        ("FLYQQ", "Spirit Aviation"),
        ("IINN", "Inspira Technologies"),
        ("INSE", "Inspired Entertainment"),
        ("INSP", "Inspire Medical Systems"),
        ("SPIR", "Spire Global Inc."),
    ]:
        _insert_otc(db, ticker=t, name=n, cik=None)
    r = client.get("/workbench/securities", params={"q": "spir", "limit": 9})
    assert r.status_code == 200
    assert r.json()[0]["ticker"] == "SPIR"


def test_scored_carries_master_identity(client, db, security_id):
    """The scored view says WHO each row is: company name + the enrichment strings (sector / exchange /
    category), joined from the master on read via ``identity_for``. Display-only (#11) — never promoted
    onto a BasketMember; a fresh row without enrichment reads null, never a crash."""
    with db.cursor() as cur:
        cur.execute(
            "UPDATE security_master SET name=%s, sector=%s, exchange=%s, category=%s WHERE id=%s",
            ("DevCo Inc.", "Semiconductors", "Nasdaq", "Large accelerated filer", security_id),
        )
    db.commit()
    tid = _scored_thesis(db, security_id)
    r = client.get(f"/workbench/theses/{tid}/scored", params={"asof": "2026-06-02"})
    assert r.status_code == 200
    m = r.json()["members"][0]
    assert m["name"] == "DevCo Inc."
    assert m["sector"] == "Semiconductors"
    assert m["exchange"] == "Nasdaq"
    assert m["category"] == "Large accelerated filer"


def test_scored_carries_derived_origin(client, db, security_id):
    """The identity-lifecycle read: the scored row carries a DERIVED ``origin`` — the enriched member
    derives from its stored 0028 ingredients via the master join (the NIO shape: country NULL, city
    "SHANGHAI" -> "Shanghai"); an un-enriched member reads ``None`` (honest abstain), never a crash.
    The RAW ingredients stay OFF the wire — only the derived display string travels (#11/#3: display
    identity, never promoted, never a number)."""
    bare = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "UPDATE security_master SET incorporation=%s, business_city=%s, business_country=%s"
            " WHERE id=%s",
            ("Cayman Islands", "SHANGHAI", None, security_id),
        )
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from)"
            " VALUES (%s, %s, %s, %s, %s)",
            (bare, DEFAULT_TENANT_ID, "BARE", "0009999991", "2026-01-01"),
        )
    db.commit()
    thesis = Thesis(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        name="Origin read",
        narrative="x",
        segments=[Segment(label="reactors", descriptor=None)],
        basket=[
            BasketMember(ticker="DEVCO", role="r", security_id=security_id, segment="reactors"),
            BasketMember(ticker="BARE", role="r", security_id=bare, segment="reactors"),
        ],
    )
    thesis_repo.upsert(db, thesis)
    db.commit()
    r = client.get(f"/workbench/theses/{thesis.id}/scored", params={"asof": "2026-06-02"})
    assert r.status_code == 200
    by_ticker = {m["ticker"]: m for m in r.json()["members"]}
    assert by_ticker["DEVCO"]["origin"] == "Shanghai"  # derived on read (the city rung), normalized
    assert by_ticker["BARE"]["origin"] is None  # un-enriched -> the honest abstain
    # derive-on-read discipline: the raw locator ingredients never ride the scored wire
    assert "business_city" not in by_ticker["DEVCO"]
    assert "incorporation" not in by_ticker["DEVCO"]


def test_scored_carries_derived_foreign_filer_form(client, db, security_id):
    """The foreign-filer explainability tell on the scored wire: a member enriched as a §16-exempt foreign
    filer (a 40-F, no domestic forms) derives ``foreign_filer_form`` "40-F"; the Energy-Fuels veto shape (a
    40-F BUT recent domestic forms) derives ``None``; an un-enriched member reads ``None``. The RAW 0031
    ingredients stay OFF the wire — only the derived string travels (#3: display identity, never a number).
    """
    veto = uuid.uuid4()
    bare = uuid.uuid4()
    with db.cursor() as cur:
        # the fire case (Cameco/40-F shape) on the seeded member (its master ticker is DEVCO — the scored
        # row's ticker comes from the master row, not the basket member)
        cur.execute(
            "UPDATE security_master SET files_domestic_forms=%s, recent_foreign_form=%s WHERE id=%s",
            (False, "40-F", security_id),
        )
        # the veto case (Energy-Fuels/UUUU shape): a 40-F on file, but recent domestic forms
        cur.execute(
            "INSERT INTO security_master"
            " (id, tenant_id, ticker, cik, files_domestic_forms, recent_foreign_form, valid_from)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (veto, DEFAULT_TENANT_ID, "VETO", "0009999992", True, "40-F", "2026-01-01"),
        )
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from)"
            " VALUES (%s, %s, %s, %s, %s)",
            (bare, DEFAULT_TENANT_ID, "BARE2", "0009999993", "2026-01-01"),
        )
    db.commit()
    thesis = Thesis(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        name="Filer read",
        narrative="x",
        segments=[Segment(label="reactors", descriptor=None)],
        basket=[
            BasketMember(ticker="DEVCO", role="r", security_id=security_id, segment="reactors"),
            BasketMember(ticker="VETO", role="r", security_id=veto, segment="reactors"),
            BasketMember(ticker="BARE2", role="r", security_id=bare, segment="reactors"),
        ],
    )
    thesis_repo.upsert(db, thesis)
    db.commit()
    r = client.get(f"/workbench/theses/{thesis.id}/scored", params={"asof": "2026-06-02"})
    assert r.status_code == 200
    by_ticker = {m["ticker"]: m for m in r.json()["members"]}
    assert by_ticker["DEVCO"]["foreign_filer_form"] == "40-F"  # foreign + no domestic -> fires
    assert by_ticker["VETO"]["foreign_filer_form"] is None  # THE VETO: domestic forms present
    assert by_ticker["BARE2"]["foreign_filer_form"] is None  # un-enriched -> honest abstain
    # derive-on-read discipline: the raw filer-form ingredients never ride the scored wire
    assert "recent_foreign_form" not in by_ticker["DEVCO"]
    assert "files_domestic_forms" not in by_ticker["DEVCO"]


def _insert_security(db, ticker, *, name=None, cik=None, is_primary=None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, is_primary, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, name, cik, is_primary, date(2026, 1, 1)),
        )
    db.commit()
    return sid


def test_securities_search_serves_the_master(client, db):
    """The authoring typeahead (Slice 4b): the resolver surfaces exact master rows for the operator to pick
    — a discovery net (INVARIANT #11), never a guess. No match -> []."""
    oklo = _insert_security(db, "OKLO", name="Oklo Inc.", cik="0001849056")
    _insert_security(db, "LEU", name="Centrus Energy Corp.")
    hits = client.get("/workbench/securities", params={"q": "OK"}).json()
    assert [h["ticker"] for h in hits] == ["OKLO"]
    assert hits[0]["security_id"] == str(oklo) and hits[0]["cik"] == "0001849056"
    assert client.get("/workbench/securities", params={"q": "ZZZ"}).json() == []


def test_extract_endpoint_serves_candidates(client, security_id, monkeypatch):
    """The extract route resolves the security's CIK, runs the extractor, and serves the candidate facts
    (the extraction LOGIC is covered by the offline golden test; this covers the route + CIK resolution +
    the wire shape — now the ExtractionResult ENVELOPE: facts + the honest empty_reason). The live SEC
    fetch is monkeypatched so the test stays offline."""
    from app.routers import workbench as wb
    from domain.extraction import ExtractedFact, LocatedPassage, Tier

    fake = ExtractionResult(
        facts=[
            ExtractedFact(
                fact_type="cash_burn",
                tier=Tier.FLAG,
                source="10-q",
                source_ref="https://sec.gov/x.htm",
                event_date=date(2026, 3, 31),
                cash_usd=1_000.0,
                quarterly_burn_usd=314_678_000.0,
                flags=["possible-one-time"],
                located_passages=[
                    LocatedPassage(
                        kind="cash-flow",
                        source_ref="https://sec.gov/x.htm",
                        anchor="264,195",
                        excerpt="… accrued (264,195) …",
                    )
                ],
            )
        ]
    )
    monkeypatch.setattr(wb, "extract_with_annual_fallback", lambda client, cik: fake)
    r = client.get(f"/workbench/securities/{security_id}/extract")
    assert r.status_code == 200
    assert r.json()["empty_reason"] is None
    f = r.json()["facts"][0]
    assert f["fact_type"] == "cash_burn" and f["tier"] == "flag"
    assert f["flags"] == ["possible-one-time"]
    assert f["located_passages"][0]["anchor"] == "264,195"


def test_extract_endpoint_serves_the_distinct_empty_reasons(client, security_id, monkeypatch):
    """The empty states must be DISTINCT on the wire (spec §5): `no-annual-filing` (genuinely
    nothing on EDGAR — SKHY) vs `cover-not-located` (an annual filing exists but its cover could not
    be read; the name is UNREAD, not empty). The FE renders them differently; a bare [] cannot.
    The runway leg's own state (Slice A) rides `runway_empty_reason` — distinct from both, and
    passed through verbatim (a shares-covered name can still carry a runway deferral)."""
    from app.routers import workbench as wb

    for reason in ("no-annual-filing", "cover-not-located"):
        monkeypatch.setattr(
            wb,
            "extract_with_annual_fallback",
            lambda client, cik, r=reason: ExtractionResult(facts=[], empty_reason=r),
        )
        body = client.get(f"/workbench/securities/{security_id}/extract").json()
        assert body == {"facts": [], "empty_reason": reason, "runway_empty_reason": None}
    for runway_reason in ("cash-generative", "financials-in-exhibit", "statements-not-located"):
        monkeypatch.setattr(
            wb,
            "extract_with_annual_fallback",
            lambda client, cik, r=runway_reason: ExtractionResult(facts=[], runway_empty_reason=r),
        )
        body = client.get(f"/workbench/securities/{security_id}/extract").json()
        assert body == {"facts": [], "empty_reason": None, "runway_empty_reason": runway_reason}


def test_extract_endpoint_attaches_grounded_purity_estimate(client, db, security_id, monkeypatch):
    """SURFACE 1b: with ``thesis_id``, the grounded purity seam attaches an UNVERIFIED value + `estimate_source`
    to the revenue_mix candidate (carrying its passage) — PURITY-ONLY; without ``thesis_id`` it stays today's
    HUMAN (located, no value). The estimate never persists (the endpoint writes nothing)."""
    from app.deps import get_purity_client
    from app.routers import workbench as wb
    from domain.extraction import ExtractedFact, LocatedPassage, Tier

    purity = ExtractedFact(
        fact_type="revenue_mix",
        tier=Tier.HUMAN,
        source="10-k-segment",
        source_ref="https://sec.gov/leu#seg",
        event_date=date(2025, 12, 31),
        located_passages=[
            LocatedPassage(
                kind="segment",
                source_ref="https://sec.gov/leu#seg",
                anchor="reportable segment",
                excerpt="LEU segment revenue of $346.2M of $448.7M total, FY2025.",
            )
        ],
    )
    # a FRESH candidate per call — the endpoint mutates the purity candidate in place
    monkeypatch.setattr(
        wb,
        "extract_with_annual_fallback",
        lambda client, cik: ExtractionResult(facts=[purity.model_copy(deep=True)]),
    )

    class _FakePurity:
        def draft_structured(self, *, system, user, tool):
            return {
                "segment": "LEU (enrichment)",
                "pct": 77.0,
                "reason": "Enrichment $346.2M of $448.7M total from the passage.",
                "grounded": True,
            }

    app.dependency_overrides[get_purity_client] = lambda: _FakePurity()
    tid = _thesis_with(db, security_id)

    # WITH thesis_id -> the grounded estimate attaches (value + tag), still carrying the passage it read
    f = client.get(
        f"/workbench/securities/{security_id}/extract", params={"thesis_id": str(tid)}
    ).json()["facts"][0]
    assert f["fact_type"] == "revenue_mix"
    assert f["value"] == 77.0 and f["estimate_source"] == "llm_proposed"
    assert (
        "$346.2M of $448.7M" in f["located_passages"][0]["excerpt"]
    )  # the estimate carries its passage

    # WITHOUT thesis_id -> purity stays HUMAN (located, no value); the seam is never consulted
    g = client.get(f"/workbench/securities/{security_id}/extract").json()["facts"][0]
    assert g["value"] is None and g["estimate_source"] is None


def test_extract_endpoint_404_without_cik(client, db):
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) VALUES (%s,%s,%s,%s,%s)",
            (sid, DEFAULT_TENANT_ID, "NOCIK", None, date(2026, 1, 1)),
        )
    db.commit()
    assert client.get(f"/workbench/securities/{sid}/extract").status_code == 404


# --- hybrid-2a: ratify a scoring fact (the first fact-WRITE) ---


def _thesis_with(db, security_id) -> uuid.UUID:
    t = Thesis(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        name="nuclear",
        narrative="x",
        segments=[Segment(label="reactors")],
        basket=[
            BasketMember(
                ticker="DEVCO",
                role="r",
                security_id=security_id,
                segment="reactors",
            )
        ],
    )
    thesis_repo.upsert(db, t)
    db.commit()
    return t.id


def test_ratify_cash_burn_writes_and_rederives_runway(client, db, security_id):
    """The loop: ratifying the RECURRING burn (the operator's composition, not the raw) writes the fact and
    the runway meter re-derives. cash 1B / (50.483M/3) ~ 59 months -> 4 pips; the raw 314.678M would be 1.
    Re-derived on the LIVE view (asof = today): the ratification is recorded NOW, so a past as-of
    honestly cannot see it (invariant #1, the transaction axis) — the operator's Workbench dial is today.
    """
    tid = _thesis_with(db, security_id)
    asof = market_today().isoformat()
    m0 = client.get(f"/workbench/theses/{tid}/scored", params={"asof": asof}).json()["members"][0]
    assert m0["runway"]["pips"] is None  # no cash_burn fact yet -> "—"
    r = client.post(
        "/workbench/facts",
        json={
            "fact_type": "cash_burn",
            "security_id": str(security_id),
            "source": "10-q",
            "source_ref": "https://www.sec.gov/smr.htm",
            "event_date": "2026-03-31",
            "note": "recurring — the ENTRA1 settlement backed out",
            "cash_usd": 1_000_000_000,
            "quarterly_burn_usd": 50_483_000,
        },
    )
    assert r.status_code == 200 and r.json()["fact_type"] == "cash_burn"
    m1 = client.get(f"/workbench/theses/{tid}/scored", params={"asof": asof}).json()["members"][0]
    assert m1["runway"]["pips"] == 4  # the recurring burn -> a comfortable runway
    with db.cursor() as cur:
        cur.execute(
            "SELECT ratified_by, source FROM fact_cash_burn WHERE security_id=%s",
            (security_id,),
        )
        row = cur.fetchone()
    assert (
        row["ratified_by"] == TEST_STEWARD.email and row["source"] == "10-q"
    )  # stamped + basis preserved


def _ratify_cash(client, security_id, **over):
    return client.post(
        "/workbench/facts",
        json={
            "fact_type": "cash_burn",
            "note": "10-Q cover states the value; second source agrees",
            "security_id": str(security_id),
            "source": "20-f",
            "source_ref": "https://www.sec.gov/foreign-20f.htm",
            "event_date": "2025-12-31",
            "cash_usd": 1_000_000_000,
            "quarterly_burn_usd": 50_000_000,
            **over,
        },
    )


def test_ratify_cash_burn_stores_the_currency_and_investment_part(client, db, security_id):
    """The steward's Workbench confirm (``steward.correct``) carries the statement currency and the investment
    part into the stored version (0208); without them it records none."""
    r = _ratify_cash(client, security_id, currency="CNY", investments_usd=300_000_000)
    assert r.status_code == 200, r.text
    with db.cursor() as cur:
        cur.execute(
            "SELECT currency, investments_usd FROM fact_cash_burn WHERE id = %s",
            (r.json()["fact_id"],),
        )
        row = cur.fetchone()
    assert (row["currency"], float(row["investments_usd"])) == ("CNY", 300_000_000)


def test_ratify_cash_burn_refuses_a_bad_currency_or_part(client, db, security_id):
    for over in ({"currency": "yen"}, {"investments_usd": 1_000_000_001}):
        r = _ratify_cash(client, security_id, **over)
        assert r.status_code == 422, r.text
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM fact_cash_burn WHERE security_id = %s", (security_id,)
        )
        assert cur.fetchone()["n"] == 0


def test_ratify_cash_burn_stores_a_confirmed_annual_candidates_parts(client, db, security_id):
    """GAP 4: the Workbench confirm of an annual candidate sends its currency, its investment part and (when it has
    one) its year-to-date pace; the stored version carries all of them (0208, 0209)."""
    r = _ratify_cash(
        client,
        security_id,
        currency="CNY",
        investments_usd=300_000_000,
        ytd_quarterly_burn_usd=60_000_000,
        ytd_burn_days=272,
    )
    assert r.status_code == 200, r.text
    with db.cursor() as cur:
        cur.execute(
            "SELECT currency, investments_usd, ytd_quarterly_burn_usd, ytd_burn_days FROM fact_cash_burn "
            "WHERE id = %s",
            (r.json()["fact_id"],),
        )
        row = cur.fetchone()
    assert (
        row["currency"],
        float(row["investments_usd"]),
        float(row["ytd_quarterly_burn_usd"]),
        row["ytd_burn_days"],
    ) == ("CNY", 300_000_000, 60_000_000, 272)


def test_ratify_revenue_mix_preserves_the_basis_source(client, db, security_id):
    """`source` is the candidate's BASIS (10-k-segment), NOT flattened to 'ratified' — the DD-rail basis
    provenance (the chip) stays honest."""
    tid = _thesis_with(db, security_id)
    client.post(
        "/workbench/facts",
        json={
            "fact_type": "revenue_mix",
            "security_id": str(security_id),
            "source": "10-k-segment",
            "source_ref": "https://www.sec.gov/10k.htm",
            "event_date": "2025-12-31",
            "segment_label": "nuclear",
            "mix_pct": 100,
        },
    )
    # the LIVE view: the ratification is recorded NOW, so only asof = today can honestly see it (#1)
    m = client.get(
        f"/workbench/theses/{tid}/scored", params={"asof": market_today().isoformat()}
    ).json()["members"][0]
    assert m["purity"]["pips"] == 4  # 100% -> 4 pips
    assert m["purity"]["provenance"][0]["source"] == "10-k-segment"  # the basis, preserved


# --- invariant #1 on the SERVE path: a scored scrub-back reads the facts as PUBLIC then ---
#
# This route builds the SAME PointInTimeData the call does and threads the SAME history clock (the PUBLIC
# clock for a past asof — operator decision 2026-10-21). A Workbench-RATIFIED fact (purity, runway, shares)
# is an operator decision whose row carries no filing date — its ``valid_from`` is the filing PERIOD / cover
# date, earlier than the filing was public — so its public instant is its ratification (``db.public_clock``):
# a fact ratified after the as-of never scores a past view.


def test_scored_scrub_back_hides_facts_ratified_after_the_asof(client, db, security_id):
    """Both scoring facts dated 2025-12-31 / 2026-03-31 but RATIFIED at the 2026-09-01 thaw. On the public
    clock a ratified fact counts from its ratification (an operator decision counts from when it was made;
    its period date is not a publication date), so a 2026-06-02 read sees NEITHER — purity and runway are the
    honest "—" (None) — while the LIVE read holds them. (The positive control is
    ``test_scored_endpoint_serves_meters_on_real_data``, the same facts ratified before the as-of.)
    """
    tid = _scored_thesis(db, security_id, recorded_at=_THAW)
    past = client.get(f"/workbench/theses/{tid}/scored", params={"asof": "2026-06-02"}).json()
    (m,) = past["members"]
    assert m["ticker"] == "DEVCO"  # the row stays (#9); only its facts aren't on file yet
    assert m["purity"]["pips"] is None and m["runway"]["pips"] is None
    live = client.get(
        f"/workbench/theses/{tid}/scored", params={"asof": market_today().isoformat()}
    ).json()
    (lm,) = live["members"]
    assert lm["purity"]["pips"] == 4 and lm["runway"]["pips"] == 4


def test_scored_threads_the_public_clock_for_a_past_view_and_the_live_read_for_today(
    client, db, security_id, monkeypatch
):
    """The per-site TEMPLATE (a future serve site that forgets the clock fails a copy of this): the scored
    PIT is built with ``known_at = known_at_for_asof(asof)`` on the PUBLIC clock for a past asof and
    ``(None, "record")`` for a live one (the unchanged live read; None, not a host-clock now — the
    one-clock rule in ``decisions_repo``). The same seam the call and the display view thread."""
    tid = _scored_thesis(db, security_id)
    seen: list[tuple[datetime | None, str]] = []

    class SpyPIT(PointInTimeData):
        def __init__(self, conn, **kw):
            seen.append((kw.get("known_at"), kw.get("clock", "record")))
            super().__init__(conn, **kw)

    monkeypatch.setattr(workbench_router, "PointInTimeData", SpyPIT)
    r = client.get(f"/workbench/theses/{tid}/scored", params={"asof": "2026-06-02"})
    assert r.status_code == 200
    r = client.get(f"/workbench/theses/{tid}/scored", params={"asof": market_today().isoformat()})
    assert r.status_code == 200
    assert seen == [(known_at_for_asof(date(2026, 6, 2)), "public"), (None, "record")]
    assert seen[0][0] == datetime(
        2026, 6, 3, 9, 59, 59, 999999, tzinfo=timezone.utc
    )  # 06-03 05:59 EDT: Tuesday's night ends at EDGAR's next open (F6)


def test_ratify_stamps_vouched_confirmed_overridden_or_null(client, db, security_id):
    """`vouched` is confirm/override PROVENANCE (SURFACE 1a): the estimate the operator was shown, compared to
    the ratified value -> 'confirmed' (as-is), 'overridden' (changed), or NULL (no estimate shown). Never a
    scoring input — just recorded on the row for the drift-cron + the agree/disagree signal."""

    def _ratify(source_ref, mix_pct, estimate):
        body = {
            "fact_type": "revenue_mix",
            "security_id": str(security_id),
            "source": "10-k-segment",
            "source_ref": source_ref,
            "event_date": "2025-12-31",
            "segment_label": "nuclear",
            "mix_pct": mix_pct,
        }
        if estimate is not None:
            body["estimate"] = estimate
        assert client.post("/workbench/facts", json=body).status_code == 200

    _ratify("ref-confirm", 20, 20)  # accepted the estimate as-is
    _ratify("ref-override", 25, 20)  # operator changed the estimate 20 -> 25
    _ratify("ref-manual", 30, None)  # no estimate shown (manual/legacy)
    with db.cursor() as cur:
        cur.execute(
            "SELECT source_ref, vouched FROM fact_revenue_mix WHERE security_id=%s", (security_id,)
        )
        got = {r["source_ref"]: r["vouched"] for r in cur.fetchall()}
    assert got == {
        "ref-confirm": "confirmed",
        "ref-override": "overridden",
        "ref-manual": None,
    }


def test_ratify_shares_persists_ads_ratio_metadata(client, db, security_id):
    """The ADS-ratio derivation metadata (spec §10) rides the shares ratify into the fact row —
    carried from the candidate like `source`, never retyped — while a plain 10-Q-shaped ratify leaves
    both NULL (the not-applicable → 1:1 encoding every legacy row already has)."""
    body = {
        "fact_type": "shares_outstanding",
        "note": "10-Q cover states the value; second source agrees",
        "security_id": str(security_id),
        "source": "annual-cover",
        "source_ref": "https://www.sec.gov/tsm-20f.htm",
        "event_date": "2025-12-31",
        "shares": 25_932_524_521,
        "ads_ratio": 5,
        "ads_ratio_status": "known",
    }
    assert client.post("/workbench/facts", json=body).status_code == 200
    with db.cursor() as cur:
        cur.execute(
            "SELECT ads_ratio, ads_ratio_status FROM fact_shares_outstanding WHERE security_id=%s",
            (security_id,),
        )
        row = cur.fetchone()
    assert row["ads_ratio"] == 5 and row["ads_ratio_status"] == "known"


def test_ratify_shares_with_no_basis_before_a_split_not_yet_in_force_is_422(
    client, db, security_id
):
    """The ratify path writes through the steward's writer: a count with no share basis while an announced split
    is not yet in force is refused (stored, the split would be put on it once in force, and a post-split count would
    read as pre-split). With the basis set to the count's own date (pre-split) it is written."""
    from datetime import timedelta

    from repositories import split_repo

    ahead = market_today() + timedelta(days=10)
    split_repo.append_version(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        security_id=security_id,
        key_date=ahead,
        values={
            "effective_date": ahead,
            "ratio_from": 10,
            "ratio_to": 1,
            "status": "announced",
            "value_source": "sec",
            "valid_from": ahead,
        },
        action=split_repo.ACTION_DETECT,
        author=split_repo.AUTHOR_DETECT,
    )
    db.commit()
    body = {
        "fact_type": "shares_outstanding",
        "note": "10-Q cover states the value; second source agrees",
        "security_id": str(security_id),
        "source": "annual-cover",
        "source_ref": "https://www.sec.gov/Archives/edgar/data/7/0002-20f.htm",
        "event_date": "2026-06-30",
        "shares": 30_000_000,
    }
    r = client.post("/workbench/facts", json=body)
    assert r.status_code == 422, r.text
    assert ahead.isoformat() in r.text
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM fact_shares_outstanding WHERE security_id=%s", (security_id,)
        )
        assert cur.fetchone()["n"] == 0
    db.rollback()
    ok = client.post("/workbench/facts", json={**body, "count_basis_date": "2026-06-30"})
    assert ok.status_code == 200, ok.text


def test_ratify_rejects_security_not_in_tenant(client):
    """Write-side tenant discipline: a security_id not in THIS tenant's master fails closed (no junk fact)."""
    r = client.post(
        "/workbench/facts",
        json={
            "fact_type": "shares_outstanding",
            "note": "10-Q cover states the value; second source agrees",
            "security_id": str(uuid.uuid4()),
            "source": "10-q-cover",
            "source_ref": "https://www.sec.gov/x.htm",
            "event_date": "2026-03-31",
            "shares": 1_000_000,
        },
    )
    assert r.status_code == 404


def test_ratify_missing_field_is_422(client, security_id):
    """The discriminated union validates per-type required fields — cash_burn without quarterly_burn_usd."""
    r = client.post(
        "/workbench/facts",
        json={
            "fact_type": "cash_burn",
            "note": "10-Q cover states the value; second source agrees",
            "security_id": str(security_id),
            "source": "10-q",
            "source_ref": "https://www.sec.gov/x.htm",
            "event_date": "2026-03-31",
            "cash_usd": 1_000_000,
        },
    )
    assert r.status_code == 422


# --- M4b: the FLAG-explanation drafter (the LLM seam) — a display aid that never becomes a fact ---


class _FakeLLM:
    """A stand-in for the live ``LLMClient`` (no network, no key) — returns/raises what the test wants. Supports
    the forced-tool ``draft_structured`` (flag + decompose) AND the auto-tool ``research`` (Slice 1), and
    records each call so a test can assert the research→decompose wiring."""

    def __init__(
        self,
        *,
        returns=None,
        raises: Exception | None = None,
        research_returns=None,
        research_raises: Exception | None = None,
        narrate_returns=None,
    ) -> None:
        self._returns = returns
        self._raises = raises
        self._research_returns = research_returns
        self._research_raises = research_raises
        self._narrate_returns = (
            narrate_returns  # returned when the NARRATE tool is used (else _returns)
        )
        self.calls: list[dict] = []
        self.research_calls: list[dict] = []

    def draft_structured(self, *, system, user, tool):
        self.calls.append({"system": system, "user": user, "tool": tool})
        if self._raises is not None:
            raise self._raises
        # the same decompose client serves BOTH the organizer (draft_value_chain) and the prose-fill
        # (narrate_placements); switch on the tool so a test can drive each independently.
        if tool.name == "narrate_placements" and self._narrate_returns is not None:
            return self._narrate_returns
        return self._returns

    def research(self, *, system, user, max_searches):
        self.research_calls.append({"system": system, "user": user, "max_searches": max_searches})
        if self._research_raises is not None:
            raise self._research_raises
        return self._research_returns


def _flag_candidate() -> dict:
    """A FLAG cash_burn candidate as the FE sends it back (the ExtractedFact it got from extract)."""
    return {
        "fact_type": "cash_burn",
        "note": "10-Q cover states the value; second source agrees",
        "tier": "flag",
        "source": "10-q-cashflow",
        "source_ref": "https://sec.gov/smr-10q#p1",
        "event_date": "2026-03-31",
        "cash_usd": 890_000_000,
        "quarterly_burn_usd": 314_678_000,
        "flags": ["possible-one-time"],
        "located_passages": [
            {
                "kind": "cash-flow-line",
                "source_ref": "https://sec.gov/smr-10q#p1",
                "anchor": "264,195",
                "excerpt": "Partnership milestone payment of 264,195 in operating cash use.",
            }
        ],
    }


def test_explain_endpoint_drafts_for_a_flag_candidate(client):
    from app.deps import get_llm_client

    fake = _FakeLLM(
        returns={
            "explanation": "The cash use includes a one-time ~$264M milestone; recurring is lower.",
            "grounded": True,
        }
    )
    app.dependency_overrides[get_llm_client] = lambda: fake
    r = client.post("/workbench/facts/explain", json=_flag_candidate())
    assert r.status_code == 200
    body = r.json()
    assert body["grounded"] is True and "milestone" in body["explanation"]


def test_explain_endpoint_is_fail_open_never_5xx(client, monkeypatch):
    """No fake, no key: the REAL client's offline gate (LLMUnavailable) is caught -> 200 + grounded:false.
    Fail-open by contract — the facts panel works exactly as today."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = client.post("/workbench/facts/explain", json=_flag_candidate())
    assert r.status_code == 200  # NOT a 502/500
    assert r.json() == {"explanation": "", "grounded": False}


def test_explaining_writes_no_fact(client, db):
    """THE BOUND: a grounded explanation that even names a figure creates ZERO scoring facts — the explain
    endpoint takes no DB connection and rides a separate rail (the ratified number can only come from the
    operator's /facts field). The candidate payload carries no security_id at all."""
    from app.deps import get_llm_client

    fake = _FakeLLM(
        returns={
            "explanation": "Strip the 264,195 milestone and recurring is lower.",
            "grounded": True,
        }
    )
    app.dependency_overrides[get_llm_client] = lambda: fake
    assert client.post("/workbench/facts/explain", json=_flag_candidate()).status_code == 200
    with db.cursor() as cur:
        for table in ("fact_cash_burn", "fact_shares_outstanding", "fact_revenue_mix"):
            cur.execute(
                f"SELECT count(*) AS n FROM {table}"
            )  # noqa: S608 — fixed literal table names
            assert cur.fetchone()["n"] == 0  # explaining persisted nothing


def test_explanation_has_no_path_into_a_ratified_fact():
    """The structural half of the bound: no ratify variant has a field an explanation could ride in on
    (no 'explanation'/'grounded'/'draft'). Pure schema guard — a regression here would re-open the rail.
    """
    from app.schemas_api import RatifyCashBurn, RatifyRevenueMix, RatifyShares

    forbidden = {"explanation", "grounded", "draft", "drafted"}
    for model in (RatifyRevenueMix, RatifyShares, RatifyCashBurn):
        assert forbidden.isdisjoint(model.model_fields)


# --- the change stamp: the ratified facts and the re-tag reach the dashboards' cache ---------------------------


def _stamp(db, sid):
    from db.change_stamp import stamp_map

    got = stamp_map(db).get(sid)
    db.rollback()
    return got


def test_ratify_and_the_retag_each_move_the_companys_change_stamp(client, db):
    """``POST /workbench/facts`` and the master's business-type re-tag write a company's stored data outside the
    company write lock, so each moves its change stamp, committed with the write (``db.change_stamp``: the
    dashboards' cache drops that company's pieces). (The machine writer's own stamp is tested in
    ``tests/platform_values``.)
    """
    sid = _insert_security(db, "NNE", name="Nano Nuclear Energy", cik="0001923891")
    assert _stamp(db, sid) is None
    seen: list = []
    r = client.post(
        "/workbench/facts",
        json={
            "fact_type": "cash_burn",
            "note": "10-Q cover states the value; second source agrees",
            "security_id": str(sid),
            "source": "10-q",
            "source_ref": "https://www.sec.gov/nne-10q.htm",
            "event_date": "2026-03-31",
            "cash_usd": 1_000_000_000,
            "quarterly_burn_usd": 50_000_000,
        },
    )
    assert r.status_code == 200
    seen.append(_stamp(db, sid))
    assert master.set_business_type(db, sid, "biotech_pharma", basis="operator:retag")
    db.commit()
    seen.append(_stamp(db, sid))
    assert None not in seen and seen == sorted(set(seen))  # each write drew a new, later seq


# --- "runway does not apply" (V2 C1) ------------------------------------------------------------------------------


def _set_sector(db, security_id, sector) -> None:
    with db.cursor() as cur:
        cur.execute("UPDATE security_master SET sector=%s WHERE id=%s", (sector, security_id))
    db.commit()


def test_scored_runway_does_not_apply_to_an_investment_adviser(client, db, security_id):
    """An "Investment Advice" company: no runway pips or months, the not-applicable provenance with the sentence,
    its cash and burn still on the figure; the fit carries no funding risk."""
    from platform_values import words

    _set_sector(db, security_id, "Investment Advice")
    tid = _scored_thesis(db, security_id)
    m = client.get(f"/workbench/theses/{tid}/scored", params={"asof": "2026-06-02"}).json()[
        "members"
    ][0]
    assert m["runway"]["pips"] is None and m["runway"]["value"] is None
    fact, na = m["runway"]["provenance"]
    assert (
        fact["detail"]["cash_usd"] == 500_000_000
        and fact["detail"]["quarterly_burn_usd"] == 25_000_000
    )
    assert (na["ref"], na["detail"]["note"]) == (
        "runway:not-applicable",
        words.RUNWAY_NOT_APPLICABLE,
    )
    assert m["fit"] == "pure-play"


def test_scored_runway_is_unchanged_for_a_crypto_miner(client, db, security_id):
    _set_sector(db, security_id, "Finance Services")
    tid = _scored_thesis(db, security_id)
    m = client.get(f"/workbench/theses/{tid}/scored", params={"asof": "2026-06-02"}).json()[
        "members"
    ][0]
    assert m["runway"]["pips"] == 4 and m["runway"]["value"] == 60.0
    assert [p["ref"] for p in m["runway"]["provenance"]] == ["10-Q"]

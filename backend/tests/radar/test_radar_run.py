"""The radar watcher end-to-end over a FIXTURE cache (allow_live=False — the suite never touches
the network): daily-index scan → lazy accretion (an unknown 425-filer classified from its own
submissions SIC, its master row durably enriched) → event persistence → term matching. The
idempotency assertions COUNT THE TABLES (convention: the as-of read dedups, so only a count can
catch a silent re-append)."""

from __future__ import annotations

import json
import uuid
from datetime import date

import pytest

from db.session import DEFAULT_TENANT_ID
from domain.enums import TermTier
from domain.scopes import WORKSPACE_ANY
from domain.thesis import TermSetEntry, Thesis
from ingest import CacheMiss
from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from radar import repo
from radar.spac import run_spac_radar
from radar.state import StateEvent, deal_state
from repositories import thesis_repo
from tests.workspaces import new_workspace

D = date(2026, 8, 3)

INDEX = """CIK|Company Name|Form Type|Date Filed|Filename
--------------------------------------------------------------------------------
1111|KNOWN SHELL CORP|8-K|2026-08-03|edgar/data/1111/0001111111-26-000001.txt
2222|New Shell Acquisition Corp|425|2026-08-03|edgar/data/2222/0002222222-26-000002.txt
3333|Ordinary Pharma Inc|425|2026-08-03|edgar/data/3333/0003333333-26-000003.txt
4444|Noise Filer Inc|10-K|2026-08-03|edgar/data/4444/0004444444-26-000004.txt
"""


def _submissions(cik: str, sic_desc: str, accessions=(), items=(), forms=()) -> dict:
    return {
        "cik": cik,
        "sicDescription": sic_desc,
        "tickers": [],
        "exchanges": [],
        "filings": {
            "recent": {
                "accessionNumber": list(accessions),
                "items": list(items),
                "form": list(forms),
                "primaryDocument": ["x.htm"] * len(list(accessions)),
                "filingDate": ["2026-08-03"] * len(list(accessions)),
                "reportDate": [""] * len(list(accessions)),
            }
        },
    }


@pytest.fixture
def cache(tmp_path):
    """A pre-seeded EDGAR cache dir — exactly the keys the watcher reads."""
    (tmp_path / "daily-index").mkdir()
    (tmp_path / "daily-index" / "master.20260803.idx").write_text(INDEX, encoding="utf-8")
    subs = tmp_path / "submissions"
    subs.mkdir()
    (subs / "CIK0000001111.json").write_text(
        json.dumps(
            _submissions(
                "1111",
                "Blank Checks",
                accessions=["0001111111-26-000001"],
                items=["1.01,9.01"],
                forms=["8-K"],
            )
        ),
        encoding="utf-8",
    )
    (subs / "CIK0000002222.json").write_text(
        json.dumps(_submissions("2222", "Blank Checks")), encoding="utf-8"
    )
    (subs / "CIK0000003333.json").write_text(
        json.dumps(_submissions("3333", "Pharmaceutical Preparations")), encoding="utf-8"
    )
    for accession, text in (
        ("0001111111-26-000001", "<html>completion-of-nothing boilerplate</html>"),
        ("0002222222-26-000002", "<html>A Psilocybin therapeutics business combination.</html>"),
    ):
        d = tmp_path / "forms" / accession
        d.mkdir(parents=True)
        (d / "full.txt").write_text(text, encoding="utf-8")
    return tmp_path


def _seed_master(db, cik10: str, ticker: str, sector: str | None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, sector, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik10, sector, date(2026, 1, 1)),
        )
    db.commit()
    return sid


def _seed_thesis(db) -> Thesis:
    t = Thesis(
        id=uuid.uuid4(),
        name="Rainbow",
        narrative="psychedelics",
        tenant_id=DEFAULT_TENANT_ID,
    )
    thesis_repo.upsert(db, t)
    thesis_repo.set_term_set(
        db,
        t.id,
        [
            TermSetEntry(term="psilocybin", tier=TermTier.SIGNAL),
            TermSetEntry(term="uranium enrichment", tier=TermTier.BROAD),
        ],
    )
    db.commit()
    return t


def _count(db, table: str) -> int:
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {table}")  # noqa: S608 — test-only, fixed names
        return cur.fetchone()["n"]


def test_radar_run_accretes_persists_matches_and_is_idempotent(db, cache):
    _seed_master(db, "0000001111", "KNWN", "Blank Checks")  # known shell (source (i))
    news_sid = _seed_master(db, "0000002222", "NEWS", None)  # unknown until the 425 (source (ii))
    thesis = _seed_thesis(db)
    client = EdgarClient(cache_dir=cache, allow_live=False)

    r = run_spac_radar(db, until=D, days=1, edgar_client=client, workspace=WORKSPACE_ANY)

    # accretion: the unknown 425-filer classified from its own SIC; the pharma 425-filer was not
    assert r.shells_admitted == ["0000002222"]
    with db.cursor() as cur:
        cur.execute("SELECT sector FROM security_master WHERE id = %s", (news_sid,))
        assert cur.fetchone()["sector"] == "Blank Checks"  # durably enriched — next run source (i)

    # events: the known shell's 8-K (items resolved) + the admitted shell's 425; nothing else
    assert r.events_appended == 2 and r.events_unchanged == 0
    assert _count(db, "fact_spac_event") == 2
    with db.cursor() as cur:
        cur.execute("SELECT form, items, security_id FROM fact_spac_event ORDER BY form")
        rows = cur.fetchall()
    assert rows[0]["form"] == "425" and rows[0]["security_id"] == news_sid
    assert rows[1]["form"] == "8-K" and rows[1]["items"] == ["1.01", "9.01"]

    # matching: both events are DA-class (425; 8-K with 1.01) — only the 425's doc carries the term
    assert r.docs_matched == 2
    assert r.matches_appended == 1
    assert _count(db, "fact_spac_match") == 1
    with db.cursor() as cur:
        cur.execute("SELECT thesis_id, matched_signal, matched_broad FROM fact_spac_match")
        m = cur.fetchone()
    assert m["thesis_id"] == thesis.id
    assert m["matched_signal"] == ["psilocybin"] and m["matched_broad"] == []

    # IDEMPOTENCY — the re-scan appends nothing; the TABLES do not grow (count, not the read)
    r2 = run_spac_radar(db, until=D, days=1, edgar_client=client, workspace=WORKSPACE_ANY)
    assert r2.events_appended == 0 and r2.events_unchanged == 2
    assert r2.matches_appended == 0 and r2.matches_unchanged == 1
    assert r2.shells_admitted == []  # now known via the enriched master row, not re-admitted
    assert _count(db, "fact_spac_event") == 2
    assert _count(db, "fact_spac_match") == 1

    assert r.errors == [] and r2.errors == []


def test_uncached_day_skips_quietly_no_live(db, cache):
    client = EdgarClient(cache_dir=cache, allow_live=False)
    r = run_spac_radar(
        db, until=date(2026, 8, 4), days=1, edgar_client=client, workspace=WORKSPACE_ANY
    )
    assert r.dates_scanned == [] and r.events_appended == 0
    assert any("not cached" in s for s in r.dates_skipped)
    assert r.errors == []


def test_no_index_day_classifier_takes_403_and_404():
    """MEASURED live 2026-08-05: EDGAR's edge serves 403 (not 404) for an absent weekend/holiday
    master.idx — both must classify as the quiet no-index skip, never a logged error."""
    from radar.spac import _is_no_index_day

    class _Resp:
        def __init__(self, code):
            self.status_code = code

    class _HttpErr(Exception):
        def __init__(self, code):
            self.response = _Resp(code)

    assert _is_no_index_day(_HttpErr(403))
    assert _is_no_index_day(_HttpErr(404))
    assert not _is_no_index_day(_HttpErr(500))
    assert not _is_no_index_day(RuntimeError("boom"))


# --- G1: the nightly radar leg builds its EDGAR client with the RECURRING TTL ------------------------


class _RecordingEdgar:
    """Constructor-compatible fake that RECORDS its kwargs; every fetch misses, so the radar skips the
    days quietly (its documented cache-miss path) and the run completes without network."""

    seen: list[dict] = []

    def __init__(self, **kw) -> None:
        self.live_fetches = 0
        _RecordingEdgar.seen.append(kw)

    def get_text(self, url, cache_key):
        raise CacheMiss(cache_key)

    def get_json(self, url, cache_key):
        raise CacheMiss(cache_key)


def test_radar_builds_its_edgar_client_with_the_RECURRING_TTL(db, monkeypatch):
    """G1 — no exceptions on the nightly path. BOTH keys this leg reads are mutable: TODAY's
    daily-index master file GROWS through the day as filings are accepted (a daytime scan cached an
    incomplete index that the 22:30 pass then served — the radar silently missed that evening's deal
    announcements), and submissions/CIK<10>.json is the same mutable index the call path enumerates from.
    Asserted against the CONSTANT (five minutes, not zero — measured in tests/ingest/test_edgar_client.py);
    this leg also memoizes submissions per CIK in-memory, so it never re-reads a key within a pass anyway.
    Only the INJECTED-client path (the tests above) keeps its own dial."""
    _RecordingEdgar.seen = []
    monkeypatch.setattr("radar.spac.EdgarClient", _RecordingEdgar)

    run_spac_radar(db, until=D, days=1, allow_live=True, workspace=WORKSPACE_ANY)

    assert len(_RecordingEdgar.seen) == 1
    assert _RecordingEdgar.seen[0]["cache_ttl_s"] == RECURRING_CACHE_TTL_S
    assert _RecordingEdgar.seen[0]["allow_live"] is True  # the other kwargs are unchanged


# --- the ANNOUNCED-only status page: a → announced transition on a thesis-matched shell (#7, #3) ------


class _CaptureNotifier:
    """A complete Notifier double that records each surface separately. The radar leg calls only
    notify_spac_status; implementing all three keeps this a faithful structural Protocol stand-in.
    """

    def __init__(self) -> None:
        self.spac_status: list = []
        self.transitions: list = []
        self.health: list = []

    def notify(self, event) -> None:  # pragma: no cover — the radar leg never calls this
        self.transitions.append(event)

    def notify_health(self, event) -> None:  # pragma: no cover — nor this
        self.health.append(event)

    def notify_spac_status(self, event) -> None:
        self.spac_status.append(event)


def _cache_for(tmp_path, *, index_rows, subs, forms):
    """Build a minimal EDGAR fixture cache for one 2026-08-03 index: ``index_rows`` = list of
    (cik, name, form, accession); ``subs`` = {cik10: submissions dict}; ``forms`` = {accession: text}.
    Mirrors the ``cache`` fixture's on-disk shape for tests needing their own filing set."""
    header = "CIK|Company Name|Form Type|Date Filed|Filename\n" + "-" * 80 + "\n"
    body = "".join(
        f"{cik}|{name}|{form}|2026-08-03|edgar/data/{cik}/{acc}.txt\n"
        for cik, name, form, acc in index_rows
    )
    (tmp_path / "daily-index").mkdir()
    (tmp_path / "daily-index" / "master.20260803.idx").write_text(header + body, encoding="utf-8")
    sdir = tmp_path / "submissions"
    sdir.mkdir()
    for cik10, payload in subs.items():
        (sdir / f"CIK{cik10}.json").write_text(json.dumps(payload), encoding="utf-8")
    for acc, text in forms.items():
        d = tmp_path / "forms" / acc
        d.mkdir(parents=True)
        (d / "full.txt").write_text(text, encoding="utf-8")
    return tmp_path


def _state_events(db, cik10: str) -> list[StateEvent]:
    """The CIK's full recorded event history, as the state walk reads it (for asserting deal_state)."""
    return [
        StateEvent(
            filed=r["filed"],
            form=r["form"],
            items=tuple(r["items"]) if r["items"] else None,
            accession=r["accession"],
        )
        for r in repo.events_for_ciks(db, [cik10])
    ]


def test_announced_transition_on_a_matched_company_pages_once(db, cache):
    """The headline: a shell whose DA moved it searching → announced AND whose DA doc hit a thesis's
    term set fires exactly ONE page (per matched thesis). A shell that ALSO went → announced but matched
    nothing does NOT page — loudness marks the exception (#7)."""
    _seed_master(
        db, "0000001111", "KNWN", "Blank Checks"
    )  # 8-K item 1.01 → announced, but no term hit
    _seed_master(
        db, "0000002222", "NEWS", None
    )  # the 425 → announced AND its doc hits "psilocybin"
    thesis = _seed_thesis(db)
    client = EdgarClient(cache_dir=cache, allow_live=False)
    notifier = _CaptureNotifier()

    r = run_spac_radar(
        db, until=D, days=1, edgar_client=client, notifier=notifier, workspace=WORKSPACE_ANY
    )

    assert r.status_notifications == 1 and len(notifier.spac_status) == 1
    evt = notifier.spac_status[0]
    assert evt.cik == "0000002222" and evt.ticker == "NEWS"  # 1111 (unmatched) did NOT page
    (m,) = evt.matches
    assert m.thesis_id == thesis.id and m.thesis_name == "Rainbow"
    assert m.signal_terms == ("psilocybin",) and m.broad_terms == ()
    assert evt.accession == m.accession == "0002222222-26-000002"
    assert "announced" in evt.label and "Rainbow" in evt.label


def test_a_second_run_over_the_same_transition_is_silent(db, cache):
    """Idempotency: the baseline is the PRIOR RECORDED state, not a fresh re-compare. A re-scan finds
    the events already stored, so prior == announced == new → no transition → no page (COUNT the pages).
    """
    _seed_master(db, "0000001111", "KNWN", "Blank Checks")
    _seed_master(db, "0000002222", "NEWS", None)
    _seed_thesis(db)
    client = EdgarClient(cache_dir=cache, allow_live=False)

    first = _CaptureNotifier()
    run_spac_radar(
        db, until=D, days=1, edgar_client=client, notifier=first, workspace=WORKSPACE_ANY
    )
    assert len(first.spac_status) == 1  # the → announced transition paged once

    second = _CaptureNotifier()
    r2 = run_spac_radar(
        db, until=D, days=1, edgar_client=client, notifier=second, workspace=WORKSPACE_ANY
    )
    assert second.spac_status == [] and r2.status_notifications == 0  # silent on the re-scan


def test_the_announced_page_goes_to_each_workspace_with_only_its_own_cards(db, cache):
    """Three workspaces, one card each: the DA filing matches the first two cards and not the third. The page
    is ONE per (announcement, workspace), through that workspace's own notifier, naming only its own card.
    """
    _seed_master(db, "0000001111", "KNWN", "Blank Checks")
    _seed_master(db, "0000002222", "NEWS", None)
    ws = {k: new_workspace(db, f"ws {k}") for k in "abc"}
    cards: dict[str, Thesis] = {}
    for k, term in (("a", "psilocybin"), ("b", "psilocybin"), ("c", "quantum computing")):
        t = Thesis(id=uuid.uuid4(), name=f"Card {k}", narrative="n", tenant_id=ws[k])
        thesis_repo.upsert(db, t)
        thesis_repo.set_term_set(db, t.id, [TermSetEntry(term=term, tier=TermTier.SIGNAL)])
        cards[k] = t
    db.commit()
    fakes = {w: _CaptureNotifier() for w in ws.values()}
    client = EdgarClient(cache_dir=cache, allow_live=False)

    r = run_spac_radar(
        db,
        until=D,
        days=1,
        edgar_client=client,
        notifier_for=lambda w: fakes[w],
        workspace=WORKSPACE_ANY,
    )

    assert r.errors == []
    assert r.status_notifications == 2
    for k in "ab":
        (evt,) = fakes[ws[k]].spac_status
        assert evt.cik == "0000002222"
        assert [m.thesis_id for m in evt.matches] == [cards[k].id]
        assert evt.thesis_names == (f"Card {k}",)
    assert fakes[ws["c"]].spac_status == []
    # the match rows landed under each matching card's OWN workspace (and none for the third)
    with db.cursor() as cur:
        cur.execute("SELECT thesis_id, tenant_id FROM fact_spac_match")
        landed = {row["thesis_id"]: row["tenant_id"] for row in cur.fetchall()}
    assert landed == {cards["a"].id: ws["a"], cards["b"].id: ws["b"]}


def test_an_unchanged_status_pages_nothing(db, tmp_path):
    """A known shell files a DEF 14A (an extension proxy) — a WATCHED form, so it records an event, but
    it is neither an announce form nor an 8-K, so the deal stays `searching`: no → announced, no page.
    """
    _seed_master(db, "0000006666", "EXTN", "Blank Checks")
    _seed_thesis(db)
    cache = _cache_for(
        tmp_path,
        index_rows=[("6666", "Extending Corp", "DEF 14A", "0006666666-26-000001")],
        subs={"0000006666": _submissions("6666", "Blank Checks")},
        forms={},  # DEF 14A is not a DA-match form — never fetched for matching
    )
    client = EdgarClient(cache_dir=cache, allow_live=False)
    notifier = _CaptureNotifier()

    r = run_spac_radar(
        db, until=D, days=1, edgar_client=client, notifier=notifier, workspace=WORKSPACE_ANY
    )

    assert r.events_appended == 1  # the proxy WAS recorded (a watched event) …
    assert deal_state(_state_events(db, "0000006666")) == "searching"  # … but the deal did not move
    assert notifier.spac_status == [] and r.status_notifications == 0


def test_announced_on_a_non_matched_universe_pages_nothing(db, cache):
    """→ announced on a shell whose DA matches NO thesis pages nothing (matched-only, #7). Both fixture
    shells transition, but the only thesis's terms hit neither DA doc, so there is no page."""
    _seed_master(db, "0000001111", "KNWN", "Blank Checks")
    _seed_master(db, "0000002222", "NEWS", None)
    t = Thesis(id=uuid.uuid4(), name="Elsewhere", narrative="x", tenant_id=DEFAULT_TENANT_ID)
    thesis_repo.upsert(db, t)
    thesis_repo.set_term_set(
        db, t.id, [TermSetEntry(term="quantum computing", tier=TermTier.SIGNAL)]
    )
    db.commit()
    client = EdgarClient(cache_dir=cache, allow_live=False)
    notifier = _CaptureNotifier()

    r = run_spac_radar(
        db, until=D, days=1, edgar_client=client, notifier=notifier, workspace=WORKSPACE_ANY
    )

    assert r.matches_appended == 0  # nothing matched the thesis …
    assert notifier.spac_status == [] and r.status_notifications == 0  # … so nothing paged


@pytest.mark.parametrize("item,expected", [("1.02", "terminated"), ("2.01", "completed")])
def test_terminated_and_completed_do_NOT_page_announced_only(db, tmp_path, item, expected):
    """ANNOUNCED-only: 5555 is ALREADY announced (a prior 425 in the log); this run's 8-K (item 1.02 /
    2.01) moves the deal announced → terminated / completed — a REAL transition, asserted non-vacuously —
    but it is NOT → announced, so nothing pages."""
    sid = _seed_master(db, "0000005555", "TERM", "Blank Checks")
    _seed_thesis(db)  # a live thesis exists to match against — yet the move still must not page
    with (
        db.cursor() as cur
    ):  # seed the prior announce so this run's baseline deal-state is `announced`
        cur.execute(
            "INSERT INTO fact_spac_event (tenant_id, cik, security_id, company_name, form, items, "
            "filed, accession, source_ref, valid_from) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                DEFAULT_TENANT_ID,
                "0000005555",
                sid,
                "Terminating Corp",
                "425",
                None,
                date(2026, 7, 1),
                "0005555555-26-000001",
                "http://x",
                date(2026, 7, 1),
            ),
        )
    db.commit()
    cache = _cache_for(
        tmp_path,
        index_rows=[("5555", "Terminating Corp", "8-K", "0005555555-26-000009")],
        subs={
            "0000005555": _submissions(
                "5555",
                "Blank Checks",
                accessions=["0005555555-26-000009"],
                items=[item],
                forms=["8-K"],
            )
        },
        forms={"0005555555-26-000009": "<html>Business combination update.</html>"},
    )
    client = EdgarClient(cache_dir=cache, allow_live=False)
    notifier = _CaptureNotifier()

    r = run_spac_radar(
        db, until=D, days=1, edgar_client=client, notifier=notifier, workspace=WORKSPACE_ANY
    )

    assert deal_state(_state_events(db, "0000005555")) == expected  # the move really happened …
    assert notifier.spac_status == [] and r.status_notifications == 0  # … just not one we page on


def test_non_blank_checks_acquisition_corp_merger_filings_are_caught_without_operating_noise(
    db, tmp_path
):
    """Radar V2: catch FGII-style SPACs carrying a non-Blank-Checks SIC when they file a merger/DA
    form (425 / S-4 / F-4 / DEFM14A / PREM14A), without grabbing normal operating companies or
    falsifying security_master.sector."""
    from radar.spac import is_spac_name

    for positive in (
        "FGII Acquisition Corp",
        "Apex Acquisition Holdings",
        "Alpha Acquisition Company",
        "Nova SPAC I",
    ):
        assert is_spac_name(positive), positive
    for negative in (
        "Ordinary Pharma Inc",
        "Acme Aerospace Corp",
        "SpaceX Holdings",
        "Global Tech",
    ):
        assert not is_spac_name(negative), negative

    fgii_sid = _seed_master(db, "0000007701", "FGII", "Services-Business Services")
    _seed_master(db, "0000007702", "OPER", "Pharmaceutical Preparations")
    _seed_master(db, "0000007703", "ACQ8", "Services-Business Services")
    _seed_master(db, "0000007704", "BLNK", "Blank Checks")
    _seed_thesis(db)

    cache = _cache_for(
        tmp_path,
        index_rows=[
            ("7701", "FGII Acquisition Corp", "F-4", "0007701000-26-000001"),
            ("7702", "Ordinary Pharma Inc", "F-4", "0007702000-26-000001"),
            ("7703", "Non-Blank Acquisition Holdings", "8-K", "0007703000-26-000001"),
            ("7704", "Classic Blank Shell", "425", "0007704000-26-000001"),
        ],
        subs={
            "0000007701": _submissions("7701", "Services-Business Services"),
            "0000007702": _submissions("7702", "Pharmaceutical Preparations"),
            "0000007703": _submissions("7703", "Services-Business Services"),
            "0000007704": _submissions("7704", "Blank Checks"),
        },
        forms={
            "0007701000-26-000001": "<html>Combination with a psilocybin therapeutics biotech.</html>",
            "0007704000-26-000001": "<html>Merger agreement for uranium enrichment plant.</html>",
        },
    )
    client = EdgarClient(cache_dir=cache, allow_live=False)
    r = run_spac_radar(db, until=D, days=1, edgar_client=client, workspace=WORKSPACE_ANY)

    assert r.errors == []
    with db.cursor() as cur:
        cur.execute("SELECT cik, form FROM fact_spac_event ORDER BY cik")
        evs = [(row["cik"], row["form"]) for row in cur.fetchall()]
        cur.execute("SELECT cik, matched_signal, matched_broad FROM fact_spac_match ORDER BY cik")
        matches = [
            (row["cik"], row["matched_signal"], row["matched_broad"]) for row in cur.fetchall()
        ]
        cur.execute("SELECT sector FROM security_master WHERE id = %s", (fgii_sid,))
        fgii_sector = cur.fetchone()["sector"]

    # Caught: non-Blank-Checks FGII Acquisition Corp (F-4) AND Blank Checks shell (425)
    # Ignored: Ordinary Pharma Inc (F-4) AND non-Blank-Checks Acquisition Holdings routine 8-K
    assert evs == [("0000007701", "F-4"), ("0000007704", "425")]
    assert matches == [
        ("0000007701", ["psilocybin"], []),
        ("0000007704", [], ["uranium enrichment"]),
    ]
    assert deal_state(_state_events(db, "0000007701")) == "announced"
    # Facts-only invariant: security_master.sector was NOT falsified
    assert fgii_sector == "Services-Business Services"


def test_failing_workspace_notifier_is_isolated_from_other_workspaces(db, cache):
    """A raising notifier on workspace A records a redacted error and still delivers workspace B's
    SPAC announcement page."""
    _seed_master(db, "0000001111", "KNWN", "Blank Checks")
    _seed_master(db, "0000002222", "NEWS", None)
    ws_a = new_workspace(db, "ws fail")
    ws_b = new_workspace(db, "ws ok")
    for ws_id, name in ((ws_a, "Test Card A"), (ws_b, "Test Card B")):
        t = Thesis(id=uuid.uuid4(), name=name, narrative="n", tenant_id=ws_id)
        thesis_repo.upsert(db, t)
        thesis_repo.set_term_set(db, t.id, [TermSetEntry(term="psilocybin", tier=TermTier.SIGNAL)])
    db.commit()

    class _FailingNotifier(_CaptureNotifier):
        def notify_spac_status(self, event) -> None:
            raise RuntimeError("POST https://hooks.slack.com/services/T000/B000/SECRETTOKEN failed")

    ok_notifier = _CaptureNotifier()
    notifiers = {ws_a: _FailingNotifier(), ws_b: ok_notifier}
    client = EdgarClient(cache_dir=cache, allow_live=False)

    r = run_spac_radar(
        db,
        until=D,
        days=1,
        edgar_client=client,
        notifier_for=lambda w: notifiers[w],
        workspace=WORKSPACE_ANY,
    )

    assert r.status_notifications == 1
    assert len(ok_notifier.spac_status) == 1
    assert ok_notifier.spac_status[0].cik == "0000002222"
    assert len(r.errors) == 1
    assert "SECRETTOKEN" not in r.errors[0]
    assert "[redacted webhook URL]" in r.errors[0]


def test_non_6770_spac_admitted_via_name_tracks_subsequent_8k_lifecycle(db, tmp_path):
    """A non-Blank-Checks SPAC admitted via name-matched 425/F-4 still captures its subsequent
    8-K Item 1.02 termination in a later run without mutating security_master.sector."""
    sid = _seed_master(db, "0000007755", "TEST1", "Services-Business Services")
    _seed_thesis(db)

    # Day 1: F-4 admitted via name_matched_da.
    run1_dir = tmp_path / "run1"
    run1_dir.mkdir()
    day1_cache = _cache_for(
        run1_dir,
        index_rows=[("7755", "TestCo Acquisition Corp", "F-4", "0007755000-26-000001")],
        subs={"0000007755": _submissions("7755", "Services-Business Services")},
        forms={"0007755000-26-000001": "<html>Psilocybin merger agreement.</html>"},
    )
    r1 = run_spac_radar(
        db,
        until=D,
        days=1,
        edgar_client=EdgarClient(cache_dir=day1_cache, allow_live=False),
        workspace=WORKSPACE_ANY,
    )
    assert r1.errors == []
    assert r1.shells_admitted == []
    assert deal_state(_state_events(db, "0000007755")) == "announced"

    # Day 2: 8-K Item 1.02 termination for the same non-6770 SPAC.
    d2 = date(2026, 8, 4)
    day2_dir = tmp_path / "run2"
    (day2_dir / "daily-index").mkdir(parents=True)
    header = "CIK|Company Name|Form Type|Date Filed|Filename\n" + "-" * 80 + "\n"
    (day2_dir / "daily-index" / "master.20260804.idx").write_text(
        header
        + "7755|TestCo Acquisition Corp|8-K|2026-08-04|edgar/data/7755/0007755000-26-000002.txt\n",
        encoding="utf-8",
    )
    sdir = day2_dir / "submissions"
    sdir.mkdir()
    (sdir / "CIK0000007755.json").write_text(
        json.dumps(
            _submissions(
                "7755",
                "Services-Business Services",
                accessions=["0007755000-26-000002"],
                items=["1.02"],
                forms=["8-K"],
            )
        ),
        encoding="utf-8",
    )
    r2 = run_spac_radar(
        db,
        until=d2,
        days=1,
        edgar_client=EdgarClient(cache_dir=day2_dir, allow_live=False),
        workspace=WORKSPACE_ANY,
    )
    assert r2.errors == []
    assert r2.events_appended == 1
    assert deal_state(_state_events(db, "0000007755")) == "terminated"
    # Sector stays untouched and known_shell_ciks is not inflated.
    assert "0000007755" not in repo.known_shell_ciks(db)
    with db.cursor() as cur:
        cur.execute("SELECT sector FROM security_master WHERE id = %s", (sid,))
        assert cur.fetchone()["sector"] == "Services-Business Services"


def test_a_spac_row_with_no_readable_date_is_on_the_result_only_for_a_form_the_radar_reads(
    db, cache
):
    """SYNTHETIC rows: a proxy (watched only for a tracked shell) from an untracked filer is no loss."""
    bad = (
        "2222|New Shell Acquisition Corp|425||edgar/data/2222/0002222222-26-000009.txt\n"
        "4444|Noise Filer Inc|10-K||edgar/data/4444/0004444444-26-000009.txt\n"
        "4444|Noise Filer Inc|DEFA14A||edgar/data/4444/0004444444-26-000010.txt\n"
    )
    (cache / "daily-index" / "master.20260803.idx").write_text(INDEX + bad, encoding="utf-8")
    client = EdgarClient(cache_dir=cache, allow_live=False)
    r = run_spac_radar(db, until=D, days=1, edgar_client=client, workspace=WORKSPACE_ANY)
    assert [(s.accession, s.cik) for s in r.skips] == [("0002222222-26-000009", "0000002222")]

"""The SPAC Radar API — the tape read (state derive + joins + match badges) and the reversible
attach/detach pair (#1: attach ⇄ detach round-trips; #10: the radar recommends, the operator's
click decides)."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from db.session import DEFAULT_TENANT_ID
from domain.scopes import WORKSPACE_ANY
from domain.thesis import ExcludedName, Thesis
from radar import repo
from repositories import candidate_repo, thesis_repo

# Option (b), INVARIANTS.md §13: "today" is the `pinned_today` fixture (tests/conftest.py), the PRODUCTION
# clock pinned for the test, so these test dates and the tape's request-time window
# (`market_today() - days`) agree by construction. Never an ambient date.today() (drifts on a runner whose
# zone leads market time; CI runs UTC), and never a module-level read at import (stale once a run
# crosses midnight ET).


def _master(db, cik10: str, ticker: str | None, sector: str | None) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, sector, valid_from) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik10, sector, date(2026, 1, 1)),
        )
    db.commit()
    return sid


def _thesis(db, name: str = "Rainbow") -> Thesis:
    t = Thesis(id=uuid.uuid4(), name=name, narrative="x", tenant_id=DEFAULT_TENANT_ID)
    thesis_repo.upsert(db, t)
    db.commit()
    return t


def _event(db, cik10, sid, form, filed, accession, items=None, name="Shell Co"):
    repo.record_event_if_changed(
        db,
        repo.SpacEvent(
            cik=cik10,
            company_name=name,
            form=form,
            filed=filed,
            accession=accession,
            source_ref=f"https://example.test/{accession}",
            items=items,
            security_id=sid,
        ),
    )
    db.commit()


def test_tape_states_joins_and_badges(client, db, pinned_today):
    dead_sid = _master(db, "0000001111", "DEAD", "Blank Checks")
    live_sid = _master(db, "0000002222", "LIVE", "Blank Checks")
    t = _thesis(db)
    # CIK 1111: announced then terminated (the Rev 2 pair — the dead deal must read terminated)
    _event(
        db, "0000001111", dead_sid, "8-K", pinned_today - timedelta(days=30), "acc-1101", ["1.01"]
    )
    _event(
        db, "0000001111", dead_sid, "8-K", pinned_today - timedelta(days=2), "acc-1102", ["1.02"]
    )
    # CIK 2222: a 425 → announced, with a stored thesis match
    _event(db, "0000002222", live_sid, "425", pinned_today - timedelta(days=1), "acc-2201")
    repo.record_match_if_changed(
        db,
        repo.SpacMatch(
            thesis_id=t.id,
            cik="0000002222",
            accession="acc-2201",
            matched_signal=["psilocybin"],
            matched_broad=["real-world assets"],
            truncated=False,
            source_ref="https://example.test/acc-2201.txt",
            filed=pinned_today - timedelta(days=1),
        ),
    )
    db.commit()

    body = client.get("/radar/spac").json()
    assert body["shells_known"] == 2
    by_acc = {e["accession"]: e for e in body["events"]}
    assert set(by_acc) == {"acc-1101", "acc-1102", "acc-2201"}
    # newest first
    assert body["events"][0]["accession"] == "acc-2201"
    # per-CIK state rides EVERY row of that CIK (derived over full history)
    assert by_acc["acc-1101"]["deal_state"] == "terminated"
    assert by_acc["acc-1102"]["deal_state"] == "terminated"
    assert by_acc["acc-2201"]["deal_state"] == "announced"
    # master join + the match badge
    assert by_acc["acc-2201"]["ticker"] == "LIVE"
    (m,) = by_acc["acc-2201"]["matches"]
    assert m["thesis_name"] == "Rainbow"
    assert m["signal_terms"] == ["psilocybin"] and m["broad_terms"] == ["real-world assets"]
    assert by_acc["acc-2201"]["in_basket_of"] == []  # not attached yet


def test_attach_is_operator_set_idempotent_and_reversible(client, db, pinned_today):
    sid = _master(db, "0000002222", "LIVE", "Blank Checks")
    t = _thesis(db)
    _event(db, "0000002222", sid, "425", pinned_today - timedelta(days=1), "acc-2201")
    repo.record_match_if_changed(
        db,
        repo.SpacMatch(
            thesis_id=t.id,
            cik="0000002222",
            accession="acc-2201",
            matched_signal=["psilocybin"],
            matched_broad=[],
            truncated=False,
            source_ref="u",
            filed=pinned_today - timedelta(days=1),
        ),
    )
    db.commit()
    payload = {"thesis_id": str(t.id), "cik": "0000002222"}

    r = client.post("/radar/spac/attach", json=payload).json()
    assert r["added"] is True and r["ticker"] == "LIVE"
    loaded = thesis_repo.get(db, t.id, workspace=WORKSPACE_ANY)
    (member,) = loaded.basket
    assert member.security_id == sid
    assert member.segment is None  # un-characterized all the way through the spine (item F)
    assert member.authored_by.value == "operator_set"  # the CLICK is the operator's decision (#10)
    assert member.surfaced_terms == ["psilocybin"]  # provenance frozen from the stored match
    # Build Studio's durable thesis_candidate row stays in sync with Radar attach
    cand = candidate_repo.get_candidate_by_security(db, t.id, sid, DEFAULT_TENANT_ID)
    assert cand is not None
    assert cand.state == "voting"
    assert "spac_radar" in cand.discovery_sources
    assert "psilocybin" in cand.matched_terms

    # idempotent second attach — no duplicate member
    r2 = client.post("/radar/spac/attach", json=payload).json()
    assert r2["already"] is True and r2["added"] is False
    assert len(thesis_repo.get(db, t.id, workspace=WORKSPACE_ANY).basket) == 1

    # the tape now shows the holding (the added-toggle's read)
    body = client.get("/radar/spac").json()
    assert body["events"][0]["in_basket_of"] == [str(t.id)]

    # detach = the visible inverse (#1) — back to the prior state (and Build Studio Inbox)
    r3 = client.post("/radar/spac/detach", json=payload).json()
    assert r3["removed"] is True
    assert thesis_repo.get(db, t.id, workspace=WORKSPACE_ANY).basket == []
    cand_after = candidate_repo.get_candidate_by_security(db, t.id, sid, DEFAULT_TENANT_ID)
    assert cand_after is not None and cand_after.state == "inbox"
    studio_after = client.get(f"/build/theses/{t.id}/studio").json()
    assert studio_after["counts"]["voting"] == 0
    assert studio_after["counts"]["inbox"] == 1
    assert studio_after["candidates"][0]["sub_tier"] == "2a"
    assert "SPAC DA" in studio_after["candidates"][0]["badges"]
    # detach again: idempotent no-op
    assert client.post("/radar/spac/detach", json=payload).json()["removed"] is False


def test_attaching_an_excluded_name_clears_its_exclusion_only(client, db, pinned_today):
    sid = _master(db, "0000002233", "ZZQS", "Blank Checks")
    other = _master(db, "0000002234", "ZZQT", "Blank Checks")
    t = _thesis(db)
    thesis_repo.set_exclusions(
        db,
        t.id,
        [
            ExcludedName(security_id=sid, ticker="ZZQS", reason="not yet"),
            ExcludedName(security_id=other, ticker="ZZQT", reason="never"),
        ],
        tenant_id=DEFAULT_TENANT_ID,
    )
    db.commit()
    payload = {"thesis_id": str(t.id), "cik": "0000002233"}
    assert client.post("/radar/spac/attach", json=payload).json()["added"] is True
    loaded = thesis_repo.get(db, t.id, workspace=WORKSPACE_ANY)
    assert [m.security_id for m in loaded.basket] == [sid]
    assert [(e.security_id, e.reason) for e in loaded.exclusions] == [(other, "never")]
    cand = candidate_repo.get_candidate_by_security(db, t.id, sid, DEFAULT_TENANT_ID)
    assert cand is not None and cand.state == "voting"


def test_attach_rejects_unknown_cik_and_unlisted(client, db):
    t = _thesis(db)
    r = client.post("/radar/spac/attach", json={"thesis_id": str(t.id), "cik": "0000009999"})
    assert r.status_code == 422
    _master(db, "0000008888", None, "Blank Checks")  # a master row with NO ticker
    r2 = client.post("/radar/spac/attach", json={"thesis_id": str(t.id), "cik": "0000008888"})
    assert r2.status_code == 422


def test_send_to_inbox_and_remove_reversible_across_sources(client, db, pinned_today):
    """Operator-clicked Send to Build Studio Inbox (SPAC Tier 2A, Fund Tier 3A, IPO Tier 2B):
    never mutates live basket, supports pre-ticker S-1 funds (unresolved), reversible undo, 404 on unknown thesis.
    """
    sid = _master(db, "0000002222", "LIVE", "Blank Checks")
    t = _thesis(db)
    _event(db, "0000002222", sid, "425", pinned_today - timedelta(days=1), "acc-2201")

    # 1. SPAC DA -> Tier 2A, state=inbox, unseen, does not mutate live basket
    spac_body = {
        "thesis_id": str(t.id),
        "source": "spac",
        "security_id": str(sid),
        "cik": "0000002222",
        "ticker": "LIVE",
        "company_name": "Live Shell Acquisition Corp",
        "accession": "acc-2201",
        "form": "425",
        "filed": (pinned_today - timedelta(days=1)).isoformat(),
        "url": "https://example.test/acc-2201",
        "signal_terms": ["psilocybin"],
        "broad_terms": ["biotech"],
    }
    res = client.post("/radar/send-to-inbox", json=spac_body)
    assert res.status_code == 200, res.text
    out = res.json()
    assert out["added"] is True and out["tier"] == "2A" and out["badge"] == "SPAC DA"
    assert out["state"] == "inbox"
    # Live basket stays untouched
    assert thesis_repo.get(db, t.id, workspace=WORKSPACE_ANY).basket == []
    cand = candidate_repo.get_candidate_by_security(db, t.id, sid, DEFAULT_TENANT_ID)
    assert cand is not None and cand.state == "inbox" and cand.seen_by_user is False
    assert cand.triage_tier == 2 and "SPAC DA" in (cand.evidence_json.get("badges") or [])

    # Tape reports in_inbox_of
    tape = client.get("/radar/spac").json()
    assert tape["events"][0]["in_inbox_of"] == [str(t.id)]

    # Idempotent re-send
    res2 = client.post("/radar/send-to-inbox", json=spac_body).json()
    assert res2["already"] is True and res2["added"] is False

    # Reversible undo removes it cleanly
    rem = client.post("/radar/remove-from-inbox", json=spac_body).json()
    assert rem["removed"] is True
    assert candidate_repo.get_candidate_by_security(db, t.id, sid, DEFAULT_TENANT_ID) is None
    assert client.post("/radar/remove-from-inbox", json=spac_body).json()["removed"] is False

    # 2. Pre-ticker S-1 Fund Launch -> Tier 3A, security_id=None, state=unresolved, reversible
    fund_body = {
        "thesis_id": str(t.id),
        "source": "fund",
        "company_name": "Grayscale Solana Trust",
        "accession": "acc-fund-1",
        "form": "S-1",
        "filed": pinned_today.isoformat(),
        "url": "https://example.test/acc-fund-1",
        "signal_terms": ["solana"],
    }
    f_res = client.post("/radar/send-to-inbox", json=fund_body)
    assert f_res.status_code == 200, f_res.text
    f_out = f_res.json()
    assert f_out["added"] is True and f_out["tier"] == "3A" and f_out["badge"] == "Fund Launch"
    assert f_out["state"] == "unresolved" and f_out["security_id"] is None
    f_rem = client.post("/radar/remove-from-inbox", json=fund_body).json()
    assert f_rem["removed"] is True

    # 3. Unknown / foreign thesis_id -> 404
    bad_body = {**fund_body, "thesis_id": str(uuid.uuid4())}
    assert client.post("/radar/send-to-inbox", json=bad_body).status_code == 404
    assert client.post("/radar/remove-from-inbox", json=bad_body).status_code == 404


def test_ipos_endpoint_suppresses_secondaries_shells_etfs_and_matches_terms(
    client, db, pinned_today
):
    """GET /radar/ipos reads stored facts only: suppresses secondary offerings (prior 10-K/20-F/10-Q),
    excludes blank-check shells and ETFs, separates Signal vs Broad matches, and supports matched_only.
    """
    from domain.enums import TermTier
    from domain.thesis import TermSetEntry
    from repositories import corpus_repo

    t = _thesis(db, "Photonics")
    thesis_repo.set_term_set(
        db,
        t.id,
        [
            TermSetEntry(term="silicon photonics", tier=TermTier.SIGNAL),
            TermSetEntry(term="optical", tier=TermTier.BROAD),
        ],
    )
    db.commit()

    def _sec(ticker, name, cik, *, sector=None, kind="equity"):
        sid = uuid.uuid4()
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO security_master (id, tenant_id, ticker, name, cik, sector, instrument_kind, valid_from) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (sid, DEFAULT_TENANT_ID, ticker, name, cik, sector, kind, date(2026, 1, 1)),
            )
        db.commit()
        return sid

    def _idx(sid, form, acc, filed):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO fact_filing_index (tenant_id, security_id, form, accession, filed, source_ref, valid_from) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (DEFAULT_TENANT_ID, sid, form, acc, filed, f"https://example.test/{acc}", filed),
            )
        db.commit()

    d_recent = pinned_today - timedelta(days=5)
    d_old = pinned_today - timedelta(days=120)

    # 1. Genuine S-1 IPO with business profile matching SIGNAL + BROAD
    ipo_sig = _sec("LUMNX", "Lumen Photonics Inc", "0000100001")
    _idx(ipo_sig, "S-1", "acc-ipo-1", d_recent)
    corpus_repo.upsert_profile(
        db,
        security_id=ipo_sig,
        cik="0000100001",
        form="S-1",
        filing_accession="acc-ipo-1",
        filing_date=d_recent,
        source_url="https://example.test/acc-ipo-1",
        item1_text="We build silicon photonics interconnects and optical transceivers for AI clusters.",
    )

    # 2. Genuine unmatched F-1 IPO
    ipo_unm = _sec("BAKE", "Euro Bakery SA", "0000100002")
    _idx(ipo_unm, "F-1", "acc-ipo-2", d_recent - timedelta(days=1))

    # 3. Secondary offering (prior 10-K strictly before S-1) -> SUPPRESSED
    sec_off = _sec("OLDCO", "Old Silicon Photonics Corp", "0000100003")
    _idx(sec_off, "10-K", "acc-old-10k", d_old)
    _idx(sec_off, "S-1", "acc-old-s1", d_recent)

    # 4. Blank-check shell filing S-1 -> EXCLUDED
    shell = _sec("SHLL", "Alpha Acquisition Corp", "0000100004", sector="Blank Checks")
    _idx(shell, "S-1", "acc-shll-s1", d_recent)

    # 5. Spot ETF filing S-1 -> EXCLUDED
    etp = _sec("SOLT", "Grayscale Solana Trust", "0000100005", kind="etf")
    _idx(etp, "S-1", "acc-etp-s1", d_recent)
    db.commit()

    matched_body = client.get("/radar/ipos", params={"days": 90, "matched_only": "true"}).json()
    assert matched_body["counts"] == {"total": 2, "matched": 1, "signal_matched": 1, "unmatched": 1}
    assert [e["ticker"] for e in matched_body["events"]] == ["LUMNX"]
    ev = matched_body["events"][0]
    assert "silicon photonics" in (ev["snippet"] or "").lower()
    (m,) = ev["matches"]
    assert m["thesis_name"] == "Photonics"
    assert m["signal_terms"] == ["silicon photonics"]
    assert m["broad_terms"] == ["optical"]

    # Send IPO to Build Studio (Tier 2B · New IPO) and verify in_inbox_of + undo
    send_res = client.post(
        "/radar/send-to-inbox",
        json={
            "thesis_id": str(t.id),
            "source": "ipo",
            "security_id": str(ipo_sig),
            "ticker": "LUMNX",
            "company_name": "Lumen Photonics Inc",
            "accession": "acc-ipo-1",
            "form": "S-1",
            "filed": d_recent.isoformat(),
            "url": "https://example.test/acc-ipo-1",
            "signal_terms": ["silicon photonics"],
        },
    ).json()
    assert send_res["added"] is True and send_res["tier"] == "2B" and send_res["badge"] == "New IPO"
    after_send = client.get("/radar/ipos", params={"days": 90, "matched_only": "true"}).json()
    assert after_send["events"][0]["in_inbox_of"] == [str(t.id)]

    # matched_only=false reveals the unmatched F-1 too
    all_body = client.get("/radar/ipos", params={"days": 90, "matched_only": "false"}).json()
    assert [e["ticker"] for e in all_body["events"]] == ["LUMNX", "BAKE"]
    assert all_body["counts"] == {"total": 2, "matched": 1, "signal_matched": 1, "unmatched": 1}


def test_lifecycle_endpoint_rolls_up_gardener_and_mention_drop_alerts(client, db, pinned_today):
    """GET /radar/lifecycle rolls up fact_security_lifecycle events + 10-K mention drops across
    live workspace cards, with direct links to /thesis/:thesis_id?tab=build."""
    from domain.thesis import BasketMember, Segment
    from repositories import corpus_repo

    sid1 = _master(db, "0000200001", "DLST", None)
    sid2 = _master(db, "0000200002", "DRP1", None)
    t1 = Thesis(
        id=uuid.uuid4(),
        name="Card Alpha",
        narrative="x",
        tenant_id=DEFAULT_TENANT_ID,
        segments=[Segment(label="Core")],
        basket=[
            BasketMember(ticker="DLST", role="r", security_id=sid1, segment="Core"),
            BasketMember(ticker="DRP1", role="r", security_id=sid2, segment="Core"),
        ],
    )
    thesis_repo.upsert(db, t1)
    corpus_repo.record_lifecycle_event(
        db,
        security_id=sid1,
        cik="0000200001",
        event_kind="delisting_form25",
        form="25-NSE",
        accession="acc-f25-1",
        source_ref="https://example.test/acc-f25-1",
        detail="Form 25-NSE filed: Removal from Listing",
        valid_from=pinned_today - timedelta(days=3),
    )
    candidate_repo.upsert_candidates(
        db,
        t1.id,
        DEFAULT_TENANT_ID,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid2,
                ticker="DRP1",
                company_name="Drop Corp",
                state="voting",
                triage_tier=1,
                evidence_json={
                    "mention_drop": {
                        "badge": "Mention dropped in latest 10-K",
                        "prior_matched_terms": ["uranium"],
                        "prior_total_hits": 4,
                        "current_total_hits": 0,
                    }
                },
                seen_by_user=True,
            )
        ],
    )
    db.commit()

    body = client.get("/radar/lifecycle", params={"days": 90}).json()
    assert body["total"] == 2
    assert body["counts_by_kind"] == {"delisting_form25": 1, "mention_drop": 1}
    by_kind = {a["event_kind"]: a for a in body["alerts"]}
    assert by_kind["delisting_form25"]["ticker"] == "DLST"
    assert by_kind["delisting_form25"]["severity"] == "high"
    assert by_kind["delisting_form25"]["build_path"] == f"/thesis/{t1.id}?tab=build"
    assert by_kind["delisting_form25"]["url"] == "https://example.test/acc-f25-1"
    assert by_kind["mention_drop"]["ticker"] == "DRP1"
    assert by_kind["mention_drop"]["severity"] == "low"
    assert "uranium" in by_kind["mention_drop"]["summary"]


def test_remove_from_inbox_preserves_discovery_and_multi_source_candidates(
    client, db, pinned_today
):
    """POST /radar/remove-from-inbox never hard-deletes Discovery/Gardener-only candidates and
    strips only the Radar source/badge on multi-source candidates, deleting only when empty."""
    sid_disc = _master(db, "0000300001", "DISC1", "Blank Checks")
    sid_solo = _master(db, "0000300002", "SOLO1", "Blank Checks")
    t = _thesis(db, "Test Card A")
    _event(
        db,
        "0000300001",
        sid_disc,
        "425",
        pinned_today - timedelta(days=1),
        "acc-disc-1",
        name="TestCo One Acquisition Corp",
    )
    _event(
        db,
        "0000300002",
        sid_solo,
        "425",
        pinned_today - timedelta(days=1),
        "acc-solo-1",
        name="TestCo Two Acquisition Corp",
    )

    # Seed a candidate from discovery_v2 alone (with fit_summary & filing hits).
    candidate_repo.upsert_candidates(
        db,
        t.id,
        DEFAULT_TENANT_ID,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid_disc,
                ticker="DISC1",
                company_name="TestCo One Acquisition Corp",
                state="inbox",
                triage_tier=1,
                discovery_sources=["discovery_v2"],
                matched_terms=["uranium"],
                filing_hit_count=5,
                operating_hits=3,
                fit_summary="Strong pure-play synthetic supplier",
                evidence_json={
                    "badges": ["Discovery hit"],
                    "custom_key": "keep-me",
                    "sample_filings": [
                        {
                            "form": "10-K",
                            "filed": (pinned_today - timedelta(days=30)).isoformat(),
                            "accession": "acc-disc-10k",
                            "url": "https://example.test/acc-disc-10k",
                        }
                    ],
                },
                seen_by_user=False,
            )
        ],
    )
    db.commit()

    # 1. Discovery-only row: NOT flagged in SPAC tape's in_inbox_of; remove-from-inbox is a no-op.
    tape0 = {e["cik"]: e for e in client.get("/radar/spac").json()["events"]}
    assert tape0["0000300001"]["in_inbox_of"] == []

    spac_req = {
        "thesis_id": str(t.id),
        "source": "spac",
        "security_id": str(sid_disc),
        "cik": "0000300001",
        "ticker": "DISC1",
        "company_name": "TestCo One Acquisition Corp",
        "accession": "acc-disc-1",
        "form": "425",
        "filed": (pinned_today - timedelta(days=1)).isoformat(),
        "url": "https://example.test/acc-disc-1",
        "signal_terms": ["uranium"],
    }
    rem_noop = client.post("/radar/remove-from-inbox", json=spac_req).json()
    assert rem_noop["removed"] is False
    cand0 = candidate_repo.get_candidate_by_security(db, t.id, sid_disc, DEFAULT_TENANT_ID)
    assert cand0 is not None
    assert cand0.discovery_sources == ["discovery_v2"]
    assert cand0.fit_summary == "Strong pure-play synthetic supplier"
    assert cand0.operating_hits == 3

    # 2. Multi-source (discovery_v2 + spac_radar): send adds spac_radar, remove strips ONLY spac_radar.
    sent = client.post("/radar/send-to-inbox", json=spac_req).json()
    assert sent["added"] is True
    tape1 = {e["cik"]: e for e in client.get("/radar/spac").json()["events"]}
    assert tape1["0000300001"]["in_inbox_of"] == [str(t.id)]

    cand1 = candidate_repo.get_candidate_by_security(db, t.id, sid_disc, DEFAULT_TENANT_ID)
    assert cand1 is not None
    assert set(cand1.discovery_sources) == {"discovery_v2", "spac_radar"}
    assert set(cand1.evidence_json.get("badges") or []) == {"Discovery hit", "SPAC DA"}
    sf_accns = {sf.get("accession") for sf in (cand1.evidence_json.get("sample_filings") or [])}
    assert sf_accns == {"acc-disc-10k", "acc-disc-1"}

    rem_multi = client.post("/radar/remove-from-inbox", json=spac_req).json()
    assert rem_multi["removed"] is True
    cand2 = candidate_repo.get_candidate_by_security(db, t.id, sid_disc, DEFAULT_TENANT_ID)
    assert cand2 is not None
    assert cand2.discovery_sources == ["discovery_v2"]
    assert cand2.fit_summary == "Strong pure-play synthetic supplier"
    assert cand2.filing_hit_count == 5 and cand2.operating_hits == 3
    assert cand2.evidence_json.get("badges") == ["Discovery hit"]
    assert cand2.evidence_json.get("custom_key") == "keep-me"
    tape2 = {e["cik"]: e for e in client.get("/radar/spac").json()["events"]}
    assert tape2["0000300001"]["in_inbox_of"] == []

    # 3. SPAC-radar-only candidate: remove-from-inbox deletes the row as before.
    solo_req = {
        "thesis_id": str(t.id),
        "source": "spac",
        "security_id": str(sid_solo),
        "cik": "0000300002",
        "ticker": "SOLO1",
        "company_name": "TestCo Two Acquisition Corp",
        "accession": "acc-solo-1",
        "form": "425",
        "filed": (pinned_today - timedelta(days=1)).isoformat(),
        "url": "https://example.test/acc-solo-1",
        "signal_terms": ["uranium"],
    }
    assert client.post("/radar/send-to-inbox", json=solo_req).json()["added"] is True
    assert client.post("/radar/remove-from-inbox", json=solo_req).json()["removed"] is True
    assert candidate_repo.get_candidate_by_security(db, t.id, sid_solo, DEFAULT_TENANT_ID) is None


def test_ipos_limit_applied_after_shell_etf_exclusion_and_matched_only(client, db, pinned_today):
    """GET /radar/ipos?limit=1&matched_only=true must not lose an older matched operating-company
    IPO behind newer Blank Checks shells, ETFs, or unmatched IPOs."""
    from domain.enums import TermTier
    from domain.thesis import TermSetEntry
    from repositories import corpus_repo

    t = _thesis(db, "Test Card A")
    thesis_repo.set_term_set(
        db, t.id, [TermSetEntry(term="silicon photonics", tier=TermTier.SIGNAL)]
    )
    db.commit()

    def _sec(ticker, name, cik, *, sector=None, kind="equity"):
        sid = uuid.uuid4()
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO security_master (id, tenant_id, ticker, name, cik, sector, instrument_kind, valid_from) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (sid, DEFAULT_TENANT_ID, ticker, name, cik, sector, kind, date(2026, 1, 1)),
            )
        db.commit()
        return sid

    def _idx(sid, form, acc, filed):
        with db.cursor() as cur:
            cur.execute(
                "INSERT INTO fact_filing_index (tenant_id, security_id, form, accession, filed, source_ref, valid_from) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (DEFAULT_TENANT_ID, sid, form, acc, filed, f"https://example.test/{acc}", filed),
            )
        db.commit()

    # Seed newer Blank Checks shells, ETFs, and an unmatched operating company ahead of the match.
    for i in range(3):
        sh = _sec(f"SHL{i}", f"Shell {i} Acquisition Corp", f"000040000{i}", sector="Blank Checks")
        _idx(sh, "S-1", f"acc-shl-{i}", pinned_today - timedelta(days=1))
    etf_sid = _sec("ETF1", "Test Synthetic Spot ETF", "0000400010", kind="etf")
    _idx(etf_sid, "S-1", "acc-etf-1", pinned_today - timedelta(days=1))
    unm_sid = _sec("TEST2", "Test Bakery Holdings Inc", "0000400011")
    _idx(unm_sid, "S-1", "acc-unm-1", pinned_today - timedelta(days=2))

    # Older genuine operating-company IPO that matches Test Card A.
    match_sid = _sec("ZRBX", "Zorbex Photonics Inc", "0000400012")
    _idx(match_sid, "S-1", "acc-zrbx-1", pinned_today - timedelta(days=10))
    corpus_repo.upsert_profile(
        db,
        security_id=match_sid,
        cik="0000400012",
        form="S-1",
        filing_accession="acc-zrbx-1",
        filing_date=pinned_today - timedelta(days=10),
        source_url="https://example.test/acc-zrbx-1",
        item1_text="We manufacture silicon photonics optical engines.",
    )
    db.commit()

    body = client.get("/radar/ipos", params={"days": 90, "limit": 1, "matched_only": "true"}).json()
    assert [e["ticker"] for e in body["events"]] == ["ZRBX"]
    assert body["counts"] == {"total": 2, "matched": 1, "signal_matched": 1, "unmatched": 1}


def test_lifecycle_mention_drop_uses_detected_date_et_and_active_basket(
    client, db, pin_market_clock
):
    """Mention-drop alerts honor persisted detected_date (immune to unrelated updated_at bumps),
    fall back to ET market date (not UTC), and exclude members removed from the live basket."""
    from datetime import datetime, timezone

    from domain.thesis import BasketMember, Segment

    # Pin market clock to 2026-12-01 10:00 ET.
    pin_market_clock(datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc))

    sid_old = _master(db, "0000500001", "OLD1", None)
    sid_et = _master(db, "0000500002", "LATE1", None)
    sid_ghost = _master(db, "0000500003", "GHST1", None)

    # Basket holds OLD1 and LATE1, but NOT GHST1 (simulating a removed member).
    t = Thesis(
        id=uuid.uuid4(),
        name="Test Card A",
        narrative="x",
        tenant_id=DEFAULT_TENANT_ID,
        segments=[Segment(label="Core")],
        basket=[
            BasketMember(ticker="OLD1", role="r", security_id=sid_old, segment="Core"),
            BasketMember(ticker="LATE1", role="r", security_id=sid_et, segment="Core"),
        ],
    )
    thesis_repo.upsert(db, t)
    candidate_repo.upsert_candidates(
        db,
        t.id,
        DEFAULT_TENANT_ID,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid_old,
                ticker="OLD1",
                company_name="Old Drop Corp",
                state="voting",
                triage_tier=1,
                evidence_json={
                    "mention_drop": {
                        "badge": "Mention dropped in latest 10-K",
                        "prior_matched_terms": ["uranium"],
                        "detected_date": "2026-06-01",
                    }
                },
                seen_by_user=True,
            ),
            candidate_repo.CandidateUpsert(
                security_id=sid_et,
                ticker="LATE1",
                company_name="Late Evening Corp",
                state="voting",
                triage_tier=1,
                evidence_json={
                    "mention_drop": {
                        "badge": "Mention dropped in latest 10-K",
                        "prior_matched_terms": ["uranium"],
                    }
                },
                seen_by_user=True,
            ),
            candidate_repo.CandidateUpsert(
                security_id=sid_ghost,
                ticker="GHST1",
                company_name="Removed Member Corp",
                state="voting",
                triage_tier=1,
                evidence_json={
                    "mention_drop": {
                        "badge": "Mention dropped in latest 10-K",
                        "prior_matched_terms": ["uranium"],
                        "detected_date": "2026-11-30",
                    }
                },
                seen_by_user=True,
            ),
        ],
    )
    # Bump OLD1's updated_at to now (should NOT resurrect it) and pin LATE1's updated_at to
    # 2026-11-30 22:30 ET == 2026-12-01 03:30 UTC.
    with db.cursor() as cur:
        cur.execute(
            "UPDATE thesis_candidate SET updated_at = %s WHERE thesis_id = %s AND security_id = %s",
            (datetime(2026, 12, 1, 14, 0, tzinfo=timezone.utc), t.id, sid_old),
        )
        cur.execute(
            "UPDATE thesis_candidate SET updated_at = %s WHERE thesis_id = %s AND security_id = %s",
            (datetime(2026, 12, 1, 3, 30, tzinfo=timezone.utc), t.id, sid_et),
        )
    db.commit()

    body = client.get("/radar/lifecycle", params={"days": 90}).json()
    assert body["total"] == 1
    (alert,) = body["alerts"]
    assert alert["ticker"] == "LATE1"
    assert alert["event_kind"] == "mention_drop"
    # ET market date (2026-11-30), NOT UTC date (2026-12-01).
    assert alert["detected_date"] == "2026-11-30"


def test_spac_tape_resolves_stale_null_security_id_from_master(client, db, pinned_today):
    """When fact_spac_event was recorded with security_id=None and security_master is populated
    later for that CIK, GET /radar/spac resolves security_id, ticker, in_basket_of, and in_inbox_of.
    """
    from domain.thesis import BasketMember, Segment

    cik10 = "0000600001"
    _event(
        db,
        cik10,
        None,
        "425",
        pinned_today - timedelta(days=1),
        "acc-stale-1",
        name="TestCo Stale Acquisition Corp",
    )
    # Master row arrives later for the same CIK.
    sid = _master(db, cik10, "TEST1", "Blank Checks")

    t_basket = Thesis(
        id=uuid.uuid4(),
        name="Test Card A",
        narrative="x",
        tenant_id=DEFAULT_TENANT_ID,
        segments=[Segment(label="Core")],
        basket=[BasketMember(ticker="TEST1", role="r", security_id=sid, segment="Core")],
    )
    thesis_repo.upsert(db, t_basket)
    t_inbox = _thesis(db, "Test Card B")
    candidate_repo.upsert_candidates(
        db,
        t_inbox.id,
        DEFAULT_TENANT_ID,
        [
            candidate_repo.CandidateUpsert(
                security_id=sid,
                ticker="TEST1",
                company_name="TestCo Stale Acquisition Corp",
                state="inbox",
                triage_tier=2,
                discovery_sources=["spac_radar"],
            )
        ],
    )
    db.commit()

    body = client.get("/radar/spac").json()
    (ev,) = body["events"]
    assert ev["cik"] == cik10
    assert ev["security_id"] == str(sid)
    assert ev["ticker"] == "TEST1"
    assert ev["in_basket_of"] == [str(t_basket.id)]
    assert ev["in_inbox_of"] == [str(t_inbox.id)]

    # Pre-master unresolved inbox candidate queued before master existed can still be undone after master resolves.
    t_unres = _thesis(db, "Test Card C")
    candidate_repo.upsert_candidates(
        db,
        t_unres.id,
        DEFAULT_TENANT_ID,
        [
            candidate_repo.CandidateUpsert(
                security_id=None,
                ticker=None,
                company_name="TestCo Stale Acquisition Corp",
                state="unresolved",
                triage_tier=2,
                discovery_sources=["spac_radar"],
            )
        ],
    )
    db.commit()
    ev2 = client.get("/radar/spac").json()["events"][0]
    assert str(t_unres.id) in ev2["in_inbox_of"]
    undo = client.post(
        "/radar/remove-from-inbox",
        json={
            "thesis_id": str(t_unres.id),
            "source": "spac",
            "security_id": str(sid),
            "cik": cik10,
            "ticker": "TEST1",
            "company_name": "TestCo Stale Acquisition Corp",
        },
    ).json()
    assert undo["removed"] is True
    ev3 = client.get("/radar/spac").json()["events"][0]
    assert str(t_unres.id) not in ev3["in_inbox_of"]

"""The SPAC Radar API — the tape read (state derive + joins + match badges) and the reversible
attach/detach pair (#1: attach ⇄ detach round-trips; #10: the radar recommends, the operator's
click decides)."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

from db.session import DEFAULT_TENANT_ID
from domain.scopes import WORKSPACE_ANY
from domain.thesis import Thesis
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

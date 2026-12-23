"""Synthetic API payloads for the steward tools (``GET /admin/splits``, its tape window and ``GET /admin/status``).

Every name is synthetic (``TK01``.., ``Company 01``..); no card, company or ticker from the live store. Each
payload is built as a dict, VALIDATED through the API's own wire model (so a fixture cannot drift from the contract) and
dumped to JSON exactly as FastAPI serves it.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from app.routers.admin_insider_holds import AdminInsiderHoldsOut
from app.routers.admin_platform_values import CompanyValuesOut, PlatformQueueOut
from app.routers.admin_share_audit import ShareAuditOut
from app.routers.admin_splits import AdminSplitListOut, AdminSplitTapeOut
from app.schemas_api import AdminStatusOut, OnboardingReadoutOut
from domain.insider_holds import reason_words
from tests.agent_tools.fixtures import text, uid

ASOF = "2026-11-06"
PASSAGE_CHARS = 700  # over the brief row's 300-character cut and under the full row's 1,500
UNPLACED_PASSAGE_CHARS = 500  # F1-4: an unplaced filing's passage (the run cuts it at 600)
CALLOFF_PASSAGE_CHARS = 450  # F10: a call-off's passage (the run cuts it at 600)


def _dump(model: Any, payload: Any) -> Any:
    return model.model_validate(payload).model_dump(mode="json")


def split_list(body: dict[str, Any]) -> dict[str, Any]:
    """A changed split-list body validated again through the API's wire model (``AdminSplitListOut``)."""
    return _dump(AdminSplitListOut, body)


def _sec(n: int, *, abstain: str | None = None) -> dict[str, Any]:
    ref = f"0001{n:06d}-26-000010"
    return {
        "accession": ref,
        "form": "8-K",
        "filed": "2026-10-20",
        "url": f"https://www.sec.gov/Archives/edgar/data/{n + 1000}/{ref.replace('-', '')}/{ref}-index.htm",
        "passage": text(PASSAGE_CHARS, n),
        "document": f"{ref}.txt",
        "effective_date": None if abstain else "2026-11-02",
        "date_kind": None if abstain else "trading",
        "ratio_from": None if abstain else "1",
        "ratio_to": None if abstain else "10",
        "ratio_label": None if abstain else "1-for-10",
        "abstain_reason": abstain,
    }


def _polygon(n: int, ticker: str) -> dict[str, Any]:
    return {
        "id": f"synthetic-{n}",
        "ticker": ticker,
        "execution_date": "2026-11-02",
        "split_from": "1",
        "split_to": "10",
        "ratio_label": "1-for-10",
    }


def _entry(n: int, status: str, **over: Any) -> dict[str, Any]:
    ticker = f"TK{n:02d}"
    base: dict[str, Any] = {
        "version_id": uid("split-version", n, status),
        "security_id": uid("split-sec", n),
        "ticker": ticker,
        "name": f"Company {n:02d}",
        "key_date": f"2026-11-0{n % 9 + 1}",
        "effective_date": "2026-11-02",
        "ratio_from": "1",
        "ratio_to": "10",
        "price_factor": "0.1",
        "direction": "forward",
        "label": "1-for-10",
        "status": status,
        "confirmed_via": None,
        "value_source": "sec",
        "author": "system",
        "action": "append",
        "recorded_at": "2026-11-03T12:00:00Z",
        "decided_by": "auto: SEC + Massive.com",
        "valid_from": "2026-11-02",
        "note": None,
        "sec": _sec(n),
        "polygon": _polygon(n, ticker),
        "confirm_options": [],
        "actions": ["reject"],
        "restore_to": None,
        "review_reason": None,
    }
    base.update(over)
    return base


def _option(source: str, label: str) -> dict[str, Any]:
    return {
        "source": source,
        "ratio_from": "1",
        "ratio_to": "10",
        "effective_date": "2026-11-02",
        "label": label,
    }


# W2-8: an open row's hints as the API states them (TREO's count: dated before the first session, so a confirm
# rescales it)
HINTS: dict[str, Any] = {
    "first_bar": "2025-03-14",
    "shares_rescaled": {"count": 13_524_682.0, "date": "2026-07-31"},
}


def needs_review_row(n: int, **over: Any) -> dict[str, Any]:
    """One more needs-review row (a different synthetic ticker), for the budget test. Like every open row it carries
    the API's two hints (W2-8): the first stored bar and the share count a confirm rescales."""
    fields: dict[str, Any] = {
        "decided_by": "needs review",
        "confirm_options": [_option("sec", "SEC: 1-for-10")],
        "actions": ["confirm_sec", "reject"],
        "review_reason": "one_source",
        **HINTS,
        **over,
    }
    return _entry(n, "needs_review", **fields)


def _jump(n: int, *, dismissed: bool = False, after: int = 3) -> dict[str, Any]:
    return {
        "security_id": uid("split-sec", n),
        "ticker": f"TK{n:02d}",
        "prior_date": "2026-10-28",
        "step_date": "2026-10-29",
        "prior_close": 2.0,
        "close": 20.5,
        "prior_volume": 900000.0,
        "volume": 80000.0,
        "step": 10.25,
        "label": "x10.2 step",
        "sessions_since": 5,
        "after": [
            {"d": f"2026-11-0{k + 1}", "close": 20.0 + k, "volume": 70000.0 + k}
            for k in range(after)
        ],
        "dismissal_id": uid("dismissal", n) if dismissed else None,
        "dismissed_at": "2026-11-04T15:00:00Z" if dismissed else None,
        "dismissed_reason": ("Real move: " + text(160, n)) if dismissed else None,
    }


def _near(n: int, status: str, *, days_from: int, same_ratio: bool | None) -> dict[str, Any]:
    """F1-4: ``listed_near`` naming ``_entry(n, status)`` (first session 2026-11-02), as the API states it."""
    return {
        "version_id": uid("split-version", n, status),
        "key_date": f"2026-11-0{n % 9 + 1}",
        "effective_date": "2026-11-02",
        "label": "1-for-10",
        "status": status,
        "same_ratio": same_ratio,
        "cites_filing": False,
        "days_from": days_from,
    }


def same_ratio_near(
    n: int, status: str, *, effective_date: str, days_from: int, cites_filing: bool = False
) -> dict[str, Any]:
    """F8-3: one entry of an open row's ``same_ratio_listed`` as the API states it: another split of company ``n`` on
    the list, of the same 1-for-10, its first session ``days_from`` days from the open row's (the version id is
    ``_entry(n, status)``'s)."""
    return {
        "version_id": uid("split-version", n, status),
        "key_date": effective_date,
        "effective_date": effective_date,
        "label": "1-for-10",
        "status": status,
        "same_ratio": True,
        "cites_filing": cites_filing,
        "days_from": days_from,
    }


def called_off_row(
    n: int,
    filed: str,
    *,
    days_from: int,
    seq: int = 0,
    kind: str = "decision",
    ratio_label: str | None = "1-for-10",
    same_ratio: bool | None = True,
    source: str = "nightly",
    seen_on: str = "2026-11-05",
) -> dict[str, Any]:
    """F10: one filing that calls company ``n``'s listed split off (``AdminSplitCalledOffOut``) as the API states
    it: filed ``days_from`` days from the split's first session, stating ``ratio_label`` (``None``: no ratio, so
    ``same_ratio`` is null too), a 450-character passage (over the brief's 300-character cut)."""
    ref = f"0003{n:06d}-26-{40 + seq:06d}"
    return {
        "accession": ref,
        "form": "8-K",
        "filed": filed,
        "url": f"https://www.sec.gov/Archives/edgar/data/{n + 1000}/{ref.replace('-', '')}/{ref}-index.htm",
        "kind": kind,
        "ratio_label": ratio_label,
        "same_ratio": None if ratio_label is None else same_ratio,
        "days_from": days_from,
        "document": f"{ref}.txt",
        "passage": text(CALLOFF_PASSAGE_CHARS, n + seq),
        "source": source,
        "seen_on": seen_on,
    }


def unplaced_row(
    n: int, filed: str, *, dismissed: bool = False, ratio: bool = True, **over: Any
) -> dict[str, Any]:
    """F1-4: one SEC filing about a split the list could not place (``AdminSplitUnplacedOut``), company ``n``: a
    500-character passage (over the brief's 300-character cut, under the full row's 1,500), a stated 1-for-20
    unless ``ratio`` is false, no split on the list near it unless ``listed_near`` is given."""
    ref = f"0002{n:06d}-26-000030"
    return {
        "security_id": uid("split-sec", n),
        "ticker": f"TK{n:02d}",
        "name": f"Company {n:02d}",
        "accession": ref,
        "form": "8-K",
        "filed": filed,
        "url": f"https://www.sec.gov/Archives/edgar/data/{n + 1000}/{ref.replace('-', '')}/{ref}-index.htm",
        "reason": "ratio but no date" if ratio else "only an authorized range",
        "document": f"{ref}.txt",
        "passage": text(UNPLACED_PASSAGE_CHARS, n),
        "ratio_from": "1" if ratio else None,
        "ratio_to": "20" if ratio else None,
        "ratio_label": "1-for-20" if ratio else None,
        "source": "nightly",
        "seen_on": "2026-11-05",
        "listed_near": None,
        "dismissal_id": uid("filing-dismissal", n) if dismissed else None,
        "dismissed_at": "2026-11-04T16:00:00Z" if dismissed else None,
        "dismissed_reason": ("Not a split: " + text(160, n)) if dismissed else None,
        **over,
    }


def unplaced(extra: int = 0) -> list[dict[str, Any]]:
    """The unplaced filings still listed, newest filing first: TK09 (1-for-20, nothing on the list near it), TK01
    (a 6-K from the long-window check stating 1-for-10, the needs-review TK01 split 8 days later) and ``extra``
    more (TK30 on, older filings)."""
    rows = [
        unplaced_row(9, "2026-10-30"),
        unplaced_row(
            1,
            "2026-10-25",
            form="6-K",
            ratio_to="10",
            ratio_label="1-for-10",
            reason="no date",
            source="check",
            seen_on="2026-11-01",
            listed_near=_near(1, "needs_review", days_from=8, same_ratio=True),
        ),
    ]
    start = date(2026, 10, 20)
    rows += [unplaced_row(30 + k, (start - timedelta(days=k)).isoformat()) for k in range(extra)]
    return rows


def splits(
    extra_needs_review: int = 0,
    extra_unplaced: int = 0,
    extra_same_ratio: bool = False,
    called_off: bool = False,
) -> dict[str, Any]:
    """The split list: 3 needs-review (TK01 two options; TK02 the extractor abstained; TK03 Massive.com only),
    1 announced (TK04), 3 confirmed (TK05, TK01 again, TK06), 1 set aside (TK07, with a long note and a restore
    target), 1 unlisted jump (TK08, three bars after) and 1 dismissed jump (TK06); F1-4: 2 unplaced filings
    (``unplaced``) and 1 the steward dismissed (TK05's authorized range, near its confirmed split). F8-3: the open
    TK01 names TK01's confirmed 1-for-10 of 06-01, 154 days before it (``same_ratio_listed``); with
    ``extra_same_ratio`` every extra needs-review row names two (the most the API names). F10: with ``called_off``
    filings call off the needs-review TK02 (a failed vote stating no ratio, from the long-window check), the confirmed
    TK05 (an 8-K stating its 1-for-10 the day before its first session, then one stating 1-for-20), the rejected TK07
    (a 1-for-20) and the last extra needs-review row, when any (its 1-for-10); the announced TK04 has none.
    """
    needs = [
        needs_review_row(
            1,
            confirm_options=[
                _option("sec", "SEC: 1-for-10"),
                _option("polygon", "Massive.com: 1-for-10"),
            ],
            actions=["confirm_sec", "confirm_polygon", "reject"],
            review_reason="sources_differ",
            same_ratio_listed=[
                same_ratio_near(1, "confirmed", effective_date="2026-06-01", days_from=-154)
            ],
        ),
        needs_review_row(
            2,
            sec=_sec(2, abstain="two ratios in the passage"),
            confirm_options=[_option("polygon", "Massive.com: 1-for-10")],
            review_reason="extractor_abstained",
        ),
        needs_review_row(3, sec=None),
    ]

    def two(n: int) -> list[dict[str, Any]]:
        return [
            same_ratio_near(n, "confirmed", effective_date="2026-07-15", days_from=-110),
            same_ratio_near(n, "rejected", effective_date="2026-12-20", days_from=48),
        ]

    needs += [
        needs_review_row(20 + k, **({"same_ratio_listed": two(20 + k)} if extra_same_ratio else {}))
        for k in range(extra_needs_review)
    ]
    if called_off:
        needs[1]["called_off"] = [
            called_off_row(
                2,
                "2026-10-30",
                days_from=-3,
                kind="failed_vote",
                ratio_label=None,
                source="check",
                seen_on="2026-11-01",
            )
        ]
        if extra_needs_review:
            last = 20 + extra_needs_review - 1
            needs[-1]["called_off"] = [called_off_row(last, "2026-10-31", days_from=-2)]
    set_aside = _entry(
        7,
        "rejected",
        decided_by="you, 11-04",
        note="Rejected: " + text(300, 3),
        actions=["restore"],
        restore_to="needs_review",
    )
    body = {
        "needs_review": needs,
        "announced": [_entry(4, "announced", decided_by="auto: SEC + Massive.com", **HINTS)],
        "confirmed": [
            _entry(5, "confirmed", confirmed_via="auto"),
            _entry(
                1,
                "confirmed",
                key_date="2026-06-01",
                effective_date="2026-06-01",
                valid_from="2026-06-01",
                confirmed_via="auto",
            ),
            _entry(6, "confirmed", confirmed_via="auto"),
        ],
        "set_aside": [set_aside],
        "unlisted_jumps": [_jump(8)],
        "dismissed_jumps": [_jump(6, dismissed=True, after=1)],
        "unlisted_jumps_error": None,
        "unplaced": unplaced(extra_unplaced),
        "unplaced_dismissed": [
            unplaced_row(
                5,
                "2026-10-10",
                dismissed=True,
                ratio=False,
                listed_near=_near(5, "confirmed", days_from=23, same_ratio=None),
            )
        ],
        "unplaced_runs": [
            {
                "source": "nightly",
                "asof": "2026-11-05",
                "started_at": "2026-11-06T03:30:00Z",
                "sec_days": None,
                "rows": 2 + extra_unplaced,
            },
            {
                "source": "check",
                "asof": "2026-11-01",
                "started_at": "2026-11-01T15:00:00Z",
                "sec_days": 800,
                "rows": 1,
            },
        ],
        "unplaced_error": None,
    }
    if called_off:
        body["confirmed"][0]["called_off"] = [  # its ratio first, as the API orders them
            called_off_row(5, "2026-11-01", days_from=-1),
            called_off_row(
                5, "2026-10-29", days_from=-4, seq=1, ratio_label="1-for-20", same_ratio=False
            ),
        ]
        set_aside["called_off"] = [
            called_off_row(7, "2026-10-28", days_from=-5, ratio_label="1-for-20", same_ratio=False)
        ]
    body["total"] = sum(
        len(body[b]) for b in ("needs_review", "announced", "confirmed", "set_aside")
    )
    return _dump(AdminSplitListOut, body)


SPLIT_BUCKETS = ("needs_review", "announced", "confirmed", "set_aside")
TAPE_SESSIONS = 5


def split_tape(version_id: str, around: str) -> dict[str, Any]:
    """``GET /admin/splits/{version_id}/tape`` (W5-1): five stored sessions either side of ``around`` (synthetic
    calendar days). The five before it were first served at about 20 and restated x0.1 (two closes each); from
    ``around`` on one version at about 2, so the step at ``around`` as first served reads about x0.1.
    """
    start = date.fromisoformat(around)
    bars = []
    for k in range(-TAPE_SESSIONS, TAPE_SESSIONS):
        before = k < 0
        close = round(20.0 + k / 10 if before else 2.0 + k / 100, 4)
        bars.append(
            {
                "d": (start + timedelta(days=k)).isoformat(),
                "close": close,
                "volume": 100_000.0 if before else 900_000.0,
                "newest_close": round(close / 10, 4) if before else close,
                "restated": before,
            }
        )
    prior, first = bars[TAPE_SESSIONS - 1], bars[TAPE_SESSIONS]
    body = {
        "version_id": version_id,
        "around": around,
        "sessions": TAPE_SESSIONS,
        "bars": bars,
        "prior_date": prior["d"],
        "step": first["close"] / prior["close"],
        "volume_ratio": first["volume"] / prior["volume"],
        "prior_served_before": True,
    }
    return _dump(AdminSplitTapeOut, body)


def _ack(ticker: str) -> dict[str, Any]:
    """S28 PR 2 — the steward's acknowledgment of one conflict (``AdminConflictAckOut``)."""
    return {
        "id": uid(f"ack-{ticker}"),
        "key": f"rename|0001990001|{ticker}",
        "ticker": ticker,
        "reason": "the member's own rename waits",
        "actor": "steward@example.com",
        "created_at": "2026-11-02T15:00:00Z",
    }


def _rename(ticker: str, old: str) -> dict[str, Any]:
    """S28 PR 2 — one standing steward rename (``AdminTickerChangeOut``)."""
    return {
        "id": uid(f"rename-{ticker}"),
        "security_id": uid(f"ours-{ticker}"),
        "old_ticker": old,
        "new_ticker": ticker,
        "cik": "0001990001",
        "actor": "steward@example.com",
        "created_at": "2026-11-02T15:05:00Z",
        "current_ticker": ticker,
        "undoable": True,
    }


def _conflict(
    ticker: str,
    kind: str,
    reading: str,
    *,
    touches: bool = False,
    old: str | None = None,
    owed: bool = False,
    acked: bool = False,
    renamed: bool = False,
    offer: bool = False,
) -> dict[str, Any]:
    """One ``AdminMasterConflictOut`` row (validated with the status body by ``_dump``)."""
    return {
        "key": f"{kind}|0001990001|{ticker}",
        "owed": owed,
        "acknowledgment": _ack(ticker) if acked else None,
        "renamed": _rename(ticker, old or "?") if renamed else None,
        "rename_offer": offer,
        "kind": kind,
        "cik": "0001990001",
        "ticker": ticker,
        "old_ticker": old,
        "name": f"{ticker} Co",
        "detail": f"{kind} {ticker} NOT applied",
        "holders": [
            {"cik": "0001990002", "security_id": uid(f"holder-{ticker}"), "ticker": ticker}
        ],
        "first_seen": "2026-10-25",
        "refreshes_seen": 2,
        "reading": reading,
        "touches_basket": touches,
    }


def status() -> dict[str, Any]:
    """The Admin status: a healthy verdict with one alarm, two missed nights, a last run with four problems and
    two audit rows (one failed), a tape with two stale rows and one newly stale, three splits needing review.
    """
    stale = [
        {
            "security_id": uid("stale", k),
            "ticker": f"TK{k:02d}",
            "edge": "2026-10-30",
            "thesis": "workspace 1a2b3c4d · thesis 5e6f7a8b",
            "kind": "price",
        }
        for k in (1, 2)
    ]
    body = {
        "record": {
            "edge": ASOF,
            "today": "2026-11-09",
            "expected_asof": ASOF,
            "days_behind": 0,
            "stale": False,
            "reason": "current",
            "missed": 2,
            "missed_asofs": ["2026-10-14", "2026-10-15"],
            "daytime_only_asofs": ["2026-10-15"],
            "window_days": 20,
            "partial_nights": [
                {
                    "asof": "2026-10-20",
                    "covered": 4,
                    "expected": 6,
                    "reconstructed_only": 0,
                    "daytime_only": 0,
                    "late": 0,
                }
            ],
            "reconstructed_nights": [],
            "late_only_nights": [],
        },
        "last_run": {
            "ran_at": "2026-11-06T03:30:00Z",
            "finished_at": "2026-11-06T04:10:00Z",
            "duration_s": 2400.0,
            "asof": ASOF,
            "mode": "live",
            "theses": 12,
            "appended": 3,
            "unchanged": 9,
            "withheld": 0,
            "errored": 0,
            "transitions": 1,
            "edgar_fetches": 800,
            "healthy": True,
            "problems": [f"Synthetic problem {k}: " + text(60, k) for k in range(4)],
            "catch_up": False,
            "code_sha": "abc1234",
            "run_kind": "cron",
            "fundamentals_refresh": {"new": 1, "known": 1, "thesis_errors": 0},
            "passenger_failures": [
                {"leg": "fund_radar", "raised": True, "error": "E: x", "errors": 0, "samples": []}
            ],
            "audit": [
                {"check": "on_time_row", "ok": True, "detail": "ok"},
                {"check": "benchmark_tape", "ok": False, "detail": "stale by one session"},
            ],
        },
        "cron": {
            "status": "healthy",
            "detail": "The last pass was clean.",
            "alarms": ["Synthetic alarm: backup is old."],
        },
        "last_backup": {
            "name": "alphadeck_2026-11-06.dump",
            "bytes": 123456,
            "created_at": "2026-11-06T05:00:00Z",
            "labeled": False,
        },
        "tape": {
            "asof": ASOF,
            "ran_at": "2026-11-06T03:50:00Z",
            "stale_days": 3,
            "fund_shares_stale_days": 10,
            "stale": stale,
            "newly_stale": ["TK01 price"],
        },
        "backend_sha": "abc1234",
        "cron_sha": "abc1234",
        "unfinished_run": None,
        "split_defects": {
            "asof": ASOF,
            "ran_at": "2026-11-06T03:55:00Z",
            "window_days": 30,
            "defects": [],
            "settled": [],
            "newly_flagged": [],
            "error": None,
        },
        "price_repairs": {
            "asof": ASOF,
            "ran_at": "2026-11-06T03:56:00Z",
            "probe_evaluated": True,
            "renamed": [
                {
                    "security_id": uid("pr", 1),
                    "ticker": "TK03",
                    "edge": "2026-10-30",
                    "thesis": "Thesis 01",
                    "successor_ticker": "TK03N",
                }
            ],
            "unpriceable": [
                {
                    "security_id": uid("pr", 2),
                    "ticker": "TK04",
                    "edge": None,
                    "thesis": "Thesis 01",
                    "reason": "no vendor symbol",
                }
            ],
            "limitations": [
                {
                    "id": uid("pr-limit", 3),
                    "security_id": uid("pr", 3),
                    "ticker": "TK05",
                    "reason": "synthetic limitation",
                    "basis": "vendor",
                    "created_at": "2026-11-01T12:00:00Z",
                }
            ],
        },
        "splits_needs_review": 3,
        "insider_holds_owed": 2,
        "fundamentals_set_aside": 0,
        "editions_nightly": {
            "line": "Editions: tonight's pages appended.",
            "ran_at": "2026-11-06T04:20:00Z",
            "night": ASOF,
            "attention": False,
        },
        "missing_closes": {
            "asof": ASOF,
            "ran_at": "2026-11-06T03:58:00Z",
            "session": ASOF,
            "is_session": True,
            "judged": 300,
            "line": "All closes present.",
            "missing": [],
            "still_missing": [],
            "loud_lines": [],
            "arrived": [],
            "error": None,
        },
        "editions_cut": {
            "line": "Edition 2 published.",
            "published_at": "2026-11-05T04:00:00Z",
            "number": 2,
            "attention": False,
        },
        "master_refresh": {
            "line": "Master refreshed.",
            "ran_at": "2026-11-01T14:00:00Z",
            "attention": False,
            "refreshed_on": "2026-11-01",
            # S28 — the conflicts, the owed rows first (the API's order), one of each reading the view counts; PR 2:
            # GXRO touches a basket but the steward acknowledged it, SXPN the steward renamed (its Undo listed)
            "conflicts": [
                _conflict("XMPL", "new_company", "possible_successor", touches=True, owed=True),
                _conflict(
                    "GXRO",
                    "rename",
                    "held_by_delisted_row",
                    touches=True,
                    old="GXMNF",
                    acked=True,
                    offer=True,
                ),
                _conflict("SXAT", "new_class", "listed_twice"),
                _conflict("SXPN", "rename", "held_by_delisted_row", old="IXPH", renamed=True),
            ],
            "renames": [_rename("SXPN", "IXPH")],
        },
        "data_tenant_theses": 0,
        "oauth_clients": {"static": 2, "dcr": 1},
        # the standing "Nightly issues" block: one failing leg, one thesis-level count, six refresh failures (more
        # than the default reply shows), one newly missing company and a non-session no-op
        "nightly_issues": {
            "asof": ASOF,
            "passenger_failures": [
                {
                    "leg": "fund_radar",
                    "raised": True,
                    "errors": 0,
                    "passes": 2,
                    "since": "2026-11-05",
                    "sample": "RuntimeError: synthetic",
                }
            ],
            "failed_steps": [
                {
                    "step": "split_list",
                    "what": "Massive.com's split list could not be read",
                    "detail": "HTTP 503",
                    "passes": 1,
                    "since": ASOF,
                }
            ],
            "thesis_fundamentals_errors": 1,
            "thesis_fundamentals_errors_asof": ASOF,
            "skipped_filings_new": [
                {"kind": "form4_unparseable", "label": "Form 4s that could not be read", "new": 2}
            ],
            "fundamentals_not_evaluated_since": None,
            "refresh_failed": [
                {
                    "security_id": uid("nightly-fail", n),
                    "ticker": f"TK{n:02d}",
                    "cik": f"{n:010d}",
                    "since": ASOF,
                    "error": "HTTP 503",
                }
                for n in range(1, 7)
            ],
            "refresh_skipped": [
                {
                    "security_id": uid("nightly-skip", 1),
                    "ticker": "TK08",
                    "cik": "0000000008",
                    "since": ASOF,
                    "error": "another writer holds this company",
                }
            ],
            "newly_missing": [
                {
                    "security_id": uid("nightly-missing", 1),
                    "ticker": "TK09",
                    "cik": "0000000009",
                    "since": ASOF,
                    "last_clean": "2026-11-05",
                }
            ],
            "cron_at_fallback": False,
            "cron_at_configured": None,
            "non_session": {
                "asof": "2026-11-07",
                "at": "2026-11-08T03:30:00Z",
                "shape": "catch-up",
                "run_kind": "cron",
            },
        },
        # the companies SEC has no fundamentals for: a fact, outside the issues block
        "fundamentals_no_sec_facts": {
            "count": 7,
            "companies": [
                {"security_id": uid("no-facts", n), "ticker": f"NF{n:02d}", "cik": None}
                for n in range(1, 8)
            ],
        },
    }
    return _dump(AdminStatusOut, body)


# --- GET /admin/platform-values/queue and /admin/platform-values/{security_id} (Shared facts) ----------------------

# the longest note and the longest located-passage block MEASURED on the fork's candidates (2,034 characters each)
LONGEST_NOTE = 2_034
LONGEST_PASSAGE = 2_034
SHARED_SECURITY_ID = uid(
    "sec", "lookup"
)  # TK01 on the fake ticker resolver (``fixtures.ticker_resolve``)
STEWARD_EMAIL = "steward@example.test"
USER_EMAIL = "user01@example.test"


def _located(n: int, k: int, chars: int) -> dict[str, Any]:
    return {
        "kind": ("cover", "cash-flow", "balance-sheet")[k % 3],
        "source_ref": f"https://www.sec.gov/Archives/edgar/data/{n + 1000}/{n:010d}26000020/doc{k}.htm",
        "anchor": "shares outstanding" if k % 2 == 0 else "net cash used in operating activities",
        "excerpt": text(chars, n + k),
        "offset": 1_200 * (k + 1),
    }


def _cand(
    n: int,
    fact: str,
    *,
    tag: str = "",
    note_chars: int = 400,
    passage_chars: int = 600,
    passages: int = 2,
    flags: tuple[str, ...] = ("stale_share_count",),
    outcome: str = "flag",
    decision: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """One extractor candidate (``PlatformCandidateOut``) for company ``n``."""
    shares = fact == "shares_outstanding"
    row: dict[str, Any] = {
        "id": uid("cand", n, fact, tag),
        "security_id": uid("sec", "shared", n),
        "fact_type": fact,
        "outcome": outcome,
        "reason": None if outcome == "flag" else "no value in the filing",
        "flags": list(flags) if outcome == "flag" else [],
        "source": "10-q-cover" if shares else "10-q",
        "source_ref": f"https://www.sec.gov/Archives/edgar/data/{n + 1000}/{n:010d}26000020/doc.htm",
        "event_date": "2026-10-30",
        "filing_accession": f"{n:010d}-26-000020",
        "filing_accepted": "2026-10-30T20:15:00Z",
        "note": text(note_chars, n) if note_chars else None,
        "located_passages": [_located(n, k, passage_chars) for k in range(passages)],
        "recorded_at": "2026-11-02T09:00:00Z",
        "decision": decision,
    }
    if shares:
        row.update({"shares": 10_000_000.0 + n, "ads_ratio": None, "ads_ratio_status": None})
    else:
        row.update(
            {
                "cash_usd": 4_000_000.0 + n,
                "quarterly_burn_usd": 750_000.0,
                "investments_usd": 1_000_000.0,
                "statement_currency": "USD",
            }
        )
    return row


def _version(n: int, fact: str, i: int, *, ratified_by: str = "auto") -> dict[str, Any]:
    shares = fact == "shares_outstanding"
    row: dict[str, Any] = {
        "id": uid("version", n, fact, i),
        "source": "10-q-cover" if shares else "10-q",
        "source_ref": f"https://www.sec.gov/Archives/edgar/data/{n + 1000}/{n:010d}25000{i:03d}/doc.htm",
        "valid_from": f"2026-0{i % 9 + 1}-15",
        "recorded_at": f"2026-0{i % 9 + 1}-16T09:00:00Z",
        "ratified_by": ratified_by,
        "vouched": None,
        "note": text(120, i),
        "filing_accession": f"{n:010d}-25-{i:06d}",
        "filing_accepted": f"2026-0{i % 9 + 1}-15T20:00:00Z",
        "set_aside": False,
    }
    if shares:
        row.update({"shares": 9_000_000.0 + i, "ads_ratio": None, "ads_ratio_status": None})
    else:
        row.update(
            {
                "cash_usd": 3_000_000.0 + i,
                "quarterly_burn_usd": 600_000.0,
                "currency": "USD",
                "investments_usd": None,
            }
        )
    return row


def _queue_value(n: int, fact: str, **kw: Any) -> dict[str, Any]:
    """A queue row's waiting value: no value shown (awaiting_steward), or the shown value with a newer flag."""
    shown = kw.pop("shown", False)
    cand = _cand(n, fact, **kw)
    if not shown:
        return {"state": "awaiting_steward", "candidate": cand, "value": None}
    return {
        "state": "from_filing",
        "candidate": cand,
        "value": _version(n, fact, 1, ratified_by=STEWARD_EMAIL),
    }


def vendor_filing_search() -> dict[str, Any]:
    """A stored filing search (``VendorFilingSearchOut``) at its largest: found, the five hits the API keeps, each
    with a document link of a real length."""
    return {
        "searched_text": "2,202,429,703",
        "status": "found",
        "reason": None,
        "total_hits": 1207,
        "searched_on": "2026-12-06",
        "hits": [
            {
                "form": "424B5",
                "filed": f"2026-09-{16 - n:02d}",
                "accession": f"0000012345-26-{123 - n:06d}",
                "url": (
                    "https://www.sec.gov/Archives/edgar/data/12345/"
                    f"00000123452600{123 - n:04d}/a-long-exhibit-document-name-ex99-{n}.htm"
                ),
            }
            for n in range(5)
        ],
    }


def vendor_check(*, candidate: bool = True) -> dict[str, Any]:
    """A company's vendor evidence (``VendorShareCheckOut``): the count shown differs from the reading, the waiting
    candidate agrees, and the vendor's number was found in the company's filings. Every field set, the reason at a
    real rule's length, so it is the object at its largest.
    """
    return {
        "vendor": "Massive.com",
        "symbol": "TKTKTK.WS",
        "read_on": "2026-12-05",
        "listed": True,
        "type": "ADRC",
        "active": True,
        "weighted_shares": 2_202_429_703.0,
        "threshold_pct": 1.0,
        "shown": {
            "outcome": "differs",
            "stored_shares": 107_204_419_840.0,
            "shares_per_ads": 4.0,
            "split_factor": 10.0,
            "stored_in_vendor_units": 2_680_110_496.0,
            "gap_pct": 21.688762774580423,
            "kind": None,
            "reason": None,
        },
        "candidate": (
            {
                "outcome": "not_comparable",
                "stored_shares": None,
                "shares_per_ads": None,
                "split_factor": None,
                "stored_in_vendor_units": None,
                "gap_pct": None,
                "kind": "basis_unsettled",
                "reason": text(240),
            }
            if candidate
            else None
        ),
        "filing_search": vendor_filing_search(),
    }


def queue_item(
    n: int,
    *,
    pen_only: bool = False,
    cards: int = 3,
    shares: bool = True,
    cash: bool = True,
    shown: bool = False,
    open_flags: int = 0,
    open_findings: int = 0,
    **kw: Any,
) -> dict[str, Any]:
    """One company of the queue: a waiting share count and/or cash-and-burn (``PlatformQueueItemOut``)."""
    return {
        "security_id": uid("sec", "shared", n),
        "ticker": f"TK{n:02d}",
        "name": f"Company {n:02d}",
        "cards": 0 if pen_only else cards,
        "pen_only": pen_only,
        "waiting_since": f"2026-11-0{n % 9 + 1}T09:00:00Z",
        "shares": _queue_value(n, "shares_outstanding", shown=shown, **kw) if shares else None,
        "cash_burn": _queue_value(n, "cash_burn", shown=shown, **kw) if cash else None,
        "open_flags": open_flags,
        "open_findings": open_findings,
    }


def queue_items(count: int = 6, pen_only: int = 2, **kw: Any) -> list[dict[str, Any]]:
    """The whole queue in the API's order: ``count`` companies, the last ``pen_only`` of them on a pen only.

    Company 2 waits on its share count alone, company 3 shows a value with a newer flag beside it and company 4
    carries two open user flags and nothing waiting."""
    out = []
    for n in range(1, count + 1):
        row_kw = dict(kw)
        if n == 2:
            row_kw["cash"] = False
        if n == 3:
            row_kw["shown"] = True
        item = queue_item(n, pen_only=n > count - pen_only, **row_kw)
        if n == 4:
            item.update({"shares": None, "cash_burn": None, "open_flags": 2})
        out.append(item)
    return out


def _value_matches_flag(value: dict[str, Any] | None, flag: str) -> bool:
    if value is None:
        return False
    if flag == "newer-filing":
        return value.get("value") is not None
    return flag in ((value.get("candidate") or {}).get("flags") or ())


def _flag_counts_for(items: list[dict[str, Any]], slot_key: str) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for item in items:
        val = item.get(slot_key)
        if val is None:
            continue
        seen = set((val.get("candidate") or {}).get("flags") or ())
        if val.get("value") is not None:
            seen.add("newer-filing")
        for f in seen:
            counts[f] = counts.get(f, 0) + 1
    return [
        {"flag": f, "count": c} for f, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


def queue_page(
    items: list[dict[str, Any]],
    *,
    limit: int = 50,
    offset: int = 0,
    pen: str = "after",
    section: str = "all",
    flag: str | None = None,
) -> dict[str, Any]:
    """``GET /admin/platform-values/queue`` over ``items``: the API's ``section``, ``flag`` and ``pen`` filters,
    paging, its two totals, and ``section_counts`` / ``flag_counts`` across non-pen-only companies.
    """
    non_pen = [i for i in items if not i["pen_only"]]
    section_counts = {
        # each company waiting on anything but cash and burn, once (the fixtures' flags are on share counts)
        "facts": sum(
            1
            for i in non_pen
            if i.get("shares") is not None
            or i.get("aged_shares") is not None
            or (i.get("open_flags") or 0) > 0
            or (i.get("open_findings") or 0) > 0
        ),
        "user_flags": sum(1 for i in non_pen if (i.get("open_flags") or 0) > 0),
        "audit_findings": sum(1 for i in non_pen if (i.get("open_findings") or 0) > 0),
        # pen-only companies included, as the API counts this one
        "superseded_findings": sum(1 for i in items if i.get("superseded_findings")),
        "cash_burn": sum(1 for i in non_pen if i.get("cash_burn") is not None),
        "shares_outstanding": sum(1 for i in non_pen if i.get("shares") is not None),
    }
    flag_counts = {
        "cash_burn": _flag_counts_for(non_pen, "cash_burn"),
        "shares_outstanding": _flag_counts_for(non_pen, "shares"),
    }

    def matches(item: dict[str, Any]) -> bool:
        if section == "audit_findings" and not (item.get("open_findings") or 0) > 0:
            return False
        if section == "user_flags" and not (item.get("open_flags") or 0) > 0:
            return False
        if section == "superseded_findings" and not item.get("superseded_findings"):
            return False
        if section == "cash_burn" and item.get("cash_burn") is None:
            return False
        if section == "shares_outstanding" and item.get("shares") is None:
            return False
        if flag is not None:
            if section == "cash_burn":
                return _value_matches_flag(item.get("cash_burn"), flag)
            if section == "shares_outstanding":
                return _value_matches_flag(item.get("shares"), flag)
            return _value_matches_flag(item.get("shares"), flag) or _value_matches_flag(
                item.get("cash_burn"), flag
            )
        return True

    filtered = [i for i in items if matches(i)]
    pen_only_total = sum(1 for i in filtered if i["pen_only"])
    chosen = {
        "after": filtered,
        "only": [i for i in filtered if i["pen_only"]],
        "exclude": [i for i in filtered if not i["pen_only"]],
    }[pen]
    return _dump(
        PlatformQueueOut,
        {
            "items": chosen[offset : offset + limit],
            "total": len(filtered),
            "pen_only_total": pen_only_total,
            "section_counts": section_counts,
            "flag_counts": flag_counts,
        },
    )


def _decision(n: int, i: int, action: str, **over: Any) -> dict[str, Any]:
    return {
        "id": uid("decision", n, i),
        "action": action,
        "candidate_id": None,
        "fact_id": None,
        "revokes": None,
        "reason": text(90, i),
        "decided_by": STEWARD_EMAIL,
        "recorded_at": f"2026-10-{i % 27 + 1:02d}T10:00:00Z",
        "undone": False,
        **over,
    }


def _user_flag(n: int, i: int, fact: str, cand: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": uid("flag", n, i),
        "value_type": fact,
        "user_email": USER_EMAIL,
        "note": "Synthetic user note: " + text(500, i),
        "opened_at": f"2026-11-0{i % 9 + 1}T12:00:00Z",
        "first_opened_at": f"2026-11-0{i % 9 + 1}T12:00:00Z",
        "current_when_flagged": "awaiting",
        "seen_value": None,
        "seen_candidate": cand,
        "closed_at": None,
        "can_reopen": False,
    }


def _audit_finding(n: int, i: int, cand: dict[str, Any]) -> dict[str, Any]:
    """An open share-count audit finding: raised under the steward who ran the audit, its note the findings."""
    return {
        **_user_flag(n, i, "shares_outstanding", cand),
        "id": uid("finding", n, i),
        "origin": "audit",
        "user_email": STEWARD_EMAIL,
        "note": "Audit: synthetic findings " + text(300, i),
    }


def company(
    n: int = 1,
    *,
    candidates: int = 6,
    versions: int = 4,
    decisions: int = 7,
    passages: int = 2,
    passage_chars: int = 600,
    note_chars: int = 400,
    open_flags: int = 2,
    open_findings: int = 0,
    attempts: int = 4,
) -> dict[str, Any]:
    """The company page of company ``n`` (``CompanyValuesOut``): its share count awaits the steward with no value
    shown, its cash-and-burn shows a value with a newer flag pending beside it and a pin; every user flag carries an
    email (the view drops it), and so does every open audit finding (its steward's; none by default).
    """
    kw = {"passages": passages, "passage_chars": passage_chars, "note_chars": note_chars}
    shares_wait = _cand(n, "shares_outstanding", tag="wait", **kw)
    cash_pending = _cand(n, "cash_burn", tag="pending", **kw)
    older = [
        _cand(n, "shares_outstanding", tag=f"old{k}", **{**kw, "passages": 1})
        for k in range(candidates - 1)
    ]
    cash_older = [
        _cand(
            n,
            "cash_burn",
            tag=f"old{k}",
            decision=_decision(n, k, "approve"),
            **{**kw, "passages": 1},
        )
        for k in range(candidates - 1)
    ]
    values = [_version(n, "cash_burn", i, ratified_by="auto") for i in range(versions)]
    flags = [
        _user_flag(n, i, "shares_outstanding" if i % 2 == 0 else "cash_burn", shares_wait)
        for i in range(open_flags)
    ]
    findings = [_audit_finding(n, i, shares_wait) for i in range(open_findings)]
    body = {
        "security_id": uid("sec", "lookup") if n == 1 else uid("sec", "shared", n),
        "ticker": f"TK{n:02d}",
        "name": f"Company {n:02d}",
        "shares": {
            "fact_type": "shares_outstanding",
            "state": "awaiting_steward",
            "reason": None,
            "ratifier": None,
            "pinned": False,
            "value": None,
            "awaiting": shares_wait,
            "pending": None,
            "versions": [],
            "candidates": [shares_wait, *older],
            "decisions": [],
            "pin": None,
        },
        "cash_burn": {
            "fact_type": "cash_burn",
            "state": "from_filing",
            "reason": None,
            "ratifier": "machine",
            "pinned": True,
            "value": values[-1] if values else None,
            "awaiting": None,
            "pending": cash_pending,
            "versions": values,
            "candidates": [cash_pending, *cash_older],
            "decisions": [
                _decision(n, i, "approve" if i % 2 else "dismiss") for i in range(decisions)
            ],
            "pin": {
                "action": "pin",
                "decided_by": STEWARD_EMAIL,
                "note": "Synthetic pin note.",
                "recorded_at": "2026-10-01T10:00:00Z",
            },
        },
        "attempts": [
            {
                "id": uid("attempt", n, i),
                "recorded_at": f"2026-11-0{i % 9 + 1}T03:00:00Z",
                "run_kind": "nightly",
                "status": "error" if i == 0 else "done",
                "shares_reason": None,
                "cash_reason": None,
                "error": text(200, i) if i == 0 else None,
                "detail": None,
            }
            for i in range(attempts)
        ],
        "flags": {
            "open": flags,
            "closed": [],
            "closed_total": 3,
            "closed_offset": 0,
            "closed_limit": 20,
        },
        "findings": {
            "open": findings,
            "closed": [],
            "closed_total": 1,
            "closed_offset": 0,
            "closed_limit": 20,
        },
    }
    return _dump(CompanyValuesOut, body)


# --- GET /admin/insider-holds (Held insider rows) -----------------------------------------------------------------

HOLD_BUCKETS = (
    "owed",
    "placed_by_rule",
    "filer_corrected",
    "decided",
    "dismissed",
    "amendment_row",
)
HOLD_BUCKET_WORDS = {
    "owed": "owed your decision",
    "placed_by_rule": "placed by rule (counted from the filing night)",
    "filer_corrected": "corrected by the filer",
    "decided": "decided",
    "dismissed": "dismissed",
    "amendment_row": "held in a Form 4/A (cannot be applied yet)",
}


def _hold_decision(n: int, i: int, action: str, **over: Any) -> dict[str, Any]:
    return {
        "id": uid("hold-decision", n, i),
        "action": action,
        "ratified_date": "2026-10-20" if action == "approve" else None,
        "reason": "Synthetic reason: " + text(300, i),
        "recorded_at": f"2026-11-0{i % 9 + 1}T15:00:00Z",
        "basis": f"steward:{action}",
        "revokes": None,
        "decided_by": {"user_id": uid("steward"), "display_name": "Steward 01"},
        **over,
    }


def hold(n: int, bucket: str, *, ticker: int | None = None, seq: int = 1) -> dict[str, Any]:
    """One held Form 4 row of company ``ticker`` (default ``n``) in ``bucket`` (``AdminInsiderHoldOut``)."""
    company_n = ticker or n
    accession = f"{1_000_000_000 + n}-26-{n:06d}"
    reason = "after_filing"
    row: dict[str, Any] = {
        "hold_id": uid("hold", n, seq),
        "security_id": uid("sec", "hold", company_n),
        "ticker": f"TK{company_n:02d}",
        "company_name": f"Company {company_n:02d}",
        "accession": accession,
        "txn_seq": seq,
        "form": "4",
        "reason": reason,
        "reason_words": reason_words(reason),
        "row": {
            "insider_name": f"Insider {n:02d}",
            "insider_role": "Chief Executive Officer",
            "txn_code": "P",
            "shares": 1_000.0 + n,
            "price": 2.5,
            "usd": 2_500.0 + n,
        },
        "date_as_filed": "10/31/2027",
        "period_of_report_as_filed": "10/31/2026",
        "signature_date_as_filed": "11/02/2026",
        "filed": "2026-11-02",
        "accepted": "2026-11-02T21:30:00Z",
        "bucket": bucket,
        "why": None,
        "filing_night": None,
        "suggested_date": "2026-10-31",
        "agrees": True,
        "suggestion_basis": "period_of_report",
        "suggestion_words": "2026-10-31: the filing's period of report; " + text(700, n),
        "window_from": "2026-10-31",
        "window_to": "2026-11-02",
        "copies": [],
        "market_date": "2026-11-02",
        "owed_why": None,
        "decision": None,
        "history": [],
        "filing_url": f"https://www.sec.gov/Archives/edgar/data/{company_n + 1000}/{accession.replace('-', '')}/",
    }
    if bucket == "owed":
        row["owed_why"] = "Filed late, so the rule cannot place it: " + text(300, n)
    elif bucket == "placed_by_rule":
        row["filing_night"] = "2026-11-02"
    elif bucket == "filer_corrected":
        row["why"] = "The filer's Form 4/A replaced this row: " + text(300, n)
    elif bucket in ("decided", "dismissed"):
        action = "approve" if bucket == "decided" else "dismiss"
        first = _hold_decision(n, 1, action)
        row["decision"] = first
        row["history"] = [first]
    return row


def holds(
    owed: int = 3,
    placed: int = 2,
    filer: int = 1,
    decided: int = 1,
    dismissed: int = 1,
    amendment: int = 1,
) -> dict[str, Any]:
    """The Held insider rows panel: the buckets in the API's order, their counts and the backend's words."""
    sizes = dict(
        zip(HOLD_BUCKETS, (owed, placed, filer, decided, dismissed, amendment), strict=True)
    )
    n = 0
    body: dict[str, Any] = {}
    for bucket in HOLD_BUCKETS:
        rows = []
        for _ in range(sizes[bucket]):
            n += 1
            rows.append(hold(n, bucket))
        body[bucket] = rows
    body["counts"] = sizes
    body["bucket_words"] = dict(HOLD_BUCKET_WORDS)
    body["total"] = sum(sizes.values())
    return _dump(AdminInsiderHoldsOut, body)


def holds_on_one_ticker(rows: int = 18) -> dict[str, Any]:
    """``rows`` held rows all on TK01 (the MEASURED most on one company is 18), across the buckets: every fifth
    is decided and carries a two-step history."""
    sizes = dict.fromkeys(HOLD_BUCKETS, 0)
    body: dict[str, Any] = {b: [] for b in HOLD_BUCKETS}
    for k in range(rows):
        bucket = "decided" if k % 5 == 4 else "owed"
        row = hold(100 + k, bucket, ticker=1, seq=k + 1)
        if bucket == "decided":
            row["history"].append(
                _hold_decision(100 + k, 2, "revoke", revokes=row["decision"]["id"])
            )
        body[bucket].append(row)
        sizes[bucket] += 1
    body["counts"] = sizes
    body["bucket_words"] = dict(HOLD_BUCKET_WORDS)
    body["total"] = rows
    return _dump(AdminInsiderHoldsOut, body)


# --- GET /admin/onboarding (Onboarding) ---------------------------------------------------------------------------

ONBOARD_LEGS = ["price", "form4", "filings"]


def _onboard(i: int, status: str, **over: Any) -> dict[str, Any]:
    return {
        "security_id": uid("sec", "admin-onboard", i),
        "ticker": f"TK{i + 1:02d}",
        "name": f"Company {i + 1:02d} synthetic onboarding name",
        "status": status,
        "legs_done": over.pop("legs_done", ONBOARD_LEGS[:2]),
        "attempts": over.pop("attempts", 1),
        "last_error": over.pop("last_error", None),
        "source": "promote",
        "in_live_basket": True,
        "parked": False,
        "enqueued_at": f"{ASOF}T21:00:00Z",
        "last_attempt_at": over.pop("last_attempt_at", f"{ASOF}T21:30:00Z"),
        "finished_at": over.pop("finished_at", None),
    }


def admin_onboarding(pending: int = 116, failed: int = 3, recent: int = 20) -> dict[str, Any]:
    """The shared onboarding queue as ``GET /admin/onboarding`` serves it: ``failed`` failed names first, then one
    in progress, then the rest queued (the MEASURED fork has 116 pending names); ``recent`` done names.
    """
    names = [
        _onboard(i, "failed", attempts=3, last_error="Synthetic: " + text(210, i))
        for i in range(failed)
    ]
    names.append(_onboard(failed, "in_progress", legs_done=ONBOARD_LEGS[:1]))
    names += [
        _onboard(i, "queued", legs_done=[], attempts=0, last_attempt_at=None)
        for i in range(failed + 1, pending)
    ]
    done = [
        _onboard(
            500 + k,
            "done",
            legs_done=ONBOARD_LEGS,
            finished_at=f"{ASOF}T20:{k:02d}:00Z",
            last_error=text(120, k) if k == 3 else None,
        )
        for k in range(recent)
    ]
    return _dump(
        OnboardingReadoutOut,
        {
            "counts": {
                "queued": max(pending - failed - 1, 0),
                "in_progress": 1,
                "failed": failed,
                "done": 1_325,
                "parked": 0,
            },
            "pending": names[:pending],
            "recent_done": done,
            "last_run": {
                "started_at": f"{ASOF}T20:00:00Z",
                "finished_at": f"{ASOF}T20:20:00Z",
                "status": "ok",
                "run_kind": "onboarding",
                "stopped": "done",
                "detail": None,
                "counts": {"done": 20, "failed": failed, "requeued": 1},
            },
            "window": "refuses 21:30 to 23:30 ET",
            "stalled": None,
            "paused": None,
            "history_legs": list(ONBOARD_LEGS),
        },
    )


# --- GET /admin/status with a full Price feed repairs panel ---------------------------------------------------------


def _probe(symbol: str, *, verified: bool, error: str | None = None) -> dict[str, Any]:
    """One EDGAR-listed symbol as the splice probe judged it: verified = at least 5 shared dates within 1%."""
    return {
        "symbol": symbol,
        "verified": verified,
        "overlap": 0 if error else (250 if verified else 3),
        "ratio": None if error else (1.0 if verified else 0.62),
        "bars": 0 if error else 240,
        "last_bar": None if error else "2026-11-05",
        "error": error,
    }


def _repair_thesis(n: int) -> list[dict[str, Any]]:
    return [{"id": uid("thesis", "repair", n), "name": "Thesis 01"}]


def _renamed(n: int, *, verified: bool, probed: bool = True) -> dict[str, Any]:
    ticker = f"TK{n:02d}"
    candidates = [_probe(f"{ticker}N", verified=verified)] if probed else []
    if probed and not verified:
        candidates.append(_probe(f"{ticker}X", verified=False, error="vendor 404"))
    return {
        "security_id": uid("repair", "renamed", n),
        "ticker": ticker,
        "edge": "2026-10-30",
        "theses": _repair_thesis(n),
        "edgar_tickers": [f"{ticker}N"],
        "edgar_name": f"Company {n:02d} Renamed Inc.",
        "former_names": [
            {"name": f"Company {n:02d} Inc.", "since": "2019-01-01", "until": "2026-09-30"}
        ],
        "name_change_filings": [{"filed": "2026-10-02", "accession": f"{n:010d}-26-000031"}],
        "candidates": candidates,
        "recommended": candidates[0]["symbol"] if probed and verified else None,
        "probed": probed,
        "price_symbol": ticker,
        "change": None,
        # W6-4 — the first renamed name is delisted on Massive.com (a measured shape); the rest carry none
        "massive_ref": (
            _massive_ref(ticker, active=False, delisted_utc="2026-11-03") if n == 1 else None
        ),
    }


def _massive_ref(symbol: str, **kw: Any) -> dict[str, Any]:
    """W6-4 — Massive.com's reference evidence on a stale row, as ``AdminMassiveRefOut`` serves it."""
    return {
        "symbol": symbol,
        "read_on": "2026-11-05",
        "listed": True,
        "active": True,
        "type": "CS",
        "delisted_utc": None,
        "traded_on": None,
        **kw,
    }


def _deregistered(n: int) -> dict[str, Any]:
    """W4-2 — the Form 15 and the 8-K event before it, as ``AdminDeregistrationOut`` serves them."""
    cik = 9_999_000 + n
    return {
        "form": "15-12G",
        "filed": "2026-10-20",
        "accession": f"{n:010d}-26-000052",
        "filing_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{n:010d}26000052/",
        "events": [
            {
                "form": "8-K",
                "filed": "2026-10-14",
                "accession": f"{n:010d}-26-000051",
                "items": ["2.01", "3.03", "5.01"],
                "item_titles": [
                    "Completion of Acquisition or Disposition of Assets",
                    "Material Modification to Rights of Security Holders",
                    "Changes in Control of Registrant",
                ],
                "filing_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{n:010d}26000051/",
            }
        ],
    }


def _unpriceable(n: int) -> dict[str, Any]:
    """A never-priced name. The first (``n == 20``) is an ADR member whose EDGAR list also carries a foreign
    ordinary line the never-priced probe fetched (W4-1): never recommended, the classes differ. The second
    (``n == 21``, EDGAR lists nothing) deregistered: a Form 15 after an acquisition's 8-K (W4-2)."""
    adr = n == 20
    candidates = [
        {
            **_probe("TKTAF", verified=False),
            "overlap": 0,
            "ratio": None,
            "listing_class": "ordinary",
        }
    ]
    return {
        "security_id": uid("repair", "unpriceable", n),
        "ticker": f"TK{n:02d}",
        "theses": _repair_thesis(n),
        "edgar_tickers": [f"TK{n:02d}", "TKTAF"] if adr else [] if n % 2 else [f"TK{n:02d}.TO"],
        "vendor_error": "404 Not Found: " + text(120, n),
        "price_symbol": None,
        "change": None,
        "member_class": "adr" if adr else None,
        "candidates": candidates if adr else [],
        "recommended": None,
        "probed": adr,
        "deregistered": _deregistered(n) if n == 21 else None,
        # W6-4 — Massive.com lists no such ticker for the third (TMRC's measured 404)
        "massive_ref": (
            _massive_ref(f"TK{n:02d}", listed=False, active=None, type=None) if n == 22 else None
        ),
    }


def _successor(n: int, *, recommended: bool) -> dict[str, Any]:
    cik = f"{1_000_000 + n:010d}"
    new = f"{2_000_000 + n:010d}"
    candidates = [
        {
            "cik": new,
            "matched_on": [f"TK{n:02d}"],
            "entity_name": f"Company {n:02d} Holdings plc",
            "edgar_tickers": [f"TK{n:02d}"],
            "former_names": [],
            "succession_filings": [
                {
                    "form": "8-K12B",
                    "filed": "2026-09-20",
                    "accession": f"{n:010d}-26-000041",
                    "items": [],
                }
            ],
            "identity_read": True,
            "recent_foreign_form": "20-F",
            "files_domestic_forms": False,
            "incorporation": "L3",
            "error": None,
        }
    ]
    if not recommended:  # SEC's map names two registrants: shown, never adoptable
        candidates.append({**candidates[0], "cik": f"{3_000_000 + n:010d}", "identity_read": False})
    return {
        "security_id": uid("repair", "successor", n),
        "ticker": f"TK{n:02d}",
        "theses": _repair_thesis(n),
        "stored_cik": cik,
        "master_name": f"Company {n:02d} Inc.",
        "old_entity_name": f"Company {n:02d} Inc.",
        "old_former_names": [],
        "deregistrations": [
            {
                "form": "15-12B",
                "filed": "2026-09-15",
                "accession": f"{n:010d}-26-000040",
                "items": [],
            }
        ],
        "candidates": candidates,
        "recommended": new if recommended else None,
        "current_cik": cik,
        "change": None,
    }


def _predecessor(n: int, *, recommended: bool, state: str = "owed") -> dict[str, Any]:
    """S31 — a successor issuer with no linked predecessor: one sibling row on a CIK SEC no longer lists (it
    qualifies and is recommended), or none (predecessor unknown). ``state`` (S31 relevance): ``owed`` (loud),
    ``stale`` / ``own`` (quieted by the rules), ``acked`` (the steward's "No link needed"), ``wrong`` (its own Form 15
    after its succession report: loud)."""
    new = f"{2_000_000 + n:010d}"
    old = f"{1_000_000 + n:010d}"
    candidates = (
        [
            {
                "cik": old,
                "security_id": uid("repair", "predecessor-sibling", n),
                "ticker": f"TK{n:02d}",
                "master_name": f"Company {n:02d} Inc.",
                "listed": [],
                "qualifies": True,
                "entity_name": f"Company {n:02d} Inc.",
                "former_names": [],
                "deregistrations": [
                    {
                        "form": "15-12B",
                        "filed": "2026-09-25",
                        "accession": f"{n:010d}-26-000042",
                        "items": [],
                    }
                ],
                "error": None,
            }
        ]
        if recommended
        else []
    )
    return {
        "security_id": uid("repair", "predecessor", n),
        "ticker": f"TK{n:02d}",
        "theses": _repair_thesis(n),
        "member_cik": new,
        "master_name": f"Company {n:02d} Holdings plc",
        "succession_filings": [
            {
                "form": "8-K12B",
                "filed": "2026-09-20",
                "accession": f"{n:010d}-26-000041",
                "items": [],
            }
        ],
        "candidates": candidates,
        "recommended": old if recommended else None,
        "current_cik": new,
        "linked": None,
        **_predecessor_state(n, new, state),
    }


def _predecessor_state(n: int, cik: str, state: str) -> dict[str, Any]:
    if state == "stale":
        return {
            "relevant": False,
            "relevance_days": 1461,
            "quiet_reason": "stale_report",
            "owed": False,
        }
    if state == "own":
        own = {
            "form": "10-K",
            "filed": "2025-03-01",
            "accession": f"{n:010d}-25-000001",
            "items": [],
        }
        return {"quiet_reason": "own_history", "own_history": own, "owed": False}
    if state == "acked":
        ack = {
            "id": uid("repair", "predecessor-ack", n),
            "security_id": uid("repair", "predecessor", n),
            "member_cik": cik,
            "succession_accession": f"{n:010d}-26-000041",
            "reason": "Synthetic reason: no link needed.",
            "actor": "steward@test.invalid",
            "created_at": "2026-10-21T12:00:00Z",
        }
        return {"acknowledgment": ack, "owed": False}
    if state == "wrong":
        exit_ = {
            "form": "15-12B",
            "filed": "2026-10-01",
            "accession": f"{n:010d}-26-000043",
            "items": [],
        }
        return {"wrong_direction": True, "exit_filing": exit_, "recommended": None}
    return {}


def status_with_price_repairs(
    renamed: int = 3,
    unpriceable: int = 4,
    successor: int = 2,
    closed: int = 2,
    predecessor: int = 0,
    predecessor_states: tuple[str, ...] = (),
) -> dict[str, Any]:
    """``GET /admin/status`` with a full Price feed repairs panel: ``renamed`` names (the first has a verified
    successor symbol, the second a probe that verified none, the rest were not probed), ``unpriceable`` names never
    priced, ``successor`` members that re-filed under a new CIK (the first has one recommended, the second an
    ambiguous map), ``closed`` names that stopped trading, one acknowledged name and one known feed limitation.
    """
    body = status()
    body["price_repairs"] = {
        "asof": ASOF,
        "ran_at": "2026-11-06T03:56:00Z",
        "probe_evaluated": True,
        "probe_error": None,
        "renamed": [_renamed(n, verified=n == 1, probed=n <= 2) for n in range(1, renamed + 1)],
        "unpriceable": [_unpriceable(20 + n) for n in range(unpriceable)],
        "acknowledged": [
            {
                "id": uid("repair", "ack", 1),
                "security_id": uid("repair", "ack-security", 1),
                "ticker": "TK30",
                "action": "acknowledge",
                "reason": "Synthetic reason: kept unpriced.",
                "basis": "operator:acknowledge",
                "created_at": "2026-10-20T12:00:00Z",
                "still_unpriceable": True,
            }
        ],
        "closed": [
            {
                "security_id": uid("repair", "closed", n),
                "ticker": f"TK{40 + n}",
                "edge": "2026-09-30",
                "thesis": "Thesis 01",
                "kind": "price",
                "closed_at": "2026-10-01",
                "renamed": False,
                "edgar_tickers": [],
                "unpriceable": False,
                "acknowledged": False,
            }
            for n in range(closed)
        ],
        "applied": [],
        "expected_misses": closed + 1,
        "successor_asof": ASOF,
        "successor_evaluated": True,
        "successor_error": None,
        "successor": [_successor(50 + n, recommended=n == 0) for n in range(successor)],
        "cik_applied": [],
        "predecessor": [_predecessor(60 + n, recommended=n == 0) for n in range(predecessor)]
        + [
            _predecessor(70 + n, recommended=False, state=st)
            for n, st in enumerate(predecessor_states)
        ],
        "predecessor_linked": [],
        "limitations": status()["price_repairs"]["limitations"],
    }
    return _dump(AdminStatusOut, body)


def share_audit_row(n: int, **over: Any) -> dict[str, Any]:
    """One must-see value of the share-count audit's stored run (synthetic)."""
    return {
        "security_id": uid(f"sec-{n}"),
        "ticker": f"TK{n:02d}",
        "name": f"Company {n:02d}",
        "value_text": f"{n * 1_000_000:,}",
        "as_of": "2025-12-31",
        "set_by": "machine",
        "reason": "the stored ADS ratio of 1 has evidence against it in the filing",
        "evidence": "ads-one-unproven: " + text(600, n),
        "changed": False,
        "kept": False,
        "user_flag": False,
        "card": "on_card",
        "owed": True,
        **over,
    }


def share_audit(must_see: int = 2, **over: Any) -> dict[str, Any]:
    """``GET /admin/share-audit``: a fresh stored run with ``must_see`` owed rows."""
    rows = [share_audit_row(n) for n in range(1, must_see + 1)]
    return _dump(
        ShareAuditOut,
        {
            "state": "ok",
            "ran_at": "2026-11-06T04:05:00Z",
            "market_day": "2026-11-05",
            "code_sha": "abc1234",
            "stale": False,
            "summary": (
                "The share-count audit last ran 2026-11-05 23:05 EST: 40 share counts checked; "
                f"{must_see} may show a wrong number, 1 needs a reader, 30 quiet, 3 could not be checked, "
                "0 kept after an audit."
            ),
            "counts": {"audited": 40, "loud": 33, "must_see": must_see, "needs_reader": 1, "quiet": 30,
                       "unaudited": 3, "kept": 0},
            "must_see": rows,
            "must_see_total": must_see,
            "must_see_listed": must_see,
            "raisable": must_see,
            "can_raise": must_see > 0,
            "needs_reader_total": 1,
            "unaudited_total": 3,
            **over,
        },
    )  # fmt: skip

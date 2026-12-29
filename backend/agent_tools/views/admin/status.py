"""``get_admin_status``: the steward's Admin status (``GET /admin/status``, undated, read live).

The default reply is the verdict and the counts: the cron verdict and alarms, the record's edge,
the passes, the newest backup, the jobs, the panel counts and the "Nightly issues" block. A
``section`` pages one panel's rows in the API's order. Every value is copied from the API's JSON; a
thesis outside the caller's workspace arrives masked. A health readout: it never feeds a call.
"""

from __future__ import annotations

from typing import Any

from ...budget import TrimRule, fit
from .common import BUDGET, ResearchRequest, ViewError, head, header, paged

SECTIONS = (
    ("tape", None),
    ("price_repairs", None),
    ("split_defects", None),
    ("missing_closes", None),
    ("master_refresh", None),
    ("nightly_issues", None),
    ("no_sec_facts", None),
    ("record", None),
    ("run", None),
)

RECORD_KEYS = ("edge", "today", "expected_asof", "days_behind", "stale", "reason", "missed")
RUN_KEYS = (
    "ran_at",
    "finished_at",
    "duration_s",
    "asof",
    "mode",
    "run_kind",
    "theses",
    "appended",
    "unchanged",
    "withheld",
    "errored",
    "transitions",
    "healthy",
    "catch_up",
    "code_sha",
    "fundamentals_refresh",
    "passenger_failures",
)
# what could not be read: copied only when there is any
RUN_UNREAD = ("passenger_failures_unreadable",)
CROSSCHECK_UNREAD = ("unreadable", "carried_unreadable")
CONFLICTS_UNREAD = (
    "conflicts_unreadable",
    "conflicts_newer_unreadable",
    "successor_scan_unread",
)
ROW_UNREAD = ("evidence_unreadable", "unreadable")
REPAIRS_UNREAD = ("successor_unreadable", "predecessor_unreadable", "auto_adopt_unreadable")
# a newer run whose record could not be read or saved: what is shown is an earlier run's
LINE_UNREAD = ("unreadable", "newer_unreadable", "unsaved_at")
PANEL_UNREAD = ("unreadable", "newer_unreadable")
SCALARS = (
    "splits_needs_review",
    "insider_holds_owed",
    "fundamentals_set_aside",
    "data_tenant_theses",
    "oauth_clients",
)
LINES = {
    "editions_nightly": ("line", "attention"),
    "missing_closes": ("line", "loud_lines", "filled_line", "filled_loud", "reread_line"),
    "editions_cut": ("line", "attention"),
    "master_refresh": ("line", "attention"),
}
PRICE_REPAIR_LISTS = (
    "renamed",
    "unpriceable",
    "acknowledged",
    "closed",
    "applied",
    "successor",
    "cik_applied",
    "predecessor",
    "predecessor_linked",
    "limitations",
)
# the company-list conflicts: the first rows ride the default reply's master_refresh line
CONFLICTS_SHOWN = 3
CONFLICT_KEYS = (
    "kind",
    "cik",
    "ticker",
    "old_ticker",
    "reading",
    "touches_basket",
    "owed",
    "rename_offer",
    "first_seen",
    "refreshes_seen",
)
MISSED_SHOWN = 10
# the "Nightly issues" block: the first companies each fundamentals flag holds (the rest with section=nightly_issues)
NIGHTLY_COMPANIES_SHOWN = 5
NIGHTLY_SCALARS = (
    "asof",
    "thesis_fundamentals_errors",
    "thesis_fundamentals_errors_asof",
    "fundamentals_not_evaluated_since",
    "late_steps_unfinished_asof",
    "cron_at_fallback",
    "non_session",
    "missing_closes",
    "filled_closes",
)
# every text the view copies from the block is cut to a fixed length (the API bounds them too; the view does not
# trust an older backend), and the passenger legs are capped, so the default reply fits on the worst night
NIGHTLY_LEGS_SHOWN = 8
NIGHTLY_TEXT_CHARS = {
    "leg": 60,
    "sample": 120,
    "step": 40,
    "what": 160,
    "detail": 160,
    "error": 160,
    "cron_at_configured": 40,
    "missing_closes": 200,
    "filled_closes": 200,
    "ticker": 20,
    "cik": 20,
    "security_id": 40,
    "shape": 20,
    "run_kind": 20,
    "decided": 20,
}
READ_ERROR_LINE = "part of this block could not be read"
NEWLY_STALE_SHOWN = 10
PROBLEMS_SHOWN = 3
STALE_LINES_SHOWN = 5
# W6-3a — the Massive.com tape cross-check's scalars (``missing_closes.crosscheck``); its rows page as a list
CROSSCHECK_KEYS = (
    "session",
    "status",
    "note",
    "error",
    "massive_status",
    "tolerance",
    "judged",
    "compared",
    "agree",
    "by_quote",
    "disagree",
    "one_source",
    "vendor_gap",
    "no_trade",
    "unmapped",
    "no_close",
    "massive_unreadable",
    "quote_unreadable",
    "line",
    "disagree_line",
    "stale_lines",
    "earlier",
    "earlier_line",
    "earlier_error",
)


def _pick(row: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: row.get(k) for k in keys}


def _unread(row: dict[str, Any], keys: tuple[str, ...] = ("unreadable",)) -> dict[str, Any]:
    """What could not be read, each only when there is any."""
    return {k: row[k] for k in keys if row.get(k)}


def _read_row(row: Any) -> Any:
    """A panel row without its zero counts of what could not be read; anything else is copied whole."""
    if not isinstance(row, dict):
        return row
    return {k: v for k, v in row.items() if v or k not in ROW_UNREAD}


def _audit(audit: list[dict[str, Any]] | None) -> dict[str, Any]:
    """The self-audit as counts: how many checks, how many FAILED (``ok`` false; null = not applicable) and the
    failed checks' names."""
    checks = audit or []
    failed = [c for c in checks if c.get("ok") is False]
    return {
        "checks": len(checks),
        "failed": len(failed),
        "failed_checks": [c.get("check") for c in failed],
    }


def _record(record: dict[str, Any]) -> dict[str, Any]:
    out = _pick(record, RECORD_KEYS)
    head(out, "missed_asofs", record.get("missed_asofs"), MISSED_SHOWN)
    out["window_days"] = record.get("window_days")
    for key in ("partial_nights", "reconstructed_nights", "late_only_nights"):
        out[key] = len(record.get(key) or [])
    return out


def _last_run(run: dict[str, Any] | None) -> dict[str, Any] | None:
    if run is None:
        return None
    out = _pick(run, RUN_KEYS)
    out.update(_unread(run, RUN_UNREAD))
    head(out, "problems", run.get("problems"), PROBLEMS_SHOWN)
    out["audit"] = _audit(run.get("audit"))
    return out


def _cut(row: Any) -> Any:
    """A row (or a scalar text) with every known text field cut to ``NIGHTLY_TEXT_CHARS`` on one line."""
    if not isinstance(row, dict):
        return row
    out = dict(row)
    for key, chars in NIGHTLY_TEXT_CHARS.items():
        if isinstance(out.get(key), str):
            out[key] = " ".join(out[key].split())[:chars]
    return out


def _nightly_scalars(block: dict[str, Any]) -> dict[str, Any]:
    out = _pick(block, NIGHTLY_SCALARS)
    out["non_session"] = _cut(out.get("non_session"))
    for key in ("cron_at_configured", "missing_closes", "filled_closes"):
        out.update(_cut({key: block.get(key)}))
    legs = [_cut(x) for x in block.get("passenger_failures") or [] if isinstance(x, dict)]
    head(out, "passenger_failures", legs, NIGHTLY_LEGS_SHOWN)
    # the pass's own steps that failed: a fixed few, present only when there is one
    steps = [_cut(x) for x in block.get("failed_steps") or [] if isinstance(x, dict)]
    if steps:
        out["failed_steps"] = steps[:NIGHTLY_LEGS_SHOWN]
    if block.get("read_error"):
        out["read_error"] = READ_ERROR_LINE
    return out


def _companies(rows: Any) -> list[Any]:
    return [_cut(r) for r in rows or [] if isinstance(r, dict)]


def _nightly(block: dict[str, Any] | None) -> dict[str, Any] | None:
    """The standing "Nightly issues" block (null when nothing is true): every scalar, the passenger legs (capped),
    one plain line when part of the block could not be read, the first companies of each fundamentals flag with
    their totals, and the new skipped-filing losses by kind. Texts are cut."""
    if not isinstance(block, dict):
        return None
    out = _nightly_scalars(block)
    head(out, "refresh_failed", _companies(block.get("refresh_failed")), NIGHTLY_COMPANIES_SHOWN)
    head(out, "refresh_skipped", _companies(block.get("refresh_skipped")), NIGHTLY_COMPANIES_SHOWN)
    head(out, "newly_missing", _companies(block.get("newly_missing")), NIGHTLY_COMPANIES_SHOWN)
    # the loss kinds of skipped filing with new filings on the newest pass: a few kinds, each a count
    out["skipped_filings_new"] = [
        {"kind": str(k.get("kind"))[:60], "label": str(k.get("label"))[:120], "new": k.get("new")}
        for k in block.get("skipped_filings_new") or []
        if isinstance(k, dict)
    ]
    return out


def _default(payload: dict[str, Any], req: ResearchRequest) -> dict[str, Any]:
    reply = header(req)
    # the parts whose read failed: each is null below, and null elsewhere means there is nothing to show
    if payload.get("unread"):
        reply["unread"] = payload["unread"]
    reply["cron"] = payload.get("cron")
    reply["record"] = _record(payload.get("record") or {})
    reply["last_run"] = _last_run(payload.get("last_run"))
    reply.update(_unread(payload, ("runs_unreadable",)))
    reply["unfinished_run"] = payload.get("unfinished_run")
    reply["backend_sha"] = payload.get("backend_sha")
    reply["cron_sha"] = payload.get("cron_sha")
    reply["last_backup"] = payload.get("last_backup")
    reply["nightly_issues"] = _nightly(payload.get("nightly_issues"))
    # the companies SEC has no fundamentals for: a fact, outside the issues block (null when none)
    no_facts = payload.get("fundamentals_no_sec_facts")
    if isinstance(no_facts, dict):
        out = {"count": no_facts.get("count")}
        head(out, "companies", _companies(no_facts.get("companies")), NIGHTLY_COMPANIES_SHOWN)
        reply["fundamentals_no_sec_facts"] = out
    else:
        reply["fundamentals_no_sec_facts"] = None
    tape = payload.get("tape")
    if tape is None:
        reply["tape"] = None
    else:
        out = _pick(tape, ("asof", "ran_at", "stale_days", "fund_shares_stale_days"))
        out["stale"] = len(tape.get("stale") or [])
        # rows of the stale list, and of Massive.com's check, that could not be read
        out.update(_unread(tape, ("unreadable", "massive_unreadable")))
        # W6-3a — the stale price rows Massive.com shows traded that session (a vendor gap, not a rename)
        out["massive_traded"] = sum(
            1 for s in tape.get("stale") or [] if isinstance(s, dict) and s.get("massive_traded")
        )
        head(out, "newly_stale", tape.get("newly_stale"), NEWLY_STALE_SHOWN)
        reply["tape"] = out
    defects = payload.get("split_defects")
    if defects is None:
        reply["split_defects"] = None
    else:
        out = _pick(defects, ("asof", "ran_at", "window_days"))
        out["defects"] = len(defects.get("defects") or [])
        out["settled"] = len(defects.get("settled") or [])
        out["newly_flagged"] = defects.get("newly_flagged")
        out["error"] = defects.get("error")
        out.update(_unread(defects, PANEL_UNREAD))
        reply["split_defects"] = out
    repairs = payload.get("price_repairs")
    if repairs is None:
        reply["price_repairs"] = None
    else:
        out = {"asof": repairs.get("asof")}
        for key in ("renamed", "unpriceable", "successor", "limitations", "closed"):
            out[key] = len(repairs.get(key) or [])
        out.update(_predecessor_counts(repairs.get("predecessor")))
        out.update(_unread(repairs, REPAIRS_UNREAD))
        out.update(_unread(repairs, ("auto_adopt_error",)))
        if repairs.get("auto_adopt_failed"):
            out["auto_adopt_failed"] = len(repairs["auto_adopt_failed"])
        # W4-2 — the never-priced names whose company filed a Form 15 (their rows carry the evidence)
        out["deregistered"] = sum(
            1
            for u in repairs.get("unpriceable") or []
            if isinstance(u, dict) and u.get("deregistered")
        )
        reply["price_repairs"] = out
    lines: dict[str, Any] = {}
    for name, keys in LINES.items():
        line = payload.get(name)
        if line is not None:
            lines[name] = {**_pick(line, keys), **_unread(line, LINE_UNREAD)}
    if isinstance(payload.get("master_refresh"), dict):
        lines["master_refresh"].update(_conflict_counts(payload["master_refresh"]))
    cc = _crosscheck(payload.get("missing_closes"))
    if cc is not None:
        out = _pick(cc, ("line", "disagree_line", "earlier_line", "earlier_error"))
        out.update(_unread(cc, CROSSCHECK_UNREAD))
        head(out, "stale_lines", cc.get("stale_lines"), STALE_LINES_SHOWN)
        lines["tape_crosscheck"] = out
    reply["lines"] = lines
    for key in SCALARS:
        reply[key] = payload.get(key)
    reply["sections"] = dict(SECTIONS)
    # the company heads give way first on a bad night (their ``_total`` counts stay); the sections page the rest
    trim = [
        TrimRule(path, min_keep=0, hint=hint)
        for path, hint in (
            (("nightly_issues", "refresh_failed"), "section=nightly_issues"),
            (("nightly_issues", "refresh_skipped"), "section=nightly_issues"),
            (("nightly_issues", "newly_missing"), "section=nightly_issues"),
            (("fundamentals_no_sec_facts", "companies"), "section=no_sec_facts"),
        )
        if isinstance(reply.get(path[0]), dict)
    ]
    return fit(reply, BUDGET, trim)


def _predecessor_owed(row: dict[str, Any]) -> bool:
    """A predecessor-link row the steward owes: the API's ``owed`` (an older backend without it: no link stands)."""
    owed = row.get("owed")
    return bool(owed) if owed is not None else row.get("linked") is None


def _predecessor_counts(rows: Any) -> dict[str, int]:
    """The predecessor-link rows as separate counts, never one total; each row counts once.

    ``predecessor`` is owed (loud), ``predecessor_quiet`` quieted by the relevance rules,
    ``predecessor_acknowledged`` the steward's "No link needed", ``predecessor_linked_rows`` linked.
    """
    listed = [r for r in rows or [] if isinstance(r, dict)]
    owed = [r for r in listed if _predecessor_owed(r)]
    rest = [r for r in listed if not _predecessor_owed(r)]
    return {
        "predecessor": len(owed),
        "predecessor_wrong_direction": sum(1 for r in owed if r.get("wrong_direction")),
        "predecessor_linked_rows": sum(1 for r in rest if r.get("linked") is not None),
        "predecessor_acknowledged": sum(
            1 for r in rest if r.get("linked") is None and r.get("acknowledgment") is not None
        ),
        "predecessor_quiet": sum(
            1
            for r in rest
            if r.get("linked") is None and r.get("acknowledgment") is None and r.get("quiet_reason")
        ),
    }


def _deregistered(row: Any) -> Any:
    """An unpriceable row with its ``deregistered`` block cut to what the steward quotes; the EDGAR
    links and item codes stay on the Admin panel. Any other row is copied whole.
    """
    d = row.get("deregistered") if isinstance(row, dict) else None
    if not isinstance(d, dict):
        return row
    events = [
        {k: e.get(k) for k in ("form", "filed", "accession", "item_titles")}
        for e in d.get("events") or []
        if isinstance(e, dict)
    ]
    return {**row, "deregistered": {**_pick(d, ("form", "filed", "accession")), "events": events}}


def _massive(row: Any) -> Any:
    """A stale row with its ``massive_ref`` cut to what Massive.com stated: null fields dropped, and
    ``symbol`` when it is the row's own ticker. Any other row is copied whole.
    """
    if not isinstance(row, dict) or "massive_ref" not in row:
        return row
    ref = row["massive_ref"]
    out = {k: v for k, v in row.items() if k != "massive_ref"}
    if isinstance(ref, dict):
        out["massive_ref"] = {
            k: v
            for k, v in ref.items()
            if v is not None and not (k == "symbol" and v == row.get("ticker"))
        }
    return out


def _conflict_row(row: Any) -> Any:
    """A company-list conflict cut to what the default reply quotes; the section has every field."""
    if not isinstance(row, dict):
        return row
    out = _pick(row, CONFLICT_KEYS)
    out["acknowledged"] = row.get("acknowledgment") is not None
    out["renamed"] = row.get("renamed") is not None
    out["holders"] = [
        _pick(h, ("cik", "ticker", "name")) for h in row.get("holders") or [] if isinstance(h, dict)
    ]
    out.update(_unread(row))
    return out


def _conflict_counts(panel: dict[str, Any]) -> dict[str, Any]:
    """The company-list line's conflicts as counts and the first rows, in the API's order.

    ``renames_standing`` counts the steward's standing renames. Read the rest with
    ``section=master_refresh``.
    """
    rows = [r for r in panel.get("conflicts") or [] if isinstance(r, dict)]
    by_reading: dict[str, int] = {}
    for r in rows:
        by_reading[str(r.get("reading"))] = by_reading.get(str(r.get("reading")), 0) + 1
    out: dict[str, Any] = {
        "refreshed_on": panel.get("refreshed_on"),
        "conflicts_from": panel.get("conflicts_from"),
        "touching_basket": sum(1 for r in rows if r.get("touches_basket")),
        "owed": sum(1 for r in rows if r.get("owed")),
        "acknowledged": sum(1 for r in rows if r.get("acknowledgment") is not None),
        "renamed": sum(1 for r in rows if r.get("renamed") is not None),
        "rename_offered": sum(1 for r in rows if r.get("rename_offer")),
        "renames_standing": len(panel.get("renames") or []),
        "by_reading": by_reading,
        **_unread(panel, CONFLICTS_UNREAD),
    }
    head(out, "conflicts", [_conflict_row(r) for r in rows], CONFLICTS_SHOWN)
    return out


def _scalars(panel: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return _pick(panel, keys)


def _crosscheck(panel: Any) -> dict[str, Any] | None:
    """W6-3a — the missing-close panel's Massive.com cross-check block, or ``None`` (absent / not produced)."""
    cc = panel.get("crosscheck") if isinstance(panel, dict) else None
    return cc if isinstance(cc, dict) else None


def view(payload: dict[str, Any], req: ResearchRequest) -> dict[str, Any]:
    section = req.section
    if section is None:
        return _default(payload, req)
    reply = header(req)
    reply["section"] = section
    if section == "run":
        reply["last_run"] = payload.get("last_run")
        reply["unfinished_run"] = payload.get("unfinished_run")
        return fit(reply, BUDGET, [])
    if section == "record":
        record = payload.get("record") or {}
        reply.update(_pick(record, (*RECORD_KEYS, "window_days")))
        lists = [
            (k, record.get(k) or [])
            for k in ("partial_nights", "reconstructed_nights", "late_only_nights")
        ]
        lists.append(("daytime_only_asofs", record.get("daytime_only_asofs") or []))
        return paged(reply, lists, req.cursor, section)
    if section == "nightly_issues":
        block = payload.get("nightly_issues")
        if not isinstance(block, dict):
            reply["present"] = False  # nothing is true now (the quiet state)
            return fit(reply, BUDGET, [])
        reply.update(_nightly_scalars(block))
        lists = [
            ("refresh_failed", _companies(block.get("refresh_failed"))),
            ("refresh_skipped", _companies(block.get("refresh_skipped"))),
            ("newly_missing", _companies(block.get("newly_missing"))),
        ]
        return paged(reply, lists, req.cursor, section)
    if section == "no_sec_facts":
        panel = payload.get("fundamentals_no_sec_facts")
        if not isinstance(panel, dict):
            reply["present"] = False  # no company lacks SEC fundamentals (the quiet state)
            return fit(reply, BUDGET, [])
        reply["count"] = panel.get("count")
        return paged(
            reply, [("companies", _companies(panel.get("companies")))], req.cursor, section
        )
    panel = payload.get(section)
    if section not in (
        "tape",
        "price_repairs",
        "split_defects",
        "missing_closes",
        "master_refresh",
    ):
        raise ViewError(f"Unknown section {section!r}.")
    if panel is None:
        # not produced yet (a quiet state), unless its read failed, which the reply says
        reply["present"] = False
        if section in (payload.get("unread") or ()):
            reply["read_failed"] = True
        return fit(reply, BUDGET, [])
    if section == "tape":
        reply.update(
            _scalars(
                panel, ("asof", "ran_at", "stale_days", "fund_shares_stale_days", "newly_stale")
            )
        )
        reply.update(_unread(panel, ("unreadable", "massive_unreadable")))
        lists = [("stale", [_massive(r) for r in panel.get("stale") or []])]
    elif section == "price_repairs":
        reply.update(
            _scalars(
                panel,
                (
                    "asof",
                    "ran_at",
                    "probe_evaluated",
                    "probe_error",
                    "expected_misses",
                    "successor_asof",
                    "successor_evaluated",
                    "successor_error",
                ),
            )
        )
        reply.update(_unread(panel, REPAIRS_UNREAD))
        # a failed automatic adoption, only when there is one: its rows lead, so a cut page never hides them
        reply.update(_unread(panel, ("auto_adopt_error",)))
        failed = ("auto_adopt_failed",) if panel.get("auto_adopt_failed") else ()
        lists = [(k, panel.get(k) or []) for k in (*failed, *PRICE_REPAIR_LISTS)]
        lists = [(k, [_massive(_deregistered(_read_row(r))) for r in rows]) for k, rows in lists]
    elif section == "master_refresh":
        # the company-list conflicts, every field, the basket-touching rows first (the API's order)
        reply.update(
            _scalars(
                panel,
                (
                    "line",
                    "ran_at",
                    "attention",
                    "refreshed_on",
                    "conflicts_from",
                    "conflicts_error",
                ),
            )
        )
        reply.update(_unread(panel, CONFLICTS_UNREAD))
        # the steward's standing renames page beside them (each with its Undo on the card)
        lists = [
            ("conflicts", [_read_row(r) for r in panel.get("conflicts") or []]),
            ("renames", panel.get("renames") or []),
        ]
    elif section == "split_defects":
        reply.update(_scalars(panel, ("asof", "ran_at", "window_days", "newly_flagged", "error")))
        reply.update(_unread(panel))
        lists = [("defects", panel.get("defects") or []), ("settled", panel.get("settled") or [])]
    else:
        reply.update(
            _scalars(
                panel,
                (
                    "asof",
                    "ran_at",
                    "session",
                    "is_session",
                    "judged",
                    "line",
                    "loud_lines",
                    "filled_line",
                    "filled_loud",
                    "reread_line",
                    "error",
                ),
            )
        )
        cc = _crosscheck(panel)
        reply.update(_unread(panel))
        reply["crosscheck"] = (
            {**_pick(cc, CROSSCHECK_KEYS), **_unread(cc, CROSSCHECK_UNREAD)}
            if cc is not None
            else None
        )
        lists = [
            ("missing", panel.get("missing") or []),
            ("still_missing", panel.get("still_missing") or []),
            ("arrived", panel.get("arrived") or []),
            # W6-3a — every company the cross-check names, each with its ``kind``
            ("crosscheck_rows", (cc or {}).get("rows") or []),
        ]
    return paged(reply, lists, req.cursor, section)

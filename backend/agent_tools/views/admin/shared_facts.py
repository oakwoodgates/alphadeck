"""``get_shared_facts``: the steward's Shared facts panel, read live from the shared data layer.

The default is the queue (``GET /admin/platform-values/queue``): one row per company with a value
waiting for the steward, a user's open flag or an open audit finding; ``section`` and ``flag``
narrow it. ``section=company`` is one company's page, cut by ``PAGE_LEVELS`` until it fits.
``vendor_check`` is Massive.com evidence only. Every value is copied from the API's JSON; a user's
email is never shown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ...budget import OutputTooLarge, TrimRule, fit
from .common import BUDGET, ResearchRequest, ViewError, header, pick, put_cut

QUEUE_SECTIONS = (
    "user_flags",
    "audit_findings",
    "superseded_findings",
    "cash_burn",
    "shares_outstanding",
)
AUDIT_SECTION = (
    "audit_must_see"  # the share-count audit's must-see list (``GET /admin/share-audit``)
)
SECTIONS = (
    ("user_flags", None),
    ("audit_findings", None),
    ("superseded_findings", None),
    ("cash_burn", None),
    ("shares_outstanding", None),
    (AUDIT_SECTION, None),
    ("company", "t"),
)
FACTS = ("shares_outstanding", "cash_burn")
PENS = ("after", "only", "exclude")
FLAG_RE = re.compile(r"^[a-z0-9-]{1,64}$")
SLOT = {
    "shares_outstanding": "shares",
    "cash_burn": "cash_burn",
}  # the fact -> the company page's key
QUEUE_PAGE = 25  # rows asked of the API a page; ``fit`` shows as many as the budget holds

T_RULE = "t narrows section=company only."
FACT_RULE = "fact narrows section=company only."
FACT_VALUE_RULE = "fact must be one of: " + ", ".join(FACTS) + "."
PEN_RULE = "pen must be one of: " + ", ".join(PENS) + "."
PEN_SECTION_RULE = "pen narrows the queue, not section=company."
FLAG_RULE = "flag must be a slug of lowercase letters, digits and hyphens (e.g. newer-filing)."
FLAG_SECTION_RULE = (
    "flag narrows the queue (default, cash_burn or shares_outstanding), not section=company."
)
FLAG_USER_FLAGS_RULE = "flag cannot be combined with section=user_flags."
FLAG_AUDIT_FINDINGS_RULE = "flag cannot be combined with section=audit_findings."
FLAG_SUPERSEDED_RULE = "flag cannot be combined with section=superseded_findings."
FLAG_AUDIT_MUST_SEE_RULE = "flag cannot be combined with section=audit_must_see."
PEN_AUDIT_MUST_SEE_RULE = "pen narrows the queue, not section=audit_must_see."

QUEUE_NOTE = 160
ANCHOR_CUT = 80
# the figures a value of each kind carries: a share count; a cash and its quarterly burn. The optional ones (the ADS
# ratio, its status and change date, the day it was read and the count's share basis (0229), the investments inside
# the cash) ride only when the row states one
FIGURES = {
    "shares": ("shares",),
    "cash_burn": ("cash_usd", "quarterly_burn_usd"),
}
OPTIONAL_FIGURES = {
    "shares": (
        "ads_ratio",
        "ads_ratio_status",
        "ads_ratio_changes_on",
        "ads_ratio_read_on",
        "count_basis_date",
    ),
    "cash_burn": ("investments_usd",),
}
QUEUE_CANDIDATE_KEYS = ("source", "source_ref", "filing_accession", "filing_accepted")
CANDIDATE_KEYS = (
    "id",
    "outcome",
    "reason",
    "flags",
    "source",
    "source_ref",
    "event_date",
    "filing_accession",
    "filing_accepted",
    "recorded_at",
)
VERSION_KEYS = (
    "id",
    "source",
    "source_ref",
    "valid_from",
    "recorded_at",
    "ratified_by",
    "vouched",
    "filing_accession",
    "filing_accepted",
    "set_aside",
)
DECISION_KEYS = (
    "id",
    "action",
    "candidate_id",
    "fact_id",
    "revokes",
    "decided_by",
    "recorded_at",
    "undone",
)
ATTEMPT_KEYS = ("id", "recorded_at", "run_kind", "status", "shares_reason", "cash_reason")
SPLIT_KEYS = (
    "effective_date",
    "label",
    "ratio_from",
    "ratio_to",
    "status",
    "sec_accession",
    "sec_document",
)
SPLITS_SHOWN = 10  # at most the newest 10 splits on the company's list (a company rarely has more)


@dataclass(frozen=True)
class Level:
    """How much of a company page one pass shows; the view tries the levels in turn and keeps the first that fits."""

    versions: int
    candidates: int
    decisions: int
    attempts: int
    flags: int
    passages: int
    excerpt: int  # characters of each passage's excerpt
    candidate_note: int  # the waiting candidate's note
    note: int  # every other note and reason


PAGE_LEVELS = (
    Level(3, 5, 5, 3, 5, 3, 600, 1_000, 300),
    Level(2, 3, 3, 2, 3, 3, 600, 1_000, 200),
    Level(1, 2, 2, 1, 2, 2, 600, 800, 150),
    Level(1, 1, 1, 1, 1, 2, 400, 500, 100),
    Level(0, 0, 0, 0, 1, 2, 300, 300, 80),
    Level(0, 0, 0, 0, 0, 1, 150, 120, 60),
    Level(0, 0, 0, 0, 0, 1, 100, 60, 60),
)
# ``fact`` reads one value: its waiting candidate whole and every candidate (the cursor pages them); the lists the
# page shows in brief stay out, with their totals
FACT_LEVELS = (
    Level(0, 0, 0, 0, 5, 6, 3_000, 3_000, 300),
    Level(0, 0, 0, 0, 3, 4, 1_500, 1_500, 200),
    Level(0, 0, 0, 0, 2, 3, 800, 800, 120),
    Level(0, 0, 0, 0, 1, 2, 400, 400, 80),
    Level(0, 0, 0, 0, 0, 1, 200, 200, 60),
)


# A candidate missing a figure has no value to approve (the approve route refuses it, 422
# ``no_value``), such as a multi-class share count whose class economics the filing does not
# state. The view says so in the Admin page's words.
NO_VALUE_OFFERED = "No value offered: enter one with Fix…"


# A share count held for its basis (``platform_values.basis.BASIS_HOLDS``) is never approved as it stands (the
# approve route refuses it, 422 ``no_basis``, whatever its filing acceptance): a Fix sets the count basis.
BASIS_NOT_SETTLED = "Share basis not settled: set the count basis with Fix…"
# the hold flags, as ``platform_values.basis.BASIS_HOLDS`` names them (the view imports no writer module; a test
# holds the two equal)
BASIS_HOLDS = frozenset({"count-basis-open", "count-basis-unread"})


def _put_offered(out: dict[str, Any], row: dict[str, Any], slot: str) -> None:
    """``no_value_offered`` (the Admin page's sentence) only on a flagged candidate missing a figure;
    ``basis_not_settled`` only on a flagged share count held for its basis."""
    if row.get("outcome", "flag") != "flag":
        return
    if any(row.get(k) is None for k in FIGURES[slot]):
        out["no_value_offered"] = NO_VALUE_OFFERED
    elif slot == "shares" and BASIS_HOLDS.intersection(row.get("flags") or ()):
        out["basis_not_settled"] = BASIS_NOT_SETTLED


def _figures(row: dict[str, Any], slot: str) -> dict[str, Any]:
    out = pick(row, FIGURES[slot])
    out.update({k: row[k] for k in OPTIONAL_FIGURES[slot] if row.get(k) is not None})
    return out


def _put_reason(out: dict[str, Any], row: dict[str, Any], cut: int) -> None:
    """``reason`` (why a candidate found nothing) only when the row has one: a flagged candidate has none."""
    if row.get("reason") is not None:
        put_cut(out, "reason", row["reason"], cut)


def _put_unreadable(out: dict[str, Any], row: dict[str, Any]) -> None:
    """``passages_unreadable`` only when a stored passage did not read as one (never dropped silently)."""
    if row.get("passages_unreadable"):
        out["passages_unreadable"] = row["passages_unreadable"]


# --- the queue ---------------------------------------------------------------------------------------------


def _queue_candidate(c: dict[str, Any], slot: str) -> dict[str, Any]:
    out = pick(c, ("id", "event_date", "flags"))
    _put_reason(out, c, QUEUE_NOTE)
    out.update(_figures(c, slot))
    _put_offered(out, c, slot)
    if slot == "cash_burn":
        out["statement_currency"] = c.get("statement_currency")
    out.update(pick(c, QUEUE_CANDIDATE_KEYS))
    out["passages"] = len(c.get("located_passages") or [])
    _put_unreadable(out, c)
    put_cut(out, "note", c.get("note"), QUEUE_NOTE)
    return out


def _queue_shown(v: dict[str, Any], slot: str) -> dict[str, Any]:
    out = pick(v, ("valid_from", "ratified_by"))
    out.update(_figures(v, slot))
    if slot == "cash_burn":
        out["currency"] = v.get("currency")
    return out


def _queue_value(v: dict[str, Any] | None, slot: str) -> dict[str, Any] | None:
    if v is None:
        return None
    shown = v.get("value")
    return {
        "state": v.get("state"),
        "candidate": _queue_candidate(v.get("candidate") or {}, slot),
        "value": None if shown is None else _queue_shown(shown, slot),
    }


def _put_vendor_check(out: dict[str, Any], row: dict[str, Any]) -> None:
    """``vendor_check`` (the vendor's latest stored reading and its comparisons, copied whole) only when the API
    states one: a company never read has no key, never an agreement."""
    if row.get("vendor_check") is not None:
        out["vendor_check"] = row["vendor_check"]


def _queue_row(item: dict[str, Any]) -> dict[str, Any]:
    out = pick(
        item,
        (
            "security_id",
            "ticker",
            "name",
            "cards",
            "pen_only",
            "waiting_since",
            "open_flags",
            "open_findings",
        ),
    )
    out["shares"] = _queue_value(item.get("shares"), "shares")
    out["cash_burn"] = _queue_value(item.get("cash_burn"), "cash_burn")
    aged = item.get("aged_shares")
    if aged:
        # a share count shown past the age limit: it stays shown, and waits for a newer count
        out["aged_shares"] = {
            "value": _queue_shown(aged.get("value") or {}, "shares"),
            "age_days": aged.get("age_days"),
            "limit_days": aged.get("limit_days"),
        }
        if aged.get("stale_reason"):
            # the reason the steward recorded on the Stale companies tab (a decided company is not listed)
            out["aged_shares"]["stale_reason"] = aged["stale_reason"]
    if item.get("superseded_findings"):
        # open findings on a share count since replaced (not owed): the value each was about and the value shown now
        out["superseded_findings"] = item["superseded_findings"]
    _put_vendor_check(out, item)
    return out


def _listed(payload: dict[str, Any], pen: str) -> int:
    """How many companies the API lists under ``pen`` (paging arithmetic on the two counts it carries)."""
    total = payload.get("total") or 0
    pen_only = payload.get("pen_only_total") or 0
    if pen == "only":
        return pen_only
    if pen == "exclude":
        return total - pen_only
    return total


def _queue(
    payload: dict[str, Any], req: ResearchRequest, audit: dict[str, Any] | None = None
) -> dict[str, Any]:
    pen = req.pen or "after"
    reply = header(req)
    if req.section is not None:
        reply["section"] = req.section
    if req.flag is not None:
        reply["flag"] = req.flag
    reply["pen"] = pen
    reply["total"] = payload.get("total")
    reply["pen_only_total"] = payload.get("pen_only_total")
    if payload.get("section_counts") is not None:
        reply["section_counts"] = payload["section_counts"]
    if payload.get("flag_counts") is not None:
        reply["flag_counts"] = payload["flag_counts"]
    if audit is not None:
        # the share-count audit's header (its must-see list: section=audit_must_see)
        reply["share_audit"] = audit_header(audit, AUDIT_BRIEF_KEYS)
    reply["items"] = [_queue_row(i) for i in payload.get("items") or []]
    reply["sections"] = dict(SECTIONS)
    done = fit(reply, BUDGET, [TrimRule(("items",), min_keep=1, start=req.cursor, hint="cursor")])
    reached = req.cursor + len(done["items"])
    if done["next_cursor"] is None and done["items"] and reached < _listed(payload, pen):
        # the API page fit whole but more companies wait: the next page starts where this one ended
        done["next_cursor"] = reached
        done["next_cursor_for"] = "items"
    return done


# --- the share-count audit's stored run -----------------------------------------------------------------------

AUDIT_HEADER_KEYS = (
    "state",
    "summary",
    "ran_at",
    "market_day",
    "code_sha",
    "stale",
    "code_differs",
    "counts",
    "must_see_total",
    "must_see_listed",
    "must_see_more",
    "must_see_changed",
    "must_see_with_finding",
    "raisable",
    "can_raise",
    "raise_blocked",
    "needs_reader_total",
    "unaudited_total",
)
AUDIT_ROW_KEYS = (
    "security_id",
    "ticker",
    "name",
    "value_text",
    "as_of",
    "set_by",
    "reason",
    "owed",
    "changed",
    "kept",
    "user_flag",
    "card",
)
AUDIT_EVIDENCE = 400  # the audit's findings on a row, cut (its full length beside it)


# the header's brief form, on the default queue's first page: the line, whether it is old, and the owed total
AUDIT_BRIEF_KEYS = ("summary", "stale", "must_see_total")


def audit_header(
    payload: dict[str, Any], keys: tuple[str, ...] = AUDIT_HEADER_KEYS
) -> dict[str, Any]:
    """The share-count audit's header as the API states it: when it ran (or that it has not), its counts and the
    must-see totals (``keys``: all of them, or the brief form). Copied, never derived."""
    return {k: payload[k] for k in keys if k in payload}


def _audit_row(r: dict[str, Any]) -> dict[str, Any]:
    out = pick(r, AUDIT_ROW_KEYS)
    put_cut(out, "evidence", r.get("evidence"), AUDIT_EVIDENCE)
    return out


def _audit(payload: dict[str, Any], req: ResearchRequest) -> dict[str, Any]:
    reply = header(req)
    reply["section"] = AUDIT_SECTION
    reply["share_audit"] = audit_header(payload)
    rows = payload.get("must_see") or []
    reply["must_see_listed"] = len(rows)
    reply["must_see"] = [_audit_row(r) for r in rows[req.cursor :]]
    reply["sections"] = dict(SECTIONS)
    return fit(
        reply, BUDGET, [TrimRule(("must_see",), min_keep=1, start=req.cursor, hint="cursor")]
    )


# --- the company page --------------------------------------------------------------------------------------


def _passage(p: dict[str, Any], cut: int) -> dict[str, Any]:
    out = pick(p, ("kind", "source_ref"))
    put_cut(out, "anchor", p.get("anchor"), ANCHOR_CUT)
    put_cut(out, "excerpt", p.get("excerpt"), cut)
    out["offset"] = p.get("offset")
    return out


def _slot_extras(row: dict[str, Any], slot: str, keys: tuple[str, ...]) -> dict[str, Any]:
    """The fields only a cash-and-burn value carries (its currency and year-to-date pace)."""
    return pick(row, keys) if slot == "cash_burn" else {}


def _waiting(c: dict[str, Any] | None, slot: str, lv: Level) -> dict[str, Any] | None:
    """The waiting candidate in full: every field, each passage's excerpt cut (its length beside it)."""
    if c is None:
        return None
    out = pick(c, CANDIDATE_KEYS)
    out.update(_figures(c, slot))
    _put_offered(out, c, slot)
    out.update(_slot_extras(c, slot, ("statement_currency", "pace")))
    put_cut(out, "note", c.get("note"), lv.candidate_note)
    passages = c.get("located_passages") or []
    out["passages_total"] = len(passages)
    _put_unreadable(out, c)
    out["located_passages"] = [_passage(p, lv.excerpt) for p in passages[: lv.passages]]
    decision = c.get("decision")
    out["decision"] = None if decision is None else pick(decision, ("action", "recorded_at"))
    return out


def _candidate_row(c: dict[str, Any], slot: str, note: int) -> dict[str, Any]:
    out = pick(c, ("id", "outcome"))
    put_cut(out, "reason", c.get("reason"), note)
    out.update(pick(c, ("flags", "event_date")))
    out.update(_figures(c, slot))
    out["filing_accession"] = c.get("filing_accession")
    out["recorded_at"] = c.get("recorded_at")
    decision = c.get("decision")
    out["decision"] = None if decision is None else pick(decision, ("action", "recorded_at"))
    return out


def _version(
    v: dict[str, Any] | None, slot: str, note: int, *, brief: bool = False
) -> dict[str, Any] | None:
    """A stored version; a ``brief`` one (a row of the versions list) leaves out its note and its filing's URL."""
    if v is None:
        return None
    out = pick(v, tuple(k for k in VERSION_KEYS if not (brief and k == "source_ref")))
    out.update(_figures(v, slot))
    out.update(_slot_extras(v, slot, ("currency", "pace")))
    if not brief:
        put_cut(out, "note", v.get("note"), note)
    return out


def _decision_row(d: dict[str, Any], note: int) -> dict[str, Any]:
    out = pick(d, DECISION_KEYS)
    put_cut(out, "reason", d.get("reason"), note)
    return out


def _attempt(a: dict[str, Any], note: int) -> dict[str, Any]:
    out = pick(a, ATTEMPT_KEYS)
    put_cut(out, "error", a.get("error"), note)
    put_cut(out, "detail", a.get("detail"), note)
    return out


def _flag(f: dict[str, Any], note: int) -> dict[str, Any]:
    """An open user flag (or audit finding): its words cut (a user's, or the audit's findings), the ids of what was
    current, and never the raiser's email."""
    out = pick(f, ("id", "value_type"))
    put_cut(out, "note", f.get("note"), note)
    out["opened_at"] = f.get("opened_at")
    out["current_when_flagged"] = f.get("current_when_flagged")
    seen_value, seen_candidate = f.get("seen_value"), f.get("seen_candidate")
    out["seen_value"] = None if seen_value is None else pick(seen_value, ("id", "valid_from"))
    out["seen_candidate"] = None if seen_candidate is None else seen_candidate.get("id")
    out["reopens"] = f.get("reopens")
    return out


def _flags(
    payload: dict[str, Any], lv: Level, value_type: str | None, key: str = "flags"
) -> dict[str, Any]:
    """The company's open users' flags (``key`` ``flags``) or open audit findings (``findings``), for one value or
    both."""
    flags = payload.get(key) or {}
    opened = [
        f
        for f in flags.get("open") or []
        if value_type is None or f.get("value_type") == value_type
    ]
    return {
        "open_total": len(opened),
        "open": [_flag(f, lv.note) for f in opened[: lv.flags]],
        "closed_total": flags.get("closed_total"),
    }


def _newest(rows: list[Any], n: int) -> list[Any]:
    """The last ``n`` rows (the API lists versions oldest first), in the API's order."""
    return rows[len(rows) - n :] if n else []


def _value_block(v: dict[str, Any], slot: str, lv: Level, *, brief_lists: bool) -> dict[str, Any]:
    out = pick(v, ("state", "reason", "ratifier", "pinned"))
    pin = v.get("pin")
    out["pin"] = None if pin is None else pick(pin, ("action", "decided_by", "recorded_at"))
    if pin is not None:
        put_cut(out["pin"], "note", pin.get("note"), lv.note)
    out["value"] = _version(v.get("value"), slot, lv.note)
    if slot == "shares":
        _put_vendor_check(out, v)
        if v.get("withheld"):
            out["withheld"] = (
                True  # withheld (Stale companies): no live user read shows ``value`` or a market cap from it
            )
    out["awaiting"] = _waiting(v.get("awaiting"), slot, lv)
    out["pending"] = _waiting(v.get("pending"), slot, lv)
    versions = v.get("versions") or []
    candidates = v.get("candidates") or []
    decisions = v.get("decisions") or []
    out["versions_total"] = len(versions)
    out["candidates_total"] = len(candidates)
    out["decisions_total"] = len(decisions)
    if brief_lists:
        out["versions"] = [
            _version(x, slot, lv.note, brief=True) for x in _newest(versions, lv.versions)
        ]
        out["candidates"] = [_candidate_row(c, slot, lv.note) for c in candidates[: lv.candidates]]
        out["decisions"] = [_decision_row(d, lv.note) for d in decisions[: lv.decisions]]
    return out


def _company_reply(payload: dict[str, Any], req: ResearchRequest, lv: Level) -> dict[str, Any]:
    reply = header(req)
    reply["section"] = "company"
    reply["t"] = req.t
    reply.update(pick(payload, ("security_id", "ticker", "name")))
    if req.fact is None:
        for slot in ("shares", "cash_burn"):
            reply[slot] = _value_block(payload.get(slot) or {}, slot, lv, brief_lists=True)
        attempts = payload.get("attempts") or []
        reply["attempts_total"] = len(attempts)
        reply["attempts"] = [_attempt(a, lv.note) for a in attempts[: lv.attempts]]
        reply["flags"] = _flags(payload, lv, None)
        reply["findings"] = _flags(payload, lv, None, "findings")
    else:
        slot = SLOT[req.fact]
        value = payload.get(slot) or {}
        reply["fact"] = req.fact
        reply[slot] = _value_block(value, slot, lv, brief_lists=False)
        reply["candidates"] = [
            _candidate_row(c, slot, lv.note) for c in (value.get("candidates") or [])[req.cursor :]
        ]
        reply["flags"] = _flags(payload, lv, req.fact)
        reply["findings"] = _flags(payload, lv, req.fact, "findings")
    if req.fact in (None, "shares_outstanding"):
        # the company's split list (evidence for the count's share basis), the newest last as the API lists them
        splits = payload.get("splits") or []
        reply["splits_total"] = len(splits)
        # fewer at the smaller levels (never under 2), so the list never makes the page fail
        shown = min(SPLITS_SHOWN, max(2, 2 * lv.candidates))
        reply["splits"] = [pick(x, SPLIT_KEYS) for x in _newest(splits, shown)]
    reply["sections"] = dict(SECTIONS)
    return reply


def _company(payload: dict[str, Any], req: ResearchRequest) -> dict[str, Any]:
    if req.fact is not None and req.fact not in SLOT:
        raise ViewError(FACT_VALUE_RULE)
    levels = PAGE_LEVELS if req.fact is None else FACT_LEVELS
    # ``fact`` pages the value's candidates; the page has no list a cursor could page
    trim = (
        []
        if req.fact is None
        else [TrimRule(("candidates",), min_keep=1, start=req.cursor, hint="cursor")]
    )
    last: OutputTooLarge | None = None
    for lv in levels:
        try:
            return fit(_company_reply(payload, req, lv), BUDGET, trim)
        except OutputTooLarge as too_large:
            last = too_large  # quiet: a smaller reply is tried; if none fits, it raises
    assert last is not None
    raise OutputTooLarge("fact" if req.fact is None else last.hint, last.chars, last.budget)


def view(
    payload: dict[str, Any], req: ResearchRequest, audit: dict[str, Any] | None = None
) -> dict[str, Any]:
    """``audit``: the share-count audit's stored run (``GET /admin/share-audit``), carried as ``share_audit`` on the
    default queue read when given."""
    if req.section == AUDIT_SECTION:
        if req.t is not None:
            raise ViewError(T_RULE)
        if req.fact is not None:
            raise ViewError(FACT_RULE)
        if req.pen is not None:
            raise ViewError(PEN_AUDIT_MUST_SEE_RULE)
        if req.flag is not None:
            raise ViewError(FLAG_AUDIT_MUST_SEE_RULE)
        return _audit(payload, req)
    if req.section is None or req.section in QUEUE_SECTIONS:
        if req.t is not None:
            raise ViewError(T_RULE)
        if req.fact is not None:
            raise ViewError(FACT_RULE)
        if req.pen is not None and req.pen not in PENS:
            raise ViewError(PEN_RULE)
        if req.flag is not None:
            if req.section == "user_flags":
                raise ViewError(FLAG_USER_FLAGS_RULE)
            if req.section == "audit_findings":
                raise ViewError(FLAG_AUDIT_FINDINGS_RULE)
            if req.section == "superseded_findings":
                raise ViewError(FLAG_SUPERSEDED_RULE)
            if not isinstance(req.flag, str) or not FLAG_RE.match(req.flag):
                raise ViewError(FLAG_RULE)
        return _queue(payload, req, audit)
    if req.section == "company":
        if req.pen is not None:
            raise ViewError(PEN_SECTION_RULE)
        if req.flag is not None:
            raise ViewError(FLAG_SECTION_RULE)
        return _company(payload, req)
    raise ViewError(f"Unknown section {req.section!r}.")

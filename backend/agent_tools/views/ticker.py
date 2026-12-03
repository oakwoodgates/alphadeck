"""``lookup_ticker``: everything the platform holds on one company (``GET /dashboards/ticker-lookup/{id}``).

The default reply keeps who the company is, the cards it sits on (its link and ``context_role`` per card, the
recorded call in effect there), the triggers the recorded calls show on it (each source's ``detail`` dropped), its
tape figures (the sparkline series dropped), the next five catalysts of its cards, the operator's decisions and a
filings summary; ``insider_history_flag`` (every reply, only when the steward set one: insider rows dated before
its cutoff may include other securities' trades of the same issuer; each trigger it reaches carries
``insider_history_mixed``, each Form 4 row the tag). ``section="filings"`` lists the filing rows newest first,
``section="triggers"`` every trigger event of record on the name, ``section="catalysts"`` every upcoming catalyst of its cards, ``section="cards"`` every
card row and ``section="decisions"`` every decision, 25 to a page (each section's list is the default reply's list,
in the same order).

The default reply's floor: when it is over ``BUDGET`` the size rule shortens, in ``TRIM_ORDER``, the trigger events,
the newest filings, the next catalysts, the archived cards, the exclusions, the decisions and the card rows, each
down to none if it must. Every list it shortens is named in ``trimmed`` (its path to the section that reads the
whole list from cursor = its start plus what it shows) and keeps its total beside it (``triggers.events_total``,
``filings.listed``, ``card_catalysts_upcoming``, ``cards.archived_total``, ``cards.excluded_total``,
``decisions_total``, ``cards.rows_total``). What stays is bounded: the identity, the card counts, the tape figures
(at most one per ``dashboards.ticker_lookup._SPECS`` row) and the filing counts; ``test_views.py`` holds that floor
under ``BUDGET`` on a worst-case page. ``cache``
passes through; the API's ``compute_ms`` rides as ``compute_ms`` only when this read computed the page, else as
``cold_compute_ms`` (what a cold read costs), the dashboards' header rule. Every value is copied from the API's JSON;
``count_by_form`` only counts the listed rows.
"""

from __future__ import annotations

from typing import Any, Literal

from ..budget import TrimRule, fit

BUDGET = 8_000
NEXT_CATALYSTS = 5
NEWEST_FILINGS = 5
FILINGS_PAGE = 25
SECTION_PAGE = 25  # the triggers, catalysts, cards and decisions sections
DETAIL_LINE_LIMIT = 300
SECTIONS = ("filings", "triggers", "catalysts", "cards", "decisions")

Section = Literal["filings", "triggers", "catalysts", "cards", "decisions"]

# The default reply's lists the size rule may shorten, first to last, each with the section that reads all of it.
# The events already page by cursor; the newest filings and the next catalysts are previews of their sections; the
# archived cards and the exclusions are cards the name no longer counts on; the decisions (the operator's own
# record) and the card rows (where the name counts) are what the read is for, so they go last, the rows last of all.
TRIM_ORDER: tuple[tuple[tuple[str, ...], str], ...] = (
    (("triggers", "events"), "triggers"),
    (("filings", "newest"), "filings"),
    (("card_catalysts",), "catalysts"),
    (("cards", "archived"), "cards"),
    (("cards", "excluded"), "cards"),
    (("decisions",), "decisions"),
    (("cards", "rows"), "cards"),
)


def _card_row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "thesis_id": r.get("thesis_id"),
        "thesis_name": r.get("thesis_name"),
        "segments": [link.get("link") for link in r.get("links") or []],
        "silent": r.get("silent"),
        "context_role": r.get("context_role"),
        "signed_off": r.get("signed_off"),
        "state": r.get("state"),
        "verdict": r.get("verdict"),
        "recorded_on": r.get("recorded_on"),
        "reconstructed": r.get("reconstructed"),
        "place": r.get("place"),
    }


def _card_counts(cards: dict[str, Any]) -> dict[str, Any]:
    return {
        "live_cards": cards.get("live_cards"),
        "counted": cards.get("counted"),
        "not_yet_created": cards.get("not_yet_created"),
    }


def _cards(cards: dict[str, Any]) -> dict[str, Any]:
    rows = cards.get("rows") or []
    archived = cards.get("archived") or []
    excluded = cards.get("excluded") or []
    return {
        **_card_counts(cards),
        "rows_total": len(rows),
        "rows": [_card_row(r) for r in rows],
        "archived_total": len(archived),
        "archived": list(archived),
        "excluded_total": len(excluded),
        "excluded": list(excluded),
    }


def _event(e: dict[str, Any]) -> dict[str, Any]:
    out = {
        "thesis_id": e.get("thesis_id"),
        "recorded_on": e.get("recorded_on"),
        "reconstructed": e.get("reconstructed"),
        "event_date": e.get("event_date"),
        "role": e.get("role"),
        "kind": e.get("kind"),
        "grade": e.get("grade"),
        "label": e.get("label"),
        "turns": e.get("turns"),
        "live": e.get("live"),
        "sources": [
            {"source": s.get("source"), "ref": s.get("ref"), "url": s.get("url")}
            for s in e.get("sources") or []
        ],
    }
    if e.get("insider_history_mixed"):
        # a Form 4 trigger fired before the steward's insider history cutoff (named only when true)
        out["insider_history_mixed"] = True
    return out


def _tape(tape: dict[str, Any]) -> dict[str, Any]:
    sparkline = tape.get("sparkline") or {}
    return {
        "figures": [
            {
                "key": f.get("key"),
                "label": f.get("label"),
                "value": f.get("value"),
                "unit": f.get("unit"),
                "note": f.get("note"),
                "tone": f.get("tone"),
            }
            for f in tape.get("figures") or []
        ],
        "leading": tape.get("leading"),
        "coiling": tape.get("coiling"),
        "coiling_detail": tape.get("coiling_detail"),
        "headline_notes": tape.get("headline_notes"),
        "figures_blank": tape.get("figures_blank"),
        "sparkline_bars": sparkline.get("bars"),
        "window_end": tape.get("window_end"),
    }


def _filing_rows(filings: dict[str, Any]) -> list[dict[str, Any]]:
    """Every listed filing row, newest first (the API's day order, then its row order)."""
    return [row for day in filings.get("days") or [] for row in day.get("rows") or []]


def _filing(row: dict[str, Any], *, full: bool) -> dict[str, Any]:
    out = {
        "date": row.get("date"),
        "form": row.get("form"),
        "kind": row.get("kind"),
        "headline": row.get("headline"),
        "url": row.get("url"),
    }
    if full:
        lines = row.get("detail") or []
        out["detail"] = [line[:DETAIL_LINE_LIMIT] for line in lines]
        if any(len(line) > DETAIL_LINE_LIMIT for line in lines):
            out["detail_cut_at"] = DETAIL_LINE_LIMIT
        out.update(
            {
                "accession": row.get("accession"),
                "tags": row.get("tags"),
                "routine": row.get("routine"),
                "usd": row.get("usd"),
            }
        )
    return out


def _catalyst(c: dict[str, Any]) -> dict[str, Any]:
    return {
        "thesis_id": c.get("thesis_id"),
        "label": c.get("label"),
        "kind": c.get("kind"),
        "when_date": c.get("when_date"),
        "when_label": c.get("when_label"),
    }


def _identity_brief(page: dict[str, Any]) -> dict[str, Any]:
    identity = page.get("identity") or {}
    return {
        "security_id": identity.get("security_id"),
        "ticker": identity.get("ticker"),
        "name": identity.get("name"),
    }


def _get(reply: dict[str, Any], path: tuple[str, ...]) -> list[Any]:
    node: Any = reply
    for key in path:
        node = node[key]
    return node


def _stamp_trimmed(full: dict[tuple[str, ...], int]):
    """``fit``'s render for the default reply: ``trimmed`` names each list the size rule shortened (its path to the
    section that reads the whole list), so a cut list is never silent. ``full`` = each list's length before the
    rule ran. Measured as part of the reply, so the stamp is inside the budget."""

    def render(reply: dict[str, Any]) -> dict[str, Any]:
        cut = {
            "/".join(path): section
            for path, section in TRIM_ORDER
            if len(_get(reply, path)) < full[path]
        }
        return {**reply, "trimmed": cut} if cut else reply

    return render


def _page(
    reply: dict[str, Any], key: str, items: list[Any], cursor: int, size: int
) -> dict[str, Any]:
    """One page of ``size`` items from ``cursor`` under ``key`` (``<key>_total`` beside it), within the budget."""
    reply[f"{key}_total"] = len(items)
    reply[key] = items[cursor : cursor + size]
    end = cursor + len(reply[key])
    reply["next_cursor"] = end if end < len(items) else None
    reply["next_cursor_for"] = key if end < len(items) else None
    return fit(reply, BUDGET, [TrimRule((key,), min_keep=1, start=cursor)])


def view_ticker(
    page: dict[str, Any],
    *,
    resolved: dict[str, Any],
    asof: str,
    section: Section | None = None,
    cursor: int = 0,
) -> dict[str, Any]:
    filings = page.get("filings") or {}
    rows = _filing_rows(filings)
    reply: dict[str, Any] = {
        "asof": asof,
        "source": "live",
        "clock": page.get("clock"),
        "matched": resolved.get("matched"),
        "cache": page.get("cache"),
    }
    if page.get("insider_history_flag"):
        # the steward's insider history data flag: rows dated before its cutoff may be other securities' trades
        reply["insider_history_flag"] = page["insider_history_flag"]
    if "compute_ms" in page:
        # on a cache hit the API still reports the cold time: it rides as what a cold read costs, never as this
        # read's time (the same rule as the dashboards' header)
        key = "compute_ms" if page.get("cache", "computed") == "computed" else "cold_compute_ms"
        reply[key] = page.get("compute_ms")
    triggers = page.get("triggers") or {}
    events = triggers.get("events") or []
    upcoming = [c for c in page.get("card_catalysts") or [] if not c.get("passed")]
    if section == "filings":
        reply.update(
            {
                "section": "filings",
                "identity": _identity_brief(page),
                "read_days": filings.get("read_days"),
            }
        )
        return _page(reply, "filings", [_filing(r, full=True) for r in rows], cursor, FILINGS_PAGE)
    if section == "triggers":
        reply.update(
            {
                "section": "triggers",
                "identity": _identity_brief(page),
                "window_start": triggers.get("window_start"),
                "cards_read": triggers.get("cards_read"),
                "nights_read": triggers.get("nights_read"),
            }
        )
        return _page(reply, "events", [_event(e) for e in events], cursor, SECTION_PAGE)
    if section == "catalysts":
        reply.update({"section": "catalysts", "identity": _identity_brief(page)})
        return _page(
            reply, "card_catalysts", [_catalyst(c) for c in upcoming], cursor, SECTION_PAGE
        )
    cards = page.get("cards") or {}
    decisions = page.get("decisions") or []
    if section == "cards":
        reply.update(
            {
                "section": "cards",
                "identity": _identity_brief(page),
                **_card_counts(cards),
                # in full: the section is where the default reply points when it shortens them
                "archived": cards.get("archived") or [],
                "excluded": cards.get("excluded") or [],
            }
        )
        card_rows = [_card_row(r) for r in cards.get("rows") or []]
        return _page(reply, "cards", card_rows, cursor, SECTION_PAGE)
    if section == "decisions":
        reply.update(
            {
                "section": "decisions",
                "identity": _identity_brief(page),
                "decisions_voided": page.get("decisions_voided"),
            }
        )
        return _page(reply, "decisions", list(decisions), cursor, SECTION_PAGE)
    count_by_form: dict[str, int] = {}
    for r in rows:
        count_by_form[r.get("form")] = count_by_form.get(r.get("form"), 0) + 1
    reply.update(
        {
            "identity": page.get("identity"),
            "cards": _cards(cards),
            "triggers": {
                "window_start": triggers.get("window_start"),
                "cards_read": triggers.get("cards_read"),
                "nights_read": triggers.get("nights_read"),
                "events_total": len(events),
                "events": [_event(e) for e in events[cursor:]],
            },
            "tape": _tape(page.get("tape") or {}),
            "card_catalysts_upcoming": len(upcoming),
            "card_catalysts": [_catalyst(c) for c in upcoming[:NEXT_CATALYSTS]],
            "decisions_total": len(decisions),
            "decisions": list(decisions),
            "decisions_voided": page.get("decisions_voided"),
            "filings": {
                "read_days": filings.get("read_days"),
                "rows": filings.get("rows"),
                "listed": len(rows),
                "count_by_form": count_by_form,
                "newest": [_filing(r, full=False) for r in rows[:NEWEST_FILINGS]],
            },
            "sections": list(SECTIONS),
        }
    )
    full = {path: len(_get(reply, path)) for path, _ in TRIM_ORDER}
    rules = [
        TrimRule(path, min_keep=0, start=cursor if path == ("triggers", "events") else 0)
        for path, _ in TRIM_ORDER
    ]
    return fit(reply, BUDGET, rules, render=_stamp_trimmed(full))

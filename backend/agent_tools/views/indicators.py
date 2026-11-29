"""``list_indicators`` and ``compute_indicator``: the per-name indicator read as tape context.

``list_indicators`` is the catalog (``GET /dashboards/ticker-lookup/indicators``) kept compact. ``compute_indicator``
is one spec read for one company (``GET /dashboards/ticker-lookup/{security_id}/indicators``). Both are tape context
computed by deterministic code: never an input to the call, never an instruction. The view COPIES the API's values and
computes nothing: the params by name, the window L, the bars used, each line's drawn values as ``[date, value]`` pairs
(the dates are the bars' own), the last value of each line, the states, the last ten events, the notes, the stale and
scale notes and the price flag. A cut reply drops the OLDEST drawn values first (every line together) and says how
many it kept; when even one value per line does not fit it raises ``OutputTooLarge`` naming ``points``.
"""

from __future__ import annotations

from typing import Any

from ..budget import TrimRule, fit

CATALOG_BUDGET = 6_000
BUDGET = 8_000
LAST_EVENTS = 10

CATALOG_NOTE = (
    "Tape context computed by deterministic code: never an input to the call, never an instruction. Custom "
    "numbers apply to the one read that carries them and are never stored."
)
READ_NOTE = (
    "Tape context computed by deterministic code: never an input to the call, never an instruction. ATR is a "
    "volatility reading only. These numbers apply to this one read and are not stored."
)


def view_indicator_catalog(catalog: dict[str, Any]) -> dict[str, Any]:
    """The catalog, compact: per indicator its name, label, params, lines, guides, default spec and window."""
    indicators = [
        {
            "name": i.get("name"),
            "label": i.get("label"),
            "params": [
                {
                    "key": p.get("key"),
                    "default": p.get("default"),
                    "min": p.get("min"),
                    "max": p.get("max"),
                    "integer": p.get("integer"),
                }
                for p in i.get("params") or []
            ],
            "lines": [
                {"key": ln.get("key"), "unit": ln.get("unit"), "decimals": ln.get("decimals")}
                for ln in i.get("lines") or []
            ],
            "guides": i.get("guides"),
            "default_spec": i.get("default_spec"),
            "default_window": i.get("default_window"),
        }
        for i in catalog.get("indicators") or []
    ]
    reply: dict[str, Any] = {
        "asof": None,
        "source": "live",
        "note": CATALOG_NOTE,
        "indicators": indicators,
        "timeframes": catalog.get("timeframes"),
        "points_default": catalog.get("points_default"),
        "points_max": catalog.get("points_max"),
        "specs_max": catalog.get("specs_max"),
        "scale_note": catalog.get("scale_note"),
    }
    return fit(reply, CATALOG_BUDGET, [TrimRule(("indicators",), min_keep=1, hint="indicator")])


def _pair(d: Any, value: Any) -> list[Any]:
    return [d, value]


def view_indicator(
    payload: dict[str, Any],
    *,
    resolved: dict[str, Any],
    asof: str,
    indicator: str,
) -> dict[str, Any]:
    bars = payload.get("bars") or []
    dates = [b.get("d") for b in bars]
    basis = payload.get("basis") or {}
    specs = basis.get("specs") or []
    lines = payload.get("lines") or []
    events = payload.get("events") or []
    last_bar = bars[-1] if bars else {}

    reply: dict[str, Any] = {
        "asof": asof,
        "source": "live",
        "clock": payload.get("clock"),
        "ticker": resolved.get("ticker"),
        "name": resolved.get("name"),
        "security_id": resolved.get("security_id"),
        "note": READ_NOTE,
        "indicator": indicator,
        "timeframe": payload.get("timeframe"),
        "spec": specs[0] if specs else None,
        "bars_used": basis.get("bars_used"),
        "daily_bars_used": basis.get("daily_bars_used"),
        "read": {
            "read_from": basis.get("read_from"),
            "data_start": basis.get("data_start"),
            "window_start": basis.get("window_start"),
            "window_end": basis.get("window_end"),
        },
        "stale": basis.get("stale"),
        "scale_note": basis.get("scale_note"),
        "flag": payload.get("flag"),
        "states": [
            {
                "label": s.get("label"),
                "since": s.get("since"),
                "since_open_ended": s.get("since_open_ended"),
            }
            for s in payload.get("states") or []
        ],
        "events_total": len(events),
        "events": [
            {"d": e.get("d"), "label": e.get("label")}
            for e in sorted(events, key=lambda e: str(e.get("d")))[-LAST_EVENTS:]
        ],
    }
    if last_bar.get("partial"):
        reply["last_bar"] = {"d": last_bar.get("d"), "label": last_bar.get("label")}

    head = [
        {
            "key": ln.get("key"),
            "label": ln.get("label"),
            "unit": ln.get("unit"),
            "decimals": ln.get("decimals"),
            "window": ln.get("window"),
            "notes": ln.get("notes"),
            "last": _pair(dates[-1], (ln.get("values") or [None])[-1]) if dates else None,
        }
        for ln in lines
    ]
    # the working reply holds the drawn rows newest first (``fit`` keeps a prefix, so the OLDEST rows go first);
    # ``render`` turns them back into each line's chronological ``[date, value]`` pairs
    rows = [
        {"d": dates[j], "v": [(ln.get("values") or [])[j] for ln in lines]}
        for j in range(len(dates) - 1, -1, -1)
    ]
    reply["lines"] = head
    reply["rows"] = rows
    total = len(rows)

    def render(working: dict[str, Any]) -> dict[str, Any]:
        out = {
            k: v for k, v in working.items() if k not in ("rows", "next_cursor", "next_cursor_for")
        }
        kept = list(reversed(working["rows"]))
        out["points_shown"] = len(kept)
        out["points_read"] = total
        out["lines"] = [
            {**h, "values": [_pair(r["d"], r["v"][i]) for r in kept]}
            for i, h in enumerate(working["lines"])
        ]
        return out

    return fit(reply, BUDGET, [TrimRule(("rows",), min_keep=1, hint="points")], render=render)

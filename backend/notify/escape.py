"""Text sent to Slack goes through here.

Slack reads ``<!channel>``, ``<@U123>`` and ``<https://x|label>`` as control syntax; its documented
escaping replaces ``&``, ``<`` and ``>`` with entities, so the text shows as typed and pings or
links nobody. The markup is escaped once, at the chokepoint every POST passes (``slack_message``).
That keeps the line breaks, so each template flattens every value it interpolates with ``one_line``
and a newline in a name cannot forge a line."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

# A value interpolated into a push (a thesis name, a company name, a term). Generous: a cap, not a format.
MAX_VALUE_LENGTH = 300
# The whole message AS SENT (after escaping). Slack truncates near 40,000 characters; a page this long is already a
# wall.
MAX_MESSAGE_LENGTH = 12_000

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")
_ELLIPSIS = "…"


def _cap(text: str, limit: int | None) -> str:
    if limit is not None and len(text) > limit:
        return text[: limit - 1] + _ELLIPSIS
    return text


def one_line(value: Any, limit: int | None = MAX_VALUE_LENGTH) -> str:
    """``value`` as one line: each run of newlines and other control characters becomes one space, then the
    length is capped (``None`` = no cap). No markup escaping (the chokepoint does that)."""
    text = "" if value is None else str(value)
    return _cap(_CONTROL.sub(" ", text), limit)


def _escape_markup(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def slack_escape(value: Any, limit: int | None = MAX_VALUE_LENGTH) -> str:
    """One value made inert for Slack: one line (``one_line``), capped, then ``&``, ``<``, ``>`` escaped. The
    cap applies before the escaping, so an entity is never cut in half."""
    return _escape_markup(one_line(value, limit))


# The tail a message cut at the chokepoint ends with: the cutter does not know what the text held, so it says only
# that it is shorter (a list builder that knows its count says "+N more" itself, ``listed``).
SHORTENED = "… (message shortened)"


def sent_length(text: str) -> int:
    """How long ``text`` is once escaped (``&``, ``<``, ``>`` grow): the length the caps measure."""
    return len(_escape_markup(text))


def listed(items: Sequence[str], budget: int | None = None, *, sep: str = ", ") -> str:
    """``items`` joined by ``sep``, as many as fit in ``budget`` characters AS SENT (escaped), then ``+N more``
    naming how many were left out; ``None`` = all of them. Never cuts inside an item. For a list whose builder knows
    its count, so a shortened message says what it dropped instead of vanishing names (#9)."""
    whole = sep.join(items)
    if budget is None or sent_length(whole) <= budget:
        return whole
    kept: list[str] = []
    used = 0
    for i, item in enumerate(items):
        add = (len(sep) if kept else 0) + sent_length(item)
        left_after = len(items) - i - 1
        tail = len(f" +{left_after} more") if left_after else 0
        if used + add + tail > budget:
            break
        kept.append(item)
        used += add
    dropped = len(items) - len(kept)
    if not dropped:
        return sep.join(kept)
    more = f"+{dropped} more"
    return f"{sep.join(kept)} {more}" if kept else more


def _safe_cut(escaped: str, keep: int) -> str:
    """``escaped[:keep]``, backed off so it never ends inside an entity (``&amp;``, ``&lt;``, ``&gt;``)."""
    cut = escaped[:keep]
    amp = cut.rfind("&")
    if amp != -1 and ";" not in cut[amp:]:
        cut = cut[:amp]
    return cut.rstrip()


def slack_message(text: str) -> str:
    """A whole push made inert at the chokepoint: each line escaped with ``slack_escape``, the
    template's line breaks kept, then capped to ``MAX_MESSAGE_LENGTH`` as sent. A cut message ends
    with ``SHORTENED``, and the cut never falls inside an entity."""
    # escaping only grows a line and a dropped "\r" halves at most, so twice the cap of raw text always fills the
    # cap: the work stays bounded however long the input
    raw = text[: 2 * MAX_MESSAGE_LENGTH]
    escaped = "\n".join(slack_escape(line, limit=None) for line in re.split(r"\r?\n", raw))
    if len(escaped) <= MAX_MESSAGE_LENGTH and len(raw) == len(text):
        return escaped
    return _safe_cut(escaped, MAX_MESSAGE_LENGTH - len(SHORTENED) - 1) + " " + SHORTENED

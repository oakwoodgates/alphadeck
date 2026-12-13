"""``notify.escape`` — the Slack escaper (security hardening PR 4a). Slack's documented escaping: ``&``, ``<`` and
``>`` become ``&amp;``, ``&lt;`` and ``&gt;``, which leaves ``<!channel>``, ``<@U123>`` and ``<url|label>`` inert
text; a newline or other control character in a value collapses to a space; a value is capped."""

from __future__ import annotations

import re

import pytest

from notify.escape import (
    MAX_MESSAGE_LENGTH,
    MAX_VALUE_LENGTH,
    SHORTENED,
    listed,
    one_line,
    sent_length,
    slack_escape,
    slack_message,
)


def test_slack_escape_neutralizes_the_three_markup_characters() -> None:
    assert slack_escape("<!channel> <@U123> <https://evil.example|click> A&B") == (
        "&lt;!channel&gt; &lt;@U123&gt; &lt;https://evil.example|click&gt; A&amp;B"
    )


def test_slack_escape_escapes_the_ampersand_first_so_nothing_is_double_counted() -> None:
    assert slack_escape("&lt;") == "&amp;lt;"


def test_slack_escape_collapses_newlines_and_control_characters_to_a_space() -> None:
    assert slack_escape("Acme\nCorp\r\n\tInc\x00\x1b[31m") == "Acme Corp Inc [31m"
    assert slack_escape("a\u2028b\u2029c\x85d") == "a b c d"


def test_slack_escape_caps_the_length() -> None:
    out = slack_escape("x" * 5000)
    assert len(out) == MAX_VALUE_LENGTH
    assert out.endswith("…")
    assert slack_escape("x" * MAX_VALUE_LENGTH) == "x" * MAX_VALUE_LENGTH


def test_slack_escape_caps_before_escaping_so_an_entity_is_never_cut() -> None:
    out = slack_escape("<" * 5000)
    assert out.endswith("&lt;…")


def test_slack_escape_leaves_plain_text_and_emoji_alone() -> None:
    text = "🔴 AI Memory — ARMED (warming → armed) · MU insider buy, breakout"
    assert slack_escape(text) == text


def test_slack_escape_accepts_a_non_string() -> None:
    assert slack_escape(None) == ""
    assert slack_escape(42) == "42"


def test_one_line_collapses_without_escaping() -> None:
    assert one_line("<b>\nA&B") == "<b> A&B"


def test_one_line_without_a_limit_keeps_a_long_label_whole() -> None:
    assert one_line("y" * 5000, limit=None) == "y" * 5000


def test_slack_message_keeps_the_template_line_breaks_and_escapes_every_line() -> None:
    text = "🔴 <!here> — ARMED\nA&B armed\r\nC <@U1>"
    assert slack_message(text) == "🔴 &lt;!here&gt; — ARMED\nA&amp;B armed\nC &lt;@U1&gt;"


def test_slack_message_caps_the_whole_message() -> None:
    out = slack_message("z" * (MAX_MESSAGE_LENGTH * 2))
    assert len(out) == MAX_MESSAGE_LENGTH
    assert out.endswith(SHORTENED)


def test_a_message_within_the_cap_is_not_touched() -> None:
    text = "a" * MAX_MESSAGE_LENGTH
    assert slack_message(text) == text


def _entities_whole(out: str) -> bool:
    """No raw ``<`` or ``>`` is left, and every ``&`` starts a whole entity."""
    return "<" not in out and ">" not in out and not re.search(r"&(?!amp;|lt;|gt;)", out)


@pytest.mark.parametrize("char", ["&", "<", ">"])
def test_the_cap_measures_the_text_as_sent_and_never_cuts_an_entity(char) -> None:
    """Escaping grows ``&`` five times and ``<`` / ``>`` four: the cap applies to what is SENT, so a message of
    markup characters under the cap before escaping is still cut to it after, and the cut never splits an entity.
    """
    for pad in range(5):  # every alignment of the cut against the entity
        out = slack_message("x" * pad + char * (MAX_MESSAGE_LENGTH // 2))
        assert len(out) <= MAX_MESSAGE_LENGTH
        assert out.endswith(SHORTENED)
        assert _entities_whole(out[: -len(SHORTENED)])


def test_the_old_shape_is_gone_the_cap_held_before_escaping() -> None:
    """Regression: 11,999 ampersands once passed the cap untouched and were sent as 59,995 characters."""
    out = slack_message("&" * (MAX_MESSAGE_LENGTH - 1))
    assert len(out) <= MAX_MESSAGE_LENGTH


def test_listed_keeps_whole_items_and_counts_the_rest() -> None:
    items = ["AAA", "BBB", "CCC", "DDD"]
    assert listed(items) == "AAA, BBB, CCC, DDD"
    assert listed(items, 100) == "AAA, BBB, CCC, DDD"
    assert listed(items, 12) == "AAA +3 more"
    assert listed(items, 2) == "+4 more"
    assert listed(items, 12, sep=" · ") == "AAA +3 more"


def test_listed_measures_each_item_as_sent() -> None:
    """``A&B`` is 7 characters once sent: a budget that fits it raw but not escaped leaves it out, counted."""
    assert sent_length("A&B") == 7
    assert listed(["A&B", "C"], 6) == "+2 more"
    assert listed(["A&B", "C"], 7 + 2 + 1) == "A&B, C"


def test_listed_output_fits_its_budget() -> None:
    names = [f"NAME{i:03d} (prices)" for i in range(400)]
    for budget in (50, 500, 1500):
        out = listed(names, budget)
        assert sent_length(out) <= budget
        kept = out.split(" +")[0].split(", ")
        dropped = int(out.rsplit("+", 1)[1].split()[0])
        assert len(kept) + dropped == len(names)  # every name is either listed or counted

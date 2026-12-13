"""No secret URL in any log (W0/S5, 2026-11-30).

An incoming-webhook URL is a credential, and ``httpx`` logs every request line at INFO with the FULL URL
(``HTTP Request: POST https://hooks.slack.com/services/T.../B.../xxx "HTTP/1.1 200 OK"``). The cron's
``python -m notify.page`` turns the root logger to INFO, so a page delivered through ``notify.post_text`` wrote the
webhook into the cron's log. Two guards, both stdlib, both idempotent:

- ``quiet_http_loggers()`` holds ``httpx`` and ``httpcore`` at WARNING: the per-request INFO line is never emitted
  (a failure still logs at WARNING or above, from our own callers, by class name only).
- ``install_redaction()`` replaces any webhook-shaped URL in a record's message, arguments and traceback with
  ``[redacted webhook URL]``. It is the belt to the first guard's braces: a third-party library that interpolates a
  URL into an exception still cannot reach the log with it.

Where the belt sits: in the LOG RECORD FACTORY (``logging.setLogRecordFactory``), so every record is clean from the
moment it is created, whatever logger made it and whatever handler later emits it. A handler filter alone was not
enough: the backend calls ``install_redaction()`` at import, when uvicorn has already configured its own loggers
(``uvicorn``, ``uvicorn.error``, ``uvicorn.access``, each with its own handler) and the root logger has NO handler,
so a filter on the root's handlers attached to nothing, and an app module's warning reached stderr through
``logging.lastResort`` unfiltered. A factory holds for uvicorn's access and error loggers, for ``lastResort``, and
for a handler added at any later time. The handler filter is still added to the root's handlers (the cron's and the
MCP server's ``basicConfig``), and it is a no-op on a record the factory already cleaned.

An ordinary URL (an sec.gov fetch line, a vendor API host) is left exactly as it is: only the webhook shapes are
redacted. Rotating a webhook that has already been logged is the operator's.
"""

from __future__ import annotations

import datetime as _dt
import logging
import re
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

REDACTED = "[redacted webhook URL]"

# Incoming-webhook / heartbeat shapes: the path IS the secret. Matches to the next whitespace or closing quote.
_STOP = r"[^\s'\"<>)\]]*"
_WEBHOOK = re.compile(
    r"https?://(?:"
    r"hooks\.slack(?:-gov)?\.com/" + _STOP + r"|"
    r"(?:[\w-]+\.)?(?:discord|discordapp)\.com/api/(?:v\d+/)?webhooks/" + _STOP + r"|"
    r"[\w.-]+\.webhook\.office\.com/" + _STOP + r"|"
    r"outlook\.office(?:365)?\.com/webhook/" + _STOP + r"|"
    r"hc-ping\.com/" + _STOP + r"|"
    r"[\w.:-]+/(?:api/)?webhooks?/" + _STOP + r"|"
    r"[\w.:-]+/services/T[A-Z0-9]+/B[A-Z0-9]+/" + _STOP + r")",
    re.IGNORECASE,
)


def redact(text: str) -> str:
    """``text`` with every webhook-shaped URL replaced. PURE. Every shape starts ``http(s)://``, so a text without
    ``://`` is returned as it is without running the pattern (the cheap common case; it cannot miss a URL).
    """
    if "://" not in text:
        return text
    return _WEBHOOK.sub(REDACTED, text)


# Argument types whose text can never hold a URL: passed through without calling ``str()`` on them.
_PLAIN_TYPES = (
    bool,
    int,
    float,
    complex,
    Decimal,
    UUID,
    _dt.date,
    _dt.time,
    _dt.timedelta,
    type(None),
)


def _clean_arg(value: object) -> object:
    """One format argument with any webhook URL redacted. Plain values pass unchanged (a ``%d`` still formats); a
    str is redacted (``redact`` skips the pattern when there is no ``://``); any other object whose text holds a
    webhook URL (an ``httpx.URL``, an exception) becomes its redacted text, so the argument tuple keeps its shape for
    a formatter that reads it by position (uvicorn's access formatter). An object whose ``str()`` raises is passed
    through as it is: one bad argument never stops the others being cleaned."""
    if isinstance(value, _PLAIN_TYPES):
        return value
    try:
        text = value if isinstance(value, str) else str(value)
    except (
        Exception
    ):  # noqa: BLE001 - its own formatting will fail the same way; the others still get cleaned
        return value
    clean = redact(text)
    return value if clean == text else clean


def _safe_text(value: object) -> str:
    try:
        return str(value)
    except Exception:  # noqa: BLE001 - an object with no text is named by its type
        return f"<{type(value).__name__}>"


def _args_text(args: object) -> str:
    """The arguments as text for a record whose format failed, each one on its own guard."""
    if isinstance(args, Mapping):
        return "{" + ", ".join(f"{_safe_text(k)}: {_safe_text(v)}" for k, v in args.items()) + "}"
    if isinstance(args, tuple):
        return "(" + ", ".join(_safe_text(a) for a in args) + ")"
    return _safe_text(args)


def scrub(record: logging.LogRecord) -> None:
    """Redact every webhook URL in ``record`` in place. Never raises; an unredacted line beats a lost one.

    - With arguments: the message is FORMATTED first, with the original format string and the original arguments,
      and the whole text is checked. That catches a URL wherever its pieces sit: in an argument, in the format
      string, or split across both in either order. The format string is never redacted before formatting: that
      could swallow a ``%s`` and leave an argument with no slot, and logging would then print that argument raw in
      its "--- Logging error ---" report. When the text holds a URL, the arguments are cleaned one by one; if
      formatting with the cleaned arguments gives the same redacted text, the record keeps its argument tuple or
      mapping (uvicorn's access formatter reads the tuple by position), otherwise it collapses to the redacted
      text with no arguments. A record whose format and arguments do not match is collapsed to the redacted text
      of both, never left to that report.
    - Without arguments: the message is redacted, whatever its type (``log.warning(exc)`` logs an exception object
      whose text can name the URL).
    - A traceback or stack text holding a URL is pre-formatted, redacted."""
    try:
        args = record.args
        if args:
            try:
                message = record.getMessage()
            except (
                Exception
            ):  # noqa: BLE001 - format and arguments do not match: keep the line, redacted
                text = f"{_safe_text(record.msg)} {_args_text(args)}"
                record.msg, record.args = redact(text), None
            else:
                clean = redact(message)
                if clean != message:
                    cleaned: object = args
                    if isinstance(args, tuple):
                        cleaned = tuple(_clean_arg(a) for a in args)
                    elif isinstance(args, Mapping):
                        cleaned = {k: _clean_arg(v) for k, v in args.items()}
                    try:
                        same = _safe_text(record.msg) % cleaned == clean
                    except (
                        Exception
                    ):  # noqa: BLE001 - cannot prove the cleaned arguments are enough: collapse
                        same = False
                    if same:
                        record.args = cleaned  # type: ignore[assignment]
                    else:
                        record.msg, record.args = clean, None
        else:
            text = record.msg if isinstance(record.msg, str) else _safe_text(record.msg)
            clean = redact(text)
            if clean != text:
                record.msg = clean
        if record.exc_info and not record.exc_text:
            text = logging.Formatter().formatException(record.exc_info)
            if redact(text) != text:
                record.exc_text = redact(text)
        elif record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
    except (
        Exception
    ):  # noqa: BLE001 - a log hook must never raise; an unredacted line beats a lost one
        pass


class RedactWebhookUrls(logging.Filter):
    """A handler filter running ``scrub``. Never drops a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        scrub(record)
        return True


_FACTORY_MARK = "_alphadeck_redacts_webhooks"


def _redacting(base: Callable[..., logging.LogRecord]) -> Callable[..., logging.LogRecord]:
    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = base(*args, **kwargs)
        scrub(record)
        return record

    setattr(factory, _FACTORY_MARK, True)
    return factory


def quiet_http_loggers() -> None:
    """Hold ``httpx`` and ``httpcore`` at WARNING so a request line (the full URL) is never logged at INFO."""
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def install_redaction() -> None:
    """Redact webhook URLs in every log record of this process (the module docstring): wrap the log record factory
    once, and put ``RedactWebhookUrls`` on each current root handler once. Idempotent; safe before or after any
    logging configuration."""
    current = logging.getLogRecordFactory()
    if not getattr(current, _FACTORY_MARK, False):
        logging.setLogRecordFactory(_redacting(current))
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactWebhookUrls) for f in handler.filters):
            handler.addFilter(RedactWebhookUrls())

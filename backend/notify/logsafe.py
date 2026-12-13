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

import logging
import re
from collections.abc import Callable, Mapping
from typing import Any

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
    """``text`` with every webhook-shaped URL replaced. PURE."""
    return _WEBHOOK.sub(REDACTED, text)


def _clean_arg(value: object) -> object:
    """One format argument with any webhook URL redacted. Numbers pass unchanged (a ``%d`` still formats); any
    other object whose text holds a webhook URL (an ``httpx.URL``, an exception) becomes its redacted text, so the
    argument tuple keeps its shape for a formatter that reads it by position (uvicorn's access formatter).
    """
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    text = value if isinstance(value, str) else str(value)
    clean = redact(text)
    return value if clean == text else clean


def scrub(record: logging.LogRecord) -> None:
    """Redact every webhook URL in ``record`` in place: the format string, each argument (the tuple or mapping
    keeps its shape), then, if a URL still survives the join (split across the string and an argument), the whole
    message is collapsed to its redacted text. A traceback or stack text holding a URL is pre-formatted, redacted.
    Never raises; an unredacted line beats a lost one."""
    try:
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        args = record.args
        if isinstance(args, tuple):
            record.args = tuple(_clean_arg(a) for a in args)
        elif isinstance(args, Mapping):
            record.args = {k: _clean_arg(v) for k, v in args.items()}
        message = record.getMessage()
        clean = redact(message)
        if clean != message:
            record.msg, record.args = clean, None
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

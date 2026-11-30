"""No secret URL in any log (W0/S5, 2026-11-30).

An incoming-webhook URL is a credential, and ``httpx`` logs every request line at INFO with the FULL URL
(``HTTP Request: POST https://hooks.slack.com/services/T.../B.../xxx "HTTP/1.1 200 OK"``). The cron's
``python -m notify.page`` turns the root logger to INFO, so a page delivered through ``notify.post_text`` wrote the
webhook into the cron's log. Two guards, both stdlib, both idempotent:

- ``quiet_http_loggers()`` holds ``httpx`` and ``httpcore`` at WARNING: the per-request INFO line is never emitted
  (a failure still logs at WARNING or above, from our own callers, by class name only).
- ``install_redaction()`` adds a ``logging.Filter`` to every root handler that replaces any webhook-shaped URL in a
  record's message, arguments and traceback with ``[redacted webhook URL]``. It is the belt to the first guard's
  braces: a third-party library that interpolates a URL into an exception still cannot reach the log with it.

An ordinary URL (an sec.gov fetch line, a vendor API host) is left exactly as it is: only the webhook shapes are
redacted. Rotating a webhook that has already been logged is the operator's.
"""

from __future__ import annotations

import logging
import re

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


class RedactWebhookUrls(logging.Filter):
    """Rewrites a record so no webhook URL survives in its message or traceback. Never drops a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            clean = redact(message)
            if clean != message:
                record.msg, record.args = clean, None
            if record.exc_info and not record.exc_text:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            if record.exc_text:
                record.exc_text = redact(record.exc_text)
            if record.stack_info:
                record.stack_info = redact(record.stack_info)
        except (
            Exception
        ):  # noqa: BLE001 - a log filter must never raise; an unredacted line beats a lost one
            pass
        return True


def quiet_http_loggers() -> None:
    """Hold ``httpx`` and ``httpcore`` at WARNING so a request line (the full URL) is never logged at INFO."""
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def install_redaction() -> None:
    """Put ``RedactWebhookUrls`` on every handler of the root logger (once each). Call it AFTER ``basicConfig``."""
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactWebhookUrls) for f in handler.filters):
            handler.addFilter(RedactWebhookUrls())

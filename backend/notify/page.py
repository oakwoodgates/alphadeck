"""The in-band failure page: ``python -m notify.page --asof YYYY-MM-DD --reason "..."``.

The cron shell (``scripts/daily_cron.sh``) calls it once a night has failed for good, so a pass that
died or never reached the database still pages. It needs no database (a test pins that importing it
loads neither ``db`` nor ``psycopg``), never raises, always exits 0 and reads no thesis. It pages
through ``get_notifier().notify_health``; when that seam cannot be built, a stdlib POST to
``SLACK_WEBHOOK_URL`` is the fallback."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import urllib.request
from dataclasses import dataclass
from datetime import date

from notify import HealthEvent, Notifier, get_notifier
from notify.escape import slack_message
from notify.logsafe import install_redaction, quiet_http_loggers

_log = logging.getLogger("alphadeck.notify.page")

# A page is one line in Slack and in the log: collapse whitespace and cap the length so a runaway reason
# (a pasted traceback) cannot turn the page into a wall.
_MAX_REASON = 400
_DEFAULT_REASON = "unspecified failure"
# the last-resort POST's wall bound; the shell also wraps the whole CLI in `timeout`
_FALLBACK_TIMEOUT_S = 10.0


@dataclass(frozen=True)
class RunFailurePage(HealthEvent):
    """A health page whose news is one failure the shell observed, not a pass's counts. A
    ``HealthEvent`` subclass so it rides ``Notifier.notify_health``; ``label`` ignores the inherited
    counts. ``asof`` may be ``None`` when the shell's date did not parse."""

    reason: str = _DEFAULT_REASON

    @property
    def label(self) -> str:
        night = self.asof.isoformat() if self.asof else "(asof unknown)"
        return f"cron {night}: FAILED — {self.reason}"


def _clean(reason: str | None) -> str:
    text = " ".join((reason or "").split())
    if len(text) > _MAX_REASON:
        text = text[: _MAX_REASON - 1] + "…"
    return text or _DEFAULT_REASON


def _parse_asof(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None  # quiet: the page says the night is unknown


def failure_event(asof: date | None, reason: str | None) -> RunFailurePage:
    """The page for one failure, zero counts (see ``RunFailurePage``)."""
    return RunFailurePage(
        asof=asof,  # None is allowed here (the field is typed ``date``); ``label`` handles it
        theses=0,
        withheld_no_live=0,
        withheld_failure=0,
        errored=0,
        edgar_fetches=0,
        frozen=False,
        reason=_clean(reason),
    )


def _fallback_post(text: str) -> None:
    """The last resort when the notify seam itself cannot be built: a stdlib JSON POST to the raw
    ``SLACK_WEBHOOK_URL``. Never raises; never logs the URL (an incoming-webhook URL is a credential). The second
    Slack chokepoint (security PR 4a): the text is made inert exactly as ``notify.post_text`` makes it.
    """
    url = (os.environ.get("SLACK_WEBHOOK_URL") or "").strip()
    if not url:
        _log.error("failure page: no SLACK_WEBHOOK_URL, so this log line is the only record")
        return
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps({"text": slack_message(text)}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=_FALLBACK_TIMEOUT_S):  # the operator-set URL
            pass
        _log.warning("failure page: delivered by the stdlib fallback")
    except Exception as exc:  # noqa: BLE001 — best-effort delivery, never raises
        _log.error("failure page: the stdlib fallback could not deliver (%s)", type(exc).__name__)


def send_page(asof: date | None, reason: str | None, *, notifier: Notifier | None = None) -> bool:
    """Deliver one failure page. True when the notify seam took it; False when the seam could not be
    built or raised and the stdlib fallback ran. Never raises. ``notifier`` is the test seam;
    without it ``get_notifier()`` is resolved here, so a broken Settings lands in the fallback."""
    event = failure_event(asof, reason)
    try:
        sink = notifier if notifier is not None else get_notifier()
        sink.notify_health(event)
        return True
    except Exception:  # noqa: BLE001 — the page must survive a broken seam
        _log.exception(
            "failure page: the notify seam failed; falling back to a raw webhook POST"
        )  # quiet: the page goes out by the raw webhook fallback below
        # the record, in the same shape the LogNotifier writes
        _log.error("CRON HEALTH %s", event.label)
        _fallback_post(f"🚨 {event.label}")
        return False


class _Parser(argparse.ArgumentParser):
    """argparse that RAISES on a usage error instead of exiting 2: a mistyped shell call must still page."""

    def error(self, message: str):
        raise ValueError(message)


def main(argv: list[str] | None = None) -> int:
    """The CLI. Always returns 0 (``--help`` included); a usage error still sends a page, with a reason
    saying the call itself was malformed, because the shell only calls this when something already failed.
    """
    logging.basicConfig(level=logging.INFO, format="notify.page %(levelname)s: %(message)s")
    # INFO on the root would otherwise let httpx log the full webhook URL of every page it posts
    quiet_http_loggers()
    install_redaction()
    p = _Parser(
        prog="python -m notify.page",
        description="Send ONE failure page (Slack when SLACK_WEBHOOK_URL is set, else a loud log line). "
        "Needs no database; never raises; always exits 0.",
    )
    p.add_argument("--asof", default=None, help="the night that failed, YYYY-MM-DD")
    p.add_argument(
        "--reason",
        default=None,
        help="what failed, in a few words (no thesis names; the shell composes it)",
    )
    asof: date | None = None
    reason: str | None = None
    try:
        args = p.parse_args(argv)
        asof, reason = _parse_asof(args.asof), args.reason
    except SystemExit:  # --help / --version print and exit; nothing failed, so nothing to page
        return 0  # quiet: only --help exits here; a usage error raises ValueError and pages
    except Exception:  # noqa: BLE001 — a malformed call must still page
        reason = "the failure page was called with unparseable arguments"  # quiet: the page still goes out, saying the call was malformed
    try:
        send_page(asof, reason)
    except (
        Exception
    ):  # noqa: BLE001 — send_page never raises; belt-and-suspenders for an exit-0 contract
        _log.exception(
            "failure page: unexpected error"
        )  # quiet: send_page never raises; this only keeps the exit code at 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""W0/S5: no secret URL in any log. Real ``httpx.post`` calls against a local stub server (a 500, then a refused
connection) with the root logger at INFO, the way ``python -m notify.page`` runs it."""

from __future__ import annotations

import io
import logging
import socket
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from notify import SlackNotifier, page, post_text
from notify.logsafe import (
    REDACTED,
    RedactWebhookUrls,
    install_redaction,
    quiet_http_loggers,
    redact,
)

_SECRET = "T0AAAAAAA/B0BBBBBBB/xYzSecretTokenValue"


class _Stub500(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - the stdlib's name
        # read the request body first: a socket closed with unread data resets on Windows, and the client then
        # reads a ReadError instead of the 500 (a flake the one retry made twice as likely)
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(500)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):  # silence the stub's own stderr
        pass


@pytest.fixture
def stub_url():
    server = HTTPServer(("127.0.0.1", 0), _Stub500)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_port}/services/{_SECRET}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def refused_url():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens: a real connect failure
    return f"http://127.0.0.1:{port}/services/{_SECRET}"


@pytest.fixture
def root_log():
    """The root logger at INFO with one handler, as ``notify.page.main`` leaves it, and the httpx loggers in
    their library-default state whatever an earlier test in this worker did (``app.main`` calls
    ``quiet_http_loggers()`` at import, and the MCP server at startup). All state touched is restored.
    """
    root = logging.getLogger()
    saved_root = (root.level, list(root.handlers), logging.root.manager.disable)
    names = ("httpx", "httpcore")
    saved_http = {
        n: (lg.level, lg.disabled, lg.propagate, list(lg.handlers), list(lg.filters))
        for n, lg in ((n, logging.getLogger(n)) for n in names)
    }
    # the plain record factory: the premise test needs the unguarded state, whatever an earlier test (or an
    # ``app.main`` import) in this worker installed
    saved_factory = logging.getLogRecordFactory()
    logging.setLogRecordFactory(logging.LogRecord)
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(logging.Formatter("%(name)s %(levelname)s: %(message)s"))
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    logging.disable(logging.NOTSET)
    for n in names:
        lg = logging.getLogger(n)
        lg.setLevel(logging.NOTSET)
        lg.disabled, lg.propagate, lg.handlers, lg.filters = False, True, [], []
    yield buf
    logging.setLogRecordFactory(saved_factory)
    root.handlers = saved_root[1]
    root.setLevel(saved_root[0])
    logging.disable(saved_root[2])
    for n, (lvl, dis, prop, hs, fs) in saved_http.items():
        lg = logging.getLogger(n)
        lg.setLevel(lvl)
        lg.disabled, lg.propagate, lg.handlers, lg.filters = dis, prop, hs, fs


def test_the_premise_httpx_logs_the_full_url_at_info(stub_url, root_log):
    """Without the guard the leak is real: this is what the cron's log held."""
    post_text(stub_url, "x", timeout=5)
    assert _SECRET in root_log.getvalue()


def test_no_url_at_info_after_the_quiet_helper(stub_url, root_log):
    quiet_http_loggers()
    delivered, detail = post_text(stub_url, "x", timeout=5)
    assert delivered is False and detail == "Slack answered 500 (after one retry)"
    assert _SECRET not in root_log.getvalue() and stub_url not in root_log.getvalue()
    assert _SECRET not in detail


def test_the_filter_alone_redacts_the_url_httpx_logs(stub_url, root_log):
    install_redaction()  # the quiet helper NOT called: the filter is the second guard
    post_text(stub_url, "x", timeout=5)
    out = root_log.getvalue()
    assert _SECRET not in out and REDACTED in out


def test_a_connect_failure_is_still_logged_at_warning_and_redacted(refused_url, root_log):
    quiet_http_loggers()
    install_redaction()
    delivered, detail = post_text(refused_url, "x", timeout=5)
    assert (
        delivered is False
        and detail.startswith("could not reach Slack (")
        and _SECRET not in detail
    )
    # the notifier's fail-open warning is the loud line for the failure; it names no URL
    page.send_page(date(2026, 11, 30), "boom", notifier=SlackNotifier([refused_url]))
    out = root_log.getvalue()
    assert "WARNING" in out and "could not reach Slack" in out
    assert _SECRET not in out


def test_a_url_inside_an_exception_traceback_is_redacted(root_log):
    install_redaction()
    try:
        raise httpx.HTTPStatusError(
            f"Server error '500' for url 'https://hooks.slack.com/services/{_SECRET}'",
            request=httpx.Request("POST", "https://hooks.slack.com/x"),
            response=httpx.Response(500),
        )
    except httpx.HTTPStatusError:
        logging.getLogger("some.lib").error("delivery failed", exc_info=True)
    out = root_log.getvalue()
    assert "delivery failed" in out and _SECRET not in out and REDACTED in out


def test_the_fallback_post_never_carries_the_url(monkeypatch, refused_url, root_log):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", refused_url)
    page._fallback_post("🚨 cron 2026-11-30: FAILED - x")
    out = root_log.getvalue()
    assert "could not deliver" in out and _SECRET not in out


def test_a_non_secret_url_passes_the_filter_unchanged(root_log):
    install_redaction()
    line = "fetched https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=0001318605 ok"
    logging.getLogger("ingest").warning("%s", line)
    assert line in root_log.getvalue() and REDACTED not in root_log.getvalue()
    assert redact(line) == line


@pytest.mark.parametrize(
    "url",
    [
        "https://hooks.slack.com/services/T01/B02/abc",
        "https://discord.com/api/webhooks/123/abcdef",
        "https://hc-ping.com/0a1b2c3d-1111-2222-3333-444455556666/start",
    ],
)
def test_webhook_shapes_are_redacted(url):
    assert redact(f"POST {url} done") == f"POST {REDACTED} done"


def test_install_redaction_is_idempotent(root_log):
    install_redaction()
    install_redaction()
    handler = logging.getLogger().handlers[0]
    assert sum(isinstance(f, RedactWebhookUrls) for f in handler.filters) == 1


def test_main_wires_both_guards(monkeypatch, root_log):
    """``notify.page.main`` (the cron's entry) leaves httpx quiet and the root handler filtered."""
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    monkeypatch.setattr(page, "send_page", lambda *a, **k: True)
    page.main(["--asof", "2026-11-30", "--reason", "x"])
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


# --- the running backend: uvicorn configures its own loggers before app.main installs the belt -----------------

_FAKE_HOOK = "https://hooks.slack.com/services/T000/B000/XXXX"


@pytest.fixture
def uvicorn_logging():
    """Logging configured exactly as ``uvicorn`` does before it imports ``app.main`` (its ``LOGGING_CONFIG``: its
    own three loggers with their own handlers, NOTHING on the root), with every touched piece restored after.
    """
    import logging.config

    from uvicorn.config import LOGGING_CONFIG

    root = logging.getLogger()
    names = ("uvicorn", "uvicorn.error", "uvicorn.access")
    saved = {
        n: (lg.level, lg.disabled, lg.propagate, list(lg.handlers), list(lg.filters))
        for n, lg in ((n, logging.getLogger(n)) for n in names)
    }
    saved_root = (root.level, list(root.handlers), logging.root.manager.disable)
    saved_factory = logging.getLogRecordFactory()
    logging.setLogRecordFactory(
        logging.LogRecord
    )  # the unguarded state, as before app.main is imported
    root.setLevel(logging.WARNING)
    logging.disable(logging.NOTSET)

    def configure():
        # called in the test body: pytest's own capture handlers sit on the root by then, so clear them; the
        # streams resolve to the CURRENT (captured) stdout/stderr
        root.handlers = []
        logging.config.dictConfig(LOGGING_CONFIG)

    yield configure
    logging.setLogRecordFactory(saved_factory)
    for n, (lvl, dis, prop, hs, fs) in saved.items():
        lg = logging.getLogger(n)
        lg.setLevel(lvl)
        lg.disabled, lg.propagate, lg.handlers, lg.filters = dis, prop, hs, fs
    root.handlers = saved_root[1]
    root.setLevel(saved_root[0])
    logging.disable(saved_root[2])


def test_the_backend_redacts_a_module_loggers_line_under_uvicorns_logging(uvicorn_logging, capsys):
    """The order the running backend has: uvicorn's logging first, then ``app.main``'s ``install_redaction()`` at
    import. A module logger's warning has no root handler and reaches stderr through ``logging.lastResort``; it is
    redacted all the same."""
    uvicorn_logging()
    assert logging.getLogger().handlers == []  # the premise: nothing on the root to filter
    install_redaction()
    logging.getLogger("pipeline.daily").warning("posting to %s failed", _FAKE_HOOK)
    err = capsys.readouterr().err
    assert "posting to" in err and REDACTED in err
    assert "T000/B000/XXXX" not in err


def test_the_backend_redacts_uvicorns_error_and_access_lines(uvicorn_logging, capsys):
    """uvicorn's own loggers (their own handlers, no propagation): the error line and the access line are both
    redacted, and the access formatter still gets its positional arguments (the line is emitted, not lost).
    """
    uvicorn_logging()
    install_redaction()
    logging.getLogger("uvicorn.error").error("Exception in ASGI application: %s", _FAKE_HOOK)
    logging.getLogger("uvicorn.access").info(
        '%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "GET", f"/x?u={_FAKE_HOOK}", "1.1", 200
    )
    out = capsys.readouterr()
    assert "Exception in ASGI application" in out.err and REDACTED in out.err
    assert "127.0.0.1:5000" in out.out and "200" in out.out and REDACTED in out.out
    assert "T000/B000/XXXX" not in out.err + out.out
    assert (
        "Logging error" not in out.err
    )  # the access formatter did not choke on the cleaned arguments


def test_a_handler_added_after_the_install_is_redacted_too(uvicorn_logging):
    uvicorn_logging()
    install_redaction()
    buf = io.StringIO()
    logging.getLogger().addHandler(logging.StreamHandler(buf))  # configured AFTER the install
    try:
        raise RuntimeError(f"Server error for url '{_FAKE_HOOK}'")
    except RuntimeError:
        logging.getLogger("notify").warning("delivery failed", exc_info=True)
    text = buf.getvalue()
    assert "delivery failed" in text and REDACTED in text and "T000/B000/XXXX" not in text


def test_an_object_argument_holding_a_url_is_redacted(uvicorn_logging, capsys):
    """httpx passes the request URL as an ``httpx.URL`` object, not a str: it is redacted as its text."""
    uvicorn_logging()
    install_redaction()
    logging.getLogger("httpx").warning("HTTP Request: %s %s", "POST", httpx.URL(_FAKE_HOOK))
    err = capsys.readouterr().err
    assert "HTTP Request: POST" in err and REDACTED in err and "T000/B000/XXXX" not in err


def test_the_record_factory_is_wrapped_once(uvicorn_logging):
    uvicorn_logging()
    install_redaction()
    first = logging.getLogRecordFactory()
    install_redaction()
    assert logging.getLogRecordFactory() is first


# --- a placeholder inside the URL: format first, then redact ----------------------------------------------------


def test_a_url_whose_token_is_a_placeholder_is_redacted_and_never_lost(uvicorn_logging, capsys):
    """``"posting https://hooks.slack.com/services/%s"`` with the token path as the argument: redacting the format
    string first swallowed the ``%s``, ``getMessage`` then raised on the leftover argument, and logging printed
    ``--- Logging error ---`` with the argument (the token) raw. The message is formatted first, then redacted.
    """
    uvicorn_logging()
    install_redaction()
    logging.getLogger("pipeline.daily").warning(
        "posting https://hooks.slack.com/services/%s failed", "T000/B000/XXXX"
    )
    err = capsys.readouterr().err
    assert "Logging error" not in err
    assert "posting" in err and REDACTED in err and "failed" in err
    assert "T000/B000/XXXX" not in err


def test_a_dict_args_record_is_redacted(uvicorn_logging, capsys):
    uvicorn_logging()
    install_redaction()
    logging.getLogger("notify").warning(
        "posting %(host)s/services/%(path)s for %(who)s",
        {"host": "https://hooks.slack.com", "path": "T000/B000/XXXX", "who": "a user"},
    )
    err = capsys.readouterr().err
    assert "Logging error" not in err and "for a user" in err
    assert "T000/B000/XXXX" not in err


def test_the_access_record_keeps_its_argument_tuple(uvicorn_logging):
    """uvicorn's access formatter unpacks ``record.args`` by position: the cleaned record keeps all five."""
    uvicorn_logging()
    install_redaction()
    seen: list[object] = []

    class _Keep(logging.Filter):
        def filter(self, record):
            seen.append(record.args)
            return True

    access = logging.getLogger("uvicorn.access")
    access.addFilter(_Keep())
    access.info(
        '%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "GET", f"/x?u={_FAKE_HOOK}", "1.1", 200
    )
    (args,) = seen
    assert isinstance(args, tuple) and len(args) == 5
    assert args[0] == "127.0.0.1:5000" and args[4] == 200 and REDACTED in args[2]


def test_one_argument_whose_str_raises_does_not_stop_the_others(uvicorn_logging, capsys):
    uvicorn_logging()
    install_redaction()

    class _Bad:
        def __str__(self):
            raise RuntimeError("no text")

        __repr__ = __str__

    record = logging.LogRecord("x", logging.WARNING, "f", 1, "%s %s", (_Bad(), _FAKE_HOOK), None)
    from notify.logsafe import scrub

    scrub(record)
    assert REDACTED in str(record.args if record.args else record.msg)
    assert "T000/B000/XXXX" not in str(record.args if record.args else record.msg)


def test_an_exception_object_logged_as_the_message_is_redacted(uvicorn_logging, capsys):
    """``log.warning(exc)``: the message is an object, not a str, and there are no arguments. Its text is checked
    all the same (an httpx error's text can name the URL it was posting to)."""
    uvicorn_logging()
    install_redaction()

    class _PostFailed(Exception):
        def __str__(self):
            return f"post failed for {_FAKE_HOOK}"

    logging.getLogger("notify").warning(_PostFailed())
    err = capsys.readouterr().err
    assert "post failed for" in err and REDACTED in err
    assert "T000/B000/XXXX" not in err


def test_a_url_split_with_its_start_in_the_argument_is_redacted_whole(uvicorn_logging, capsys):
    """The scheme and host arrive as the argument and the token path sits in the format string. Cleaning the
    argument alone would leave the token path behind, so the joined message is what gets checked."""
    uvicorn_logging()
    install_redaction()
    logging.getLogger("notify").warning(
        "split %s/B000/XXXX done", "https://hooks.slack.com/services/T000"
    )
    err = capsys.readouterr().err
    assert "Logging error" not in err
    assert "split" in err and REDACTED in err
    assert "B000/XXXX" not in err and "T000" not in err


@pytest.mark.parametrize("module", ["pipeline.daily", "editions.run"])
def test_the_cron_entry_points_install_the_redaction(root_log, module, capsys):
    """The nightly's processes that send pushes and pages (``scripts/daily_cron.sh`` runs both): their ``main``
    installs the belt before anything else (``--help`` exits right after it)."""
    import importlib

    mod = importlib.import_module(module)
    assert not getattr(logging.getLogRecordFactory(), "_alphadeck_redacts_webhooks", False)
    with pytest.raises(SystemExit):
        mod.main(["--help"])
    capsys.readouterr()
    assert getattr(logging.getLogRecordFactory(), "_alphadeck_redacts_webhooks", False)
    assert logging.getLogger("httpx").level == logging.WARNING
    logging.getLogger("pipeline.daily").warning("posting to %s", _FAKE_HOOK)
    out = root_log.getvalue()
    assert REDACTED in out and "T000/B000/XXXX" not in out

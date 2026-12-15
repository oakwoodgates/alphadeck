"""A fake Alpha Deck API over the synthetic fixtures: an httpx ``MockTransport`` handler for in-process tests and
a stdlib loopback HTTP server for the real stdio-client test. GET only; it records every request it answers.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import httpx

from tests.agent_tools import admin_fixtures as afx
from tests.agent_tools import dashboard_fixtures as dfx
from tests.agent_tools import fixtures as fx
from tests.agent_tools import research_fixtures as rfx

UNDATED = {"what-changed", "catalyst-calendar"}  # the two dashboards whose route takes no asof
THESIS_ID = fx.uid("thesis", 0)
SECURITY_ID = fx.uid("sec", "lookup")


# --- the routes, in the order they are tried: (method, exact path | compiled pattern, handler) ----------------------
# A handler takes (api, query, **named groups) and returns (status, body), or None to let the next route try.


def _clock(api: FakeApi, query: dict[str, str]):
    return 200, fx.CLOCK


def _theses(api: FakeApi, query: dict[str, str]):
    with_call = query.get("with_call") == "true"
    if with_call and "asof" not in query:
        return 422, {"detail": "with_call=true requires asof (YYYY-MM-DD)"}
    listed = api.theses if api.theses is not None else fx.theses_list(with_call)
    return 200, listed


def _data_flags(api: FakeApi, query: dict[str, str]):
    return 200, fx.data_flags_all()


def _ticker_resolve(api: FakeApi, query: dict[str, str]):
    if query.get("t", "").upper() == "TK01":
        return 200, fx.ticker_resolve()
    return 404, {"detail": "no company with ticker"}


def _ticker_lookup(api: FakeApi, query: dict[str, str]):
    return 200, fx.ticker_lookup()


def _indicator_catalog(api: FakeApi, query: dict[str, str]):
    return 200, fx.indicator_catalog()


def _indicators(api: FakeApi, query: dict[str, str]):
    """``GET /{security_id}/indicators``: the real kernel over the synthetic walk; a spec outside the catalog is the
    route's 422 whose detail is the catalog's own message."""
    from indicators.catalog import SpecError

    if "asof" not in query:
        return 422, {"detail": "asof: Field required"}
    try:
        return 200, fx.indicators_reply(
            query["spec"],
            asof=query["asof"],
            timeframe=query.get("tf", "daily"),
            points=int(query.get("points", "252")),
        )
    except SpecError as exc:
        return 422, {"detail": str(exc)}


def _dashboard(api: FakeApi, query: dict[str, str], slug: str):
    if slug not in dfx.PAYLOADS:
        return None
    if slug not in UNDATED and "asof" not in query:
        return 422, {"detail": "asof: Field required"}
    if slug == "rotation-map" and query.get("group_by") == "business_type":
        # the comparison's two dates: the end night serves the end variant (keys differ, not labels)
        if query.get("asof") == dfx.ASOF_END:
            return 200, dfx.rotation_map_end("business_type")
        return 200, dfx.rotation_map("business_type")
    return 200, dfx.PAYLOADS[slug]()


def _thesis(api: FakeApi, query: dict[str, str], thesis_id: str, tail: str):
    if thesis_id not in {t["id"] for t in fx.theses_list(with_call=False)}:
        return 404, {"detail": "thesis not found"}
    tail = tail.strip("/")
    if tail == "" and thesis_id in api.details:
        return 200, api.details[thesis_id]
    if tail == "call" and thesis_id in api.calls:
        return 200, api.calls[thesis_id]
    payload = {
        "": fx.thesis_detail,
        "call": fx.call_payload,
        "data-flags": fx.data_flags_one,
        "display-signals": fx.display_signals,
        "decisions": fx.decisions,
    }.get(tail)
    return (200, payload()) if payload is not None else None


def _known(thesis_id: str) -> bool:
    return thesis_id in {t["id"] for t in fx.theses_list(with_call=False)}


def _scored(api: FakeApi, query: dict[str, str], thesis_id: str):
    if not _known(thesis_id):
        return 404, {"detail": "thesis not found"}
    if "asof" not in query:
        return 422, {"detail": "asof: Field required"}
    return 200, rfx.scored()


def _thesis_values(api: FakeApi, query: dict[str, str], thesis_id: str):
    if not _known(thesis_id):
        return 404, {"detail": "thesis not found"}
    return 200, rfx.thesis_values()


def _runs(api: FakeApi, query: dict[str, str], thesis_id: str):
    if not _known(thesis_id):
        return 404, {"detail": "thesis not found"}
    if api.runs_disabled:
        return 404, {"detail": "run loader is disabled"}
    return 200, rfx.runs() if thesis_id == rfx.THESIS_ID else []


def _run(api: FakeApi, query: dict[str, str], thesis_id: str, run_id: str):
    if not _known(thesis_id):
        return 404, {"detail": "thesis not found"}
    if api.runs_disabled:
        return 404, {"detail": "run loader is disabled"}
    drafts = {rfx.RUN_LATEST_ID: rfx.run_latest, rfx.RUN_SMALL_ID: rfx.run_small}
    if thesis_id != rfx.THESIS_ID or run_id not in drafts:
        return 404, {"detail": "saved run not found"}
    return 200, drafts[run_id]()


def _extract(api: FakeApi, query: dict[str, str], security_id: str):
    if security_id != SECURITY_ID:
        return 404, {"detail": "security not found"}
    # the route's rule (W7a): a plain user's extract is the purity candidate only
    return 200, rfx.extract(thesis_scoped="thesis_id" in query, purity_only=not api.steward)


def _onboarding(api: FakeApi, query: dict[str, str], thesis_id: str):
    if not _known(thesis_id):
        return 404, {"detail": "thesis not found"}
    return 200, rfx.onboarding()


def _build_studio(api: FakeApi, query: dict[str, str], thesis_id: str):
    if not _known(thesis_id):
        return 404, {"detail": "thesis not found"}
    return 200, api.build_studio if api.build_studio is not None else rfx.build_studio()


def _build_runs(api: FakeApi, query: dict[str, str], thesis_id: str):
    if not _known(thesis_id):
        return 404, {"detail": "thesis not found"}
    if api.build_runs_404:
        return 404, {"detail": "run loader is disabled"}
    if api.build_runs is not None:
        return 200, api.build_runs
    return 200, rfx.build_runs() if thesis_id == rfx.THESIS_ID else []


def _playbooks(api: FakeApi, query: dict[str, str]):
    include_archived = query.get("include_archived") == "true"
    if api.playbooks is not None:
        return 200, api.playbooks
    return 200, rfx.playbooks_list(include_archived=include_archived)


def _playbook_detail(api: FakeApi, query: dict[str, str], playbook_id: str):
    if api.playbook_details and playbook_id in api.playbook_details:
        return 200, api.playbook_details[playbook_id]
    known_ids = {p["id"] for p in (api.playbooks or rfx.playbooks_list(include_archived=True))}
    if playbook_id not in known_ids:
        return 404, {"detail": "playbook not found"}
    return 200, rfx.playbook_detail(playbook_id)


def _auth_me(api: FakeApi, query: dict[str, str]):
    if (
        api.me_role is None
    ):  # the default: no login door, so a stdio server stays the plain principal
        return None
    body = {"id": "00000000-0000-0000-0000-00000000fa4e", "role": api.me_role}
    if (
        api.me_account_role is not None
    ):  # a read-only token's own account role (the API's `account_role`)
        body["account_role"] = api.me_account_role
    return 200, body


def _admin(api: FakeApi, query: dict[str, str], build: Callable[[], dict]):
    if not api.steward:  # the real route's ``require_super_admin``
        return 403, {"detail": "stewards only"}
    return 200, build()


def _admin_splits(api: FakeApi, query: dict[str, str]):
    return _admin(api, query, lambda: api.splits if api.splits is not None else afx.splits())


def _admin_split_tape(api: FakeApi, query: dict[str, str], version_id: str):
    """``GET /admin/splits/{version_id}/tape``: the synthetic window around the listed version's key date (404 for
    a version the list does not hold); ``api.tape_status`` makes every tape read answer that status instead.
    """
    if not api.steward:
        return 403, {"detail": "stewards only"}
    if api.tape_status is not None:
        return api.tape_status, {"detail": "the tape read failed"}
    body = api.splits if api.splits is not None else afx.splits()
    listed = [
        e for b in afx.SPLIT_BUCKETS for e in body.get(b) or [] if e["version_id"] == version_id
    ]
    if not listed:
        return 404, {"detail": f"no split version {version_id}"}
    return 200, afx.split_tape(version_id, query.get("around", listed[0]["key_date"]))


def _admin_status(api: FakeApi, query: dict[str, str]):
    return _admin(api, query, lambda: api.status if api.status is not None else afx.status())


_FLAG_SLUG = re.compile(r"^[a-z0-9-]{1,64}$")


def _admin_share_audit(api: FakeApi, query: dict[str, str]):
    """``GET /admin/share-audit``: ``api.share_audit`` (default: ``afx.share_audit()``)."""
    return _admin(
        api, query, lambda: api.share_audit if api.share_audit is not None else afx.share_audit()
    )


def _admin_queue(api: FakeApi, query: dict[str, str]):
    """``GET /admin/platform-values/queue``: the API's ``pen``, ``section``, ``flag`` filters and paging over ``api.queue``."""
    try:
        limit, offset = int(query.get("limit", "50")), int(query.get("offset", "0"))
    except ValueError:
        return 422, {"detail": "queue: parameter out of bounds"}
    pen = query.get("pen")
    section = query.get("section")
    flag = query.get("flag")
    if (
        not 1 <= limit <= 200
        or offset < 0
        or pen not in (None, "after", "only", "exclude")
        or section
        not in (
            None,
            "all",
            "user_flags",
            "audit_findings",
            "superseded_findings",
            "cash_burn",
            "shares_outstanding",
        )
        or (flag is not None and not _FLAG_SLUG.match(flag))
    ):
        return 422, {"detail": "queue: parameter out of bounds"}
    if section in ("user_flags", "audit_findings", "superseded_findings") and flag is not None:
        return 422, {"detail": f"flag cannot be used with section={section}"}
    items = api.queue if api.queue is not None else afx.queue_items()
    return _admin(
        api,
        query,
        lambda: afx.queue_page(
            items,
            limit=limit,
            offset=offset,
            pen=pen or "after",
            section=section or "all",
            flag=flag,
        ),
    )


def _admin_company(api: FakeApi, query: dict[str, str], security_id: str):
    if not api.steward:
        return 403, {"detail": "stewards only"}
    if security_id != SECURITY_ID:
        return 404, {"detail": "No such company."}
    return 200, api.company if api.company is not None else afx.company()


def _admin_holds(api: FakeApi, query: dict[str, str]):
    return _admin(api, query, lambda: api.holds if api.holds is not None else afx.holds())


def _admin_filing(api: FakeApi, query: dict[str, str], accession: str, document: str = ""):
    """``GET /admin/filings/{accession}[/{document}]``: the REAL route functions over ``api.filing_cache`` (a
    cache-shaped temp folder), so the wire shape is the API's own; an ``HTTPException`` answers its status.
    """
    from fastapi import HTTPException

    from app.routers import admin_filings

    if not api.steward:
        return 403, {"detail": "stewards only"}
    if api.filing_cache is None:
        return None
    try:
        if not document:
            out = admin_filings.filing_documents(accession, cache_dir=api.filing_cache)
        else:
            at = query.get("at")
            out = admin_filings.filing_text(
                accession,
                document,
                find=query.get("find"),
                at=None if at is None else int(at),
                offset=int(query.get("offset", "0")),
                limit=int(query.get("limit", str(admin_filings.MATCH_LIMIT_DEFAULT))),
                cache_dir=api.filing_cache,
            )
    except HTTPException as e:
        return e.status_code, {"detail": e.detail}
    return 200, out.model_dump(mode="json")


def _admin_onboarding(api: FakeApi, query: dict[str, str]):
    return _admin(
        api,
        query,
        lambda: api.admin_onboarding if api.admin_onboarding is not None else rfx.onboarding(),
    )


ROUTES: tuple[tuple[str, str | re.Pattern[str], Callable[..., tuple[int, object] | None]], ...] = (
    ("GET", "/clock", _clock),
    ("GET", "/auth/me", _auth_me),
    ("GET", "/admin/splits", _admin_splits),
    ("GET", re.compile(r"^/admin/splits/(?P<version_id>[^/]+)/tape$"), _admin_split_tape),
    ("GET", "/admin/status", _admin_status),
    ("GET", "/admin/platform-values/queue", _admin_queue),
    ("GET", "/admin/share-audit", _admin_share_audit),
    ("GET", re.compile(r"^/admin/platform-values/(?P<security_id>[^/]+)$"), _admin_company),
    ("GET", "/admin/insider-holds", _admin_holds),
    (
        "GET",
        re.compile(r"^/admin/filings/(?P<accession>[^/]+)(?:/(?P<document>[^/]+))?$"),
        _admin_filing,
    ),
    ("GET", "/admin/onboarding", _admin_onboarding),
    ("GET", "/theses", _theses),
    ("GET", "/data-flags", _data_flags),
    ("GET", "/dashboards/ticker-lookup/resolve", _ticker_resolve),
    ("GET", "/dashboards/ticker-lookup/indicators", _indicator_catalog),
    ("GET", f"/dashboards/ticker-lookup/{SECURITY_ID}/indicators", _indicators),
    ("GET", f"/dashboards/ticker-lookup/{SECURITY_ID}", _ticker_lookup),
    ("GET", re.compile(r"^/*workbench/theses/(?P<thesis_id>[^/]+)/scored$"), _scored),
    ("GET", re.compile(r"^/*workbench/theses/(?P<thesis_id>[^/]+)/onboarding$"), _onboarding),
    ("GET", re.compile(r"^/*platform-values/theses/(?P<thesis_id>[^/]+)$"), _thesis_values),
    ("GET", re.compile(r"^/*workbench/theses/(?P<thesis_id>[^/]+)/runs$"), _runs),
    (
        "GET",
        re.compile(r"^/*workbench/theses/(?P<thesis_id>[^/]+)/runs/(?P<run_id>[^/]+)$"),
        _run,
    ),
    ("GET", re.compile(r"^/*workbench/securities/(?P<security_id>[^/]+)/extract$"), _extract),
    ("GET", re.compile(r"^/*build/theses/(?P<thesis_id>[^/]+)/studio$"), _build_studio),
    ("GET", re.compile(r"^/*build/theses/(?P<thesis_id>[^/]+)/runs$"), _build_runs),
    ("GET", "/playbooks", _playbooks),
    ("GET", re.compile(r"^/*playbooks/(?P<playbook_id>[^/]+)$"), _playbook_detail),
    ("GET", re.compile(r"^/*dashboards/(?P<slug>[^/]+)/*$"), _dashboard),
    ("GET", re.compile(r"^/*theses/(?P<thesis_id>[^/]+)(?:/(?P<tail>.*))?$"), _thesis),
)


class FakeApi:
    def __init__(
        self,
        theses: list[dict] | None = None,
        calls: dict[str, dict] | None = None,
        details: dict[str, dict] | None = None,
        runs_disabled: bool = False,
        steward: bool = True,
        me_role: str | None = None,
        me_account_role: str | None = None,
        splits: dict | None = None,
        status: dict | None = None,
        queue: list[dict] | None = None,
        company: dict | None = None,
        holds: dict | None = None,
        admin_onboarding: dict | None = None,
        tape_status: int | None = None,
        build_studio: dict | None = None,
        build_runs: list[dict] | None = None,
        build_runs_404: bool = False,
        playbooks: list[dict] | None = None,
        playbook_details: dict[str, dict] | None = None,
        filing_cache: object = None,
        share_audit: dict | None = None,
    ) -> None:
        # GET /auth/me answers this role (None = 404): what a stdio server learns its scopes from
        self.me_role = me_role
        self.me_account_role = me_account_role
        # the caller is a super admin: /admin/* answers 403 "stewards only" otherwise
        self.steward = steward
        self.splits = splits  # the GET /admin/splits payload (default: afx.splits())
        self.status = status  # the GET /admin/status payload (default: afx.status())
        # every GET /admin/splits/{version_id}/tape answers this status (None: the synthetic window)
        self.tape_status = tape_status
        # the whole Shared facts queue (the fake pages and filters it like the route; default: afx.queue_items()),
        # the company page of TK01 (afx.company()), the held rows (afx.holds()) and the shared onboarding queue
        # (the card's own fixture, the same wire shape)
        self.queue = queue
        self.company = company
        self.holds = holds
        self.admin_onboarding = admin_onboarding
        self.theses = theses
        self.details = (
            details or {}
        )  # thesis id -> its GET /theses/{id} payload (default: fx.thesis_detail)
        self.runs_disabled = runs_disabled  # the run loader off: the two /runs reads answer 404
        self.calls = (
            calls or {}
        )  # thesis id -> its /call payload (default: fx.call_payload for every card)
        self.build_studio = build_studio
        self.build_runs = build_runs
        self.build_runs_404 = build_runs_404
        self.playbooks = playbooks
        self.playbook_details = playbook_details or {}
        # a cache-shaped folder the filing reader's real route functions read (``tests/filing_cache_fixtures.py``)
        self.filing_cache = filing_cache
        # the GET /admin/share-audit payload (default: afx.share_audit())
        self.share_audit = share_audit
        self.requests: list[tuple[str, str, dict]] = []

    def route(self, method: str, path: str, query: dict[str, str]) -> tuple[int, object]:
        self.requests.append((method, path, query))
        if method != "GET":
            return 405, {"detail": "read-only fake"}
        for route_method, matcher, handler in ROUTES:
            if route_method != method:
                continue
            if isinstance(matcher, str):
                groups = {} if path == matcher else None
            else:
                hit = matcher.match(path)
                groups = hit.groupdict(default="") if hit else None
            if groups is None:
                continue
            answer = handler(self, query, **groups)
            if answer is not None:  # None = this route declines; a later route may answer
                return answer
        return 404, {"detail": "Not Found"}

    def handler(self, request: httpx.Request) -> httpx.Response:
        query = dict(parse_qsl(request.url.query.decode()))
        status, body = self.route(request.method, request.url.path, query)
        return httpx.Response(status, json=body)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


class LoopbackServer:
    """The fake API on ``127.0.0.1:<free port>`` in a thread (for a subprocess MCP server to read)."""

    def __init__(self, api: FakeApi) -> None:
        fake = api

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 (stdlib name)
                url = urlsplit(self.path)
                status, body = fake.route("GET", url.path, dict(parse_qsl(url.query)))
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):  # quiet
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> LoopbackServer:
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

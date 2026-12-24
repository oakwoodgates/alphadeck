"""The API's error contract (docs/SECURITY.md, Errors): what a failed request answers.

Every unhandled failure answers a fixed sentence for its class plus a reference id; the exception is
logged under that id. No SQL, value, path or upstream text is in the body. A steward also sees the
exception class and message; an unknown caller counts as a plain user. ``install`` registers the
handlers; a route that catches an exception raises ``fail(...)`` for the same contract.
"""

from __future__ import annotations

import logging
import secrets
from typing import Any

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.auth import CurrentUser, require_user
from domain.text_types import DECISION_NOTE_MIN

_log = logging.getLogger("alphadeck.errors")

# Seconds a 503 asks the client to wait before retrying.
RETRY_AFTER_S = 5

# The fixed sentence per class of failure. Each is a complete plain sentence: the frontend shows ``detail`` as is.
SENTENCES: dict[str, str] = {
    "data": (
        "The request has a value the database cannot store (a character, number or date out of range). "
        "Check it and try again."
    ),
    "unique": "That already exists, so it was not saved again.",
    "constraint": "The request breaks one of the data rules, so nothing was saved. Check it and try again.",
    "too_large": "A value in the request is too large to store. Shorten it and try again.",
    "busy": "The database took too long to answer. Try again in a moment.",
    "unavailable": "The database cannot be reached right now. Try again in a moment.",
    "server": "Something went wrong on the server. Try again, and quote the reference if it keeps happening.",
    # A new-member ingest job's unexpected failure, shown on its poll (workbench/ingest_jobs.py).
    "fetch": "The data fetch failed on the server. Try again, and quote the reference if it keeps happening.",
    # Every password-check slot stayed taken (app.auth.password_check_slot): sign-in and
    # change-password answer 503 with Retry-After. No reference: nothing failed, the server is busy.
    "signin_busy": "Sign-in is busy. Try again in a moment.",
}


# (docs/TENANT_SCOPES.md) The Workbench's company-catalyst form is retired (company catalysts are
# platform data), and only a steward sets a share count or a cash/burn value by hand (the value is
# shared by every workspace). Complete sentences: shown as is.
CATALYST_FORM_RETIRED = "Company catalysts move to the thesis's catalyst list in V2; this form is retired on this branch."
STEWARD_SETS_PLATFORM_VALUE = (
    "Only a steward can set a share count or cash/burn value. It is shared by every workspace."
)


# (docs/PLATFORM_VALUES.md) The steward's platform-value actions (``platform_values.steward``). One
# fixed sentence per refusal ``kind``; the status comes from the exception's class
# (``PlatformValueConflict`` 409, ``PlatformValueInvalid`` 422). Complete sentences: shown as is.
PLATFORM_VALUE_NOT_FOUND = "There is no such company, candidate or decision."
PLATFORM_VALUE_SENTENCES: dict[str, str] = {
    # 422: the request cannot be stored
    "after_today": "The value is dated after today, so it would never be shown. Nothing was saved.",
    "nothing": "This candidate records that no value was found, so there is nothing to approve.",
    "no_value": "This candidate does not carry a complete value. Correct the value instead.",
    "no_basis": (
        "This count's share basis is not settled, so it cannot be approved as it stands. Set the count basis with "
        "Fix instead."
    ),
    "bad_ads": (
        "The ADS ratio and its status do not match: a ratio needs the status known, and unread carries no "
        "ratio. Nothing was saved."
    ),
    "bad_values": "The value is incomplete, so nothing was saved. Check it and try again.",
    "blank_reason": "A dismissal needs a reason. Nothing was saved.",
    "decision_note": (
        f"Approve and Fix need a note of at least {DECISION_NOTE_MIN} characters: the filing, the sentence that "
        "decides it, and the second source. Nothing was saved."
    ),
    # 409: the value's state refuses it
    "older_than_shown": (
        "A value with a later date is shown, so this one would not be. Nothing was saved."
    ),
    "not_shown": "This value would not be shown, so nothing was saved.",
    "already_decided": "This candidate already has a decision. Undo that decision first.",
    "wrong_candidate": "That candidate belongs to another company or value type. Nothing was saved.",
    "undo_of_undo": "An undo cannot be undone. Make a new decision instead.",
    "already_undone": "That decision is already undone.",
    "already_pinned": "This value is already pinned.",
    "not_pinned": "This value is not pinned.",
    # stale companies (migration 0232): 422 first, then 409
    "stale_bad_action": "That is not a stale-company action. Nothing was saved.",
    "stale_bad_reason": "That is not a stale-company reason. Nothing was saved.",
    "stale_needs_permanent": (
        "Keep, Withhold and Successor need a permanent reason (deregistered, delisted, wound down or succeeded). "
        "Nothing was saved."
    ),
    "stale_blank_note": "This decision needs a note. Nothing was saved.",
    "stale_successor_reason": (
        "A successor is named only with Point to successor and the reason succeeded. Nothing was saved."
    ),
    "stale_no_successor": "Name the successor's ticker or CIK. Nothing was saved.",
    "stale_bad_cik": "A CIK is 1 to 10 digits. Nothing was saved.",
    "stale_self_successor": "A company cannot be its own successor. Nothing was saved.",
    "stale_nothing_to_withhold": "No share count is shown, so there is nothing to withhold. Nothing was saved.",
    "stale_not_stale": "This company's share count is current, so it needs no stale-company decision.",
    "stale_already_decided": "A decision already stands on this count. Reopen it first.",
    "stale_reopen_of_reopen": "A reopen cannot be reopened. Record a new reason instead.",
    "stale_not_standing": "Only the company's standing row can be reopened.",
}
# "Extract now" refusals, before anything is fetched or written.
PLATFORM_VALUE_NO_CIK = "This company has no CIK, so its SEC filings cannot be read. Resolve its CIK first. Nothing was fetched."
PLATFORM_VALUE_FUND = "This is a fund: its share count comes from the fund's own filings, not this extraction. Nothing was fetched."


# The share-count audit's "Raise as findings" (``app/routers/admin_share_audit.py``): refused before anything is
# raised (409). The detail a steward sees names the window or the pass.
SHARE_AUDIT_REFUSED = "Findings are not raised during the nightly window or while a pass runs. Nothing was raised; try again later."
SHARE_AUDIT_UNSURE = (
    "The app could not tell whether a nightly pass, backfill or repair is running, so it raised nothing. "
    "Try again later."
)
SHARE_AUDIT_NO_RUN = (
    "The share-count audit has no stored run to raise findings from. Nothing was raised."
)
SHARE_AUDIT_STALE = (
    "The share-count audit's last run is too old to raise findings from; the next nightly run replaces it. "
    "Nothing was raised."
)
SHARE_AUDIT_OLD_CODE = (
    "The share-count audit's last run was made by an earlier version of the audit; the next nightly run replaces "
    "it. Nothing was raised."
)


# A malformed ALPHADECK_CRON_AT, wherever a route reads the schedule (the value itself: a steward only, and the log).
SCHEDULE_SETTING_MALFORMED = "The server's nightly schedule setting is malformed, so the schedule cannot be read. A steward needs to fix it."


# (docs/VALUE_FLAGS.md) A user's flag on a platform value (``platform_values.flags``). One fixed
# sentence per refusal ``kind``; the status comes from the exception's class (``FlagConflict`` 409,
# ``FlagInvalid`` 422, ``FlagNotFound`` 404). Complete sentences: shown as is.
VALUE_FLAG_STEWARD = "The steward corrects values on the company page. A flag is for users."
VALUE_FLAG_NOT_FOUND = "There is no such flag."
VALUE_FLAG_SENTENCES: dict[str, str] = {
    # 409: the flag's state refuses it
    "already_open": "You already have an open flag on this value. The steward will look at it.",
    "already_closed": "This flag is already closed.",
    "not_closed": "This flag is still open, so there is nothing to reopen.",
    "already_reopened": "This flag was already reopened. Reopen its newest closed flag instead.",
    "withdrawn_by_user": "The user withdrew this flag. Only a flag you closed can be reopened.",
    "user_has_open_flag": "The user has a newer open flag on this value, so this one is not reopened.",
    "newer_finding_open": "A newer audit finding is open on this value, so this one is not reopened.",
    "wrong_decision": (
        "That decision is not a standing approve or correct of this company's value made after the flag was "
        "raised, or it set the value the flag reports. Close the flag as kept instead. Nothing was saved."
    ),
    # 422: the request cannot be stored
    "fixed_needs_decision": "Closing a flag as fixed needs the decision that fixed it. Nothing was saved.",
    "decision_on_kept": "A flag closed as kept names no decision. Nothing was saved.",
    "blank_note": "Closing a flag as kept needs a note for the user. Nothing was saved.",
    "finding_blank_note": (
        f"Closing a finding needs a note for the record of at least {DECISION_NOTE_MIN} characters: the filing, the "
        "sentence that decides it, and the second source. Nothing was saved."
    ),
}


def new_reference() -> str:
    """A short random id (8 hex characters) that ties a response to its log line."""
    return secrets.token_hex(4)


def note_caller(request: Request, user: CurrentUser = Depends(require_user)) -> None:
    """Router dependency: remember the signed-in caller on the request, so a global handler knows whether to show
    the underlying error (a steward) or not (anyone else). It shares ``require_user``'s cached result.
    """
    request.state.caller = user


def _is_steward(user: CurrentUser | None) -> bool:
    return bool(user is not None and user.is_super_admin)


def caller_of(request: Request) -> CurrentUser | None:
    """The caller ``note_caller`` recorded, or None (the open login route, or a failure before the gate)."""
    return getattr(request.state, "caller", None)


def describe(exc: BaseException) -> str:
    """The underlying error as a steward sees it: class and message, on one line."""
    text = " ".join(str(exc).split())
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def message(sentence: str, ref: str, exc: BaseException | str, *, steward: bool) -> str:
    """The response text: the fixed sentence, the reference, and (for a steward only) the underlying error.
    ``exc`` is the exception, or its description already stored by ``describe`` (a background job keeps the
    description and builds the text when it is polled, once the caller is known)."""
    out = f"{sentence} Reference {ref}."
    if steward:
        out += f" Detail: {describe(exc) if isinstance(exc, BaseException) else exc}"
    return out


def log_failure(
    status: int, sentence: str, ref: str, exc: BaseException, *, detail: str | None = None
) -> None:
    """Log ``exc`` with its traceback under ``ref`` (ERROR for a 5xx, WARNING otherwise). ``detail``, when given,
    is logged after it: the steward-only text the exception itself does not carry."""
    level = logging.ERROR if status >= 500 else logging.WARNING
    _log.log(
        level,
        "%s Reference %s. (%d %s)%s",
        sentence,
        ref,
        status,
        type(exc).__name__,
        f" Detail: {detail}" if detail else "",
        exc_info=(type(exc), exc, exc.__traceback__),
    )


def fail(
    status: int,
    sentence: str,
    exc: BaseException,
    *,
    user: CurrentUser | None = None,
    request: Request | None = None,
    headers: dict[str, str] | None = None,
) -> HTTPException:
    """The ONE helper a route uses for a failure it caught: log ``exc`` under a new reference id and return the
    ``HTTPException`` to raise (``raise fail(...) from exc``). The caller is ``user``, else the one recorded on
    ``request``; a steward's detail carries the underlying error after the sentence."""
    caller = user if user is not None else (caller_of(request) if request is not None else None)
    ref = new_reference()
    log_failure(status, sentence, ref, exc)
    return HTTPException(
        status_code=status,
        detail=message(sentence, ref, exc, steward=_is_steward(caller)),
        headers=headers,
    )


def classify(exc: BaseException) -> tuple[int, str]:
    """The (status, sentence key) a database error answers. Order matters: the specific classes are subclasses of
    ``OperationalError`` / ``IntegrityError`` in psycopg."""
    e = psycopg.errors
    if isinstance(exc, e.UniqueViolation):
        return 409, "unique"
    if isinstance(exc, (e.CheckViolation, e.ForeignKeyViolation, e.NotNullViolation)):
        return 422, "constraint"
    if isinstance(exc, psycopg.IntegrityError):
        return 409, "constraint"
    if isinstance(exc, psycopg.DataError):
        return 422, "data"
    if isinstance(exc, e.ProgramLimitExceeded):
        return 413, "too_large"
    if isinstance(exc, (e.QueryCanceled, e.LockNotAvailable)):
        return 503, "busy"
    if isinstance(exc, psycopg.OperationalError):
        return 503, "unavailable"
    return 500, "server"


def _respond(request: Request, exc: BaseException, status: int, key: str) -> JSONResponse:
    sentence = SENTENCES[key]
    ref = new_reference()
    log_failure(status, sentence, ref, exc)
    headers = {"Retry-After": str(RETRY_AFTER_S)} if status == 503 else None
    return JSONResponse(
        status_code=status,
        content={"detail": message(sentence, ref, exc, steward=_is_steward(caller_of(request)))},
        headers=headers,
    )


async def database_error(request: Request, exc: Exception) -> JSONResponse:
    status, key = classify(exc)
    return _respond(request, exc, status, key)


async def server_error(request: Request, exc: Exception) -> JSONResponse:
    """Any exception nothing else handled. Starlette's server-error layer runs this, sends the 500, then re-raises
    so the server's own log still records the crash."""
    return _respond(request, exc, 500, "server")


def _without_input(err: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in err.items() if k not in ("input", "url")}


async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's 422 for a request that does not match its model, minus the echoed ``input``."""
    return JSONResponse(
        status_code=422,
        content={"detail": jsonable_encoder([_without_input(e) for e in exc.errors()])},
    )


def install(app: FastAPI) -> None:
    """Register the handlers on ``app``."""
    app.add_exception_handler(RequestValidationError, validation_error)  # type: ignore[arg-type]
    app.add_exception_handler(psycopg.Error, database_error)
    app.add_exception_handler(Exception, server_error)


__all__ = [
    "PLATFORM_VALUE_NOT_FOUND",
    "PLATFORM_VALUE_SENTENCES",
    "RETRY_AFTER_S",
    "SCHEDULE_SETTING_MALFORMED",
    "SENTENCES",
    "caller_of",
    "classify",
    "describe",
    "fail",
    "install",
    "log_failure",
    "message",
    "new_reference",
    "note_caller",
]

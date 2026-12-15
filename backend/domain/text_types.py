"""The request INPUT LIMITS, defined once (security hardening PR 3, docs/SECURITY.md §Request limits).

Limits apply to what comes IN on a request and NEVER when stored data is read. The domain models (``Thesis``,
``BasketMember``, ``Segment``, ``ExtractedFact``, ...) are built from database rows and server-side extraction on
every load (the nightly, the replay harness, the backtest, every route), so none of these types may appear on a
domain model's own field: one stored value over a limit would make that card unloadable everywhere. They are used
only on the REQUEST models in ``app/schemas_api.py`` (and the request-side copies of the nested domain models there)
and on query parameters.

The rules every text class shares:

- leading and trailing whitespace is trimmed, and nothing else about the value is altered;
- a NUL or any other control character (Unicode category Cc: U+0000-U+001F, U+007F-U+009F) is refused; the prose
  classes (``Prose``, ``Narrative``, ``Excerpt``) allow tab, newline and carriage return, the one-line classes allow
  none;
- a value over its limit is refused (422 naming the field and the limit), never cut.

Numbers are finite (no NaN, no Infinity) and ranged; a request date sits in a window around today's market date.
Each limit is a named constant here, so raising one is a one-line change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Annotated, Any

from annotated_types import Ge, Gt, Le
from pydantic import AfterValidator, AllowInfNan, GetCoreSchemaHandler, StringConstraints
from pydantic_core import CoreSchema, core_schema

from domain import market_time
from securities.symbols import normalize_ticker

# --- the limits ----------------------------------------------------------------------------------------------------

# text, in characters (after the trim)
LINE_MAX = (
    200  # a one-line label: a name, a link label, a role, a ticker shown as a label, a token name
)
PROSE_MAX = (
    2_000  # short prose: a link descriptor, thesis fit, a kill criterion, a reason, a ratify note
)
NARRATIVE_MAX = 20_000  # the thesis narrative
# the floor on a steward's value-decision note (an Approve, a Fix, an audit finding's close): enough that "ok" is
# refused and the filing, its deciding sentence and the second source fit; the ceiling is PROSE_MAX
DECISION_NOTE_MIN = 20
TERM_MAX = 200  # a search term, a seed, a surfaced term
URL_MAX = 2_000  # a URL or a ``source_ref``
EMAIL_MAX = 254
PASSWORD_MIN = 12  # app.auth.MIN_PASSWORD_LEN: every stored password was set under it
PASSWORD_MAX = 1_024
SEARCH_Q_MAX = 100  # the security search ``q``
CIK_MAX_DIGITS = 10
EXCERPT_MAX = 4_000  # one located passage sent back to the flag explainer
# a catalyst calendar row's label: wider than a Line because the list is re-sent whole and a stored label can be a
# sentence (the nuclear theme row, converted from a conviction's label, is 227 characters)
CATALYST_LABEL_MAX = 500

# the OAuth sign-in's unauthenticated routes (security PR 5; app/oauth/provider.py): checked by the provider, since
# the request models there are the MCP SDK's, not ours
OAUTH_STATE_MAX = 512  # the `state` an app sends to /authorize (echoed back on the redirect)
PKCE_CHALLENGE_MIN, PKCE_CHALLENGE_MAX = (
    43,
    128,
)  # RFC 7636: a code challenge is 43 to 128 characters
OAUTH_SCOPE_MAX = 200  # the space-separated scope string an app asks for
OAUTH_REDIRECT_URIS_MAX = 10  # redirect URIs on one client (each at most URL_MAX)

# collections, in items
BASKET_MAX = 3_000  # basket rows per card
SEGMENTS_MAX = 100  # links per card
TERMS_MAX = 500  # terms per card
SEEDS_MAX = 100  # seeds per term run
SURFACED_TERMS_MAX = 200  # surfaced terms per basket row
CATALYSTS_MAX = 500
KILL_CRITERIA_MAX = 200
EXCLUSIONS_MAX = 5_000
IDENTITY_OVERRIDES_MAX = 3_000  # one per basket row at most
EXPLAIN_PASSAGES_MAX = 10
EXPLAIN_FLAGS_MAX = 20

# the per-name indicator read (``GET /dashboards/ticker-lookup/{security_id}/indicators``): one ``spec`` is an
# indicator name with optional numbers, like ``macd(12,26,9)``; the kernel's catalog checks each number's range
INDICATOR_SPEC_MAX = 40  # characters in one spec
INDICATOR_SPEC_PATTERN = r"^[A-Za-z][A-Za-z0-9_]*(\([0-9., ]*\))?$"
INDICATOR_SPECS_MAX = 8  # specs on one read
INDICATOR_POINTS_MAX = 600  # bars drawn by one read

# numbers
MIX_PCT_MIN, MIX_PCT_MAX = 0.0, 100.0
SHARES_MAX = 1e13  # largest stored share count: 6.1e10
# ordinary shares per ADS: a fraction allowed (W4: Genmab 0.1), down to a ten-thousandth of a share
ADS_RATIO_MIN, ADS_RATIO_MAX = 0.0001, 1_000_000
MONEY_ABS_MAX = 1e15  # cash and quarterly burn, either sign (largest stored: 2.8e12)
# a currency: an ISO 4217 code, three capital letters (the steward states a cash/burn value's statement currency;
# the same rule as the stored column's check, migration 0208)
CURRENCY_CODE_PATTERN = r"^[A-Z]{3}$"
# a year-to-date pace's span in days (migration 0209): above zero, at most a fiscal year and a week (the extractor's
# ``ExtractorConfig.pace_ytd_max_days``, 371, so a 53-week year fits)
BURN_DAYS_MAX = 371
DECISION_AMOUNT_MAX = 1e13  # a decision's shares and price

# dates
REQUEST_DATE_MIN = date(1990, 1, 1)
REQUEST_DATE_AHEAD_DAYS = 366  # after today's market date
# a catalyst calendar row's date: the calendar legitimately holds events years out (a bridge that ends in 2027), and
# the whole list is re-sent on every save, so the forward window is about ten years
CATALYST_DATE_AHEAD_DAYS = 3_660
ASOF_MIN = date(2000, 1, 1)
ASOF_AHEAD_DAYS = 7

# the triage-session autosave (opaque, never interpreted)
STATE_MAX_BYTES = 25 * 1024 * 1024  # the request body; the nginx ceiling on that location
STATE_MAX_DEPTH = 32


@dataclass(frozen=True)
class Bounded:
    """A marker in a type's metadata: this request type carries its own limit. The guard test
    (``tests/app/test_request_bounds_guard.py``) reads it; pydantic ignores it."""

    kind: str


# --- text ---------------------------------------------------------------------------------------------------------

_CONTROL_ANY = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_CONTROL_BUT_BREAKS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def _one_line(value: str) -> str:
    if _CONTROL_ANY.search(value):
        raise ValueError(
            "must not contain a control character (a NUL, a tab, a line break or similar)"
        )
    return value


def _prose(value: str) -> str:
    if _CONTROL_BUT_BREAKS.search(value):
        raise ValueError(
            "must not contain a control character other than a tab or a line break (a NUL or similar)"
        )
    return value


def _line_type(max_length: int, kind: str) -> Any:
    return Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=max_length),
        AfterValidator(_one_line),
        Bounded(kind),
    ]


def _prose_type(max_length: int, kind: str) -> Any:
    return Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=max_length),
        AfterValidator(_prose),
        Bounded(kind),
    ]


Line = _line_type(LINE_MAX, "line")
Term = _line_type(TERM_MAX, "term")
UrlText = _line_type(URL_MAX, "url")
EmailIn = _line_type(EMAIL_MAX, "email")
SearchQuery = _line_type(SEARCH_Q_MAX, "search")
Prose = _prose_type(PROSE_MAX, "prose")
Narrative = _prose_type(NARRATIVE_MAX, "narrative")
Excerpt = _prose_type(EXCERPT_MAX, "excerpt")
CatalystLabel = _line_type(CATALYST_LABEL_MAX, "catalyst_label")

# One indicator spec on a query (``rsi(14)``): a name, then digits, dots, commas and spaces inside one pair of
# parentheses. The shape only; the indicator and its number ranges are the kernel catalog's (``indicators``).
IndicatorSpecIn = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=INDICATOR_SPEC_MAX,
        pattern=INDICATOR_SPEC_PATTERN,
    ),
    Bounded("indicator_spec"),
]

# A password is counted as typed: never trimmed (a space is part of it) and never inspected beyond its length (it is
# only ever hashed). The bounds are checked by the request model, so a refused one never reaches the hash.
PasswordIn = Annotated[
    str,
    StringConstraints(min_length=PASSWORD_MIN, max_length=PASSWORD_MAX),
    Bounded("password"),
]


def _cik(value: str) -> str:
    if not (value.isascii() and value.isdigit()):
        raise ValueError(f"a CIK is 1 to {CIK_MAX_DIGITS} digits")
    return value


CikIn = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=CIK_MAX_DIGITS),
    AfterValidator(_cik),
    Bounded("cik"),
]

# A ticker typed into a request that can reach the shared security master (security hardening PR 1a): stripped +
# uppercased, then held to ``securities.symbols`` (1-12 of A-Z 0-9 . -, starting with a letter or digit), else 422
# before the route runs.
TickerIn = Annotated[str, AfterValidator(normalize_ticker), Bounded("ticker")]

# --- numbers ------------------------------------------------------------------------------------------------------

_FINITE = AllowInfNan(False)
FiniteFloat = Annotated[float, _FINITE, Bounded("finite")]
MixPct = Annotated[float, _FINITE, Ge(MIX_PCT_MIN), Le(MIX_PCT_MAX), Bounded("mix_pct")]
Shares = Annotated[float, _FINITE, Gt(0), Le(SHARES_MAX), Bounded("shares")]
Money = Annotated[float, _FINITE, Ge(-MONEY_ABS_MAX), Le(MONEY_ABS_MAX), Bounded("money")]
# the investment part of a cash figure (never negative; the steward also checks it is not above the cash)
MoneyPart = Annotated[float, _FINITE, Ge(0), Le(MONEY_ABS_MAX), Bounded("money_part")]
# a cash/burn value's year-to-date pace span (0209): whole days above zero
BurnDays = Annotated[int, Ge(1), Le(BURN_DAYS_MAX), Bounded("burn_days")]
CurrencyCode = Annotated[
    str,
    StringConstraints(strip_whitespace=True, pattern=CURRENCY_CODE_PATTERN),
    Bounded("currency"),
]
DecisionAmount = Annotated[
    float, _FINITE, Ge(0), Le(DECISION_AMOUNT_MAX), Bounded("decision_amount")
]
AdsRatio = Annotated[float, _FINITE, Ge(ADS_RATIO_MIN), Le(ADS_RATIO_MAX), Bounded("ads_ratio")]

# --- dates --------------------------------------------------------------------------------------------------------


def _window(lo: date, ahead_days: int) -> Any:
    def check(value: date) -> date:
        hi = market_time.market_today() + timedelta(days=ahead_days)
        if not lo <= value <= hi:
            raise ValueError(
                f"must be on or after {lo.isoformat()} and no later than {hi.isoformat()} "
                f"({ahead_days} days after today's market date)"
            )
        return value

    return check


# A date on a request body: not before 1990-01-01, not more than 366 days after today's market date.
RequestDate = Annotated[
    date, AfterValidator(_window(REQUEST_DATE_MIN, REQUEST_DATE_AHEAD_DAYS)), Bounded("date")
]
# A catalyst calendar row's date: not before 1990-01-01, not more than 3,660 days after today's market date.
CatalystDate = Annotated[
    date,
    AfterValidator(_window(REQUEST_DATE_MIN, CATALYST_DATE_AHEAD_DAYS)),
    Bounded("catalyst_date"),
]
_check_asof = _window(ASOF_MIN, ASOF_AHEAD_DAYS)


class AsofDate(date):
    """An ``asof`` (or other date) QUERY parameter on a read: not before 2000-01-01, not more than 7 days after
    today's market date. Earlier than any data the app holds; a cold read per distinct date is what the bound
    protects.

    A class rather than an ``Annotated`` alias because FastAPI keeps an ``Annotated`` type's validators only in the
    ``Annotated[..., Query()]`` form, and the routes declare ``asof: AsofDate = Query(...)`` (so each keeps its own
    description and its parameter order). Validation hands the route a plain ``date``; the schema is a plain
    ``format: date`` string, so the contract does not change."""

    BOUNDED = Bounded("asof")

    @classmethod
    def __get_pydantic_core_schema__(cls, source: Any, handler: GetCoreSchemaHandler) -> CoreSchema:
        return core_schema.no_info_after_validator_function(_check_asof, core_schema.date_schema())


# --- the opaque blob ----------------------------------------------------------------------------------------------


def json_depth(value: Any, *, stop_after: int | None = None) -> int:
    """The nesting depth of parsed JSON: 1 for a flat object or array, 0 for a scalar. Walks the containers in place
    with an explicit stack (no copy, no recursion); string contents are never inspected. ``stop_after`` returns as
    soon as the depth passes it."""
    deepest = 0
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, dict):
            children = node.values()
        elif isinstance(node, list):
            children = node
        else:
            continue
        if depth > deepest:
            deepest = depth
            if stop_after is not None and deepest > stop_after:
                return deepest
        stack.extend((c, depth + 1) for c in children if isinstance(c, (dict, list)))
    return deepest


def _shallow_enough(value: dict[str, Any]) -> dict[str, Any]:
    if json_depth(value, stop_after=STATE_MAX_DEPTH) > STATE_MAX_DEPTH:
        raise ValueError(f"nesting is deeper than {STATE_MAX_DEPTH} levels")
    return value


# The triage-session ``state``: never interpreted, its strings never inspected; only its nesting is bounded here
# (its serialized size is bounded by the route on the raw request body).
OpaqueState = Annotated[dict[str, Any], AfterValidator(_shallow_enough), Bounded("opaque")]


__all__ = [
    "ADS_RATIO_MAX",
    "ADS_RATIO_MIN",
    "ASOF_AHEAD_DAYS",
    "ASOF_MIN",
    "BASKET_MAX",
    "BURN_DAYS_MAX",
    "CATALYSTS_MAX",
    "CIK_MAX_DIGITS",
    "CURRENCY_CODE_PATTERN",
    "DECISION_AMOUNT_MAX",
    "DECISION_NOTE_MIN",
    "EMAIL_MAX",
    "EXCERPT_MAX",
    "EXCLUSIONS_MAX",
    "EXPLAIN_FLAGS_MAX",
    "EXPLAIN_PASSAGES_MAX",
    "IDENTITY_OVERRIDES_MAX",
    "INDICATOR_POINTS_MAX",
    "INDICATOR_SPECS_MAX",
    "INDICATOR_SPEC_MAX",
    "INDICATOR_SPEC_PATTERN",
    "KILL_CRITERIA_MAX",
    "LINE_MAX",
    "MIX_PCT_MAX",
    "MIX_PCT_MIN",
    "MONEY_ABS_MAX",
    "NARRATIVE_MAX",
    "OAUTH_REDIRECT_URIS_MAX",
    "OAUTH_SCOPE_MAX",
    "OAUTH_STATE_MAX",
    "PASSWORD_MAX",
    "PASSWORD_MIN",
    "PKCE_CHALLENGE_MAX",
    "PKCE_CHALLENGE_MIN",
    "PROSE_MAX",
    "REQUEST_DATE_AHEAD_DAYS",
    "REQUEST_DATE_MIN",
    "SEARCH_Q_MAX",
    "SEEDS_MAX",
    "SEGMENTS_MAX",
    "SHARES_MAX",
    "STATE_MAX_BYTES",
    "STATE_MAX_DEPTH",
    "SURFACED_TERMS_MAX",
    "TERMS_MAX",
    "TERM_MAX",
    "URL_MAX",
    "AdsRatio",
    "AsofDate",
    "Bounded",
    "BurnDays",
    "CikIn",
    "CurrencyCode",
    "DecisionAmount",
    "EmailIn",
    "Excerpt",
    "FiniteFloat",
    "IndicatorSpecIn",
    "Line",
    "MixPct",
    "Money",
    "MoneyPart",
    "Narrative",
    "OpaqueState",
    "PasswordIn",
    "Prose",
    "RequestDate",
    "SearchQuery",
    "Shares",
    "Term",
    "TickerIn",
    "UrlText",
    "json_depth",
]

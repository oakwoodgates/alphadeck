"""MODEL ROUTING: which provider and model each LLM seam runs on, read at the moment its client is built.

The steward switches a seam from the Admin page's Model routing tab (``app/routers/admin_llm.py``); each switch or
clear is one append-only row in ``llm_seam_route`` (migration 0237, ``repositories/llm_route_repo.py``). Precedence:
the seam's row in force, then its env dial, then the Settings default (``docs/DATA_FLOW.md``, "Switching a seam's
provider or model").

The lookup lives HERE, outside ``backend/llm``: that package imports no database module, and ``llm.seams.client_for``
only takes the overrides as keywords. ``seam_client`` is the one resolver; every ``app.deps`` seam factory calls it.

- **No cache, no timer.** One indexed query each time a client is built. A draft job already running keeps the
  client it was built with.
- **Fail-open and loud.** A lookup that raises (no table, no database) logs a warning on ``alphadeck.llm`` and
  builds the env default. A row naming a provider nothing registers is treated as no override, logged, and shown
  as invalid in the readout; the write path refuses one, so that needs a provider removed after the row was set.
- **Nothing fails over by itself.** Only a steward's action appends a row; nothing here writes.
- **With no row,** ``seam_client(seam)`` is exactly ``client_for(seam)``.
- **The model check** (``check_setting``) asks the provider's models listing whether a model id
  exists: one GET, never a model call. Only the Admin check route and a route's save run it; building a client and
  reading the readout never do.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import psycopg

from db.session import connect_request
from domain.settings import get_settings
from llm.client import LLMClient
from llm.providers import (
    DEFAULT_PROVIDER,
    PROVIDERS,
    build_provider,
    check_model,
    split_model_setting,
)
from llm.providers.base import LLMConfigError, ModelCheck
from llm.seams import SEAMS, client_for
from repositories import llm_route_repo
from repositories.llm_route_repo import SeamRoute

_log = logging.getLogger("alphadeck.llm")

# The ceiling a route may set, inclusive (the table's CHECK holds the same range).
MAX_TOKENS_MIN = 1
MAX_TOKENS_MAX = 64000
MODEL_ID_MAX = 160
# The longest check detail stored on a row (the table's CHECK holds the same bound).
CHECK_DETAIL_MAX = 400

# A switch on these seams changes what discovery finds (invariant 9; the recall-rescore skill).
RECALL_SEAMS = frozenset({"keyword", "decompose", "research"})


class RouteInvalid(ValueError):
    """A route the steward asked for that cannot run: the message is the sentence the API answers."""


def supports_research(provider: str) -> bool:
    """True when the registered ``provider`` runs a web-search research pass: its class declares
    ``supports_research``; one that declares nothing has none."""
    factory = PROVIDERS.get(provider)
    if factory is None:
        return False
    return getattr(factory, "supports_research", False) is True


def supports_seam(seam: str, provider: str) -> bool:
    """True when ``provider`` is registered and can run ``seam`` (the research seam needs web search)."""
    if provider not in PROVIDERS:
        return False
    return supports_research(provider) if seam == "research" else True


def parse_stored(model_setting: str) -> tuple[str, str] | None:
    """A stored route's ``provider:model`` as ``(provider, model)``, or None when its provider is not registered (a
    write always stores the provider explicitly, so an unregistered prefix is never a bare id here).
    """
    prefix, sep, rest = model_setting.partition(":")
    if sep and prefix in PROVIDERS and rest.strip():
        return prefix, rest
    return None


def normalize(seam: str, model_setting: str, max_tokens: int | None) -> str:
    """Validate a requested route and return its model setting as ``provider:model``.

    ``model_setting`` is read as the env dial reads it (``split_model_setting``): ``provider:model`` names a
    registered provider, anything else is a bare id on the default provider. Raises ``LookupError`` for an unknown
    seam and ``RouteInvalid`` for a route that cannot run."""
    if seam not in SEAMS:
        raise LookupError(f"unknown LLM seam {seam!r}")
    text = (model_setting or "").strip()
    prefixed, model = split_model_setting(text)
    provider = prefixed or DEFAULT_PROVIDER
    model = model.strip()
    if not model:
        raise RouteInvalid("Name a model id.")
    if any(ch.isspace() for ch in model) or len(model) > MODEL_ID_MAX:
        raise RouteInvalid(f"A model id has no spaces and at most {MODEL_ID_MAX} characters.")
    if max_tokens is not None and not MAX_TOKENS_MIN <= max_tokens <= MAX_TOKENS_MAX:
        raise RouteInvalid(f"Max tokens must be from {MAX_TOKENS_MIN} to {MAX_TOKENS_MAX}.")
    if not supports_seam(seam, provider):
        raise RouteInvalid(
            f"The {provider} provider has no web search, so the research seam cannot run on it."
        )
    return f"{provider}:{model}"


def _in_force(conn: psycopg.Connection, seam: str) -> SeamRoute | None:
    row = llm_route_repo.latest(conn, seam)
    if row is None or row.model_setting is None:
        return None
    if parse_stored(row.model_setting) is None:
        _log.warning(
            "LLM route for seam %s names an unregistered provider (%r); using the env default",
            seam,
            row.model_setting,
        )
        return None
    return row


def route_in_force(seam: str, conn: psycopg.Connection | None = None) -> SeamRoute | None:
    """The steward's route in force for ``seam``, or None (no row, a clear, an invalid row, or a failed lookup).

    With ``conn`` the read runs on it (the caller owns its transaction); without, on a short connection of its own
    that is closed at once, so a request's transaction never gains an open read. Fail-open: any error is logged as a
    warning on ``alphadeck.llm`` and answers None."""
    try:
        if conn is not None:
            return _in_force(conn, seam)
        own = connect_request()
        try:
            return _in_force(own, seam)
        finally:
            own.close()
    except Exception:  # noqa: BLE001 - fail-open by contract: the env default runs
        _log.warning(
            "LLM route lookup for seam %s failed; using the env default", seam, exc_info=True
        )
        return None


def seam_client(seam: str, conn: psycopg.Connection | None = None) -> LLMClient:
    """THE resolver: the live client for ``seam`` on its route in force, else exactly ``client_for(seam)``."""
    route = route_in_force(seam, conn)
    if route is None:
        return client_for(seam)
    try:
        return client_for(seam, model_setting=route.model_setting, max_tokens=route.max_tokens)
    except LLMConfigError:
        _log.warning(
            "LLM route for seam %s could not build a client; using the env default",
            seam,
            exc_info=True,
        )
        return client_for(seam)


# --- the Admin readout -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SeamReadout:
    seam: str
    uses: str
    env_provider: str
    env_model: str
    env_max_tokens: int
    override: SeamRoute | None
    override_valid: bool
    provider: str
    model: str
    max_tokens: int
    key_present: bool
    supports_seam: bool
    changes_recall: bool


def _key_present(provider: str) -> bool:
    """True when ``provider`` resolves an API key now (the provider's own late env read). A boolean only."""
    try:
        p = build_provider(provider, api_key=None, timeout_s=1.0, base_url=None, max_retries=None)
        return bool(p.api_key)
    except Exception:  # noqa: BLE001 - a provider that cannot be built has no usable key
        return False


def readout(conn: psycopg.Connection) -> list[SeamReadout]:
    """Every seam, in ``SEAMS`` order: its env default, its route in force and what runs now."""
    s = get_settings()
    latest = llm_route_repo.latest_per_seam(conn)
    keys: dict[str, bool] = {}
    out: list[SeamReadout] = []
    for name, spec in SEAMS.items():
        prefixed, env_model = split_model_setting(getattr(s, spec.model))
        env_provider = prefixed or DEFAULT_PROVIDER
        env_max = int(getattr(s, spec.max_tokens))
        row = latest.get(name)
        override = row if row is not None and row.model_setting is not None else None
        parsed = parse_stored(override.model_setting) if override is not None else None
        valid = override is None or parsed is not None
        if parsed is not None:
            provider, model = parsed
            max_tokens = override.max_tokens if override.max_tokens is not None else env_max
        else:
            provider, model, max_tokens = env_provider, env_model, env_max
        if provider not in keys:
            keys[provider] = _key_present(provider)
        out.append(
            SeamReadout(
                seam=name,
                uses=spec.uses,
                env_provider=env_provider,
                env_model=env_model,
                env_max_tokens=env_max,
                override=override,
                override_valid=valid,
                provider=provider,
                model=model,
                max_tokens=max_tokens,
                key_present=keys[provider],
                supports_seam=supports_seam(name, provider),
                changes_recall=name in RECALL_SEAMS,
            )
        )
    return out


def providers() -> list[dict[str, Any]]:
    """The registered provider names (``llm.providers.PROVIDERS``, so a new one appears here unchanged), sorted,
    each with whether it runs the research seam."""
    return [{"name": n, "supports_research": supports_research(n)} for n in sorted(PROVIDERS)]


# --- the model check ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CheckedModel:
    """A model check's answer for one ``provider`` and ``model``: ``status`` ``found``, ``not_found`` or
    ``unverified`` and its one plain sentence (``llm.providers.base.ModelCheck``)."""

    provider: str
    model: str
    status: str
    detail: str


def check_setting(setting: str) -> CheckedModel:
    """Check a NORMALIZED ``provider:model`` (``normalize``'s answer) with its provider. One GET of the provider's
    models listing, never a model call; never raises."""
    provider, _, model = setting.partition(":")
    result: ModelCheck = check_model(provider, model)
    return CheckedModel(
        provider=provider,
        model=model,
        status=result.status,
        detail=(result.detail or "")[:CHECK_DETAIL_MAX],
    )


def runs_on(seam: str, conn: psycopg.Connection) -> tuple[str, str]:
    """``(provider, model)`` a client built for ``seam`` now runs on: the route in force, else the env dial."""
    route = _in_force(conn, seam)
    parsed = parse_stored(route.model_setting) if route is not None else None
    if parsed is not None:
        return parsed
    prefixed, model = split_model_setting(getattr(get_settings(), SEAMS[seam].model))
    return prefixed or DEFAULT_PROVIDER, model


def setting_now(seam: str, conn: psycopg.Connection) -> str:
    """``provider:model`` a client built for ``seam`` now runs on: its route in force, else its env default (the
    model check's subject when none is named). Raises ``LookupError`` for an unknown seam."""
    if seam not in SEAMS:
        raise LookupError(f"unknown LLM seam {seam!r}")
    provider, model = runs_on(seam, conn)
    return f"{provider}:{model}"

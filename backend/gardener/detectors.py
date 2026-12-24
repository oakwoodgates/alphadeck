"""Deterministic Thesis Gardener detectors: no LLM and no notification (invariants #3 and #7).

``detect_lifecycle_events`` reads bankruptcy, merger close, delisting and deregistration filings;
``detect_mention_drop`` flags a company whose newest 10-K Item 1 matches no signal term its prior
one did; ``detect_new_entrants_from_profiles`` matches newly filed business profiles against a
card's signal terms; ``detect_radar_matches`` wraps radar matches into quiet Inbox signals.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from domain.settings import get_settings
from ingest.edgar.acceptance import parse_filing_date, resolve_public_acceptance
from ingest.edgar.client import EdgarClient
from ingest.edgar.form25 import (
    FORM_25,
    delisted_class_is_other,
    fetch_form25_class,
)
from ingest.edgar.form25 import (
    OTHER as FORM25_OTHER,
)
from ingest.edgar.submissions import (
    delisting_filings,
    deregistration,
    edgar_tickers,
    form8k_filings,
)
from radar import fund_match, matcher
from radar.fund_stage import FundLaunch
from skips.tally import Skip, SkipTally

EVENT_BANKRUPTCY_8K = "bankruptcy_8k"
EVENT_DELISTING_FORM25 = "delisting_form25"
EVENT_DEREGISTRATION_FORM15 = "deregistration_form15"
EVENT_MERGER_CLOSE_8K = "merger_close_8k"

# the 8-K items ``detect_lifecycle_events`` reads
_LIFECYCLE_ITEMS = frozenset({"1.03", "2.01", "5.01"})

# why a filing was left out unread (``detect_lifecycle_events``' ``unread``)
UNREAD_FILING = "filing"
UNREAD_FORM25 = "form25"

_IPO_FORMS = frozenset({"S-1", "S-1/A", "F-1", "F-1/A"})


@dataclass(frozen=True)
class LifecycleSignal:
    """One deterministic corporate lifecycle filing signal for a security."""

    event_kind: str  # bankruptcy_8k | delisting_form25 | deregistration_form15 | merger_close_8k
    form: str
    accession: str
    filed: date
    accepted_at: datetime | None
    source_ref: str
    cik: str
    detail: str


@dataclass(frozen=True)
class MentionDropSignal:
    """Signal fired when a company drops all card SIGNAL term mentions between consecutive 10-Ks."""

    prior_matched_terms: tuple[str, ...]
    prior_total_hits: int
    current_total_hits: int = 0


@dataclass(frozen=True)
class ScopedTerm:
    """One SIGNAL term paired with its optional value-chain link scope (``None`` = card-wide)."""

    term: str
    scope_segment: str | None = None


@dataclass(frozen=True)
class ProfileSnapshot:
    """Minimal view of a stored ``security_business_profile`` row used by entrant detection."""

    security_id: UUID
    cik: str
    form: str
    filing_accession: str
    filing_date: date | None
    source_url: str
    item1_text: str
    segment_text: str | None = None


@dataclass(frozen=True)
class EntrantSignal:
    """One newly discovered entrant or IPO matched deterministically from SEC business profiles."""

    security_id: UUID
    cik: str
    form: str
    filing_accession: str
    filing_date: date | None
    source_url: str
    matched_terms: tuple[str, ...]
    matched_segments: tuple[str, ...]
    triage_tier: int
    badge: str
    excerpt: str


@dataclass(frozen=True)
class RadarInboxSignal:
    """Quiet Inbox signal wrapped from SPAC Radar or Fund Launch Radar matches."""

    thesis_id: UUID
    source: str  # "spac_radar" | "fund_radar"
    badge: str  # "SPAC DA" | "New ETF launch"
    triage_tier: int
    proposed_segment: str | None
    security_id: UUID | None
    cik: str | None
    title: str
    matched_terms: tuple[str, ...]
    filed: date | None
    accession: str
    source_ref: str
    symbols: tuple[str, ...] = ()


def _filing_index_url(cik: str, accession: str) -> str:
    if not cik or not accession:
        return ""
    try:
        cik_int = int(cik)
    except ValueError:  # quiet: the event is still raised, without a filing link
        return ""
    nodash = accession.replace("-", "")
    return f"{get_settings().sec_archives_base}/{cik_int}/{nodash}/{accession}-index.htm"


def _acceptance_map_from_submissions(submissions: dict[str, Any]) -> dict[str, str]:
    recent = submissions.get("filings", {}).get("recent", {}) or {}
    accns = recent.get("accessionNumber", []) or []
    accepts = recent.get("acceptanceDateTime", []) or []
    return {
        str(accns[i]): str(accepts[i])
        for i in range(min(len(accns), len(accepts)))
        if accns[i] and accepts[i]
    }


def make_form25_checker(
    client: EdgarClient,
    submissions: dict[str, Any],
    *,
    label: str = "",
) -> Callable[[str], bool | None]:
    """Build a ``form25_is_other(accession)`` callback backed by ``form25.delisted_class_is_other``.

    Fetches each Form 25 / 25-NSE document at most once (immutable ``forms/`` cache); ``True``
    when the filing removes a non-common class (warrants, units, preferred, debt). Unknown is
    ``False`` (fail-safe), except on a cache-only client for a company EDGAR still lists tickers
    for: there an uncached Form 25 is ``None``, left out unread.
    """
    by_accn = {df.accession: df for df in delisting_filings(submissions) if df.form in FORM_25}
    tag = label or str(submissions.get("cik") or "")
    has_active_tickers = bool(edgar_tickers(submissions))

    def _is_other(accession: str) -> bool | None:
        filing = by_accn.get(accession)
        if filing is None:
            return False
        # In cache-only mode (`allow_live=False`), actively-listed issuers (e.g. AAPL, GM) often
        # have uncached Form 25-NSE filings for maturing debt/warrants. Leave uncached Form 25s out
        # when EDGAR still lists an active exchange ticker; keep fail-safe when delisted or live.
        if has_active_tickers and not getattr(client, "allow_live", True):
            reading = fetch_form25_class(client, filing)
            if reading.kind == FORM25_OTHER:
                return True
            if reading.kind is None and "not cached" in (reading.why or ""):
                return None
            return False
        return delisted_class_is_other(client, tag, filing)

    return _is_other


def detect_lifecycle_events(
    submissions: dict[str, Any],
    *,
    form25_is_other: Callable[[str], bool | None] | None = None,
    since: date | None = None,
    unread: set[str] | None = None,
) -> list[LifecycleSignal]:
    """Deterministically detect corporate lifecycle events from an EDGAR submissions JSON.

    A merger close is item 5.01, or 2.01 with no active ticker; Form 25 counts unless
    ``form25_is_other`` is true, Form 15 unless tickers are active. ``unread`` collects why a filing was
    left out: ``UNREAD_FILING`` (no readable date or item codes) or ``UNREAD_FORM25`` (answered ``None``).
    """
    unread = unread if unread is not None else set()
    undated: SkipTally[Skip] = SkipTally()
    raw_cik = str(submissions.get("cik") or "").strip()
    cik10 = raw_cik.zfill(10) if raw_cik.isdigit() else raw_cik
    active_tickers = edgar_tickers(submissions)
    accepts_by_accn = _acceptance_map_from_submissions(submissions)

    signals: list[LifecycleSignal] = []
    seen: set[tuple[str, str]] = set()

    def _add(sig: LifecycleSignal) -> None:
        if since is not None and sig.filed < since:
            return
        key = (sig.event_kind, sig.accession)
        if key not in seen:
            seen.add(key)
            signals.append(sig)

    # 1. 8-K bankruptcy (Item 1.03) and merger / change-of-control close (Item 2.01 / 5.01).
    for row in form8k_filings(submissions):
        items = set(row.get("items") or ())
        if items and not items & _LIFECYCLE_ITEMS:
            continue  # quiet: its item codes name no lifecycle event
        filed = parse_filing_date(row.get("filed"))
        if filed is None:
            unread.add(UNREAD_FILING)
            continue
        if since is not None and filed < since:
            continue  # quiet: filed before the window this run was asked for
        if not items:
            unread.add(UNREAD_FILING)
            continue
        accession = str(row.get("accession") or "")
        form = str(row.get("form") or "8-K")
        accepted = resolve_public_acceptance(row.get("accepted"), filed).at
        source_ref = _filing_index_url(cik10, accession)

        if "1.03" in items:
            _add(
                LifecycleSignal(
                    event_kind=EVENT_BANKRUPTCY_8K,
                    form=form,
                    accession=accession,
                    filed=filed,
                    accepted_at=accepted,
                    source_ref=source_ref,
                    cik=cik10,
                    detail=f"{form} filed {filed.isoformat()}: Item 1.03 Bankruptcy or Receivership",
                )
            )

        has_501 = "5.01" in items
        has_201 = "2.01" in items
        if has_501 or (has_201 and not active_tickers):
            matched_codes = [c for c in ("2.01", "5.01") if c in items]
            _add(
                LifecycleSignal(
                    event_kind=EVENT_MERGER_CLOSE_8K,
                    form=form,
                    accession=accession,
                    filed=filed,
                    accepted_at=accepted,
                    source_ref=source_ref,
                    cik=cik10,
                    detail=(
                        f"{form} filed {filed.isoformat()}: Item {', '.join(matched_codes)} "
                        "Acquisition / Change in Control"
                    ),
                )
            )

    # 2. Form 25 / 25-NSE delistings (suppress warrant/preferred/unit/note removals).
    dates = undated.reporter(security_id=None, ticker=None, cik=cik10)
    for df in delisting_filings(submissions, dates):
        if df.form not in FORM_25:
            continue  # quiet: a Form 15, read in part 3 below
        if since is not None and df.filed < since:
            continue  # quiet: delisted before the window this run was asked for
        is_other = form25_is_other(df.accession) if form25_is_other is not None else False
        if is_other is None:
            unread.add(UNREAD_FORM25)
            continue
        if is_other:
            continue  # quiet: it removed another class (warrants, debt), not this security
        df_cik = df.cik.zfill(10) if df.cik.isdigit() else (df.cik or cik10)
        accepted = resolve_public_acceptance(accepts_by_accn.get(df.accession), df.filed).at
        _add(
            LifecycleSignal(
                event_kind=EVENT_DELISTING_FORM25,
                form=df.form,
                accession=df.accession,
                filed=df.filed,
                accepted_at=accepted,
                source_ref=_filing_index_url(df_cik, df.accession),
                cik=df_cik,
                detail=f"Form {df.form} filed {df.filed.isoformat()}: Removal from Listing",
            )
        )

    # 3. Form 15 / 15F deregistration (suppressed when EDGAR still lists active tickers).
    dereg = deregistration(submissions, dates)
    if undated:
        unread.add(UNREAD_FILING)
    if dereg is not None and not active_tickers:
        d_cik = dereg.cik.zfill(10) if dereg.cik.isdigit() else (dereg.cik or cik10)
        accepted = resolve_public_acceptance(accepts_by_accn.get(dereg.accession), dereg.filed).at
        _add(
            LifecycleSignal(
                event_kind=EVENT_DEREGISTRATION_FORM15,
                form=dereg.form,
                accession=dereg.accession,
                filed=dereg.filed,
                accepted_at=accepted,
                source_ref=_filing_index_url(d_cik, dereg.accession),
                cik=d_cik,
                detail=dereg.describe(),
            )
        )

    signals.sort(key=lambda s: (s.filed, s.event_kind, s.accession), reverse=True)
    return signals


def detect_mention_drop(
    prior_item1: str,
    current_item1: str,
    signal_terms: Sequence[str],
) -> MentionDropSignal | None:
    """Flag when a company matched >=1 SIGNAL term in its prior 10-K Item 1 and matches 0 now.

    Uses ``radar.matcher.compile_term`` (exact word boundaries + case-sensitive acronyms).
    Returns ``None`` when either text is empty or ``signal_terms`` is empty.
    """
    if not prior_item1 or not prior_item1.strip():
        return None
    if not current_item1 or not current_item1.strip():
        return None

    clean_terms = [t.strip() for t in signal_terms if t and t.strip()]
    if not clean_terms:
        return None

    prior_matched: set[str] = set()
    prior_hits = 0
    current_hits = 0

    for term in dict.fromkeys(clean_terms):
        pat = matcher.compile_term(term)
        p_count = len(pat.findall(prior_item1))
        if p_count > 0:
            prior_matched.add(term)
            prior_hits += p_count
        if current_hits == 0 and pat.search(current_item1):
            current_hits += 1

    if prior_matched and current_hits == 0:
        return MentionDropSignal(
            prior_matched_terms=tuple(sorted(prior_matched)),
            prior_total_hits=prior_hits,
            current_total_hits=0,
        )
    return None


def _normalize_scoped_terms(
    card_signal_terms: Sequence[Any] | Mapping[str | None, Sequence[str]],
) -> list[ScopedTerm]:
    """Accept ScopedTerm, (term, segment), plain str, object(.term/.scope_segment), or segment->terms map."""
    out: list[ScopedTerm] = []
    if isinstance(card_signal_terms, Mapping):
        for seg, terms in card_signal_terms.items():
            for raw in terms:
                t = str(raw).strip()
                if t:
                    out.append(ScopedTerm(term=t, scope_segment=seg))
        return out

    for item in card_signal_terms:
        if isinstance(item, ScopedTerm):
            if item.term.strip():
                out.append(ScopedTerm(term=item.term.strip(), scope_segment=item.scope_segment))
        elif isinstance(item, str):
            if item.strip():
                out.append(ScopedTerm(term=item.strip(), scope_segment=None))
        elif isinstance(item, tuple) and len(item) == 2:
            t = str(item[0]).strip()
            seg = str(item[1]).strip() if item[1] is not None else None
            if t:
                out.append(ScopedTerm(term=t, scope_segment=seg or None))
        elif isinstance(item, Mapping):
            t = str(item.get("term") or "").strip()
            seg_raw = item.get("scope_segment")
            seg = str(seg_raw).strip() if seg_raw is not None else None
            if t:
                out.append(ScopedTerm(term=t, scope_segment=seg or None))
        else:
            t = str(getattr(item, "term", "") or "").strip()
            seg_raw = getattr(item, "scope_segment", None)
            seg = str(seg_raw).strip() if seg_raw is not None else None
            if t:
                out.append(ScopedTerm(term=t, scope_segment=seg or None))
    return out


def _snippet_around(text: str, span: tuple[int, int], radius: int = 120) -> str:
    start = max(0, span[0] - radius)
    end = min(len(text), span[1] + radius)
    excerpt = re.sub(r"\s+", " ", text[start:end]).strip()
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(text) else ""
    return f"{prefix}{excerpt}{suffix}"


def _read_profile_field(
    profile: ProfileSnapshot | Mapping[str, Any], name: str, default: Any = None
) -> Any:
    if isinstance(profile, Mapping):
        return profile.get(name, default)
    return getattr(profile, name, default)


def detect_new_entrants_from_profiles(
    profiles: Iterable[ProfileSnapshot | Mapping[str, Any]],
    card_signal_terms: Sequence[Any] | Mapping[str | None, Sequence[str]],
    existing_sids: set[UUID] | frozenset[UUID],
) -> list[EntrantSignal]:
    """Match newly filed 10-K/20-F/40-F/S-1/F-1 business profiles against a card's SIGNAL terms.

    Handles both card-wide umbrella terms (``scope_segment=None``) and per-link terms
    (``scope_segment=<link>``), preserving which value-chain link(s) matched. Skips any
    ``security_id`` already in ``existing_sids``.
    """
    scoped = _normalize_scoped_terms(card_signal_terms)
    if not scoped:
        return []

    compiled = [(st.term, st.scope_segment, matcher.compile_term(st.term)) for st in scoped]
    out: list[EntrantSignal] = []

    for prof in profiles:
        sid = _read_profile_field(prof, "security_id")
        if sid is None or sid in existing_sids:
            continue  # quiet: already on this card, so not a new entrant
        item1 = str(_read_profile_field(prof, "item1_text", "") or "")
        segment = str(_read_profile_field(prof, "segment_text", "") or "")
        haystack = f"{item1}\n\n{segment}".strip() if segment else item1.strip()
        if not haystack:
            continue  # quiet: cannot happen: the loader takes only profiles with business text

        matched_terms: set[str] = set()
        matched_segments: set[str] = set()
        first_span: tuple[int, int] | None = None

        for term, scope_seg, pat in compiled:
            m = pat.search(haystack)
            if m is None:
                continue  # quiet: this term is not in the text; the card's other terms are still tried
            matched_terms.add(term)
            if scope_seg:
                matched_segments.add(scope_seg)
            if first_span is None or m.start() < first_span[0]:
                first_span = (m.start(), m.end())

        if not matched_terms:
            continue  # quiet: the profile holds none of the card's terms

        form = str(_read_profile_field(prof, "form", "") or "")
        is_ipo = form in _IPO_FORMS
        out.append(
            EntrantSignal(
                security_id=sid,
                cik=str(_read_profile_field(prof, "cik", "") or ""),
                form=form,
                filing_accession=str(_read_profile_field(prof, "filing_accession", "") or ""),
                filing_date=_read_profile_field(prof, "filing_date"),
                source_url=str(_read_profile_field(prof, "source_url", "") or ""),
                matched_terms=tuple(sorted(matched_terms)),
                matched_segments=tuple(sorted(matched_segments)),
                triage_tier=2 if is_ipo else 1,
                badge="New IPO" if is_ipo else "New entrant / pivot",
                excerpt=_snippet_around(haystack, first_span) if first_span else "",
            )
        )

    out.sort(key=lambda s: (s.triage_tier, -len(s.matched_terms), str(s.security_id)))
    return out


def detect_radar_matches(
    *,
    thesis_id: UUID,
    card_input: fund_match.CardInput | None = None,
    fund_launches: Sequence[FundLaunch] = (),
    spac_matches: Sequence[Any] = (),
    sid_by_cik: Mapping[str, UUID] | None = None,
    sid_by_symbol: Mapping[str, UUID] | None = None,
    existing_sids: set[UUID] | frozenset[UUID] = frozenset(),
    include_private_funds: bool = False,
) -> list[RadarInboxSignal]:
    """Wrap existing ``radar.fund_match`` and ``radar.spac`` matches into quiet Inbox signals."""
    signals: list[RadarInboxSignal] = []
    cik_map = sid_by_cik or {}
    sym_map = {k.upper(): v for k, v in (sid_by_symbol or {}).items()}

    # 1. Fund Launch Radar matches -> quiet Inbox routed toward "ETFs".
    if card_input is not None and fund_launches:
        fund_hits = fund_match.match_launches(
            list(fund_launches),
            card_input,
            include_private=include_private_funds,
        )
        for hit in fund_hits:
            lc = hit.launch
            sid: UUID | None = None
            for sym in lc.symbols:
                resolved = sym_map.get(sym.upper())
                if resolved is not None:
                    sid = resolved
                    break
            if sid is not None and sid in existing_sids:
                continue  # quiet: the card already holds this fund

            terms: list[str] = []
            if hit.theme is not None:
                terms.extend(hit.theme.signal)
                terms.extend(hit.theme.broad)
            for nh in hit.names:
                terms.append(nh.token)

            signals.append(
                RadarInboxSignal(
                    thesis_id=thesis_id,
                    source="fund_radar",
                    badge="New ETF launch",
                    triage_tier=1 if (hit.theme is not None and hit.theme.tier == "signal") else 2,
                    proposed_segment="ETFs",
                    security_id=sid,
                    cik=None,
                    title=lc.name,
                    matched_terms=tuple(sorted(set(terms))),
                    filed=lc.public_date,
                    accession=lc.accession,
                    source_ref=lc.source_ref,
                    symbols=lc.symbols,
                )
            )

    # 2. SPAC Radar DA matches -> quiet Inbox ("SPAC DA").
    for m in spac_matches:
        get = m.get if isinstance(m, Mapping) else lambda k, d=None: getattr(m, k, d)
        m_thesis = get("thesis_id")
        if m_thesis != thesis_id:
            continue  # quiet: another card's match, raised on that card's own turn
        cik_raw = str(get("cik") or "").strip()
        cik10 = cik_raw.zfill(10) if cik_raw.isdigit() else cik_raw
        sid = cik_map.get(cik10) or cik_map.get(cik_raw)
        if sid is not None and sid in existing_sids:
            continue  # quiet: the card already holds this SPAC

        sig_terms = list(get("matched_signal") or ())
        broad_terms = list(get("matched_broad") or ())
        all_terms = tuple(sorted(set(sig_terms + broad_terms)))
        if not all_terms:
            continue  # quiet: cannot happen: the radar stores a match only when a term hit

        filed = get("filed") or get("valid_from")
        if isinstance(filed, str):
            filed = parse_filing_date(filed)
        accession = str(get("accession") or "")
        source_ref = str(get("source_ref") or _filing_index_url(cik10, accession))
        title = str(get("company_name") or cik10)

        signals.append(
            RadarInboxSignal(
                thesis_id=thesis_id,
                source="spac_radar",
                badge="SPAC DA",
                triage_tier=2,
                proposed_segment=None,
                security_id=sid,
                cik=cik10 or None,
                title=title,
                matched_terms=all_terms,
                filed=filed,
                accession=accession,
                source_ref=source_ref,
            )
        )

    return signals


__all__ = [
    "EVENT_BANKRUPTCY_8K",
    "EVENT_DELISTING_FORM25",
    "EVENT_DEREGISTRATION_FORM15",
    "EVENT_MERGER_CLOSE_8K",
    "EntrantSignal",
    "LifecycleSignal",
    "MentionDropSignal",
    "ProfileSnapshot",
    "RadarInboxSignal",
    "ScopedTerm",
    "UNREAD_FILING",
    "UNREAD_FORM25",
    "detect_lifecycle_events",
    "detect_mention_drop",
    "detect_new_entrants_from_profiles",
    "detect_radar_matches",
    "make_form25_checker",
]

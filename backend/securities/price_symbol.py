"""Price-symbol resolution: which vendor symbol a name is priced under, decided deterministically.

The canonical ticker is the SEC's, but the vendor may index the full history under another symbol
that no suffix rule predicts, so the symbol is resolved from a Yahoo symbol search, never guessed
(invariant #3). This module is the pure decider over search payloads and pre-probed bar counts
(``propose_price_symbol``); the I/O lives in ``ingest/prices/resolve_symbol.py``, the write in
``securities/master.set_price_symbol``."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

# How much MORE history the resolved symbol must carry to count as "longer history" (gate 4). A genuine
# resolution recovers the full multi-year tape (FDCTD 251 vs FDCT 16 = +235), so a modest floor cleanly
# separates it from same-day fetch jitter or a trivially-longer alias — below it, a lone match is FLAG
# (unverified), the operator confirms. ~a trading month.
_MIN_HISTORY_GAIN = 20

# Legal-form suffix tokens stripped in name normalization (gate 3). ONLY the corporate form — descriptive
# words (HOLDINGS, GROUP, PHARMACEUTICALS) are KEPT, so "ABC Holdings" and "ABC Group" never collapse to a
# false match. Matched case-insensitively, trailing occurrences peeled (e.g. "XYZ Co Ltd").
_LEGAL_SUFFIXES = frozenset(
    "INC INCORPORATED CORP CORPORATION CO COMPANY LTD LIMITED LLC LLP LP PLC "
    "SA NV AG AB ASA OYJ SE".split()
)


@dataclass(frozen=True)
class PriceSymbolProposal:
    """A resolution outcome: the ``tier`` (AUTO/FLAG/NONE), the ``proposed_symbol`` to adopt (AUTO) or the
    first/only candidate (FLAG; ``None`` for NONE), the human-readable ``why`` (provenance for the basis),
    and every US-EQUITY exact-name ``candidates`` considered (so a FLAG can list the ambiguous set).
    ``unread``: each symbol whose history could not be read, with why; it was compared as 0 bars.
    """

    tier: str  # "AUTO" | "FLAG" | "NONE"
    proposed_symbol: str | None
    why: str
    candidates: tuple[str, ...] = field(default_factory=tuple)
    unread: tuple[tuple[str, str], ...] = ()


def normalize_company_name(name: str | None) -> str:
    """Normalize a company name for exact matching: upper-case, punctuation → space, collapse whitespace,
    drop a leading "THE", and peel trailing legal-form suffix tokens. "Curaleaf Holdings, Inc." and
    "Curaleaf Holdings Inc" both → "CURALEAF HOLDINGS"; "" for a blank input."""
    if not name:
        return ""
    tokens = re.sub(r"[^A-Za-z0-9]+", " ", name.upper()).split()
    if tokens and tokens[0] == "THE":
        tokens = tokens[1:]
    while tokens and tokens[-1] in _LEGAL_SUFFIXES:
        tokens = tokens[:-1]
    return " ".join(tokens)


def shortened_name_queries(name: str | None) -> list[str]:
    """Shortened search queries from the master name, in priority order: a recall aid only
    (candidates still exact-match the full name). The name with punctuation, a leading "The" and
    trailing legal-form suffixes stripped, its first two tokens, its first token; de-duplicated,
    blanks dropped."""
    if not name:
        return []
    tokens = re.sub(r"[^A-Za-z0-9 ]+", " ", name).split()
    if tokens and tokens[0].upper() == "THE":
        tokens = tokens[1:]
    while tokens and tokens[-1].upper() in _LEGAL_SUFFIXES:
        tokens = tokens[:-1]
    candidates = [
        " ".join(tokens),  # 1. suffix-stripped full name
        " ".join(tokens[:2]),  # 2. first two significant tokens
        tokens[0] if tokens else "",  # 3. first token
    ]
    out: list[str] = []
    for q in candidates:
        q = q.strip()
        if q and q not in out:
            out.append(q)
    return out


def _is_us_symbol(symbol: str) -> bool:
    """A US Yahoo symbol carries no dotted foreign-venue suffix (``.TO``/``.CN``/``.F``/…). US class/derivative
    lines use a hyphen (BRK-B, KTTA-WT), never a dot — so "a dot means foreign" cleanly rejects the
    higher-ranked foreign listing (CURA.TO) while keeping FDCTD / CURLF / VREOF."""
    return bool(symbol) and "." not in symbol


def us_equity_name_matches(search: Mapping | None, name: str | None) -> list[str]:
    """The pure filter: from a Yahoo search payload, the symbols that are EQUITY + US-venue + an exact
    normalized name match to ``name`` — order-preserving, de-duplicated, upper-cased. Empty when the payload
    or name is missing, or nothing passes all three gates (never a fuzzy/top-score pick)."""
    quotes = (search or {}).get("quotes") or []
    target = normalize_company_name(name)
    if not target:
        return []
    out: list[str] = []
    for q in quotes:
        if str(q.get("quoteType") or "").upper() != "EQUITY":
            continue  # quiet: a fund, warrant or other non-stock quote
        symbol = str(q.get("symbol") or "").strip().upper()
        if not _is_us_symbol(symbol):
            continue  # quiet: a foreign listing, never this company's US line
        qname = q.get("shortname") or q.get("longname") or q.get("longName") or ""
        if normalize_company_name(qname) == target:
            out.append(symbol)
    return list(dict.fromkeys(out))  # de-dup, order preserved


def propose_price_symbol(
    *,
    ticker: str,
    name: str | None,
    ticker_search: Mapping | None,
    name_search: Mapping | None = None,
    extra_searches: Sequence[Mapping | None] | None = None,
    canonical_bars: int = 0,
    candidate_bars: Mapping[str, int] | None = None,
) -> PriceSymbolProposal:
    """The pure decider. Each search in priority order (ticker, full name, then ``extra_searches``)
    is filtered through the same ``us_equity_name_matches`` gate, self-matches dropped; the first
    with a match wins. No match is NONE; several are FLAG; one is AUTO when its bars beat
    ``canonical_bars`` by more than ``_MIN_HISTORY_GAIN``, else FLAG."""
    tkr = (ticker or "").upper()
    candidate_bars = candidate_bars or {}

    ordered: list[tuple[str, Mapping | None]] = [
        ("ticker search", ticker_search),
        ("name search", name_search),
    ]
    ordered += [("shortened-name search", s) for s in (extra_searches or [])]
    matches: list[str] = []
    via = "ticker search"
    for label, search in ordered:
        # the SAME gate each time; a self-match isn't a resolution so it never blocks the fallthrough
        found = [m for m in us_equity_name_matches(search, name) if m != tkr]
        if found:
            matches, via = found, label
            break

    if not matches:
        return PriceSymbolProposal(
            tier="NONE",
            proposed_symbol=None,
            why=f"no US-equity exact-name quote for {tkr!r} / {name!r} — kept under the canonical ticker",
        )
    if len(matches) > 1:
        return PriceSymbolProposal(
            tier="FLAG",
            proposed_symbol=matches[0],
            why=f"{len(matches)} US-equity name matches ({', '.join(matches)}) via {via} — operator picks",
            candidates=tuple(matches),
        )
    cand = matches[0]
    cand_bars = candidate_bars.get(cand, 0)
    if cand_bars > canonical_bars + _MIN_HISTORY_GAIN:
        return PriceSymbolProposal(
            tier="AUTO",
            proposed_symbol=cand,
            why=(
                f"{cand}: US-equity exact-name match via {via}, {cand_bars} bars vs {tkr} "
                f"{canonical_bars} (longer history)"
            ),
            candidates=(cand,),
        )
    return PriceSymbolProposal(
        tier="FLAG",
        proposed_symbol=cand,
        why=(
            f"{cand}: US-equity name match via {via}, but history not materially longer "
            f"({cand_bars} vs {canonical_bars}) — operator confirms"
        ),
        candidates=(cand,),
    )

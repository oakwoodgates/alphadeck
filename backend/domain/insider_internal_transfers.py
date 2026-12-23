"""Internal transfers: a buy and a sale between linked filers, kept on the read and screened from
signals.

A signature is the code-P and code-S rows of one security sharing (date, shares, price). Two legs
link only by their filings' own evidence: the same filer, a shared holding (``filing_links``) or an
indirect holding naming the other leg's owner. Each buy pairs with one linked sale and both are
tagged, as is an indirect leftover linked by a holding.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from domain.insider_joint_reports import (
    JOINT_ACCESSIONS,
    JOINT_REPORTERS,
    _num,
    filing_links,
    owner_key,
)

# The key a SCREENED leg carries (not a table column — like ``joint_reporters`` on a joint survivor): a dict
# ``{"with": (counterparty names...), "evidence": (kinds...), "co_report": bool}``.
INTERNAL_TRANSFER = "internal_transfer"

# the linking evidence kinds (``evidence`` on the tag, in this order)
SAME_FILER = "same_filer"
SHARED_HOLDING = "shared_holding"
NAMED_HOLDING = "named_holding"
_EVIDENCE_ORDER = (SAME_FILER, SHARED_HOLDING, NAMED_HOLDING)

BUY, SELL = "P", "S"
DIRECT, INDIRECT = "D", "I"

# --- naming: does a filer's text NAME an owner? ----------------------------------------------------------------
# Words that never identify an owner by themselves: corporate suffixes and generic fund/trust
# vocabulary. An owner is named when every remaining word of its name (letters only, 3+ characters)
# appears in the text. A name left with a single word must be 5+ letters to count; a lone short word
# would match too many owners.
_NAME_STOP = frozenset(
    {
        "the",
        "and",
        "for",
        "llc",
        "inc",
        "corp",
        "corporation",
        "ltd",
        "limited",
        "plc",
        "company",
        "fund",
        "funds",
        "management",
        "capital",
        "partners",
        "partnership",
        "investments",
        "investment",
        "group",
        "holdings",
        "holding",
        "trust",
        "trusts",
        "advisors",
        "advisers",
        "associates",
        "ventures",
        "master",
        "offshore",
        "international",
        "global",
    }
)
_WORD = re.compile(r"[a-z]+")


def name_words(name: str | None) -> frozenset[str]:
    """The words that identify an owner name (letters only, 3+ characters, minus ``_NAME_STOP``)."""
    return frozenset(
        w for w in _WORD.findall((name or "").casefold()) if len(w) >= 3 and w not in _NAME_STOP
    )


def names_owner(owner_name: str | None, text: str | None) -> bool:
    """Does ``text`` NAME the owner ``owner_name``? Every identifying word of the name appears in the text; a
    single identifying word must be 5+ letters (see ``_NAME_STOP``). Deterministic — never a model's reading.
    """
    words = name_words(owner_name)
    if not words or (len(words) == 1 and len(next(iter(words))) < 5):
        return False
    return words <= frozenset(_WORD.findall((text or "").casefold()))


# --- reading a screened row (the detectors, the display rail, the Scoreboard ledger) --------------------------


def is_internal_transfer(row: Mapping[str, Any]) -> bool:
    """Is this row a screened internal-transfer leg (kept on the read, left out of every signal total)?"""
    return bool(row.get(INTERNAL_TRANSFER))


def transfer_with(row: Mapping[str, Any]) -> tuple[str, ...]:
    """The counterparties a screened leg transferred with (``()`` for any other row)."""
    tag = row.get(INTERNAL_TRANSFER)
    return tuple(tag.get("with") or ()) if isinstance(tag, Mapping) else ()


def screened_label(rows: Sequence[Mapping[str, Any]]) -> str | None:
    """``"2 internal-transfer txns ($37,999,990) screened"`` for the screened legs among ``rows``, else ``None`` —
    the detectors' named set-aside (#6), the 10b5-1 screen's phrasing."""
    legs = [r for r in rows if is_internal_transfer(r)]
    if not legs:
        return None
    usd = sum(float(r.get("usd") or 0.0) for r in legs)
    n = len(legs)
    return f"{n} internal-transfer txn{'s' if n != 1 else ''} (${usd:,.0f}) screened"


# --- the screen ----------------------------------------------------------------------------------------------


def _signature(row: Mapping[str, Any]) -> tuple[Any, ...] | None:
    if row.get("txn_code") not in (BUY, SELL) or row.get("valid_from") is None:
        return None
    sh = _num(row.get("shares"))
    if sh is None or sh <= 0:
        return None
    return (row["valid_from"], sh, _num(row.get("price")))


class _Leg:
    """One signature row and the evidence behind it (its own row plus, for a joint survivor, every co-reporter's
    row of the same trade)."""

    __slots__ = ("i", "row", "code", "owners", "accessions", "natures", "direct")

    def __init__(self, i: int, row: Mapping[str, Any], group: Sequence[Mapping[str, Any]]) -> None:
        self.i = i
        self.row = row
        self.code = row["txn_code"]
        self.direct = row.get("direct_indirect") == DIRECT
        self.owners: dict[str, str] = {}
        for r in (row, *group):
            self.owners.setdefault(owner_key(r), str(r.get("insider_name") or ""))
        for name in row.get(JOINT_REPORTERS) or ():
            # a joint survivor's co-reporter (its row left the read) — by name; its CIK, if any, is on the
            # group row above, already added
            self.owners.setdefault("name:" + " ".join(str(name).casefold().split()), str(name))
        self.accessions = {str(row.get("accession"))} | {
            str(a) for a in row.get(JOINT_ACCESSIONS) or ()
        }
        # the INDIRECT natures the leg's filings state — None when no row behind it carries the capture (0055)
        captured = [
            r.get("filing_natures") for r in (row, *group) if r.get("filing_natures") is not None
        ]
        self.natures: list[str] | None = (
            [str(n) for ns in captured for n in ns] if captured else None
        )


def _names_any(natures: list[str] | None, owners: Mapping[str, str]) -> bool:
    if not natures:
        return False
    return any(names_owner(name, nature) for name in owners.values() for nature in natures)


def screen_internal_transfers(
    rows: Sequence[dict[str, Any]], evidence_rows: Sequence[Mapping[str, Any]] | None = None
) -> list[dict[str, Any]]:
    """One security's read with every internal-transfer leg tagged (``INTERNAL_TRANSFER``), never
    dropped.

    ``rows`` = the read after the joint-report collapse; ``evidence_rows`` = the same read before it
    (``None``: ``rows`` is its own evidence). A screened leg is a new dict in its place; the input
    is never mutated. Nothing to screen -> the same list."""
    by_sig: dict[tuple[Any, ...], list[int]] = {}
    for i, r in enumerate(rows):
        sig = _signature(r)
        if sig is not None:
            by_sig.setdefault(sig, []).append(i)
    sigs = {
        sig: idx
        for sig, idx in by_sig.items()
        if any(rows[i]["txn_code"] == BUY for i in idx)
        and any(rows[i]["txn_code"] == SELL for i in idx)
    }
    if not sigs:
        return rows if isinstance(rows, list) else list(rows)

    evidence = rows if evidence_rows is None else evidence_rows
    ev: dict[tuple[Any, ...], list[Mapping[str, Any]]] = {}
    for r in evidence:
        sig = _signature(r)
        if sig in sigs:
            ev.setdefault((*sig, r["txn_code"]), []).append(r)  # type: ignore[misc]
    # the joint-report union-find, built only when two legs come from different filings
    links = None

    tags: dict[int, dict[str, Any]] = {}
    for sig, idx in sigs.items():
        legs: list[_Leg] = []
        for i in idx:
            row = rows[i]
            accs = {str(row.get("accession"))} | {str(a) for a in row.get(JOINT_ACCESSIONS) or ()}
            group = [
                r
                for r in ev.get((*sig, row["txn_code"]), ())
                if r is not row and str(r.get("accession")) in accs
            ]
            legs.append(_Leg(i, row, group))
        n = len(legs)
        kinds: dict[tuple[int, int], tuple[str, ...]] = {}
        for a in range(n):
            for b in range(a + 1, n):
                la, lb = legs[a], legs[b]
                found: list[str] = []
                if set(la.owners) & set(lb.owners):
                    found.append(SAME_FILER)
                if la.accessions != lb.accessions:
                    if links is None:
                        links = filing_links(evidence)
                    ra = {links.find(x) for x in la.accessions - lb.accessions}
                    rb = {links.find(x) for x in lb.accessions - la.accessions}
                    if ra & rb:
                        found.append(SHARED_HOLDING)
                if _names_any(la.natures, lb.owners) or _names_any(lb.natures, la.owners):
                    found.append(NAMED_HOLDING)
                if found:
                    kinds[(a, b)] = kinds[(b, a)] = tuple(found)
        if not kinds:
            continue  # quiet: no two legs are linked, so these are separate trades and stay as they are
        # pair each buy with ONE sale it is linked to — a maximum matching, direct legs first
        order = sorted(range(n), key=lambda x: (not legs[x].direct, x))
        buys = [x for x in order if legs[x].code == BUY]
        sells = [x for x in order if legs[x].code == SELL]
        sale_of: dict[int, int] = {}  # sale leg -> its buy leg

        def assign(buy: int, seen: set[int]) -> bool:
            for s in sells:
                if (buy, s) not in kinds or s in seen:
                    continue  # quiet: no evidence links this sale to the buy, or it was tried on this path
                seen.add(s)
                if s not in sale_of or assign(sale_of[s], seen):
                    sale_of[s] = buy
                    return True
            return False

        for b in buys:
            assign(b, set())
        if not sale_of:
            continue  # quiet: linked legs, but no buy pairs with a sale
        partner = {**sale_of, **{b: s for s, b in sale_of.items()}}
        for x, y in partner.items():
            tags[legs[x].i] = {
                "with": tuple(dict.fromkeys(legs[y].owners.values())),
                "evidence": tuple(k for k in _EVIDENCE_ORDER if k in kinds[(x, y)]),
                "co_report": False,
            }
        # an INDIRECT leftover linked by a HOLDING to a paired leg: those shares reported again
        for x in range(n):
            if x in partner or legs[x].row.get("direct_indirect") != INDIRECT:
                continue  # quiet: already paired, or a direct trade that is never a co-report
            via = [
                y
                for y in partner
                if (x, y) in kinds
                and (SHARED_HOLDING in kinds[(x, y)] or NAMED_HOLDING in kinds[(x, y)])
            ]
            if not via:
                continue  # quiet: no shared or named holding ties it to a paired leg, so it keeps counting
            others = [partner[y] if legs[y].code == legs[x].code else y for y in via]
            tags[legs[x].i] = {
                "with": tuple(dict.fromkeys(nm for y in others for nm in legs[y].owners.values())),
                "evidence": tuple(
                    k for k in _EVIDENCE_ORDER if any(k in kinds[(x, y)] for y in via)
                ),
                "co_report": True,
            }
    if not tags:
        return rows if isinstance(rows, list) else list(rows)
    return [{**r, INTERNAL_TRANSFER: tags[i]} if i in tags else r for i, r in enumerate(rows)]

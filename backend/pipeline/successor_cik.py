"""T7 — the SUCCESSOR-CIK detector: a basket member whose company now files under a NEW CIK.

THE GAP (MEASURED read-only on prod, 2026-10-17). Every filing leg reads ``fetch_submissions(client,
sec.cik)`` (``pipeline/ingest_thesis.py``), and nothing ever changes a stored CIK. Two signed-off members
re-registered under a successor issuer (Rule 12g-3) and kept their ticker:

- **UROY** — stored CIK 0001711570 (now "Uranium Royalty Corp. /CA", ``tickers=[]``, a 15-12G 2026-07-31);
  the live CIK is 0002143673 (8-K12B 2026-07-28). Missed: the CEO's open-market Form 4 buy (2026-07-30),
  two 8-Ks, a 13D, the 10-K / 10-K/A / 10-Q.
- **REAX** — stored CIK 0001862461 (``tickers=[]``, a 15-12G 2026-09-04); the live CIK is 0002136387 "Real
  REMAX Group Inc." (8-K12B 2026-08-24). Missed: 25 Form 4s + 6 Form 4/As, an 8-K, a 13D.

Nothing alerted: the tape monitor only reads ``edgar_tickers`` for a STALE tape, and both tapes were fresh
(the price feed follows the ticker, not the CIK). The master still said ``recent_foreign_form=40-F`` /
``files_domestic_forms=false``, so the app told the operator insider flow was structurally unavailable.

THE RULE — for EVERY member the pass ingested (fresh tapes included), flag it when BOTH hold:

  (a) the STORED CIK's submissions list NO tickers (``NameResult.edgar_tickers == ()`` — read tonight
      by the ingest from the cached doc, zero extra fetches); AND
  (b) SEC's ticker map assigns the member's ``ticker`` or ``price_symbol`` to a DIFFERENT CIK.

(a) alone also matches a closed name (acquired / delisted — the ticker leaves the map with it), a
no-ticker filer that still files (UCLE, KAYS) and a never-listed one (WONDF); (b) is what separates the
successor: SEC itself now assigns OUR symbol to another registrant. MEASURED across prod's 688 basket
securities: exactly UROY and REAX, no false positive.

THE EVIDENCE (display, never a gate): the old CIK's deregistration (15-12B / 15-12G / 15-15D), its
current entity name and ``formerNames`` (EDGAR re-labels a predecessor — "Uranium Royalty Corp. /CA"), and
the successor's 8-K12B / 8-K12G3, entity name, ``formerNames`` and symbols. The successor's IDENTITY
(``parse_identity`` — the ``enrich_identity`` derivation, not a fork) rides the row too, so the operator's
Adopt can refresh the CIK-dependent identity fields with NO fetch of its own.

WHAT THIS IS, AND IS NOT:

- **A pending RECOMMENDATION, never applied (#3).** It writes no row anywhere. The operator's Adopt on the
  Admin "Price feed repairs" panel re-points ``security_master.cik`` in place (``app/routers/
  admin_price_feed.py`` -> ``repositories/cik_change_repo.py``), with an exact Undo.
- **Bounded cost.** ONE request for SEC's ticker map (only on a night some member lists no tickers), plus
  ONE submissions fetch per flagged candidate CIK (two today). The old CIK's evidence is re-read from the
  cache the ingest just filled (a cache-only client — zero requests).
- **Pages ONCE.** A row whose key (security + successor CIK) is absent from the carried inventory — each
  thesis as the newest scanned pass that covered it saw it, a skipped-thesis catch-up included
  (``carried_successors``) — is NEW and pages through the R4 health event; a known row is one quiet report
  line and stays on Admin.
- **Fail-open for the pass, loud for the operator.** Any fault returns ``evaluated=False`` with the
  ``error`` (printed loud, shown on Admin) — never an exception into the cron, never a lost record.

S31 — THE PREDECESSOR LINK (the other half of a succession). A member whose OWN submissions list a succession
report (8-K12B / 8-K12G3 / 8-K15D5 — read by the ingest's stop facts, ``NameResult.succession_filings``, zero
extra fetches) IS a successor issuer: EDGAR keeps its company's earlier filings under the predecessor's CIK, so
every reader keyed by its CIK sees a company born on the succession date. Unless its lineage already names a
predecessor (``securities/cik_lineage.py``: a confirmed link, or a standing T7 adopt's prior CIK), it gets a
LINK ROW — a pending recommendation (#10), never applied:

- **recommended** = the ONE sibling master row on another CIK holding the member's ticker or price symbol whose
  CIK SEC's ticker map no longer lists (exact identifiers only, #11 — the predecessor's master row from before
  the company list inserted the successor's). Its Form 15 and EDGAR name ride along as evidence, never a gate.
- **predecessor unknown** = no sibling qualifies (or more than one does): the row shows the member's succession
  report and the steward types the CIK. The 8-K12B's own words are never matched.

The steward confirms on Admin ("Successor CIK", ``POST /admin/price-feed/{id}/link-predecessor``); nothing
links until then. A link row pages ONCE through the same carry-forward (``carried_successors``). Cost: one
ticker-map read on a night some link row has a sibling (shared with the rule above), plus one submissions read
per sibling candidate (the cache first).

S31 RELEVANCE (operator decision 2026-12-08). A link row is LOUD and OWED only when it is worth a steward's time;
every other row stays listed in the panel's quiet fold with its reason, still linkable (WB#2, #6, #7). From data
the pass already holds (``NameResult.succession_context``, the same cached submissions; zero extra fetches):

1. **Time limit.** Its newest succession report was filed on or after (the pass's asof minus
   ``predecessor_link_relevance_days``, 1461 by default); the boundary day stays loud. An older one is quiet:
   ``quiet_reason = "stale_report"``. Judged on the pass's asof, never the wall clock (#1).
2. **Own history.** The member's own CIK filed a periodic report (``succession.PERIODIC_FORMS``) STRICTLY BEFORE
   that report: its earlier history already sits on its own CIK, so ``quiet_reason = "own_history"``. A window
   too short to tell (``history_window_short``) stays loud.
3. **Wrong direction.** The member's own CIK filed a Form 15 / 25 (``succession.EXIT_FORMS``) on or after that
   report: it looks like the PREDECESSOR (its successor files under another CIK). ``wrong_direction`` is LOUD
   whatever rules 1 and 2 say, with no Link recommendation: the name needs moving to its successor. UNLESS the
   CIK's reporting carried on (operator decision 2026-12-09): it filed a periodic report (``CARRY_ON_FORMS``, no
   amendments) strictly after its NEWEST exit form AND its own submissions still list a ticker
   (``reporting_after_exit``). Both signs are required; either one missing or unknown keeps the flag up. In a
   holding-company reorganization or a redomicile that keeps the CIK, the forms retiring the old shares (or a class
   of warrants or notes) land on that CIK while the company keeps reporting. A stood-down row falls through to
   rules 1 and 2 like a row with no exit form, and keeps its exit form and the report that outlived it as evidence.

A steward's "No link needed" (``predecessor_link_ack``, migration 0234) quiets a row too: keyed by the security,
its CIK and the newest succession accession, so a NEW succession report reopens it. ``owed`` = loud by the rules
and not acknowledged. Only an owed row pages; a quiet one prints one summary line. The row ``key`` is unchanged:
a row turning quiet never re-pages, and a row the pass wrote quiet is not "already told" (if it turns loud it
pages once). No call input moves: these rules only sort the steward's queue; a link itself is unchanged.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from ingest.edgar.client import RECURRING_CACHE_TTL_S, EdgarClient
from ingest.edgar.submissions import (
    FormerName,
    edgar_tickers,
    entity_name,
    fetch_submissions,
    former_names,
    parse_identity,
)
from ingest.edgar.succession import (
    FilingRef,
    SuccessionContext,
    deregistration_filings,
    fetch_ticker_map,
    succession_filings,
)
from securities import cik_lineage

if TYPE_CHECKING:  # the scan opens a connection; the pure core never needs psycopg
    import psycopg

_MAX_ERROR = 300  # how much of an error message rides the artifact (the name-error convention)


def cik10(v: object) -> str | None:
    """A CIK as the master stores it (10 digits, zero-padded), or ``None`` when ``v`` is not one."""
    s = str(v or "").strip()
    if not s.isdigit():
        return None
    n = int(s)
    return f"{n:010d}" if 0 < n < 10**10 else None


def _clip(s: str) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= _MAX_ERROR else s[: _MAX_ERROR - 1] + "…"


def _err(e: BaseException) -> str:
    return f"{type(e).__name__}: {_clip(str(e))}"


# --- the pure rule -------------------------------------------------------------------------------------


def successor_ciks(
    *,
    stored_cik: str | None,
    ticker: str | None,
    price_symbol: str | None,
    listed: tuple[str, ...] | None,
    ticker_map: Mapping[str, frozenset[str]],
) -> dict[str, tuple[str, ...]]:
    """THE RULE (module docstring), pure: ``{successor CIK: (our symbols SEC maps to it)}`` — empty when the
    member is not a successor case. ``listed`` is EDGAR's symbol list for the STORED CIK as read tonight
    (``None`` = not read: no verdict, never a guess). Condition (a) is ``listed == ()``; condition (b) is a
    ticker-map entry for ``ticker`` or ``price_symbol`` naming a CIK other than ``stored_cik``."""
    stored = cik10(stored_cik)
    if stored is None or listed is None or listed != ():
        return {}
    out: dict[str, list[str]] = {}
    for sym in (ticker, price_symbol):
        s = (sym or "").strip().upper()
        if not s:
            continue
        for c in sorted(ticker_map.get(s, ())):
            if c != stored and s not in out.setdefault(c, []):
                out[c].append(s)
    return {c: tuple(v) for c, v in sorted(out.items())}


# --- the evidence + the row ----------------------------------------------------------------------------


@dataclass(frozen=True)
class SuccessorCandidate:
    """One CIK SEC's ticker map now assigns our symbol to, with the evidence read from ITS submissions:
    who it is (``entity_name``, ``formerNames``), what it lists, its succession reports (8-K12B / 8-K12G3),
    and the IDENTITY an Adopt would apply (``parse_identity`` dumped to JSON — ``None`` when the read
    failed, then ``error`` says why)."""

    cik: str
    matched_on: tuple[str, ...]
    entity_name: str | None = None
    edgar_tickers: tuple[str, ...] = ()
    former_names: tuple[FormerName, ...] = ()
    succession_filings: tuple[FilingRef, ...] = ()
    identity: dict[str, Any] | None = None
    error: str | None = None

    def to_json(self) -> dict:
        return {
            "cik": self.cik,
            "matched_on": list(self.matched_on),
            "entity_name": self.entity_name,
            "edgar_tickers": list(self.edgar_tickers),
            "former_names": [
                {"name": f.name, "since": f.since, "until": f.until} for f in self.former_names
            ],
            "succession_filings": [f.to_json() for f in self.succession_filings],
            "identity": self.identity,
            "error": self.error,
        }


@dataclass(frozen=True)
class SuccessorRow:
    """One flagged member: who it is (``security_id`` is the key, never the ticker), the CIK the master
    holds, the theses that hold it, the OLD CIK's evidence (its current EDGAR name, ``formerNames`` and
    deregistration filings — read from the cache the ingest filled), and each successor candidate.
    ``recommended`` = the one candidate when there is exactly one (``None`` when SEC's map is ambiguous:
    shown, never adoptable — the operator repairs that by hand)."""

    security_id: UUID
    ticker: str | None
    price_symbol: str | None
    stored_cik: str
    master_name: str | None
    candidates: tuple[SuccessorCandidate, ...]
    theses: tuple[tuple[UUID, str], ...] = ()
    old_entity_name: str | None = None
    old_former_names: tuple[FormerName, ...] = ()
    deregistrations: tuple[FilingRef, ...] = ()
    old_error: str | None = None

    @property
    def recommended(self) -> str | None:
        return self.candidates[0].cik if len(self.candidates) == 1 else None

    @property
    def key(self) -> str:
        """The page-once diff key: the security AND the successor it points at (a different successor on
        a later night is news again)."""
        return f"{self.security_id}:{'+'.join(c.cik for c in self.candidates)}"

    @property
    def label(self) -> str:
        """``"UROY -> CIK 0002143673 (8-K12B 2026-07-28)"`` — the page / report line for one row."""
        who = self.ticker or str(self.security_id)
        bits = []
        for c in self.candidates:
            ev = c.succession_filings[0] if c.succession_filings else None
            tail = f" ({ev.form} {ev.filed.isoformat()})" if ev else ""
            bits.append(f"CIK {c.cik}{tail}")
        return f"{who} -> {' or '.join(bits)}"

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "price_symbol": self.price_symbol,
            "stored_cik": self.stored_cik,
            "master_name": self.master_name,
            "theses": [{"id": str(i), "name": n} for i, n in self.theses],
            "old_entity_name": self.old_entity_name,
            "old_former_names": [
                {"name": f.name, "since": f.since, "until": f.until} for f in self.old_former_names
            ],
            "deregistrations": [f.to_json() for f in self.deregistrations],
            "old_error": self.old_error,
            "candidates": [c.to_json() for c in self.candidates],
            "recommended": self.recommended,
            "key": self.key,
            "label": self.label,
        }


@dataclass(frozen=True)
class PredecessorCandidate:
    """One sibling master row (S31): another CIK holding the member's ticker or price symbol on our master,
    with what SEC's ticker map lists for that CIK tonight (``listed``: ``()`` = none, it no longer trades under
    it; ``None`` = not read) and the evidence read from its submissions (its EDGAR name, ``formerNames`` and
    deregistration filings; ``error`` when that read failed)."""

    cik: str
    security_id: UUID | None = None
    ticker: str | None = None
    master_name: str | None = None
    listed: tuple[str, ...] | None = None
    entity_name: str | None = None
    former_names: tuple[FormerName, ...] = ()
    deregistrations: tuple[FilingRef, ...] = ()
    error: str | None = None

    @property
    def qualifies(self) -> bool:
        """SEC's map lists no symbol for this CIK tonight: the predecessor's row, not a live company."""
        return self.listed == ()

    def to_json(self) -> dict:
        return {
            "cik": self.cik,
            "security_id": str(self.security_id) if self.security_id else None,
            "ticker": self.ticker,
            "master_name": self.master_name,
            "listed": list(self.listed) if self.listed is not None else None,
            "entity_name": self.entity_name,
            "former_names": [
                {"name": f.name, "since": f.since, "until": f.until} for f in self.former_names
            ],
            "deregistrations": [f.to_json() for f in self.deregistrations],
            "error": self.error,
        }


@dataclass(frozen=True)
class PredecessorRow:
    """One member that is a successor issuer with no linked predecessor (S31): who it is, its CIK as the master
    holds it (``member_cik``, the link's drift check), its own succession reports, the theses that hold it, and
    each sibling candidate. ``recommended`` = the ONE qualifying candidate's CIK, else ``None`` (the steward
    types the predecessor's CIK)."""

    security_id: UUID
    ticker: str | None
    price_symbol: str | None
    member_cik: str
    master_name: str | None
    succession_filings: tuple[FilingRef, ...]
    candidates: tuple[PredecessorCandidate, ...] = ()
    theses: tuple[tuple[UUID, str], ...] = ()
    # S31 relevance (module docstring): the own-submissions context, rule 1's verdict and window, and whether an
    # active steward "No link needed" matched this row's ack key when the pass ran
    context: SuccessionContext | None = None
    relevant: bool = True
    relevance_days: int | None = None
    acknowledged: bool = False

    @property
    def newest(self) -> FilingRef | None:
        """The newest succession report (the one the rules and the ack key read)."""
        return (
            max(self.succession_filings, key=lambda f: f.filed) if self.succession_filings else None
        )

    @property
    def own_history(self) -> FilingRef | None:
        """Rule 2's evidence: the member's own periodic report filed before the succession report."""
        return self.context.own_history if self.context is not None else None

    @property
    def exit_filing(self) -> FilingRef | None:
        """Rule 3's evidence: the member's own Form 15 / 25 filed on or after the succession report (the oldest).
        Shown whether or not the flag stands; ``reporting_after_exit`` says when it does not count.
        """
        return self.context.exit_filing if self.context is not None else None

    @property
    def latest_exit_filing(self) -> FilingRef | None:
        """The NEWEST of those exit forms: the one rule 3's stand-down measures from."""
        return self.context.latest_exit if self.context is not None else None

    @property
    def reporting_after_exit(self) -> FilingRef | None:
        """Why the exit form does not count: the CIK's first periodic report filed after its newest exit form,
        while it still lists a ticker (``SuccessionContext.reporting_after_exit``). ``None`` = it counts, or none.
        """
        return self.context.reporting_after_exit if self.context is not None else None

    @property
    def wrong_direction(self) -> bool:
        return self.context is not None and self.context.wrong_direction

    @property
    def history_window_short(self) -> bool:
        """Rule 2 could not tell: no periodic report in a ``recent`` window that starts on or after the succession
        report while older pages exist (the row stays loud)."""
        return (
            self.context is not None
            and self.context.own_history is None
            and not self.context.window_reaches
        )

    @property
    def quiet_reason(self) -> str | None:
        """Why the rules quiet this row: ``stale_report`` (rule 1), ``own_history`` (rule 2), else ``None`` (loud).
        A wrong-direction row is never quiet by the rules."""
        if self.wrong_direction:
            return None
        if not self.relevant:
            return "stale_report"
        if self.own_history is not None:
            return "own_history"
        return None

    @property
    def owed(self) -> bool:
        """Loud by the rules and not acknowledged: what pages and what the steward owes."""
        return self.quiet_reason is None and not self.acknowledged

    @property
    def ack_accession(self) -> str | None:
        """The accession the steward's "No link needed" names (with the security and ``member_cik``)."""
        n = self.newest
        return n.accession if n is not None and n.accession else None

    @property
    def recommended(self) -> str | None:
        if self.wrong_direction:
            return None  # the member looks like the predecessor itself: linking it would point the wrong way
        hits = sorted({c.cik for c in self.candidates if c.qualifies})
        return hits[0] if len(hits) == 1 else None

    @property
    def key(self) -> str:
        """The page-once diff key: the security AND the predecessor it recommends (``unknown`` when none), so a
        recommendation that appears later is news again."""
        return f"{self.security_id}:predecessor:{self.recommended or 'unknown'}"

    @property
    def label(self) -> str:
        """``"XOM: successor issuer (8-K12B 2026-07-01), link predecessor CIK 0000034088"``, the page / report
        line for one row (``predecessor unknown`` when none is recommended)."""
        who = self.ticker or str(self.security_id)
        ev = self.succession_filings[0] if self.succession_filings else None
        what = f" ({ev.form} {ev.filed.isoformat()})" if ev else ""
        x = self.exit_filing
        if x is not None and self.wrong_direction:
            return (
                f"{who}: its own CIK filed {x.form} {x.filed.isoformat()} after its succession report{what}, so it "
                "looks like the predecessor; move it to its successor"
            )
        rec = self.recommended
        tail = f"link predecessor CIK {rec}" if rec else "predecessor unknown"
        return f"{who}: successor issuer{what}, {tail}"

    def to_json(self) -> dict:
        return {
            "security_id": str(self.security_id),
            "ticker": self.ticker,
            "price_symbol": self.price_symbol,
            "member_cik": self.member_cik,
            "master_name": self.master_name,
            "theses": [{"id": str(i), "name": n} for i, n in self.theses],
            "succession_filings": [f.to_json() for f in self.succession_filings],
            "candidates": [c.to_json() for c in self.candidates],
            "recommended": self.recommended,
            "relevant": self.relevant,
            "relevance_days": self.relevance_days,
            "quiet_reason": self.quiet_reason,
            "wrong_direction": self.wrong_direction,
            "own_history": self.own_history.to_json() if self.own_history else None,
            "exit_filing": self.exit_filing.to_json() if self.exit_filing else None,
            "latest_exit_filing": (
                self.latest_exit_filing.to_json() if self.latest_exit_filing else None
            ),
            "reporting_after_exit": (
                self.reporting_after_exit.to_json() if self.reporting_after_exit else None
            ),
            "history_window_short": self.history_window_short,
            "acknowledged": self.acknowledged,
            "owed": self.owed,
            "ack_accession": self.ack_accession,
            "key": self.key,
            "label": self.label,
        }


@dataclass
class SuccessorScan:
    """One pass's successor-CIK outcome — the artifact's ``successor_cik`` block, the printed report and
    the R4 page. ``evaluated`` = the scan ran (a live pass whose reads succeeded — including the common
    night with nothing flagged); ``error`` = why it did not, on a live pass. ``judged`` = members whose
    stored CIK's symbol list was read tonight; ``no_ticker`` = of those, the ones listing none (condition
    (a)); ``new`` = rows absent from the previous evaluated pass (what PAGES, once); ``fetches`` = SEC
    requests the scan itself made (the ticker map + one per successor read)."""

    evaluated: bool = False
    rows: tuple[SuccessorRow, ...] = ()
    new: tuple[SuccessorRow, ...] = ()
    error: str | None = None
    judged: int = 0
    no_ticker: int = 0
    fetches: int = 0
    duration_s: float = 0.0
    # S31 — the successor issuers with no linked predecessor (``PredecessorRow``), and the NEW ones (they page)
    links: tuple[PredecessorRow, ...] = ()
    new_links: tuple[PredecessorRow, ...] = ()

    @property
    def known(self) -> int:
        return len(self.rows) - len(self.new)

    @property
    def owed_links(self) -> tuple[PredecessorRow, ...]:
        """S31 relevance — the link rows the steward owes (loud by the rules, not acknowledged)."""
        return tuple(r for r in self.links if r.owed)

    @property
    def quiet_links(self) -> tuple[PredecessorRow, ...]:
        return tuple(r for r in self.links if not r.owed)

    @property
    def known_links(self) -> int:
        return len(self.owed_links) - len(self.new_links)

    @property
    def new_labels(self) -> tuple[str, ...]:
        return tuple(r.label for r in self.new) + tuple(r.label for r in self.new_links)

    def payload(self) -> dict:
        """The run artifact's ``successor_cik`` key (ONE nested object, like ``rename_probe``). Readers use
        ``.get``: an artifact written before T7 lacks it and reads as "not evaluated", never an alarm.
        """
        return {
            "successor_cik": {
                "evaluated": self.evaluated,
                "error": self.error,
                "judged": self.judged,
                "no_ticker": self.no_ticker,
                "fetches": self.fetches,
                "duration_s": round(self.duration_s, 3),
                "rows": [r.to_json() for r in self.rows],
                "links": [r.to_json() for r in self.links],
                "new": [{"key": r.key, "label": r.label} for r in (*self.new, *self.new_links)],
            }
        }


# --- the nightly unit ----------------------------------------------------------------------------------


@dataclass
class _Member:
    security_id: UUID
    listed: tuple[str, ...] | None
    theses: list[tuple[UUID, str]] = field(default_factory=list)
    succession: tuple[FilingRef, ...] = ()
    context: SuccessionContext | None = None


def members_of(results: Iterable) -> dict[UUID, _Member]:
    """Every member the pass ingested, deduped by security (EDGAR's symbol list for its stored CIK, as
    the ingest read it), with every thesis that holds it. Tolerates a result without ``ingested``.
    """
    out: dict[UUID, _Member] = {}
    for r in results:
        ref = (getattr(r, "thesis_id", None), str(getattr(r, "name", "") or ""))
        for x in getattr(r, "ingested", ()) or ():
            m = out.get(x.security_id)
            if m is None:
                m = out[x.security_id] = _Member(x.security_id, getattr(x, "edgar_tickers", None))
            elif m.listed is None:
                m.listed = getattr(x, "edgar_tickers", None)
            if not m.succession:
                m.succession = tuple(getattr(x, "succession_filings", None) or ())
                m.context = getattr(x, "succession_context", None)
            if ref[0] is not None and ref not in m.theses:
                m.theses.append(ref)
    return out


_MASTER_SQL = "SELECT id, cik, ticker, price_symbol, name FROM security_master WHERE id = ANY(%s)"


def _read_master(conn: psycopg.Connection, ids: list[UUID]) -> dict[UUID, dict]:
    with conn.cursor() as cur:
        cur.execute(_MASTER_SQL, (ids,))
        return {r["id"]: dict(r) for r in cur.fetchall()}


def _successor(client: EdgarClient, cik: str, matched_on: tuple[str, ...]) -> SuccessorCandidate:
    """ONE submissions read of a successor CIK -> its evidence + the identity an Adopt applies. Only a
    GENUINE submissions doc yields an identity (a top-level ``cik`` — the ``enrich_for_ciks`` guard), so a
    broken response can never become a false identity. Never raises."""
    try:
        subs = fetch_submissions(client, cik)
    except Exception as e:  # noqa: BLE001 — one candidate's read, recorded
        return SuccessorCandidate(cik=cik, matched_on=matched_on, error=_err(e))
    if not isinstance(subs, dict) or not subs.get("cik"):
        return SuccessorCandidate(
            cik=cik, matched_on=matched_on, error="not a submissions document (no top-level cik)"
        )
    return SuccessorCandidate(
        cik=cik,
        matched_on=matched_on,
        entity_name=entity_name(subs),
        edgar_tickers=edgar_tickers(subs),
        former_names=former_names(subs),
        succession_filings=succession_filings(subs),
        identity=parse_identity(subs).model_dump(mode="json"),
    )


def _old_evidence(client: EdgarClient, cik: str) -> tuple[str | None, tuple, tuple, str | None]:
    """The OLD CIK's evidence from the cache the ingest just filled (``client`` is cache-only): ``(entity
    name, formerNames, deregistration filings, error)``. Never raises."""
    try:
        subs = fetch_submissions(client, cik)
    except Exception as e:  # noqa: BLE001 — evidence only; the flag does not depend on it
        return None, (), (), _err(e)
    return entity_name(subs), former_names(subs), deregistration_filings(subs), None


def _default_live_client() -> EdgarClient:
    """The scan's NETWORK client: the recurring pass's five-minute TTL (``RECURRING_CACHE_TTL_S``), so
    tonight's ticker map and each successor's submissions are tonight's, never a daytime-warm copy.
    """
    return EdgarClient(allow_live=True, cache_ttl_s=RECURRING_CACHE_TTL_S)


def _default_cache_client() -> EdgarClient:
    """The scan's CACHE-ONLY client for the old CIK's evidence: the ingest fetched that doc minutes ago, so
    a stale-by-TTL copy is still tonight's — re-fetching it would cost one request per flagged name for
    nothing."""
    return EdgarClient(allow_live=False)


def run_successor_scan(
    *,
    results: Iterable,
    allow_live: bool,
    connect: Callable[[], psycopg.Connection],
    previous: Callable[[], set[str] | None],
    clock: Callable[[], float],
    live_client: EdgarClient | None = None,
    cache_client: EdgarClient | None = None,
    asof: date | None = None,
    relevance_days: int | None = None,
) -> SuccessorScan:
    """The nightly unit (module docstring): judge every ingested member, fetch SEC's ticker map ONCE when
    some member lists no tickers, read each flagged candidate's evidence, diff against the previous
    evaluated pass. FAIL-OPEN for the pass. A ``--no-live`` pass does not scan (its symbol lists are cache
    reads, and it must never become the diff baseline). ``previous`` is called only after a successful
    scan. The clients are seams (tests inject a cache dir); by default the network client carries the
    recurring TTL and the evidence client is cache-only. S31 — the same pass judges every member whose own
    submissions list a succession report and whose lineage names no predecessor (``PredecessorRow``): its
    sibling master rows, SEC's ticker map (read once, shared) and each qualifying sibling's evidence. S31 relevance
    — each link row is judged on the PASS's ``asof`` (rule 1; ``None`` = not judged, every row relevant) with
    ``relevance_days`` (default: the setting ``predecessor_link_relevance_days``), and matched to the steward's
    active "No link needed" acknowledgments (one SELECT on the same read-only connection).
    """
    if not allow_live:
        return SuccessorScan()
    if relevance_days is None:
        from domain.settings import get_settings

        relevance_days = get_settings().predecessor_link_relevance_days
    since = (
        asof - timedelta(days=relevance_days) if asof is not None and relevance_days > 0 else None
    )
    t0 = clock()
    net = _LazyLive(live_client)
    try:
        members = members_of(results)
        judged = [m for m in members.values() if m.listed is not None]
        empty = [m for m in judged if m.listed == ()]
        succ = [m for m in members.values() if m.succession]
        rows: list[SuccessorRow] = []
        links: list[PredecessorRow] = []
        if empty or succ:
            # lazy: the pure core (and its importers) never need psycopg
            from repositories import predecessor_ack_repo

            conn = connect()
            try:
                conn.read_only = (
                    True  # the scan reads the master; structurally it cannot write a row
                )
                stored = _read_master(conn, [m.security_id for m in (*empty, *succ)])
                # S31 — a successor issuer whose lineage already names a predecessor needs no link
                linked = cik_lineage.predecessor_ciks(conn, [m.security_id for m in succ])
                unlinked = [
                    m for m in succ if m.security_id in stored and m.security_id not in linked
                ]
                siblings = _read_siblings(conn, [m.security_id for m in unlinked])
                acked = predecessor_ack_repo.active_ack_keys(
                    conn, [m.security_id for m in unlinked]
                )
                conn.rollback()
            finally:
                conn.close()
            cache = cache_client or _default_cache_client()
            for m in sorted(empty, key=lambda x: str(x.security_id)):
                s = stored.get(m.security_id)
                if s is None:
                    continue
                found = successor_ciks(
                    stored_cik=s["cik"],
                    ticker=s["ticker"],
                    price_symbol=s["price_symbol"],
                    listed=m.listed,
                    ticker_map=net.ticker_map(),
                )
                if not found:
                    continue
                old_name, old_formers, dereg, old_err = _old_evidence(cache, s["cik"])
                rows.append(
                    SuccessorRow(
                        security_id=m.security_id,
                        ticker=s["ticker"],
                        price_symbol=s["price_symbol"],
                        # AS STORED (the Adopt's drift check compares it to the master verbatim)
                        stored_cik=str(s["cik"]),
                        master_name=s["name"],
                        candidates=tuple(
                            _successor(net.client(), c, on) for c, on in found.items()
                        ),
                        theses=tuple(m.theses),
                        old_entity_name=old_name,
                        old_former_names=old_formers,
                        deregistrations=dereg,
                        old_error=old_err,
                    )
                )
            for m in sorted(unlinked, key=lambda x: str(x.security_id)):
                s = stored[m.security_id]
                sibs = siblings.get(m.security_id, [])
                listed = _listed_by_cik(net.ticker_map()) if sibs else {}
                row = PredecessorRow(
                    security_id=m.security_id,
                    ticker=s["ticker"],
                    price_symbol=s["price_symbol"],
                    member_cik=str(s["cik"]),
                    master_name=s["name"],
                    succession_filings=m.succession,
                    candidates=tuple(
                        _predecessor(cache, net, sib, listed.get(cik10(sib["cik"]) or "", ()))
                        for sib in sibs
                    ),
                    theses=tuple(m.theses),
                    context=m.context,
                    relevance_days=relevance_days,
                )
                newest = row.newest
                links.append(
                    replace(
                        row,
                        # rule 1 on the PASS's asof; the boundary day stays loud
                        relevant=since is None or newest is None or newest.filed >= since,
                        acknowledged=(
                            m.security_id,
                            cik10(s["cik"]),
                            row.ack_accession,
                        )
                        in acked,
                    )
                )
        rows.sort(key=lambda r: (r.ticker or "", str(r.security_id)))
        links.sort(key=lambda r: (r.ticker or "", str(r.security_id)))
    except Exception as e:  # noqa: BLE001 — a monitor fault is reported, never a failed pass
        return SuccessorScan(error=_err(e), fetches=net.fetches(), duration_s=clock() - t0)
    try:
        prior = previous()
    except (
        Exception
    ):  # noqa: BLE001 — an unreadable baseline errs LOUD (a repeat page, never a miss)
        prior = None
    new = tuple(r for r in rows if prior is None or r.key not in prior)
    # only an OWED row pages (a quiet or acknowledged one is listed, never paged)
    new_links = tuple(r for r in links if r.owed and (prior is None or r.key not in prior))
    return SuccessorScan(
        evaluated=True,
        rows=tuple(rows),
        new=new,
        judged=len(judged),
        no_ticker=len(empty),
        fetches=net.fetches(),
        duration_s=clock() - t0,
        links=tuple(links),
        new_links=new_links,
    )


class _LazyLive:
    """The scan's network client and SEC's ticker map, each made or read on FIRST use only — a night with
    nothing to judge makes no request — and the requests it made (``fetches``)."""

    def __init__(self, injected: EdgarClient | None) -> None:
        self._injected = injected
        self._client: EdgarClient | None = None
        self._before = 0
        self._map: dict[str, frozenset[str]] | None = None

    def client(self) -> EdgarClient:
        if self._client is None:
            self._client = self._injected or _default_live_client()
            self._before = self._client.live_fetches
        return self._client

    def ticker_map(self) -> dict[str, frozenset[str]]:
        if self._map is None:
            self._map = fetch_ticker_map(self.client())
        return self._map

    def fetches(self) -> int:
        return (self._client.live_fetches - self._before) if self._client is not None else 0


_SIBLINGS_SQL = """
SELECT s.id AS member_id, o.id, o.cik, o.ticker, o.name
  FROM security_master s
  JOIN security_master o
    ON o.tenant_id = s.tenant_id AND o.id <> s.id AND o.cik IS NOT NULL AND o.cik <> s.cik
   AND (o.ticker = s.ticker OR o.ticker = s.price_symbol)
 WHERE s.id = ANY(%s)
 ORDER BY s.id, o.cik, o.ticker, o.id
"""


def _read_siblings(conn: psycopg.Connection, ids: list[UUID]) -> dict[UUID, list[dict]]:
    """S31 — ``member id -> its sibling master rows``: the rows of ANOTHER CIK in the member's tenant holding its
    ticker or price symbol (exact symbol equality, never a name). One SELECT."""
    if not ids:
        return {}
    out: dict[UUID, list[dict]] = {}
    with conn.cursor() as cur:
        cur.execute(_SIBLINGS_SQL, (ids,))
        for r in cur.fetchall():
            out.setdefault(r["member_id"], []).append(dict(r))
    return out


def _listed_by_cik(ticker_map: Mapping[str, frozenset[str]]) -> dict[str, tuple[str, ...]]:
    """SEC's ticker map inverted: ``10-digit CIK -> its symbols`` (a CIK absent from the result lists none)."""
    out: dict[str, list[str]] = {}
    for sym, ciks in ticker_map.items():
        for c in ciks:
            out.setdefault(c, []).append(sym)
    return {c: tuple(sorted(v)) for c, v in out.items()}


def _predecessor(
    cache: EdgarClient, net: _LazyLive, sib: Mapping, listed: tuple[str, ...]
) -> PredecessorCandidate:
    """One sibling row as a candidate, with its evidence when it QUALIFIES (SEC's map lists nothing for its
    CIK): its submissions from the cache, else one network read. A still-listed sibling (a live company that
    holds the symbol too) is shown without a read. Never raises."""
    cik = cik10(sib.get("cik")) or str(sib.get("cik"))
    base = PredecessorCandidate(
        cik=cik,
        security_id=sib.get("id"),
        ticker=sib.get("ticker"),
        master_name=sib.get("name"),
        listed=listed,
    )
    if not base.qualifies:
        return base
    try:
        subs = fetch_submissions(cache, cik)
    except Exception:  # noqa: BLE001 — not cached: one network read below
        try:
            subs = fetch_submissions(net.client(), cik)
        except (
            Exception
        ) as e:  # noqa: BLE001 — evidence only; the recommendation does not depend on it
            return replace(base, error=_err(e))
    return replace(
        base,
        entity_name=entity_name(subs),
        former_names=former_names(subs),
        deregistrations=deregistration_filings(subs),
    )


# --- the baseline + the readers ------------------------------------------------------------------------


def keys_of(doc: Mapping) -> set[str]:
    """The row keys one artifact's ``successor_cik`` block holds — what the next pass diffs against.
    Fail-open: a malformed row is skipped."""
    block = doc.get("successor_cik")
    if not isinstance(block, Mapping):
        return set()
    return {
        str(r["key"])
        for key in ("rows", "links")
        for r in block.get(key) or []
        if isinstance(r, Mapping) and r.get("key") and _told(r)
    }


def _told(row: Mapping) -> bool:
    """Was this row LOUD when its pass wrote it (so the steward was told)? A predecessor-link row written quiet
    (``owed`` false: stale, own history, acknowledged) was never paged, so it is not "already told"; a row from an
    artifact before the relevance rules carries no ``owed`` and counts as told (nothing re-pages on deploy).
    """
    return row.get("owed") is not False


def is_scan_pass(doc: Mapping) -> bool:
    """May this artifact CONTRIBUTE to the baseline (and the Admin inventory)? A LIVE, FINISHED (M1) pass
    whose scan was ``evaluated`` (a pre-T7 artifact or a failed scan carries no inventory — read as "nothing
    flagged" it would re-page every known row). A partial ``--catch-up`` (M2) qualifies too, but only for
    the theses it covered: WHICH rows count is ``carried_successors``' per-thesis rule, never this test.
    """
    from pipeline.cron_run_log import is_finished  # lazy: cron_run_log imports this module

    block = doc.get("successor_cik")
    return (
        doc.get("mode") == "live"
        and isinstance(block, Mapping)
        and bool(block.get("evaluated"))
        and is_finished(doc)  # type: ignore[arg-type]
    )


@dataclass(frozen=True)
class CarriedSuccessors:
    """The successor-CIK inventory a baseline reads (``carried_successors``): ``newest`` = the newest pass
    whose scan ran (the night the inventory is "as of"); ``rows`` = each carried row paired with the pass
    that wrote it, one per security (the newest pass's row wins), in the order the passes are read.
    ``links`` (S31) = the predecessor-link rows (``PredecessorRow``), carried by the same rule.
    """

    newest: Mapping
    rows: tuple[tuple[Mapping, Mapping], ...]
    links: tuple[tuple[Mapping, Mapping], ...] = ()

    def keys(self) -> set[str]:
        """The page-once diff keys (``SuccessorRow.key`` / ``PredecessorRow.key``) of the carried rows."""
        return {str(r["key"]) for r, _ in (*self.rows, *self.links) if r.get("key") and _told(r)}

    def source_of(self, security_id: object) -> tuple[Mapping, Mapping] | None:
        """``(row, the pass that wrote it)`` for one security, or ``None``."""
        sid = str(security_id)
        return next(((r, d) for r, d in self.rows if str(r.get("security_id")) == sid), None)

    def link_source_of(self, security_id: object) -> tuple[Mapping, Mapping] | None:
        """S31 — ``(link row, the pass that wrote it)`` for one security, or ``None``."""
        sid = str(security_id)
        return next(((r, d) for r, d in self.links if str(r.get("security_id")) == sid), None)

    def as_doc(self) -> dict:
        """The newest pass's payload with its ``successor_cik.rows`` (and ``links``) replaced by the carried
        rows — the artifact-shaped view the Admin panel walks. Built in memory, never written."""
        block = self.newest.get("successor_cik")
        return {
            **self.newest,
            "successor_cik": {
                **(block if isinstance(block, Mapping) else {}),
                "rows": [r for r, _ in self.rows],
                "links": [r for r, _ in self.links],
            },
        }


def _row_theses(row: Mapping) -> set[str]:
    """The thesis ids a row says hold its member on that pass (``SuccessorRow.theses``). Empty when the row
    carries none — then it covers no thesis."""
    return {str(t["id"]) for t in row.get("theses") or [] if isinstance(t, Mapping) and t.get("id")}


def carried_successors(payloads: Iterable[Mapping]) -> CarriedSuccessors | None:
    """THE PER-THESIS CARRY-FORWARD for the successor-CIK rows (2026-10-17) — the rule the page-once diff
    (``previous_successor_keys``) AND the Admin panel (``admin_price_feed.successor_doc``) read, so the panel
    lists exactly what the next pass treats as already told. ``payloads`` are parsed artifacts NEWEST-FIRST.

    The scan judges only the members a pass INGESTED, so a ``--catch-up`` that skipped theses (M2) judges
    none of their members. The old FULL-ROSTER baseline skipped such a pass entirely: a row it first flagged
    paged there and AGAIN at the next full pass (which diffed against the pass before the catch-up), and a
    row it saw CLEAR stayed "already told", so its return never paged. Now — the stale-tape / name-error
    rule, ``cron_run_log.carried_inventory``, applied to these rows — each thesis on the newest scanned
    pass's roster contributes the rows ATTRIBUTED to it (``SuccessorRow.theses``, which names exactly the
    ingested theses that hold the member) on the newest scanned pass that COVERED it. A thesis the catch-up
    skipped keeps its rows from the last pass that covered it; the look-back ends at the newest full-roster
    scanned pass; a thesis off the roster takes its rows with it. One row per security, the newest pass's.
    S31 — the predecessor-link rows (the block's ``links``) are carried by the very same rule, apart.

    OLD ARTIFACTS read as covering only what they list: a row with no thesis attribution covers no thesis,
    so it counts only when its pass is the NEWEST scanned pass (today's whole-artifact reading); it is never
    carried for a thesis a later catch-up skipped — that flag then pages again (loud, never a silent miss).
    ``None`` = no scanned pass at all (the first pass after T7 deploys pages its inventory once). KNOWN LIMIT
    (shared with the twins): a member held by a thesis the catch-up skipped AND by one it covered and saw
    clear stays in the skipped thesis's carried rows until a full pass reads both. Pure — no I/O."""
    from pipeline.cron_run_log import carried_inventory  # lazy: cron_run_log imports this module

    scanned = [d for d in payloads if isinstance(d, Mapping) and is_scan_pass(d)]
    # every doc here has an evaluated successor block, so the block's presence is the evaluated flag
    inv = carried_inventory(scanned, evaluated_key="successor_cik")  # type: ignore[arg-type]
    if inv is None:
        return None
    covered: dict[int, set[str]] = {}  # pass index -> the thesis ids carried from that pass
    for t, i in inv.theses:
        if isinstance(t.get("id"), str) and t["id"]:
            covered.setdefault(i, set()).add(t["id"])

    def carry(key: str) -> tuple[tuple[Mapping, Mapping], ...]:
        out: dict[str, tuple[Mapping, Mapping]] = {}
        for i, doc in enumerate(inv.passes):
            block = doc.get("successor_cik")
            for r in (block.get(key) if isinstance(block, Mapping) else None) or []:
                if not isinstance(r, Mapping) or not r.get("security_id"):
                    continue
                held = _row_theses(r)
                if (held & covered.get(i, set())) or (i == 0 and not held):
                    out.setdefault(str(r["security_id"]), (r, doc))
        return tuple(out.values())

    return CarriedSuccessors(newest=inv.newest, rows=carry("rows"), links=carry("links"))


def previous_successor_keys(
    *, base_dir: Path | None = None, runs: Iterable[Mapping] | None = None
) -> set[str] | None:
    """The row keys of the carried successor-CIK inventory (``carried_successors``) — what the next pass
    diffs against so a row pages ONCE, across a skipped-thesis catch-up too. ``None`` (distinct from an empty
    set) when no pass has scanned yet: the first pass after T7 deploys pages its whole inventory ONCE.
    Fail-open per artifact. Pure file read. ``runs`` is the pass's shared ``cron_run_log.RunLogs`` view;
    ``None`` reads the history fresh."""
    from pipeline.cron_run_log import list_run_logs  # lazy: cron_run_log imports this module

    inv = carried_successors(list_run_logs(base_dir=base_dir) if runs is None else runs)
    return None if inv is None else inv.keys()


def new_labels_of(doc: Mapping) -> tuple[str, ...]:
    """The NEW-row labels one artifact recorded (what that pass paged) — the Admin history re-derives the
    run's page from these. ``()`` for an artifact without the block; a malformed entry is skipped.
    """
    block = doc.get("successor_cik")
    if not isinstance(block, Mapping):
        return ()
    return tuple(
        str(r["label"]) for r in block.get("new") or [] if isinstance(r, Mapping) and r.get("label")
    )


def report_lines(scan: SuccessorScan) -> list[str]:
    """The cron's printed block (``pipeline.daily._report``): NEW rows LOUD (one line each, with the old
    CIK's deregistration), KNOWN ones ONE quiet lowercase line, a failed scan LOUD, nothing at all on a
    clean or un-scanned (``--no-live``) night — loudness marks the exception."""
    if scan.error:
        return [f"SUCCESSOR-CIK DETECTOR FAILED — {scan.error} (tonight's CIKs were not checked)"]
    if not scan.evaluated or not (scan.rows or scan.links):
        return []
    lines: list[str] = []
    lines += _link_lines(scan)
    if not scan.rows:
        return lines
    if scan.new:
        lines.append(
            "SUCCESSOR CIK — NEW: the company now files under another CIK, so the filing legs read the "
            "dead one (Form 4 / 8-K / 13D/G missed); Adopt on the Admin page:"
        )
        for r in scan.new:
            d = r.deregistrations[0] if r.deregistrations else None
            dereg = f"; CIK {r.stored_cik} filed {d.form} {d.filed.isoformat()}" if d else ""
            lines.append(f"  {r.label}{dereg}")
    if scan.known:
        fresh = {r.key for r in scan.new}
        known = [r for r in scan.rows if r.key not in fresh]
        lines.append(
            f"{scan.known} known successor-CIK name(s) awaiting the operator's Adopt (Admin page): "
            f"{', '.join(r.ticker or str(r.security_id) for r in known)}"
        )
    return lines


def _link_lines(scan: SuccessorScan) -> list[str]:
    """S31 — the predecessor-link part of the printed block: NEW rows LOUD, known ones ONE quiet line."""
    lines: list[str] = []
    if scan.new_links:
        lines.append(
            "PREDECESSOR CIK — NEW: a successor issuer whose earlier filings sit under its predecessor's CIK "
            "(its history reads from the succession date); link on the Admin page:"
        )
        lines += [f"  {r.label}" for r in scan.new_links]
    if scan.known_links:
        fresh = {r.key for r in scan.new_links}
        known = [r for r in scan.owed_links if r.key not in fresh]
        lines.append(
            f"{scan.known_links} known successor issuer(s) awaiting the steward's predecessor link (Admin "
            f"page): {', '.join(r.ticker or str(r.security_id) for r in known)}"
        )
    quiet = scan.quiet_links
    if quiet:
        n_stale = sum(1 for r in quiet if r.quiet_reason == "stale_report")
        n_own = sum(1 for r in quiet if r.quiet_reason == "own_history")
        n_ack = len(quiet) - n_stale - n_own
        why = [
            f"{n_stale} report older than the relevance window" if n_stale else "",
            f"{n_own} history already on the company's own SEC number" if n_own else "",
            f"{n_ack} marked no link needed" if n_ack else "",
        ]
        lines.append(
            f"{len(quiet)} successor issuer(s) need no predecessor link now ({'; '.join(w for w in why if w)}): "
            "quiet on the Admin page"
        )
    return lines

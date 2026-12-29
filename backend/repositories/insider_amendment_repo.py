"""The Form 4/A amendment log: the Admin panel's reads, the operator's decisions and the system's
writes.

Reads ``insider_amendment``, ``insider_amendment_link`` and ``insider_amendment_decision`` and
appends decisions; every decision has a visible inverse (WB#1: ``revoke``, ``undo_pick``). The
system writes (``sweep``, ``relink``, ``rederive``) never touch an amendment the operator decided.
Every write locks the amendment's link rows ``FOR UPDATE`` first, so two writes on one amendment
serialize. A verdict the disposition (``domain.insider_amendments``) does not admit is refused. The
caller owns the transaction."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Json

from db.change_stamp import mark_changed
from db.insider_resolution import load_inputs, load_own_ciks
from domain.insider_amendment_cards import (
    CardAction,
    TradeGroup,
    card_actions,
    changes_no_call,
    filed_date,
    owner_role,
    signal_usd,
    trade_groups,
)
from domain.insider_amendments import (
    ACTION_ADD,
    ACTION_APPLY,
    ACTION_KEEP,
    ACTION_LINK,
    AMBIGUOUS,
    AUTO_DISPOSITIONS,
    BASIS_HELD,
    BASIS_REDERIVE,
    BASIS_RELINK,
    BASIS_SOLE_MATCH,
    INERT_DISPOSITIONS,
    METHOD_ORIG_DATE_OWNER,
    REVIEW_AUTO,
    REVIEW_DECIDED,
    REVIEW_HISTORICAL,
    REVIEW_INERT,
    REVIEW_OWED,
    REVIEW_QUEUED,
    ROUTED_DISPOSITIONS,
    ROUTED_NO_PROVISIONAL,
    STATUS_APPLIED,
    VERDICTS,
    AmendmentFacts,
    Effective,
    LinkResult,
    ReviewLine,
    RowMatch,
    SystemPick,
    SystemResolution,
    VoidReading,
    before_after,
    changed_signal_rows,
    effect_of,
    effective_states,
    filer_text,
    in_window_codes,
    is_held_row,
    is_legacy_whole,
    is_system_basis,
    latest_by_accession,
    link_amendment,
    link_identity,
    link_to_candidate,
    match_for,
    norm_cik,
    rederive_scope,
    relink_rule,
    review_bucket,
    review_line,
    sole_match_coverage,
    standing_decisions,
    sweep_resolution,
    system_pick,
    system_resolution,
    unsettled_supersedes,
    void_for,
)
from ingest.edgar.form4a import (
    stored_rows_by_accession,
    system_decision_values,
    write_link,
    write_pick,
)
from repositories import editions_repo


class AmendmentConflict(Exception):
    """A decision the current state does not allow (nothing to ratify, a decision already stands, the
    candidate is not one the cascade found). The API maps it to **409**; the message is operator-facing.
    """


@dataclass
class AmendmentItem:
    """One amendment as the Admin panel shows it: the filing as filed, its link, its effective state, the
    standing decisions (each undoable), and the ORIGINAL rows it touches beside its own."""

    security_id: UUID
    ticker: str | None
    accession: str
    issuer_cik: str | None
    filed: date | None
    accepted: datetime | None
    recorded_at: datetime
    owners: list[dict[str, Any]]
    date_of_original_submission: date | None
    remarks: str | None
    footnotes: list[dict[str, Any]]
    rows: list[dict[str, Any]]
    derivative_count: int
    effective: Effective
    why: str
    link_recorded_at: datetime
    decisions: list[dict[str, Any]] = field(default_factory=list)  # every decision, oldest first
    # accession -> its stored rows
    originals: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # does its effect change a row a call signal reads; was it applied by the SYSTEM (``review == auto``);
    # which signal codes' changed rows sit inside the live read horizon at the read's asof (the urgency); does
    # either side carry a code-P buy
    signal_effect: bool = True
    auto_resolved: bool = False
    in_window: tuple[str, ...] = ()
    touches_buy: bool = False
    # the basis of the standing verdict (``system:*`` = the system applied it, ``operator:*`` =
    # yours); does a changed signal row sit inside the review horizon at the read's asof; where it
    # sits in the operator's review (``domain.insider_amendments.review_bucket``)
    verdict_basis: str | None = None
    in_review: bool = False
    review: str = REVIEW_OWED
    # a MATCHED disposition's row match against the FULL stored originals (``match_rows``): which
    # original rows it accounts for, which STAND, and whether it is unresolved (owed); ``None`` for
    # any other disposition
    match: RowMatch | None = None
    # the original rows (``row_key``) this amendment does not replace — they STAND beside it: when applied, the
    # originals its stored match did not account for (none for a whole-original replacement); else its match's
    kept_rows: tuple[str, ...] = ()
    # a void's reading (``void_reading``), and what the SYSTEM records for it (the sweep's input;
    # ``None`` = nothing: the operator's, or inert)
    void: VoidReading | None = None
    resolution: SystemResolution | None = None
    # the SYSTEM's pick: ``system_link`` = the standing link decision is the system's
    # (``system:sole-match``); ``pick`` = that pick's evidence, or, for an ambiguous amendment
    # nothing was ever decided on, the pick the next sweep records (``pick_standing`` False);
    # ``coverage`` = per candidate, how many of the 4/A's rows it matches by shares + price (same
    # owner)
    system_link: bool = False
    pick: SystemPick | None = None
    pick_standing: bool = False
    coverage: dict[str, int] = field(default_factory=dict)
    # the plain-English card: who filed it, in what role; what each Table I group says; each
    # original's filing date (``None`` = not on file); each button's effect on the read; the dollar
    # total of the 4/A's buys / sells; and whether ANY answer on the card can change a call
    owner_name: str | None = None
    owner_role: str | None = None
    trades: list[TradeGroup] = field(default_factory=list)
    original_trades: dict[str, list[TradeGroup]] = field(default_factory=dict)
    original_filed: dict[str, date | None] = field(default_factory=dict)
    # the submissions index the filing dates come from could not be read, so a ``None`` date is unknown
    filing_dates_unread: bool = False
    actions: list[CardAction] = field(default_factory=list)
    usd_total: float | None = None
    changes_no_call: bool = True
    # the earlier amendments with a trade that still counts although this one says it replaces an
    # earlier amendment (``domain.insider_amendments.unsettled_supersedes``)
    earlier_still_counting: tuple[str, ...] = ()

    @property
    def unresolved(self) -> bool:
        return self.match is not None and self.match.unresolved

    @property
    def held(self) -> bool:
        """The system kept the original of a retraction it cannot place (``system:held``) — owed."""
        return self.verdict_basis == BASIS_HELD

    @property
    def reading(self) -> str | None:
        """How the filer's words settled it: a row match's reading, or a void's kind."""
        if self.match is not None:
            return self.match.reading
        return self.void.kind if self.void is not None else None

    @property
    def passage(self) -> str | None:
        """The filer's words that settled it (the located passage shown on Admin)."""
        if self.match is not None:
            return self.match.passage
        return self.void.passage if self.void is not None else None

    @property
    def needs_operator(self) -> bool:
        """Owed an operator decision (``review == REVIEW_OWED``, from
        ``domain.insider_amendments.review_bucket``)."""
        return self.review == REVIEW_OWED

    @property
    def system_basis(self) -> str | None:
        """The standing verdict's basis when the system applied it, else ``None``."""
        return self.verdict_basis if is_system_basis(self.verdict_basis) else None


def _lock(conn: psycopg.Connection, security_id: UUID, accession: str) -> list[dict[str, Any]]:
    """Lock every link version of one amendment for the caller's transaction; ``LookupError`` if none."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM insider_amendment_link WHERE security_id = %s AND amendment_accession = %s "
            "ORDER BY recorded_at, id FOR UPDATE",
            (security_id, accession),
        )
        rows = cur.fetchall()
    if not rows:
        raise LookupError(f"no Form 4/A {accession} linked for security {security_id}")
    return rows


def _decisions(conn: psycopg.Connection, security_id: UUID, accession: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT * FROM insider_amendment_decision WHERE security_id = %s AND amendment_accession = %s "
            "ORDER BY recorded_at, id",
            (security_id, accession),
        )
        return cur.fetchall()


def _state(
    links: list[dict[str, Any]], decisions: list[dict[str, Any]], accession: str
) -> tuple[Effective, dict[str, Any] | None, dict[str, Any] | None]:
    link = latest_by_accession(links, "amendment_accession")[accession]
    link_d, verdict = standing_decisions(decisions).get(accession, (None, None))
    return effect_of(link, link_d, verdict), link_d, verdict


def _amendment_rows(
    conn: psycopg.Connection, security_id: UUID, accession: str
) -> list[dict[str, Any]]:
    """The 4/A's Table I rows as filed (its newest stored version)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT rows FROM insider_amendment WHERE security_id = %s AND accession = %s "
            "ORDER BY recorded_at DESC, id DESC LIMIT 1",
            (security_id, accession),
        )
        row = cur.fetchone()
    return list((row or {}).get("rows") or [])


def _insert(conn: psycopg.Connection, values: dict[str, Any]) -> dict[str, Any]:
    cols = list(values)
    with conn.cursor() as cur:
        cur.execute(
            f"INSERT INTO insider_amendment_decision ({', '.join(cols)}) "  # noqa: S608 — fixed columns
            f"VALUES ({', '.join('%s' for _ in cols)}) RETURNING *",
            [Json(v) if isinstance(v, dict) else v for v in values.values()],
        )
        row = cur.fetchone()
    # a decision changes which insider rows count for the company: move its change stamp (dashboards)
    mark_changed(conn, [values.get("security_id")])
    return row


def decide(
    conn: psycopg.Connection,
    security_id: UUID,
    accession: str,
    action: str,
    *,
    reason: str,
    basis: str,
) -> dict[str, Any]:
    """Append the operator's verdict on one amendment: ``apply`` replaces the whole original
    (``replaced_rows`` NULL), ``keep`` changes nothing, ``add`` keeps every original row and adds
    the amendment's (stored as an ``apply`` with ``replaced_rows = []``). It may stand over a SYSTEM
    verdict, never over another operator verdict (``AmendmentConflict``). ``LookupError`` for an
    unknown amendment."""
    if action not in (ACTION_APPLY, ACTION_KEEP, ACTION_ADD):
        raise ValueError(f"action must be one of apply / keep / add, got {action!r}")
    if not reason.strip() or not basis.strip():
        raise ValueError("a decision needs a reason and a basis")
    links = _lock(conn, security_id, accession)
    eff, link_d, verdict = _state(links, _decisions(conn, security_id, accession), accession)
    over_system = verdict is not None and is_system_basis(verdict.get("basis"))
    if verdict is not None and not over_system:
        raise AmendmentConflict(
            f"{accession}: your '{verdict['action']}' decision already stands — undo it first"
        )
    disp = eff.disposition
    if disp == AMBIGUOUS and link_d is None:
        raise AmendmentConflict(
            f"{accession} is ambiguous — link it to one of its candidates before ratifying"
        )
    if disp in INERT_DISPOSITIONS:
        raise AmendmentConflict(f"{accession} is {disp} — there is nothing to ratify")
    if disp in AUTO_DISPOSITIONS and action != ACTION_KEEP:
        raise AmendmentConflict(f"{accession} is an auto-applied correction — it already applies")
    if action == ACTION_ADD and disp not in ROUTED_NO_PROVISIONAL:
        raise AmendmentConflict(f"{accession} is a {disp} — it has no rows to add")
    if disp not in ROUTED_DISPOSITIONS and disp not in AUTO_DISPOSITIONS:
        raise AmendmentConflict(f"{accession}: unknown disposition {disp!r}")
    sec = links[-1]
    return _insert(
        conn,
        {
            "tenant_id": sec["tenant_id"],
            "security_id": security_id,
            "amendment_accession": accession,
            "action": ACTION_APPLY if action == ACTION_ADD else action,
            "reason": reason.strip(),
            "basis": basis,
            "replaced_rows": [] if action == ACTION_ADD else None,
            "detail": {
                "disposition": disp,
                "status_before": eff.status,
                "verdict": action,
                # the system decision this verdict stands over (its Undo restores it)
                **({"over_system_decision": str(verdict["id"])} if over_system else {}),
            },
        },
    )


def link_candidate(
    conn: psycopg.Connection,
    security_id: UUID,
    accession: str,
    target: str,
    *,
    reason: str,
    basis: str,
    signal_codes: Collection[str] | None = None,
) -> dict[str, Any]:
    """Link an AMBIGUOUS amendment to the candidate original ``target``: the disposition against the target's
    full stored rows is computed now (with the signal codes — a role change on a signal row is a
    ``field_change``, never clerical) and stored on the decision. ``AmendmentConflict`` unless the amendment
    is ambiguous, unlinked by the operator, and ``target`` is one of its candidates."""
    codes = frozenset(signal_codes) if signal_codes is not None else frozenset(default_horizons())
    if not reason.strip() or not basis.strip():
        raise ValueError("a link needs a reason and a basis")
    links = _lock(conn, security_id, accession)
    link = latest_by_accession(links, "amendment_accession")[accession]
    _, link_d, _ = _state(links, _decisions(conn, security_id, accession), accession)
    if link["disposition"] != AMBIGUOUS:
        raise AmendmentConflict(
            f"{accession} is not ambiguous ({link['disposition']}) — nothing to link"
        )
    if link_d is not None:
        raise AmendmentConflict(
            f"{accession} is already linked to {link_d['target_accession']} — undo that link first"
        )
    if target not in (link["candidate_accessions"] or []):
        raise AmendmentConflict(f"{target} is not a candidate original of {accession}")
    amend_rows = _amendment_rows(conn, security_id, accession)
    held = stored_rows_by_accession(conn, security_id, tenant_id=link["tenant_id"])
    disposition, originals = link_to_candidate(amend_rows, target, held.get(target, []), codes)
    return _insert(
        conn,
        {
            "tenant_id": link["tenant_id"],
            "security_id": security_id,
            "amendment_accession": accession,
            "action": ACTION_LINK,
            "target_accession": target,
            "disposition": disposition,
            "original_accessions": list(originals),
            "reason": reason.strip(),
            "basis": basis,
            "detail": {"candidates": list(link["candidate_accessions"] or [])},
        },
    )


def revoke(
    conn: psycopg.Connection, decision_id: UUID, *, reason: str, basis: str
) -> dict[str, Any]:
    """Undo one STANDING decision by appending a ``revoke`` row naming it. ``LookupError`` when no standing
    decision has that id; ``AmendmentConflict`` when it is a link a verdict still stands under."""
    if not reason.strip() or not basis.strip():
        raise ValueError("a revoke needs a reason and a basis")
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM insider_amendment_decision WHERE id = %s", (decision_id,))
        target = cur.fetchone()
    if target is None or target["action"] == "revoke":
        raise LookupError(f"no decision with id {decision_id}")
    links = _lock(conn, target["security_id"], target["amendment_accession"])
    decisions = _decisions(conn, target["security_id"], target["amendment_accession"])
    if any(d["revokes"] == decision_id for d in decisions):
        raise LookupError(f"decision {decision_id} was already undone")
    _, link_d, verdict = _state(links, decisions, target["amendment_accession"])
    if target["action"] == ACTION_LINK and verdict is not None:
        raise AmendmentConflict(
            f"a '{verdict['action']}' decision stands under this link — undo that one first"
        )
    if target["action"] in VERDICTS and (verdict is None or verdict["id"] != decision_id):
        raise LookupError(f"decision {decision_id} is not the standing verdict")
    if target["action"] == ACTION_LINK and (link_d is None or link_d["id"] != decision_id):
        raise LookupError(f"decision {decision_id} is not the standing link")
    return _insert(
        conn,
        {
            "tenant_id": target["tenant_id"],
            "security_id": target["security_id"],
            "amendment_accession": target["amendment_accession"],
            "action": "revoke",
            "revokes": decision_id,
            "reason": reason.strip(),
            "basis": basis,
        },
    )


def undo_pick(
    conn: psycopg.Connection, security_id: UUID, accession: str, *, reason: str, basis: str
) -> dict[str, Any]:
    """Undo the SYSTEM's pick of an ambiguous amendment's original (WB#1): revoke the system's
    standing verdict under it (if any), then its ``link`` decision. Both revokes carry the
    operator's ``basis``, so the sweep never picks it again. ``LookupError`` when no system pick
    stands; ``AmendmentConflict`` when an operator verdict stands over it. Returns the link's
    revoke."""
    if not reason.strip() or not basis.strip():
        raise ValueError("an undo needs a reason and a basis")
    links = _lock(conn, security_id, accession)
    decisions = _decisions(conn, security_id, accession)
    _, link_d, verdict = _state(links, decisions, accession)
    if link_d is None or not is_system_basis(link_d.get("basis")):
        raise LookupError(f"{accession}: no standing system pick to undo")
    if verdict is not None and not is_system_basis(verdict.get("basis")):
        raise AmendmentConflict(
            f"{accession}: your '{verdict['action']}' decision stands over the system's pick — undo it first"
        )
    common = {
        "tenant_id": link_d["tenant_id"],
        "security_id": security_id,
        "amendment_accession": accession,
        "action": "revoke",
        "reason": reason.strip(),
        "basis": basis,
    }
    if verdict is not None:
        _insert(conn, {**common, "revokes": verdict["id"]})
    return _insert(conn, {**common, "revokes": link_d["id"]})


# --- the reads ---------------------------------------------------------------------------------------------


_UNSET: Any = object()

# a card's "who / what" reads these buckets' originals' FILING dates from the submissions index (``filing_dates``):
# the ones that ask the operator something, plus any system pick (its Undo names the filing it picked)
_DATED_REVIEWS = frozenset({REVIEW_OWED, REVIEW_DECIDED, REVIEW_HISTORICAL, REVIEW_QUEUED})

# ``(security_id, member cik) -> {accession: EDGAR filing date}`` — the submissions index a card reads its
# candidates' filing dates from; ``None`` = not available (the card falls back to what the link itself proves);
# one that raises could not be read (the same fallback, and the item says so)
FilingDates = Callable[[UUID, str | None], Mapping[str, date] | None]


def _owner_name(owners: Iterable[Mapping[str, Any]]) -> str | None:
    names = [str(o.get("name") or "").strip() for o in owners or ()]
    names = [n for n in names if n]
    return " and ".join(names) if names else None


def _known_filed(
    link: Mapping[str, Any], filing: Mapping[str, Any], accessions: Iterable[str]
) -> dict[str, date | None]:
    """What the LINK itself proves about its filings' dates: a step-1 link (``orig_date_owner``) matched every
    original / candidate / duplicate on the 4/A's ``dateOfOriginalSubmission`` against the submissions index — so
    that IS each one's filing date. Anything else is unknown here (``None``)."""
    dos = filed_date(filing.get("date_of_original_submission"))
    proven = (
        set(link.get("original_accessions") or [])
        | set(link.get("candidate_accessions") or [])
        | set(link.get("voided_accessions") or [])
    )
    step1 = str(link.get("method")) == METHOD_ORIG_DATE_OWNER and dos is not None
    return {a: (dos if step1 and a in proven else None) for a in accessions}


def items(
    conn: psycopg.Connection,
    *,
    security_ids: Iterable[UUID] | None = None,
    asof: date | None = None,
    horizons: Mapping[str, int | None] | None = None,
    review_days: int | None = _UNSET,
    line: ReviewLine | None = None,
    filing_dates: FilingDates | None = None,
    cards: bool = True,
) -> list[AmendmentItem]:
    """Every linked amendment (optionally of these securities) with its effective state and review
    bucket. Owed items in a live read window sort first, then by ticker and newest acceptance.
    ``horizons`` defaults to ``default_horizons``; without ``asof`` nothing is in-window. The review
    line is ``line``, else a flat ``review_days`` horizon when passed (``None`` = unbounded), else
    ``review_line_in_force``. ``cards=False`` skips the card fields."""
    if horizons is None:
        horizons = default_horizons()
    codes = frozenset(horizons)
    if asof is None:
        from domain.market_time import market_today  # lazy: the review line needs SOME asof

        review_asof = market_today()
    else:
        review_asof = asof
    if line is None:
        if review_days is _UNSET:
            line = review_line_in_force(conn, asof=review_asof, horizons=horizons)
        else:
            line = ReviewLine.flat(review_asof, review_days)
    sid_filter = list(security_ids) if security_ids is not None else None
    where = "" if sid_filter is None else " WHERE x.security_id = ANY(%(ids)s)"
    p: dict[str, Any] = {"ids": sid_filter}
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM insider_amendment_link x" + where, p)  # noqa: S608
        links = cur.fetchall()
        cur.execute("SELECT * FROM insider_amendment_decision x" + where, p)  # noqa: S608
        decisions = cur.fetchall()
        cur.execute(
            "SELECT DISTINCT ON (x.security_id, x.accession) x.*, sm.ticker, sm.cik AS member_cik "
            "FROM insider_amendment x JOIN security_master sm ON sm.id = x.security_id"
            + where
            + " ORDER BY x.security_id, x.accession, x.recorded_at DESC, x.id DESC",  # noqa: S608
            p,
        )
        filings = {(r["security_id"], r["accession"]): r for r in cur.fetchall()}
    by_sid_links: dict[UUID, list[dict[str, Any]]] = {}
    for r in links:
        by_sid_links.setdefault(r["security_id"], []).append(r)
    by_sid_dec: dict[UUID, list[dict[str, Any]]] = {}
    for d in decisions:
        by_sid_dec.setdefault(d["security_id"], []).append(d)
    own_ciks: dict[UUID, list[str]] = {}
    if cards and by_sid_links:
        owners = {r["tenant_id"] for r in links}
        for lineage_sid, cik in load_own_ciks(conn, list(by_sid_links), tenant_id=list(owners)):
            own_ciks.setdefault(lineage_sid, []).append(cik)
    out: list[AmendmentItem] = []
    held_cache: dict[UUID, dict[str, list[dict[str, Any]]]] = {}
    index_cache: dict[UUID, Mapping[str, date] | None] = {}
    index_unread: set[UUID] = set()

    def index_of(sid: UUID, cik: str | None) -> Mapping[str, date] | None:
        if filing_dates is None:
            return None
        if sid not in index_cache:
            try:
                index_cache[sid] = filing_dates(sid, cik)
            except Exception:  # noqa: BLE001 — a card date is display, never worth the panel
                index_unread.add(sid)
                index_cache[sid] = None
        return index_cache[sid]

    for sid, sid_links in by_sid_links.items():
        latest = latest_by_accession(sid_links, "amendment_accession")
        standing = standing_decisions(by_sid_dec.get(sid, []))
        unsettled = (
            unsettled_supersedes(
                effective_states(sid_links, by_sid_dec.get(sid, [])),
                {acc: filings[sid, acc] for acc in latest if (sid, acc) in filings},
                own_ciks.get(sid, ()),
            )
            if cards
            else {}
        )
        for acc, link in latest.items():
            f = filings.get((sid, acc))
            if f is None:
                continue  # quiet: cannot happen: the filing record and its link are written in one transaction
            link_d, verdict = standing.get(acc, (None, None))
            eff = effect_of(link, link_d, verdict)
            if sid not in held_cache:
                held_cache[sid] = stored_rows_by_accession(conn, sid, tenant_id=link["tenant_id"])
            held = held_cache[sid]
            wanted = (
                set(eff.candidate_accessions)
                | set(eff.original_accessions)
                | set(eff.voided_accessions)
            )
            amend_rows = list(f.get("rows") or [])
            # the row match against the FULL stored originals; what an APPLIED one replaces is what
            # its decision stored (whole originals for a legacy decision), else what the match
            # accounts for
            text = filer_text(f.get("remarks"), f.get("footnotes"))
            match = match_for(
                eff.disposition, eff.original_accessions, held, amend_rows, codes, text
            )
            void = void_for(eff.disposition, eff.original_accessions, held, codes, text)
            replaced: tuple[str, ...] | None
            kept: tuple[str, ...] = ()
            if match is None:
                replaced = None
            elif eff.status == STATUS_APPLIED:
                replaced = None if eff.suppress else eff.suppress_rows
                if replaced is not None:
                    gone = set(replaced)
                    kept = tuple(k for k in sorted((*match.replaced, *match.kept)) if k not in gone)
            else:
                replaced = None if match.unresolved else match.replaced
                kept = match.kept
            before, after = before_after(
                eff.disposition,
                original_accessions=eff.original_accessions,
                voided_accessions=eff.voided_accessions,
                candidate_accessions=eff.candidate_accessions,
                stored=held,
                amend_rows=amend_rows,
                replaced=replaced,
            )
            changed = changed_signal_rows(eff.disposition, before, after, codes)
            own = [d for d in by_sid_dec.get(sid, []) if d["amendment_accession"] == acc]
            unresolved = match is not None and match.unresolved
            in_review = line.inside(match.conflicts if unresolved else changed)
            system_link = link_d is not None and is_system_basis(link_d.get("basis"))
            review = review_bucket(
                eff,
                verdict_basis=verdict.get("basis") if verdict is not None else None,
                # "the operator took it back" — an OPERATOR decision ever recorded; the system's own revoke
                # of a decision it re-linked away from (``system:relink``) is not the operator's Undo
                ever_decided=any(not is_system_basis(d.get("basis")) for d in own),
                in_review=in_review,
                unresolved=unresolved,
                system_link=system_link,
            )
            resolution = system_resolution(
                eff.disposition, signal_effect=bool(changed), match=match, void=void
            )
            # rule 2b — the standing system pick, or the one the next sweep records (nothing ever decided)
            pick: SystemPick | None = None
            pick_standing = False
            coverage: dict[str, int] = {}
            ambiguous_open = eff.disposition == AMBIGUOUS and link_d is None
            if ambiguous_open or system_link:
                cands = list(link.get("candidate_accessions") or [])
                coverage = {c: sole_match_coverage(amend_rows, held.get(c, ())) for c in cands}
            if system_link and link_d is not None:
                pick_standing = True
                pick = system_pick(
                    amend_rows, list(link.get("candidate_accessions") or []), held, codes, text
                )
            elif ambiguous_open and not own:
                pick = system_pick(amend_rows, eff.candidate_accessions, held, codes, text)
            # the card: who, what, each button's effect, and whether ANY answer can change a call
            originals = {a: held.get(a, []) for a in sorted(wanted)}
            actions = (
                []
                if review == REVIEW_INERT or not cards
                else card_actions(
                    amendment=f,
                    link=link,
                    decisions=own,
                    stored=originals,
                    eff=eff,
                    signal_codes=codes,
                )
            )
            ambiguous_rows = changed if ambiguous_open else []
            filed = _known_filed(link, f, wanted)
            dates_unread = False
            if cards and (review in _DATED_REVIEWS or system_link or ambiguous_open):
                idx = index_of(sid, f.get("member_cik"))
                if idx:
                    filed = {a: (idx.get(a) or filed.get(a)) for a in wanted}
                dates_unread = sid in index_unread
            first_original = [r for a in sorted(wanted) for r in held.get(a, [])]
            out.append(
                AmendmentItem(
                    security_id=sid,
                    ticker=f.get("ticker"),
                    accession=acc,
                    issuer_cik=f.get("issuer_cik"),
                    filed=f.get("filed"),
                    accepted=f.get("accepted"),
                    recorded_at=f["recorded_at"],
                    owners=list(f.get("owners") or []),
                    date_of_original_submission=f.get("date_of_original_submission"),
                    remarks=f.get("remarks"),
                    footnotes=list(f.get("footnotes") or []),
                    rows=list(f.get("rows") or []),
                    derivative_count=int(f.get("derivative_count") or 0),
                    effective=eff,
                    why=str((link.get("detail") or {}).get("why") or ""),
                    link_recorded_at=link["recorded_at"],
                    decisions=sorted(own, key=lambda d: (d["recorded_at"], str(d["id"]))),
                    originals=originals,
                    signal_effect=bool(changed),
                    auto_resolved=review == REVIEW_AUTO,
                    in_window=(
                        in_window_codes(changed, asof, horizons) if asof is not None else ()
                    ),
                    touches_buy=any(r.get("txn_code") == "P" for r in (*before, *after)),
                    verdict_basis=(
                        str(verdict["basis"])
                        if verdict is not None and eff.verdict is not None
                        else None
                    ),
                    in_review=in_review,
                    review=review,
                    match=match,
                    kept_rows=kept,
                    void=void,
                    resolution=resolution,
                    system_link=system_link,
                    pick=pick,
                    pick_standing=pick_standing,
                    coverage=coverage,
                    owner_name=_owner_name(f.get("owners") or []),
                    owner_role=owner_role(amend_rows, f.get("remarks"), first_original),
                    trades=trade_groups(amend_rows),
                    original_trades={a: trade_groups(rs) for a, rs in originals.items()},
                    original_filed=filed,
                    filing_dates_unread=dates_unread,
                    actions=actions,
                    usd_total=signal_usd(amend_rows, codes),
                    # the buttons' effects leave out an earlier amendment's trades, so no promise here
                    changes_no_call=acc not in unsettled
                    and changes_no_call(actions, line, eff=eff, ambiguous_rows=ambiguous_rows),
                    earlier_still_counting=unsettled.get(acc, ()),
                )
            )
    out.sort(
        key=lambda i: (
            not (i.needs_operator and i.in_window),
            i.ticker or "",
            -(i.accepted.timestamp() if i.accepted else i.recorded_at.timestamp()),
            i.accession,
        )
    )
    return out


def default_horizons() -> dict[str, int | None]:
    """``{code: days}`` a CALL signal reads from ``fact_insider_txn`` — the registered detectors' own
    declarations under the config the cron runs (lazy: the detector registry sits above the repository).
    """
    from domain.config import DEFAULT_CONFIG
    from signals.horizons import insider_signal_codes

    return insider_signal_codes(DEFAULT_CONFIG)


def pinned_review_days() -> int | None:
    """The dial ``insider_amendment_review_horizon_days`` when SET — it pins a FLAT review horizon (every code
    ``asof - days``; a negative value reads as 0) — else ``None``: the line is DERIVED (``review_line_in_force``).
    """
    from domain.settings import get_settings

    pinned = get_settings().insider_amendment_review_horizon_days
    return None if pinned is None else max(0, int(pinned))


def earliest_edition_night(
    conn: psycopg.Connection, *, tenant_id: UUID | None = None
) -> date | None:
    """The earliest night any current Scoreboard edition re-ran (``edition.first_night``, the minimum over the
    unretired editions of ``tenant_id``'s workspace, or of every workspace when none is named) — the oldest night an
    edition PAGE reads; ``None`` when no edition is published. A read, never cached: a new edition with an
    earlier first night moves the line with it."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT min(e.first_night) AS n FROM edition e "
            "WHERE (%(t)s::uuid IS NULL OR e.tenant_id = %(t)s) AND e.generation = "
            + editions_repo.CURRENT_GENERATION_SQL,
            {"t": tenant_id},
        )
        row = cur.fetchone()
    return (row or {}).get("n")


def review_line_in_force(
    conn: psycopg.Connection,
    *,
    asof: date,
    horizons: Mapping[str, int | None] | None = None,
    tenant_id: UUID | None = None,
) -> ReviewLine:
    """The review line at ``asof``: the pinned dial's flat horizon when set
    (``pinned_review_days``), else derived per signal code from the earliest edition night and its
    read window (``domain.insider_amendments.review_line``). Read-only."""
    pinned = pinned_review_days()
    return review_line(
        asof,
        horizons if horizons is not None else default_horizons(),
        first_edition_night=(
            None if pinned is not None else earliest_edition_night(conn, tenant_id=tenant_id)
        ),
        pinned_days=pinned,
    )


def pending_keys(
    conn: psycopg.Connection,
    *,
    security_ids: Iterable[UUID],
    asof: date | None = None,
    horizons: Mapping[str, int | None] | None = None,
    review_days: int | None = _UNSET,
) -> dict[str, AmendmentItem]:
    """``"<security_id>:<accession>" -> item`` for every amendment owed an operator decision among
    these securities (``AmendmentItem.needs_operator``), in ``items`` order: the nightly scan's
    inventory."""
    return {
        f"{i.security_id}:{i.accession}": i
        for i in items(
            conn,
            security_ids=security_ids,
            asof=asof,
            horizons=horizons,
            review_days=review_days,
            cards=False,
        )
        if i.needs_operator
    }


# --- the SYSTEM's sweep ------------------------------------------------------------


@dataclass(frozen=True)
class SweepResult:
    """One sweep's outcome: the decisions it appended, by basis and by disposition (``applied`` = keys
    ``"<security_id>:<accession>"``), and how many it considered. ``picked`` (rule 2b) = the ambiguous amendments
    whose original the system picked — their resolution against the pick is counted in ``applied`` /
    ``by_basis`` too."""

    considered: int = 0
    applied: tuple[str, ...] = ()
    by_basis: dict[str, int] = field(default_factory=dict)
    by_disposition: dict[str, int] = field(default_factory=dict)
    picked: tuple[str, ...] = ()


def sweep_plan(found: Iterable[AmendmentItem]) -> list[tuple[AmendmentItem, SystemResolution]]:
    """Pure over ``items`` output: ``(item, resolution)`` for every amendment the system resolves
    now (``domain.insider_amendments.sweep_resolution``, given whether anything was ever decided on
    it)."""
    out: list[tuple[AmendmentItem, SystemResolution]] = []
    for it in found:
        res = sweep_resolution(
            it.effective, ever_decided=bool(it.decisions), resolution=it.resolution
        )
        if res is not None:
            out.append((it, res))
    return out


def pick_plan(found: Iterable[AmendmentItem]) -> list[tuple[AmendmentItem, SystemPick]]:
    """PURE over ``items`` output — rule 2b: ``(item, pick)`` for every AMBIGUOUS amendment with NO decision ever
    recorded on it whose candidates one alone covers (``domain.insider_amendments.system_pick``). Anything the
    operator (or the system) ever decided — an operator link, an Undo of a pick — is left exactly as it is.
    """
    out: list[tuple[AmendmentItem, SystemPick]] = []
    for it in found:
        eff = it.effective
        if (
            eff.disposition == AMBIGUOUS
            and eff.link_decision_id is None
            and not it.decisions
            and it.pick is not None
            and not it.pick_standing
        ):
            out.append((it, it.pick))
    return out


def sweep(
    conn: psycopg.Connection,
    *,
    security_ids: Iterable[UUID] | None = None,
    signal_codes: Collection[str] | None = None,
) -> SweepResult:
    """Append the system's decisions for every amendment with no decision row: one ``apply`` or
    ``keep`` per ``sweep_plan`` item and the system's pick (``ingest.edgar.form4a.write_pick``) per
    ``pick_plan`` item. Each is re-checked under the amendment's ``FOR UPDATE`` lock, so a re-run or
    a racing click never doubles it. Every security when ``security_ids`` is None. The caller owns
    the transaction."""
    codes = frozenset(signal_codes) if signal_codes is not None else frozenset(default_horizons())
    # the plan is time-free (no asof, an unbounded review horizon): WHETHER the system applies an amendment
    # depends on its disposition and decisions only, never on a date window
    found = items(
        conn,
        security_ids=security_ids,
        horizons={c: None for c in codes},
        review_days=None,
        cards=False,
    )
    applied: list[str] = []
    picked: list[str] = []
    by_basis: dict[str, int] = {}
    by_disp: dict[str, int] = {}
    for it, res in sweep_plan(found):
        links = _lock(conn, it.security_id, it.accession)
        decisions = _decisions(conn, it.security_id, it.accession)
        eff, _, _ = _state(links, decisions, it.accession)
        if decisions or eff.disposition != it.effective.disposition:
            continue  # quiet: decided or re-linked since the read: the newer state wins
        v = system_decision_values(
            tenant_id=links[-1]["tenant_id"],
            security_id=it.security_id,
            accession=it.accession,
            basis=res.basis,
            disposition=eff.disposition,
            signal_codes=codes,
            via="sweep",
            replaced_rows=res.replaced_rows,
            action=res.action,
        )
        _insert(conn, v)
        applied.append(f"{it.security_id}:{it.accession}")
        by_basis[res.basis] = by_basis.get(res.basis, 0) + 1
        by_disp[eff.disposition] = by_disp.get(eff.disposition, 0) + 1
    for it, pick in pick_plan(found):
        links = _lock(conn, it.security_id, it.accession)
        decisions = _decisions(conn, it.security_id, it.accession)
        latest = latest_by_accession(links, "amendment_accession")[it.accession]
        if decisions or str(latest["disposition"]) != AMBIGUOUS:
            continue  # quiet: decided or re-linked since the read: the newer state wins
        with conn.cursor() as cur:
            write_pick(
                cur,
                tenant_id=latest["tenant_id"],
                security_id=it.security_id,
                accession=it.accession,
                pick=pick,
                candidates=list(latest.get("candidate_accessions") or []),
                signal_codes=codes,
                via="sweep",
            )
        key = f"{it.security_id}:{it.accession}"
        picked.append(key)
        by_basis[BASIS_SOLE_MATCH] = by_basis.get(BASIS_SOLE_MATCH, 0) + 1
        if pick.resolution is not None:
            applied.append(key)
            basis = pick.resolution.basis
            by_basis[basis] = by_basis.get(basis, 0) + 1
            by_disp[pick.disposition] = by_disp.get(pick.disposition, 0) + 1
    return SweepResult(
        considered=len(found),
        applied=tuple(applied),
        by_basis=by_basis,
        by_disposition=by_disp,
        picked=tuple(picked),
    )


# --- the RE-LINK ------------------------------------------------------------


# one security's submissions index as the linker reads it: ``({accession: filed}, {accession: accepted})``
FilingIndex = tuple[Mapping[str, date], Mapping[str, datetime]]


@dataclass(frozen=True)
class RelinkItem:
    """One stored link the fixed cascade moves (``domain.insider_amendments.relink_rule``): the stored link
    row it supersedes, the fresh ``LinkResult``, the rule, and the standing SYSTEM verdict it takes back
    (computed against the wrong original) — ``None`` when nothing stands. ``revoke_link`` = the standing SYSTEM
    pick (rule 2b's ``link`` decision, chosen among the old link's candidates) it takes back too."""

    security_id: UUID
    ticker: str | None
    accession: str
    rule: str
    old: Mapping[str, Any]
    new: LinkResult
    revoke: Mapping[str, Any] | None
    rejected: int = 0
    revoke_link: Mapping[str, Any] | None = None


@dataclass
class RelinkPlan:
    """What a re-link pass would do: ``items`` to append; ``operator_held`` the amendments the rule would move
    but the operator decided or linked (never touched — the operator's); ``drift`` the stored links the fresh
    cascade reads differently for ANOTHER reason (reported, never re-linked here); ``no_index`` the securities
    with no filing-date index to judge by (not judged)."""

    considered: int = 0
    items: list[RelinkItem] = field(default_factory=list)
    operator_held: list[RelinkItem] = field(default_factory=list)
    drift: list[tuple[str | None, str, tuple[Any, ...], tuple[Any, ...]]] = field(
        default_factory=list
    )
    no_index: list[tuple[str | None, UUID, int]] = field(default_factory=list)


def facts_from_record(filing: Mapping[str, Any]) -> AmendmentFacts:
    """A STORED 4/A (``insider_amendment``, as filed) as the linker reads it — the same facts the ingest built
    from the XML: every reporting owner, ``dateOfOriginalSubmission``, the filing date and acceptance, the
    kept Table I rows, and the filer's own words."""
    return AmendmentFacts(
        accession=str(filing["accession"]),
        owners=tuple(
            (norm_cik(o.get("cik")), (o.get("name") or None)) for o in (filing.get("owners") or [])
        ),
        date_of_original_submission=filing.get("date_of_original_submission"),
        filed=filing.get("filed"),
        accepted=filing.get("accepted"),
        rows=tuple(filing.get("rows") or []),
        text=filer_text(filing.get("remarks"), filing.get("footnotes")),
    )


def relink_plan(
    conn: psycopg.Connection,
    *,
    index: Callable[[UUID, str | None], FilingIndex | None],
    security_ids: Iterable[UUID] | None = None,
    signal_codes: Collection[str] | None = None,
) -> RelinkPlan:
    """Read-only: re-run the linker cascade over each amendment's latest stored link against the
    security's stored Form 4 rows and its filing-date index (``index`` returns ``None`` when
    unavailable: the security is not judged). A link moves only when ``relink_rule`` says so; an
    amendment with any operator decision goes to ``operator_held``, any other changed link to
    ``drift``."""
    codes = frozenset(signal_codes) if signal_codes is not None else frozenset(default_horizons())
    sid_filter = list(security_ids) if security_ids is not None else None
    where = "" if sid_filter is None else " WHERE x.security_id = ANY(%(ids)s)"
    p: dict[str, Any] = {"ids": sid_filter}
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM insider_amendment_link x" + where, p)  # noqa: S608
        links = cur.fetchall()
        cur.execute("SELECT * FROM insider_amendment_decision x" + where, p)  # noqa: S608
        decisions = cur.fetchall()
        cur.execute(
            "SELECT DISTINCT ON (x.security_id, x.accession) x.*, sm.ticker, sm.cik AS member_cik "
            "FROM insider_amendment x JOIN security_master sm ON sm.id = x.security_id"
            + where
            + " ORDER BY x.security_id, x.accession, x.recorded_at DESC, x.id DESC",  # noqa: S608
            p,
        )
        filings = {(r["security_id"], r["accession"]): r for r in cur.fetchall()}
    by_sid: dict[UUID, list[dict[str, Any]]] = {}
    for r in links:
        by_sid.setdefault(r["security_id"], []).append(r)
    dec_by: dict[tuple[UUID, str], list[dict[str, Any]]] = {}
    for d in decisions:
        dec_by.setdefault((d["security_id"], d["amendment_accession"]), []).append(d)
    plan = RelinkPlan()
    for sid in sorted(by_sid, key=str):
        latest = latest_by_accession(by_sid[sid], "amendment_accession")
        recs = [filings.get((sid, acc)) for acc in latest]
        first = next((f for f in recs if f is not None), None)
        if first is None:
            continue  # quiet: cannot happen: every link is written with its filing record
        idx = index(sid, first.get("member_cik"))
        if idx is None:
            plan.no_index.append((first.get("ticker"), sid, len(latest)))
            continue  # quiet: listed in the plan's no_index just above
        held = stored_rows_by_accession(conn, sid, tenant_id=first["tenant_id"])
        # the stored rows alone — the view every link was computed on before the linker saw held rows; read
        # only for a security with a held Form 4 row (otherwise the two views are the same)
        blind_rows = (
            stored_rows_by_accession(conn, sid, tenant_id=first["tenant_id"], with_holds=False)
            if any(is_held_row(r) for rows in held.values() for r in rows)
            else None
        )
        for acc in sorted(latest):
            f = filings.get((sid, acc))
            if f is None:
                continue  # quiet: cannot happen: every link is written with its filing record
            plan.considered += 1
            link = latest[acc]
            facts = facts_from_record(f)
            fresh = link_amendment(facts, held, idx[0], codes, idx[1])
            blind = (
                link_amendment(facts, blind_rows, idx[0], codes, idx[1])
                if blind_rows is not None
                else None
            )
            own = dec_by.get((sid, acc), [])
            link_d, verdict = standing_decisions(own).get(acc, (None, None))
            rule = relink_rule(link, fresh, blind=blind, standing=(link_d, verdict))
            if rule is None:
                if link_identity(link) != link_identity(fresh):
                    plan.drift.append(
                        (f.get("ticker"), acc, link_identity(link), link_identity(fresh))
                    )
                continue  # quiet: the stored link stands; one that reads differently is listed as drift
            item = RelinkItem(
                security_id=sid,
                ticker=f.get("ticker"),
                accession=acc,
                rule=rule,
                old=link,
                new=fresh,
                revoke=verdict,
                rejected=int((link.get("detail") or {}).get("rejected_rows") or 0),
                revoke_link=link_d,
            )
            if any(not is_system_basis(d.get("basis")) for d in own):
                plan.operator_held.append(item)  # anything the operator did stays the operator's
            else:
                plan.items.append(item)
    return plan


@dataclass(frozen=True)
class RelinkResult:
    """What ``relink`` appended: link versions, the system's revokes of its own stale decisions, and the
    system's decisions against the new originals; ``skipped`` = planned items the state moved under (re-checked
    under the amendment's lock — decided or re-linked since the plan)."""

    links: int = 0
    revokes: int = 0
    decisions: int = 0
    applied: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()


def relink(
    conn: psycopg.Connection,
    plan: RelinkPlan,
    *,
    signal_codes: Collection[str] | None = None,
) -> RelinkResult:
    """Append the planned re-links under each amendment's ``FOR UPDATE`` lock, skipping an item
    whose state moved since the plan: the system's ``revoke`` (``system:relink``) of the standing
    verdict and of the standing pick, then the new link version and its decision (``write_link``).
    Each re-linked company gets a change stamp. The caller owns the transaction."""
    codes = frozenset(signal_codes) if signal_codes is not None else frozenset(default_horizons())
    n_links = n_rev = n_dec = 0
    applied: list[str] = []
    skipped: list[str] = []
    moved: set[UUID] = set()
    for it in plan.items:
        key = f"{it.security_id}:{it.accession}"
        links = _lock(conn, it.security_id, it.accession)
        decisions = _decisions(conn, it.security_id, it.accession)
        latest = latest_by_accession(links, "amendment_accession")[it.accession]
        link_d, verdict = standing_decisions(decisions).get(it.accession, (None, None))
        stale = (
            str(latest["id"]) != str(it.old["id"])
            or any(not is_system_basis(d.get("basis")) for d in decisions)
            or (verdict is None) != (it.revoke is None)
            or (verdict is not None and str(verdict["id"]) != str(it.revoke["id"]))  # type: ignore[index]
            or (link_d is None) != (it.revoke_link is None)
            or (
                link_d is not None
                and str(link_d["id"]) != str(it.revoke_link["id"])  # type: ignore[index]
            )
        )
        if stale:
            skipped.append(key)
            continue
        relink_detail = {
            "rule": it.rule,
            "from_link": str(it.old["id"]),
            "from": {
                "method": it.old["method"],
                "disposition": it.old["disposition"],
                "original_accessions": list(it.old["original_accessions"] or []),
                "candidate_accessions": list(it.old["candidate_accessions"] or []),
            },
        }
        if verdict is not None:
            _insert(
                conn,
                {
                    "tenant_id": latest["tenant_id"],
                    "security_id": it.security_id,
                    "amendment_accession": it.accession,
                    "action": "revoke",
                    "revokes": verdict["id"],
                    "reason": (
                        "re-linked by the system: this decision was computed against "
                        f"{', '.join(it.old['original_accessions'] or []) or 'no original'}, which is "
                        "not the filing this amendment amends"
                    ),
                    "basis": BASIS_RELINK,
                    "detail": relink_detail,
                },
            )
            n_rev += 1
        if (
            link_d is not None
        ):  # the system's pick among the old candidates (rule 2b) — taken back too
            _insert(
                conn,
                {
                    "tenant_id": latest["tenant_id"],
                    "security_id": it.security_id,
                    "amendment_accession": it.accession,
                    "action": "revoke",
                    "revokes": link_d["id"],
                    "reason": "re-linked by the system: its pick was made among candidates the fixed link replaces",
                    "basis": BASIS_RELINK,
                    "detail": relink_detail,
                },
            )
            n_rev += 1
        with conn.cursor() as cur:
            n_dec += write_link(
                cur,
                tenant_id=latest["tenant_id"],
                security_id=it.security_id,
                accession=it.accession,
                link=it.new,
                signal_codes=codes,
                accepted=latest.get("accepted"),
                rejected=it.rejected,
                via="relink",
                extra_detail={"relink": relink_detail},
            )
        n_links += 1
        applied.append(key)
        moved.add(it.security_id)
    # every company re-linked changes what its insider read returns: stamp it, so dashboards re-read it (a
    # revoke already stamps through ``_insert``; a re-link with nothing to revoke would otherwise not)
    mark_changed(conn, moved)
    return RelinkResult(
        links=n_links,
        revokes=n_rev,
        decisions=n_dec,
        applied=tuple(applied),
        skipped=tuple(skipped),
    )


# --- the RE-DERIVATION of the legacy whole-original decisions ------------------------------------


@dataclass(frozen=True)
class RederiveItem:
    """One legacy system ``apply`` (``is_legacy_whole``) and what the row match records for it
    instead: the rows it replaces and keeps, how many amendment rows match no original (``added``),
    the ``reading`` and ``passage`` that settled it, and the system basis under that match."""

    security_id: UUID
    ticker: str | None
    accession: str
    disposition: str
    original_accessions: tuple[str, ...]
    stale: Mapping[str, Any]
    replaced_rows: tuple[str, ...]
    kept_rows: tuple[str, ...]
    added: int
    reading: str
    passage: str | None
    basis: str | None
    signal_effect: bool


@dataclass
class RederivePlan:
    """What a re-derivation pass would do: ``items`` change a read (``rederive_scope``);
    ``unchanged`` change none; ``unresolved`` have an unresolved row match (reported, never moved);
    ``operator_held`` sit on an amendment the operator ever decided. ``gained`` / ``lost`` are the
    rows the read gains or loses, ``(ticker, security_id, row)``."""

    considered: int = 0
    items: list[RederiveItem] = field(default_factory=list)
    unchanged: list[RederiveItem] = field(default_factory=list)
    unresolved: list[RederiveItem] = field(default_factory=list)
    operator_held: list[RederiveItem] = field(default_factory=list)
    gained: list[tuple[str | None, UUID, dict[str, Any]]] = field(default_factory=list)
    lost: list[tuple[str | None, UUID, dict[str, Any]]] = field(default_factory=list)


_FAR_KNOWN_AT = datetime(9999, 12, 31, tzinfo=timezone.utc)


def _full_insider_rows(
    conn: psycopg.Connection, security_id: UUID, tenant_id: UUID
) -> list[dict[str, Any]]:
    """The security's stored insider rows — the latest version of each (the as-of read's natural key), every
    column, no time gate: what a read of the whole history resolves."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (accession, insider_name, valid_from, txn_seq) * FROM fact_insider_txn "
            "WHERE tenant_id = %s AND security_id = %s "
            "ORDER BY accession, insider_name, valid_from, txn_seq, recorded_at DESC, id DESC",
            (tenant_id, security_id),
        )
        return cur.fetchall()


def rederive_plan(
    conn: psycopg.Connection,
    *,
    security_ids: Iterable[UUID] | None = None,
    signal_codes: Collection[str] | None = None,
) -> RederivePlan:
    """Read-only: every legacy system ``apply`` (``is_legacy_whole``: a matched disposition applied
    with ``replaced_rows`` NULL) with its row match against the full stored originals and its basis
    under that match. Only a decision whose row match changes the read of an original it amends goes
    to ``items``."""
    codes = frozenset(signal_codes) if signal_codes is not None else frozenset(default_horizons())
    sid_filter = list(security_ids) if security_ids is not None else None
    where = "" if sid_filter is None else " WHERE x.security_id = ANY(%(ids)s)"
    p: dict[str, Any] = {"ids": sid_filter}
    with conn.cursor() as cur:
        cur.execute("SELECT * FROM insider_amendment_link x" + where, p)  # noqa: S608
        links = cur.fetchall()
        cur.execute("SELECT * FROM insider_amendment_decision x" + where, p)  # noqa: S608
        decisions = cur.fetchall()
        cur.execute(
            "SELECT DISTINCT ON (x.security_id, x.accession) x.*, sm.ticker FROM insider_amendment x "
            "JOIN security_master sm ON sm.id = x.security_id"
            + where
            + " ORDER BY x.security_id, x.accession, x.recorded_at DESC, x.id DESC",  # noqa: S608
            p,
        )
        filings = {(r["security_id"], r["accession"]): r for r in cur.fetchall()}
    by_sid: dict[UUID, list[dict[str, Any]]] = {}
    for r in links:
        by_sid.setdefault(r["security_id"], []).append(r)
    dec_by: dict[UUID, list[dict[str, Any]]] = {}
    for d in decisions:
        dec_by.setdefault(d["security_id"], []).append(d)
    plan = RederivePlan()
    for sid in sorted(by_sid, key=str):
        latest = latest_by_accession(by_sid[sid], "amendment_accession")
        standing = standing_decisions(dec_by.get(sid, []))
        held: dict[str, list[dict[str, Any]]] | None = None
        candidates: list[RederiveItem] = []
        for acc in sorted(latest):
            link = latest[acc]
            link_d, verdict = standing.get(acc, (None, None))
            eff = effect_of(link, link_d, verdict)
            if not is_legacy_whole(eff, verdict):
                continue  # quiet: not a legacy whole-original decision, the only kind this plan moves
            f = filings.get((sid, acc))
            if f is None:
                continue  # quiet: cannot happen: every link is written with its filing record
            plan.considered += 1
            if held is None:
                held = stored_rows_by_accession(conn, sid, tenant_id=link["tenant_id"])
            amend_rows = list(f.get("rows") or [])
            match = match_for(
                eff.disposition,
                eff.original_accessions,
                held,
                amend_rows,
                codes,
                filer_text(f.get("remarks"), f.get("footnotes")),
            )
            assert match is not None  # a matched disposition (``is_legacy_whole``)
            before, after = before_after(
                eff.disposition,
                original_accessions=eff.original_accessions,
                voided_accessions=eff.voided_accessions,
                candidate_accessions=eff.candidate_accessions,
                stored=held,
                amend_rows=amend_rows,
                replaced=None if match.unresolved else match.replaced,
            )
            effect = bool(changed_signal_rows(eff.disposition, before, after, codes))
            res = system_resolution(eff.disposition, signal_effect=effect, match=match)
            item = RederiveItem(
                security_id=sid,
                ticker=f.get("ticker"),
                accession=acc,
                disposition=eff.disposition,
                original_accessions=eff.original_accessions,
                stale=verdict,  # type: ignore[arg-type]  # ``is_legacy_whole`` = a standing verdict
                replaced_rows=match.replaced,
                kept_rows=match.kept,
                added=match.added,
                reading=match.reading,
                passage=match.passage,
                basis=res.basis if res is not None else None,
                signal_effect=effect,
            )
            own = [d for d in dec_by.get(sid, []) if d["amendment_accession"] == acc]
            if any(not is_system_basis(d.get("basis")) for d in own):
                plan.operator_held.append(item)  # anything the operator did stays the operator's
            elif res is None:
                plan.unresolved.append(item)  # R8-B would owe the operator: never moved here
            else:
                candidates.append(item)
        if not candidates:
            continue  # quiet: nothing to move here; held and unresolved ones are listed above
        tenant = latest[candidates[0].accession]["tenant_id"]
        inputs = load_inputs(conn, [sid], known_at=_FAR_KNOWN_AT, tenant_id=tenant)
        key = str(sid)
        picked, gained, lost = rederive_scope(
            _full_insider_rows(conn, sid, tenant),
            amendments=inputs.amendments.get(key, []),
            links=inputs.links.get(key, []),
            decisions=inputs.decisions.get(key, []),
            replaced={str(c.stale["id"]): c.replaced_rows for c in candidates},
            originals_of={str(c.stale["id"]): c.original_accessions for c in candidates},
            own_ciks=inputs.own_ciks.get(key, ()),
        )
        ticker = candidates[0].ticker
        for c in candidates:
            (plan.items if str(c.stale["id"]) in picked else plan.unchanged).append(c)
        plan.gained.extend((ticker, sid, r) for r in gained)
        plan.lost.extend((ticker, sid, r) for r in lost)
    return plan


@dataclass(frozen=True)
class RederiveResult:
    """What ``rederive`` appended: the system's revokes of its legacy decisions and the system's re-derived
    applications; ``skipped`` = planned items the state moved under (re-checked under the amendment's lock).
    """

    revokes: int = 0
    decisions: int = 0
    applied: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()


def rederive(
    conn: psycopg.Connection,
    plan: RederivePlan,
    *,
    signal_codes: Collection[str] | None = None,
) -> RederiveResult:
    """Append the planned re-derivations under each amendment's ``FOR UPDATE`` lock, skipping an
    item whose legacy decision no longer stands with ``replaced_rows`` NULL or whose amendment the
    operator decided: the system's ``revoke`` (``system:rederive``) of it, then a system ``apply``
    carrying the row match. The caller owns the transaction."""
    codes = frozenset(signal_codes) if signal_codes is not None else frozenset(default_horizons())
    n_rev = n_dec = 0
    applied: list[str] = []
    skipped: list[str] = []
    for it in plan.items:
        key = f"{it.security_id}:{it.accession}"
        links = _lock(conn, it.security_id, it.accession)
        decisions = _decisions(conn, it.security_id, it.accession)
        _, verdict = standing_decisions(decisions).get(it.accession, (None, None))
        if (
            verdict is None
            or str(verdict["id"]) != str(it.stale["id"])
            or verdict.get("replaced_rows") is not None
            or any(not is_system_basis(d.get("basis")) for d in decisions)
        ):
            skipped.append(key)
            continue
        tenant = links[-1]["tenant_id"]
        detail = {
            "rule": "row-match",
            "from_decision": str(it.stale["id"]),
            "reading": it.reading,
            "passage": it.passage,
            "replaced_rows": list(it.replaced_rows),
            "kept_rows": list(it.kept_rows),
            "added": it.added,
        }
        _insert(
            conn,
            {
                "tenant_id": tenant,
                "security_id": it.security_id,
                "amendment_accession": it.accession,
                "action": "revoke",
                "revokes": it.stale["id"],
                "reason": (
                    "re-derived by the system: this decision replaced the WHOLE original (written before the "
                    "row match existed); the filer's correction replaces only the rows it accounts for"
                ),
                "basis": BASIS_REDERIVE,
                "detail": detail,
            },
        )
        n_rev += 1
        v = system_decision_values(
            tenant_id=tenant,
            security_id=it.security_id,
            accession=it.accession,
            basis=it.basis or str(it.stale["basis"]),
            disposition=it.disposition,
            signal_codes=codes,
            via="rederive",
            replaced_rows=it.replaced_rows,
            action=ACTION_APPLY,
        )
        v["detail"] = {**v["detail"], "rederive": detail}
        _insert(conn, v)
        n_dec += 1
        applied.append(key)
    return RederiveResult(
        revokes=n_rev, decisions=n_dec, applied=tuple(applied), skipped=tuple(skipped)
    )


def system_applied_since(conn: psycopg.Connection, since: datetime) -> dict[str, int]:
    """``{basis: n}`` of the SYSTEM decisions (applications, keeps, and rule 2b's picks — ``system:sole-match``
    links) recorded at/after ``since`` (any security) — the cron's quiet count line ("N applied automatically,
    P matched to their original, K kept as filed"). Read-only.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT basis, count(*) AS n FROM insider_amendment_decision "
            "WHERE action IN ('apply', 'keep', 'link') AND basis LIKE 'system:%%' AND recorded_at >= %s "
            "GROUP BY basis",
            (since,),
        )
        return {r["basis"]: int(r["n"]) for r in cur.fetchall()}

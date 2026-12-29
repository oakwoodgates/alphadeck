"""The push policy's CallCard side: what the daily cron reads off two consecutive calls of record to
build a ``TransitionEvent`` (``pushable`` says when) and the pass-end digest.

The class rule is pure, in ``notify.policy``; this module enriches (grades, armed names by
identity, card-carried reasons). Fail-open: ``transition_event`` reads in a savepoint inside the
record's transaction; the digest functions never raise.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Sequence
from datetime import date
from uuid import UUID

import psycopg

from domain.call import CallCard, MemberCall
from domain.enums import Kind, State
from domain.scopes import DATA_TENANT_ID
from domain.thesis import Thesis
from notify import (
    DIGEST,
    NO_PRIOR,
    ArmedName,
    DigestEvent,
    DigestLeft,
    DigestThesis,
    FailureHook,
    Notifier,
    Timing,
    TransitionEvent,
    name_label,
    note_failure,
)
from securities import master

_log = logging.getLogger(__name__)

# security_id -> (ticker, company name): how a push names a company (``notify.name_label``)
Identities = dict[UUID, tuple[str | None, str | None]]


def armed_ids(card: CallCard | None) -> list[UUID]:
    """The card's armed names — distinct ``security_id``s in ``armed_members`` rank order — or ``[]`` when the
    card is not ARMED (a Managing card's held name is not an arm)."""
    if card is None or card.state is not State.ARMED:
        return []
    return list(dict.fromkeys(m.security_id for m in card.armed_members))


def _grade(card: CallCard) -> str | None:
    return card.entry_grade.value if card.entry_grade else None


def identities(conn: psycopg.Connection, sids: Iterable[UUID], *, tenant_id: UUID) -> Identities:
    """Each name's (ticker, company name) from the security master. The company name is read only
    for names with no ticker, so the common case is one query. Raises on a DB fault; the caller
    decides how to fail open.
    """
    ids = list(dict.fromkeys(sids))
    tickers = master.tickers_for(conn, ids, tenant_id=tenant_id)
    missing = [s for s in ids if not tickers.get(s)]
    names = master.names_for(conn, missing, tenant_id=tenant_id) if missing else {}
    return {s: (tickers.get(s), names.get(s)) for s in ids}


def _armed_name(m: MemberCall, ident: Identities) -> ArmedName:
    ticker, name = ident.get(m.security_id, (None, None))
    return ArmedName(
        ticker=ticker,
        # distinct, order-preserving (headline kind first)
        trigger_kinds=tuple(dict.fromkeys(t.kind.value for t in m.triggers)),
        grade=(m.entry_grade.value if m.entry_grade else None),
        name=name,
        security_id=m.security_id,
    )


def _dearm_reason(card: CallCard, sid: UUID) -> str | None:
    """The de-arm signal (``Kind.BREAKDOWN``) the NEW card carries for a name that is no longer armed — the
    label's own head ("Fast breakdown: close ..." -> "fast breakdown"), distinct, in card order. ``None`` when
    the card carries none (an arm can also end because its window lapsed): then the push names the company.
    """
    heads = [
        r.label.split(":", 1)[0].strip().lower()
        for r in card.risk_signals
        if r.security_id == sid and r.kind is Kind.BREAKDOWN and r.label
    ]
    heads = list(dict.fromkeys(h for h in heads if h))
    return ", ".join(heads) if heads else None


def _reasons(
    prior: CallCard, card: CallCard, dropped: Sequence[UUID], ident: Identities
) -> tuple[str, ...]:
    """What a quiet armed -> armed push states as its reason, read off the cards: each name no
    longer armed (with its de-arm signal), and the confirmation key's detail when the confirmation
    grade moved. Every dropped name is listed, never collapsed into a count."""
    out: list[str] = []
    if dropped:
        items: list[str] = []
        for sid in dropped:
            ticker, name = ident.get(sid, (None, None))
            who = name_label(ticker, name, sid)
            why = _dearm_reason(card, sid)
            items.append(f"{who} ({why})" if why else who)
        out.append("no longer armed: " + ", ".join(items))
    if prior.confirmation_grade != card.confirmation_grade and card.key_confirmation.detail:
        out.append(card.key_confirmation.detail)
    return tuple(out)


def pushable(prior: CallCard | None, card: CallCard) -> bool:
    """Does ``prior`` -> ``card`` earn a ``TransitionEvent``? A state or verdict move, a name newly
    armed on a card Armed on both, or (no ``prior``) an Armed first call. ``prior`` is the row at or
    before the as-of, so a second pass on the same night compares against the first pass's row and
    never re-announces it."""
    if prior is None:
        return card.state is State.ARMED
    if prior.state is not card.state or prior.verdict is not card.verdict:
        return True
    return bool(newly_armed(prior, card))


def transition_event(
    conn: psycopg.Connection,
    thesis: Thesis,
    prior: CallCard | None,
    card: CallCard,
    *,
    asof: date,
    timing: Timing,
) -> TransitionEvent:
    """The ``TransitionEvent`` for ``prior`` -> ``card`` (the caller decided it is one, ``pushable``):
    the grade and armed-name count the policy classifies on, plus, fail-open, the armed names when
    the new card is armed and, on an armed -> armed move, the reasons a quiet push states. No
    ``prior`` is a first call: from ``NO_PRIOR``, no grade, no armed names."""
    prior_ids = armed_ids(prior)
    card_ids = armed_ids(card)
    both_armed = prior is not None and prior.state is State.ARMED and card.state is State.ARMED
    dropped = [s for s in prior_ids if s not in set(card_ids)] if both_armed else []
    armed_payload: tuple[ArmedName, ...] = ()
    reasons: tuple[str, ...] = ()
    names_fault = ""
    if card_ids or dropped:
        try:
            # SAVEPOINT: isolate the enrichment read from the record's transaction (the module docstring).
            # The tuple-build stays OUTSIDE the savepoint (pure Python, no DB).
            with conn.transaction():
                ident = identities(conn, [*card_ids, *dropped], tenant_id=DATA_TENANT_ID)
            if card.state is State.ARMED:
                armed_payload = tuple(_armed_name(m, ident) for m in card.armed_members)
            if both_armed and prior is not None:
                reasons = _reasons(prior, card, dropped, ident)
        except Exception as exc:  # noqa: BLE001 — enrichment never risks the record
            names_fault = type(exc).__name__  # quiet: the notifier records it once the push is out
            _log.warning(
                "armed-notify enrichment failed for %s (fail-open)", thesis.id, exc_info=True
            )
            armed_payload = ()
            reasons = ()
    if (
        both_armed
        and prior is not None
        and not reasons
        and prior.confirmation_grade != card.confirmation_grade
    ):
        # the confirmation detail needs no DB — keep it even when the identity read failed
        detail = card.key_confirmation.detail
        reasons = (detail,) if detail else ()
    return TransitionEvent(
        thesis_id=thesis.id,
        thesis_name=thesis.name,
        asof=asof,
        from_state=prior.state.value if prior is not None else NO_PRIOR,
        to_state=card.state.value,
        from_verdict=prior.verdict.value if prior is not None else NO_PRIOR,
        to_verdict=card.verdict.value,
        armed=armed_payload,
        timing=timing,
        from_grade=_grade(prior) if prior is not None else None,
        to_grade=_grade(card),
        from_armed=len(prior_ids),
        to_armed=len(card_ids),
        reasons=reasons,
        names_fault=names_fault,
        first_call=prior is None,
    )


def covers_names(event: TransitionEvent | None) -> bool:
    """Did this thesis-level push already list the armed names, so the digest must not repeat them? A loud
    push does, unless it went out thesis-only (``names_fault``): then the digest names an upgrade's newly armed
    names, but no message names those of a card entering Armed (``newly_armed``)."""
    return event is not None and event.loud and bool(event.armed)


def newly_armed(prior: CallCard | None, card: CallCard) -> list[MemberCall]:
    """O4 — the members armed on ``card`` that were NOT armed on ``prior``, when the thesis was ARMED on both
    (a thesis entering Armed is the transition push's news, not the digest's). Card rank order, distinct.
    """
    if prior is None or prior.state is not State.ARMED or card.state is not State.ARMED:
        return []
    before = set(armed_ids(prior))
    seen: set[UUID] = set()
    out: list[MemberCall] = []
    for m in card.armed_members:
        if m.security_id in before or m.security_id in seen:
            continue  # quiet: armed on the last call too, or already listed
        seen.add(m.security_id)
        out.append(m)
    return out


def digest_entry(
    conn: psycopg.Connection,
    thesis: Thesis,
    prior: CallCard | None,
    card: CallCard,
    *,
    covered: bool,
    on_failure: FailureHook | None = None,
) -> DigestThesis | None:
    """This thesis's line for the pass-end digest, or ``None`` (nothing newly armed, or ``covered``:
    already listed by a push). ``prior`` is the row ``record_if_changed`` compared against. Called
    after the thesis's commit; never raises: a failed identity read lists the names by security id, and
    a line that cannot be built goes to ``on_failure``.
    """
    try:
        if covered:
            return None
        members = newly_armed(prior, card)
        if not members:
            return None
        try:
            ident = identities(
                conn, [m.security_id for m in members], tenant_id=DATA_TENANT_ID
            )  # the master is DATA (domain.scopes)
            conn.commit()  # end the read transaction it opened (the record is already committed)
        except Exception:  # noqa: BLE001  # quiet: the names are still listed, by security id
            conn.rollback()
            _log.warning("digest identity read failed for %s (fail-open)", thesis.id, exc_info=True)
            ident = {}
        return DigestThesis(
            thesis_id=thesis.id,
            thesis_name=thesis.name,
            names=tuple(_armed_name(m, ident) for m in members),
        )
    except Exception as exc:  # noqa: BLE001 — the digest never costs the pass anything
        note_failure(
            on_failure,
            DIGEST,
            f"a card's newly armed line could not be built ({type(exc).__name__})",
        )
        _log.warning("digest entry failed for %s (fail-open)", thesis.id, exc_info=True)
        return None


def left_entry(
    conn: psycopg.Connection,
    thesis: Thesis,
    prior: CallCard | None,
    card: CallCard,
    *,
    evented: bool,
    on_failure: FailureHook | None = None,
) -> DigestLeft | None:
    """This thesis's "No longer armed" digest line, or ``None``. ``prior`` Armed and ``card`` neither
    Armed nor Managing (a taken trade is not news): every name ``prior`` held armed. Both Armed with
    no event built (``evented`` false): the names that de-armed. Each name carries ``card``'s de-arm
    signal. Called after the commit; never raises, as ``digest_entry``."""
    try:
        if prior is None or prior.state is not State.ARMED or card.state is State.MANAGING:
            return None
        if card.state is State.ARMED:
            if evented:
                return None  # the push names what it lost
            sids = [s for s in armed_ids(prior) if s not in set(armed_ids(card))]
            if not sids:
                return None
        else:
            sids = armed_ids(prior)
        try:
            ident = identities(conn, sids, tenant_id=DATA_TENANT_ID) if sids else {}
            conn.commit()  # end the read transaction it opened (the record is already committed)
        except Exception:  # noqa: BLE001  # quiet: the names are still listed, by security id
            conn.rollback()
            _log.warning(
                "left-armed identity read failed for %s (fail-open)", thesis.id, exc_info=True
            )
            ident = {}
        names: list[str] = []
        for sid in sids:
            ticker, name = ident.get(sid, (None, None))
            who = name_label(ticker, name, sid)
            why = _dearm_reason(card, sid)
            names.append(f"{who} ({why})" if why else who)
        return DigestLeft(
            thesis_id=thesis.id,
            thesis_name=thesis.name,
            to_state=card.state.value,
            from_verdict=prior.verdict.value,
            to_verdict=card.verdict.value,
            names=tuple(names),
        )
    except Exception as exc:  # noqa: BLE001 — the digest never costs the pass anything
        note_failure(
            on_failure,
            DIGEST,
            f"a card's no longer armed line could not be built ({type(exc).__name__})",
        )
        _log.warning("left-armed digest entry failed for %s (fail-open)", thesis.id, exc_info=True)
        return None


# The one definition of "ever armed before": a name is a re-arm in thesis T on night D when it is an
# armed member of an armed, non-reconstructed call of record of T at an as-of on or before D,
# earlier than this pass's own row (the newest row for (T, D), which this pass appended); otherwise
# it is a first-time arm. An earlier same-night row still counts: a name armed on it and again now
# flapped.
_EVER_ARMED_SQL = """
SELECT DISTINCT c.thesis_id, (m->>'security_id')::uuid AS security_id
FROM (
    SELECT thesis_id, asof, seq, card,
           max(seq) OVER (PARTITION BY thesis_id, asof) AS newest_seq
    FROM calls
    WHERE thesis_id = ANY(%(tids)s) AND NOT reconstructed AND state = 'armed' AND asof <= %(asof)s
) c
CROSS JOIN LATERAL jsonb_array_elements(c.card->'armed_members') AS m
WHERE c.asof < %(asof)s OR c.seq < c.newest_seq
"""


def ever_armed(
    conn: psycopg.Connection, thesis_ids: Collection[UUID], *, asof: date
) -> set[tuple[UUID, UUID]]:
    """``{(thesis_id, security_id)}`` armed on an earlier honest recorded row of that thesis (the ONE
    definition above) — ONE read for the whole pass, read-only. Raises on a DB fault (``send_digest`` fails
    open)."""
    if not thesis_ids:
        return set()
    with conn.cursor() as cur:
        cur.execute(_EVER_ARMED_SQL, {"tids": list(thesis_ids), "asof": asof})
        return {(r["thesis_id"], r["security_id"]) for r in cur.fetchall()}


def split_rearms(
    entries: Iterable[DigestThesis], ever: Collection[tuple[UUID, UUID]]
) -> tuple[DigestThesis, ...]:
    """Pure: each entry's names split into FIRST-TIME arms (``names``, listed first, unmarked) and RE-ARMS
    (``rearms``, marked), each keeping the card's rank order. A name with no security id cannot be looked up
    and stays first-time. Entries with no names are dropped (no line, never a "nothing new" ping).
    """
    out: list[DigestThesis] = []
    for e in entries:
        if not e.all_names:
            continue  # quiet: no newly armed name, so there is no line to send
        first: list[ArmedName] = []
        rearms: list[ArmedName] = []
        for n in e.all_names:
            seen_before = n.security_id is not None and (e.thesis_id, n.security_id) in ever
            (rearms if seen_before else first).append(n)
        out.append(
            DigestThesis(
                thesis_id=e.thesis_id,
                thesis_name=e.thesis_name,
                names=tuple(first),
                rearms=tuple(rearms),
            )
        )
    return tuple(out)


def send_digest(
    conn: psycopg.Connection,
    notifier: Notifier,
    entries: Iterable[DigestThesis],
    *,
    asof: date,
    timing: Timing,
    left: Iterable[DigestLeft] = (),
    on_failure: FailureHook | None = None,
) -> DigestEvent | None:
    """Emit one quiet digest for the pass, or nothing when no name newly armed and no thesis left
    Armed. Reads the re-arm history once (``ever_armed``) when a name newly armed; if that read
    fails, every name is a first-time arm. Returns the event sent, or ``None``. Never raises: either
    failure goes to ``on_failure``."""
    try:
        entries = tuple(e for e in entries if e.all_names)
        left = tuple(left)
        if not entries and not left:
            return None
        ever: set[tuple[UUID, UUID]] = set()
        if entries:
            try:
                ever = ever_armed(conn, {e.thesis_id for e in entries}, asof=asof)
                conn.commit()  # end the read transaction (every record of the pass is already committed)
            except Exception as exc:  # noqa: BLE001 — unlabeled, never dropped
                conn.rollback()
                note_failure(
                    on_failure,
                    DIGEST,
                    f"went out without its re-arm history ({type(exc).__name__})",
                )
                _log.warning(
                    "digest re-arm history read failed (fail-open: every name reads first-time)",
                    exc_info=True,
                )
                ever = set()
        event = DigestEvent(asof=asof, theses=split_rearms(entries, ever), timing=timing, left=left)
        notifier.notify_digest(event)
        return event
    except Exception as exc:  # noqa: BLE001 — a digest fault never costs a record or another push
        note_failure(on_failure, DIGEST, f"was not sent ({type(exc).__name__})")
        _log.warning("the newly-armed digest failed (fail-open)", exc_info=True)
        return None

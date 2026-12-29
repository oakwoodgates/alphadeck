"""The nightly's report of the members a card's laggard check left out (``signals.laggard.align``).

The detector and the assembler are pure and report nothing, so this asks the same function the same
question on the view the call read. Display only: never a call input.
"""

from __future__ import annotations

from datetime import date, datetime

import psycopg

from domain.call import CallCard
from domain.config import CallConfig
from domain.enums import Kind
from domain.thesis import Thesis, voting_thesis
from pipeline.call_for_thesis import load_call_inputs
from signals import laggard, split_hold
from skips.kinds import LAGGARD_OTHER_SESSION
from skips.tally import Skip, SkipTally


def laggard_left_out(
    conn: psycopg.Connection,
    thesis: Thesis,
    card: CallCard,
    *,
    asof: date,
    known_at: datetime | None,
    cfg: CallConfig,
) -> tuple[Skip, ...]:
    """One ``Skip`` per voting member left out of ``card``'s laggard check; none when no breakout was
    live, so no check ran. A member under a split hold is not listed: the card's hold line names it.
    Never raises: a fault prints and reports nothing."""
    if not any(t.kind is Kind.TECHNICAL_BREAKOUT for t in card.triggers_fired):
        return ()
    try:
        loaded, pit = load_call_inputs(
            conn,
            thesis.id,
            asof,
            known_at=known_at,
            cfg=cfg,
            workspace=thesis.tenant_id,
            loaded_thesis=thesis,
        )
        voting = voting_thesis(loaded)
        holds = split_hold.find_holds(pit, voting, asof)
        bars = laggard.priced_bars(split_hold.HeldPriceView(pit, holds), voting, cfg)
        session, left_out = laggard.align({sid: b[-1][0] for sid, b in bars.items()})
        conn.rollback()  # reads only: end the read transaction
    except Exception as e:  # noqa: BLE001  # quiet: printed; the call is already recorded
        conn.rollback()
        print(f"WARNING: laggard check report failed for thesis {thesis.id}: {e}")
        return ()
    tickers = {m.security_id: m.ticker for m in voting.basket}
    tally: SkipTally[Skip] = SkipTally()
    for sid, last in left_out.items():
        if sid in holds:
            continue  # quiet: the card's hold line names it
        ticker = tickers.get(sid)
        most = f"most of its card at {session}" if session else "no session to compare on"
        # a correct kind's row keeps no reason, so the label carries both dates
        tally.reporter(security_id=sid, ticker=ticker).skip(
            LAGGARD_OTHER_SESSION, f"{ticker or sid}: last price {last}, {most}", "left out"
        )
    return tally.rows()

"""How tonight's price legs ran, for the run record: the source setting, how many companies, how long they took,
how many stored rows they read back, and how the two sources compared (``session_plan.tally``). Counts, codes,
class names, and the held companies by name; never an error's text.

The block also keeps where the next pass's read of Yahoo's kept answers may start
(``tape_crosscheck.BesideRead``).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from ingest.prices.session_pick import SOURCE_YAHOO
from ingest.prices.session_plan import tally
from pipeline.tape_crosscheck import BESIDE_BLOCK, BesideRead, TapeCrossCheck

KEY = BESIDE_BLOCK


@dataclass
class PriceSession:
    """``source`` = ``Settings.price_session_source``, ``None`` when no pass filled this in; ``protecting`` =
    Massive.com's bars are protected; ``companies`` = those whose price leg ran, ``failed`` of them with an
    error; ``seconds`` = their legs added up (the wait for each pull included); ``version_rows`` = the stored
    bar versions the legs read back; ``compared`` = ``session_plan.tally`` over the companies and benchmarks.
    """

    source: str | None = None
    protecting: bool = False
    session: date | None = None
    companies: int = 0
    failed: int = 0
    seconds: float = 0.0
    version_rows: int = 0
    beside: BesideRead | None = None
    compared: dict[str, Any] = field(default_factory=lambda: tally(()))

    def payload(self) -> dict:
        return {
            KEY: {
                "source": self.source,
                "protecting": self.protecting,
                "session": self.session.isoformat() if self.session else None,
                "companies": self.companies,
                "failed": self.failed,
                "seconds": round(self.seconds, 3),
                "version_rows": self.version_rows,
                "beside": self.beside.to_json() if self.beside else None,
                **self.compared,
            }
        }


def price_session_run(
    results: Iterable[Any],
    crosscheck: TapeCrossCheck,
    bench_results: Iterable[Any] = (),
    *,
    session: date,
    source: str,
    protecting: bool,
) -> PriceSession:
    """The pass's price legs added up, each company counted once however many theses hold it."""
    out = PriceSession(source, protecting, session, beside=crosscheck.beside)
    ran, failed = set(), set()
    outcomes = []
    for r in results:
        for x in getattr(r, "ingested", ()) or ():
            if (seconds := getattr(x, "price_seconds", None)) is None:
                continue  # quiet: no price leg ran for it here
            ran.add(x.security_id)
            outcomes.append((x.security_id, x.ticker or str(x.security_id), x.price_session))
            out.seconds += seconds
            out.version_rows += x.price_version_rows
            if any(leg == "price" for leg, _ in x.leg_errors):
                failed.add(x.security_id)
    out.companies, out.failed = len(ran), len(failed)
    out.compared = tally(
        [*outcomes, *((b.security_id, b.ticker, b.session) for b in bench_results)]
    )
    return out


def price_session_line(run: PriceSession) -> str | None:
    """One quiet report line; ``None`` while Yahoo is the source."""
    if run.source in (None, SOURCE_YAHOO):
        return None
    labels = ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in run.compared["labels"].items())
    beside = f", {run.beside.rows} kept Yahoo answer(s) compared" if run.beside else ""
    return (
        f"price legs · source {run.source}: {run.companies} companies in {run.seconds:.1f}s"
        f" ({run.failed} failed), {run.version_rows} stored version(s) read{beside}"
        + (f" · the sources: {labels}" if labels else "")
    )

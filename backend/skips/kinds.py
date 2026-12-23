"""The registry of skip kinds: what can be skipped, in plain words, and where each shows.

``tone``: ``loss`` (the platform lacks something it should hold; loud when new) or ``correct`` (rightly
not held, such as a filing about another company; always quiet). ``shows``: ``run_report`` (the nightly
record and its Admin list), ``discovery_runs`` (the discovery runs' own Admin list), ``nightly_issues``
(one Admin line while new ones exist), ``ops_issue`` (one event per run through ``db.ops_issue``, whose
``KINDS`` derive from here). Pure.
"""

from __future__ import annotations

from dataclasses import dataclass

LOSS = "loss"
CORRECT = "correct"
TONES = (LOSS, CORRECT)

RUN_REPORT = "run_report"
DISCOVERY_RUNS = "discovery_runs"
NIGHTLY_ISSUES = "nightly_issues"
OPS_ISSUE = "ops_issue"
SURFACES = (RUN_REPORT, DISCOVERY_RUNS, NIGHTLY_ISSUES, OPS_ISSUE)

# the ops_issue area a skip kind reports under (``db.ops_issue.AREAS``)
OPS_AREA = "jobs"

FORM4_UNPARSEABLE = "form4_unparseable"
SCHEDULE13_IDENTITY = "schedule13_identity"
DISCOVERY_NO_ENTRY = "discovery_no_entry"
FORM4_OTHER_ISSUER = "form4_other_issuer"
SCHEDULE13_OUTBOUND = "schedule13_outbound"


@dataclass(frozen=True)
class SkipKind:
    """One kind: ``label`` names it on Admin, ``detail`` says in one sentence what it means and what the
    steward can do; ``tone`` and ``shows`` as in the module docstring."""

    key: str
    label: str
    detail: str
    tone: str
    shows: frozenset[str]

    @property
    def loud_when_new(self) -> bool:
        return self.tone == LOSS


def _kind(key: str, label: str, detail: str, tone: str, *shows: str) -> SkipKind:
    return SkipKind(key, label, detail, tone, frozenset(shows))


# The registry, in display order: losses first.
KINDS: dict[str, SkipKind] = {
    k.key: k
    for k in (
        _kind(
            FORM4_UNPARSEABLE,
            "Form 4s that could not be read",
            "A Form 4 or 4/A that failed to fetch or parse, so its insider trades are missing. It is "
            "retried every night and leaves this list once it reads.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            SCHEDULE13_IDENTITY,
            "13D/G filings stored without their filer",
            "The filer could not be read, so the filing is stored with no filer or stake. It is retried "
            "every night and leaves this list once it reads.",
            LOSS,
            RUN_REPORT,
            NIGHTLY_ISSUES,
        ),
        _kind(
            DISCOVERY_NO_ENTRY,
            "Listed companies discovery found that are not in the company list",
            "SEC's ticker file shows a ticker for the company, but the shared company list has no entry for "
            "it, so it never reached an Inbox. It leaves this list once it has an entry.",
            LOSS,
            DISCOVERY_RUNS,
        ),
        _kind(
            FORM4_OTHER_ISSUER,
            "Form 4s about another company",
            "The company is the reporting owner, not the issuer; the filing belongs to the other company. "
            "Correct, nothing to do.",
            CORRECT,
            RUN_REPORT,
        ),
        _kind(
            SCHEDULE13_OUTBOUND,
            "13D filings about another company",
            "The company filed it about a stake it holds in another company; the filing belongs to that "
            "company. Correct, nothing to do.",
            CORRECT,
            RUN_REPORT,
        ),
    )
}


def kind_of(key: str) -> SkipKind:
    """The registered kind, or ``ValueError``: an unknown kind is a programming error, never a silent drop."""
    spec = KINDS.get(key)
    if spec is None:
        raise ValueError(f"unknown skip kind {key!r}")
    return spec


def kinds_showing(surface: str) -> tuple[SkipKind, ...]:
    """The kinds that reach ``surface``, in registry order."""
    return tuple(k for k in KINDS.values() if surface in k.shows)

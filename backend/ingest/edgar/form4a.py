"""Form 4/A, the AMENDMENT leg: store an amended ownership document AS FILED and link it to the Form
4 it amends (``domain.insider_amendments`` holds the pure rules; this module is the I/O).

An amendment never enters ``fact_insider_txn``, where its rows would double-count. It is stored in
``insider_amendment`` with an append-only link; as-of reads resolve stored rows against them. A
filing about another issuer is skipped; a row the Form 4 sanity bound refuses is HELD with form
``'4/A'``.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.types.json import Json

from db.public_clock import hold_accepted_sql
from db.session import DEFAULT_TENANT_ID
from domain.insider_amendments import (
    BASIS_FILER_CORRECTION,
    BASIS_HELD,
    BASIS_NO_RETRACTION,
    BASIS_NO_SIGNAL_EFFECT,
    BASIS_SOLE_MATCH,
    INERT_DISPOSITIONS,
    STATUS_PENDING,
    AmendmentFacts,
    LinkResult,
    SystemPick,
    filer_text,
    link_amendment,
    norm_cik,
    supersede_dates,
    with_held_rows,
)
from ingest.edgar.acceptance import AcceptanceTally, resolve_filing_acceptance, trusted_listed
from ingest.edgar.form4 import (
    HOLD_FORM_4A,
    HoldEvidence,
    _txn_date,
    filing_held_rows,
    hold_evidence,
    hold_line,
    hold_reason_text,
    parse_form4,
    write_hold,
)
from ingest.edgar.submissions import (
    filed_on_or_after,
    filings_of,
    form4_doc_url,
    form4_filings,
)
from skips.dates import filed_or_report
from skips.kinds import (
    FORM4_OTHER_ISSUER,
    FORM4_ROWS_UNDATED,
    FORM4_UNPARSEABLE,
    FORM4A_SUPERSEDE_UNDATED,
)
from skips.tally import SkipReporter, SkipTally, clip_reason

AMENDMENT_FORM = "4/A"


def form4_leg_filings(
    submissions: Mapping[str, Any], *, filed_since: date | None = None
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """THE ONE RULE for which documents the Form 4 leg reads: ``(originals, amendments)``, shared
    with its fetch-ahead. ``filed_since`` None: every Form 4 and 4/A. Set: only Form 4s filed on
    or after it and no 4/A, since a 4/A's original may be older than the window and not stored
    yet."""
    subs = dict(submissions)
    originals = filed_on_or_after(form4_filings(subs), filed_since)
    amendments = [] if filed_since is not None else filings_of(subs, AMENDMENT_FORM)
    return originals, amendments


@dataclass(frozen=True)
class ParsedAmendment:
    """One 4/A ownership document, as filed."""

    document_type: str | None
    issuer_cik: str | None
    issuer_name: str | None
    owners: tuple[tuple[str | None, str | None], ...]
    date_of_original_submission: date | None
    period_of_report: date | None
    remarks: str | None
    footnotes: tuple[dict[str, str], ...]
    rows: tuple[dict[str, Any], ...]  # the non-derivative transactions, ``parse_form4``'s row shape
    derivative_count: int


def default_signal_codes() -> frozenset[str]:
    """The codes a CALL signal reads from ``fact_insider_txn``, derived from the registered detectors' declared
    ``txn_codes`` under the config the cron runs (``signals.horizons.insider_signal_codes``). Imported lazily:
    the detector registry sits above the ingest."""
    from domain.config import DEFAULT_CONFIG
    from signals.horizons import insider_signal_codes

    return frozenset(insider_signal_codes(DEFAULT_CONFIG))


# the reason a SYSTEM application carries, per basis (the Admin panel shows it beside the Undo)
SYSTEM_REASONS: dict[str, str] = {
    BASIS_NO_SIGNAL_EFFECT: "changes no row a call signal reads (no signal effect)",
    BASIS_FILER_CORRECTION: (
        "the filer's own amendment, resolved to the Form 4 it amends — applied by the system (R8-B)"
    ),
    BASIS_NO_RETRACTION: (
        "a zero-row 4/A whose text retracts nothing (a holdings / Table II / power-of-attorney fix) — the "
        "original stands"
    ),
    BASIS_HELD: (
        "a zero-row 4/A that retracts a trade, against an original with several — the original stands until "
        "the operator decides"
    ),
    BASIS_SOLE_MATCH: (
        "every trade this 4/A reports matches one candidate Form 4 by shares and price, and no other — the "
        "system linked it to that filing (rule 2b)"
    ),
}


def pick_decision_values(
    *,
    tenant_id: UUID,
    security_id: UUID,
    accession: str,
    pick: SystemPick,
    candidates: Collection[str],
    signal_codes: Collection[str],
    via: str,
) -> dict[str, Any]:
    """The SYSTEM's ``link`` decision for an ambiguous amendment (basis ``system:sole-match``): the
    candidate it picked, the disposition against it (stored on the decision, exactly like the operator's link —
    a read never recomputes it), and the evidence (each candidate's matched-row count)."""
    return {
        "tenant_id": tenant_id,
        "security_id": security_id,
        "amendment_accession": accession,
        "action": "link",
        "target_accession": pick.target,
        "disposition": pick.disposition,
        "original_accessions": list(pick.originals),
        "reason": SYSTEM_REASONS[BASIS_SOLE_MATCH],
        "basis": BASIS_SOLE_MATCH,
        "detail": {
            "rule": "sole-match",
            "candidates": list(candidates),
            "rows": pick.rows,
            "coverage": dict(pick.coverage),
            "signal_codes": sorted(signal_codes),
            "via": via,
        },
    }


def pick_settles(pick: SystemPick | None) -> bool:
    """Does the system's pick leave nothing owed by itself — a resolution against the picked filing, or an inert
    disposition against it (nothing to apply)? ``False`` for no pick, or an unresolved match (still the
    operator's, owed or historical by the review line)."""
    return pick is not None and (
        pick.resolution is not None or pick.disposition in INERT_DISPOSITIONS
    )


def _insert_decision(
    cur: psycopg.Cursor[Any], values: Mapping[str, Any], stamp: str, common: Mapping[str, Any]
) -> None:
    cols = [c for c in values if c not in ("tenant_id", "security_id", "amendment_accession")]
    cur.execute(
        "INSERT INTO insider_amendment_decision (tenant_id, security_id, amendment_accession, "
        + ", ".join(cols)
        + ", recorded_at) VALUES (%(tenant)s, %(sid)s, %(acc)s, "
        + ", ".join(f"%(v_{c})s" for c in cols)
        + f", {stamp})",  # noqa: S608 — fixed column names, stamp is one of two literals
        {
            **common,
            **{
                f"v_{c}": (Json(values[c]) if isinstance(values[c], dict) else values[c])
                for c in cols
            },
        },
    )


def write_pick(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: UUID,
    security_id: UUID,
    accession: str,
    pick: SystemPick,
    candidates: Collection[str],
    signal_codes: Collection[str],
    via: str,
    recorded_at: datetime | None = None,
) -> int:
    """Append the SYSTEM's pick (its ``link`` decision) and, when it resolves one, the system's
    decision against the picked filing (``system_decision_values`` — the ingest's own shape),
    both at ONE ``recorded_at`` (``now()`` unless given). The ingest's write (in the link's
    transaction) and the nightly sweep's. Returns the decisions appended (1 or 2)."""
    common: dict[str, Any] = {"tenant": tenant_id, "sid": security_id, "acc": accession}
    stamp = "%(rec)s" if recorded_at is not None else "now()"
    if recorded_at is not None:
        common["rec"] = recorded_at
    link_v = pick_decision_values(
        tenant_id=tenant_id,
        security_id=security_id,
        accession=accession,
        pick=pick,
        candidates=candidates,
        signal_codes=signal_codes,
        via=via,
    )
    _insert_decision(cur, link_v, stamp, common)
    res = pick.resolution
    if res is None:
        return 1
    v = system_decision_values(
        tenant_id=tenant_id,
        security_id=security_id,
        accession=accession,
        basis=res.basis,
        disposition=pick.disposition,
        signal_codes=signal_codes,
        via=via,
        replaced_rows=res.replaced_rows if res.action == "apply" else None,
        action=res.action,
    )
    v["detail"] = {**v["detail"], "picked": pick.target}
    _insert_decision(cur, v, stamp, common)
    return 2


def system_decision_values(
    *,
    tenant_id: UUID,
    security_id: UUID,
    accession: str,
    basis: str,
    disposition: str,
    signal_codes: Collection[str],
    via: str,
    replaced_rows: Collection[str] | None = None,
    action: str = "apply",
) -> dict[str, Any]:
    """One SYSTEM decision's columns (the ingest's and the sweep's, one shape); ``action``
    defaults to ``apply``. ``via`` names the writer (``ingest`` / ``sweep``); ``replaced_rows`` =
    the original rows a MATCHED disposition accounts for (only those are replaced); ``None`` when
    it does not match rows."""
    return {
        "tenant_id": tenant_id,
        "security_id": security_id,
        "amendment_accession": accession,
        "action": action,
        "reason": SYSTEM_REASONS[basis],
        "basis": basis,
        "detail": {"disposition": disposition, "signal_codes": sorted(signal_codes), "via": via},
        "replaced_rows": list(replaced_rows) if replaced_rows is not None else None,
    }


def link_detail(
    link: LinkResult,
    signal_codes: Collection[str],
    *,
    rejected: int,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """A link row's ``detail`` (the cascade's reading, shown on Admin): the why, the system's
    judgment, the candidates refused as made public after the amendment, whether the row
    tie-break settled an ambiguous set, and any sole-match pick."""
    return {
        "why": link.why,
        "rejected_rows": rejected,
        "signal_effect": link.signal_effect,
        "auto_resolved": link.auto_resolved,
        "basis": link.basis,
        "unresolved_match": link.unresolved,
        "void_reading": link.void_kind,
        "signal_codes": sorted(signal_codes),
        "excluded_later": list(link.excluded_later),
        "tie_break": link.tie_break,
        # the system's pick for an ambiguous link (recorded as decisions beside it — ``write_pick``)
        **(
            {"sole_match": {"target": link.pick.target, "coverage": dict(link.pick.coverage)}}
            if link.pick is not None
            else {}
        ),
        **(dict(extra) if extra else {}),
    }


def write_link(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: UUID,
    security_id: UUID,
    accession: str,
    link: LinkResult,
    signal_codes: Collection[str],
    accepted: datetime | None,
    rejected: int,
    via: str,
    recorded_at: datetime | None = None,
    extra_detail: Mapping[str, Any] | None = None,
) -> int:
    """Append one amendment's LINK and, when the system resolves it, the system's decision, in
    the caller's transaction at ONE ``recorded_at`` (``now()`` unless given). An ambiguous link
    with a sole-match pick writes the pick instead (``write_pick``). Returns the decisions
    appended (0, 1 or 2)."""
    common: dict[str, Any] = {"tenant": tenant_id, "sid": security_id, "acc": accession}
    stamp = "%(rec)s" if recorded_at is not None else "now()"
    if recorded_at is not None:
        common["rec"] = recorded_at
    cur.execute(
        "INSERT INTO insider_amendment_link (tenant_id, security_id, amendment_accession, "
        "original_accessions, voided_accessions, candidate_accessions, owner_ciks, method, "
        "disposition, status, detail, accepted, recorded_at) VALUES (%(tenant)s, %(sid)s, %(acc)s, "
        "%(orig)s, %(void)s, %(cand)s, %(owners)s, %(method)s, %(disp)s, %(status)s, %(detail)s, "
        f"%(accepted)s, {stamp})",  # noqa: S608 — stamp is one of two literals
        {
            **common,
            "orig": list(link.original_accessions),
            "void": list(link.voided_accessions),
            "cand": list(link.candidate_accessions),
            "owners": list(link.owner_ciks),
            "method": link.method,
            "disp": link.disposition,
            "status": link.status,
            "detail": Json(link_detail(link, signal_codes, rejected=rejected, extra=extra_detail)),
            "accepted": accepted,
        },
    )
    if link.pick is not None:
        return write_pick(
            cur,
            tenant_id=tenant_id,
            security_id=security_id,
            accession=accession,
            pick=link.pick,
            candidates=link.candidate_accessions,
            signal_codes=signal_codes,
            via=via,
            recorded_at=recorded_at,
        )
    if link.basis is None:
        return 0
    # the system's application, recorded exactly like an operator's verdict (append-only, undoable)
    v = system_decision_values(
        tenant_id=tenant_id,
        security_id=security_id,
        accession=accession,
        basis=link.basis,
        disposition=link.disposition,
        signal_codes=signal_codes,
        via=via,
        replaced_rows=link.replaced_rows if link.system_action == "apply" else None,
        action=link.system_action or "apply",
    )
    cur.execute(
        "INSERT INTO insider_amendment_decision (tenant_id, security_id, amendment_accession, action, "
        "reason, basis, detail, replaced_rows, recorded_at) VALUES (%(tenant)s, %(sid)s, %(acc)s, "
        f"%(action)s, %(reason)s, %(basis)s, %(ddetail)s, %(replaced)s, {stamp})",  # noqa: S608
        {
            **common,
            "action": v["action"],
            "reason": v["reason"],
            "basis": v["basis"],
            "ddetail": Json(v["detail"]),
            "replaced": v["replaced_rows"],
        },
    )
    return 1


def _opt_date(raw: str | None) -> date | None:
    try:
        return _txn_date(raw)
    except ValueError:
        return None  # quiet: the link falls back to other evidence, and one it cannot settle waits on Admin


def parse_form4a(xml: str) -> ParsedAmendment:
    """Parse a 4/A ownership document. The rows reuse ``parse_form4``; the header adds EVERY
    reporting owner, ``dateOfOriginalSubmission`` (the original's filing date, the link key),
    ``periodOfReport``, the remarks, the footnotes and the count of derivative transactions."""
    root = ET.fromstring(xml)
    owners = tuple(
        (
            norm_cik(ro.findtext("reportingOwnerId/rptOwnerCik")),
            (ro.findtext("reportingOwnerId/rptOwnerName") or "").strip() or None,
        )
        for ro in root.findall("reportingOwner")
    )
    footnotes = tuple(
        {"id": f.get("id") or "", "text": " ".join((f.text or "").split())}
        for f in root.findall("footnotes/footnote")
    )
    rows = parse_form4(xml)
    for i, r in enumerate(rows):
        r["txn_seq"] = i  # position within the amendment, the ``ingest_form4`` convention
    return ParsedAmendment(
        document_type=(root.findtext("documentType") or "").strip() or None,
        issuer_cik=norm_cik(root.findtext("issuer/issuerCik")),
        issuer_name=(root.findtext("issuer/issuerName") or "").strip() or None,
        owners=owners,
        date_of_original_submission=_opt_date(root.findtext("dateOfOriginalSubmission")),
        period_of_report=_opt_date(root.findtext("periodOfReport")),
        remarks=" ".join((root.findtext("remarks") or "").split()) or None,
        footnotes=footnotes,
        rows=tuple(rows),
        derivative_count=len(root.findall("derivativeTable/derivativeTransaction")),
    )


def _json_row(r: dict[str, Any]) -> dict[str, Any]:
    """A parsed row as stored JSON: the date as ISO text, every other field verbatim."""
    out = dict(r)
    out["txn_date"] = r["txn_date"].isoformat() if r.get("txn_date") else None
    return out


def stored_rows_by_accession(
    conn: psycopg.Connection,
    security_id: UUID,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    with_holds: bool = True,
) -> dict[str, list[dict[str, Any]]]:
    """THE LINKER'S VIEW of one security's Form 4 filings, grouped by accession: every STORED row
    (latest version per natural key, no time gate) plus every HELD Form 4 row as a row of its filing
    (``domain.insider_amendments.with_held_rows``). ``with_holds=False`` = the stored rows alone.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (accession, insider_name, valid_from, txn_seq) "
            "accession, insider_name, insider_role, valid_from, txn_seq, txn_code, shares, price, usd, "
            "aff_10b5_1, rpt_owner_cik, accepted "
            "FROM fact_insider_txn WHERE tenant_id = %s AND security_id = %s "
            "ORDER BY accession, insider_name, valid_from, txn_seq, recorded_at DESC, id DESC",
            (tenant_id, security_id),
        )
        out: dict[str, list[dict[str, Any]]] = {}
        for r in cur.fetchall():
            out.setdefault(r["accession"], []).append(r)
        holds: list[dict[str, Any]] = []
        if with_holds:
            # ``accepted`` RESOLVED: the hold's own, else its filing's stored one
            # (``db.public_clock.hold_accepted_sql``)
            cur.execute(
                sql.SQL(
                    'SELECT h.accession, h.txn_seq, h.form, h."row", {acc} AS accepted '
                    "FROM insider_txn_hold h "
                    "WHERE h.tenant_id = %s AND h.security_id = %s AND h.form = '4'"
                ).format(acc=hold_accepted_sql("h")),
                (tenant_id, security_id),
            )
            holds = cur.fetchall()
    for rows in out.values():
        rows.sort(key=lambda r: r["txn_seq"])
    if not holds:
        return out
    return with_held_rows(out, holds)  # type: ignore[return-value]


def existing_amendment_accessions(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> set[str]:
    """The 4/A accessions already stored for (tenant, security) — the leg skips them (a re-run appends
    nothing; the link is never silently recomputed)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT accession FROM insider_amendment WHERE tenant_id = %s AND security_id = %s",
            (tenant_id, security_id),
        )
        return {r["accession"] for r in cur.fetchall()}


@dataclass(frozen=True)
class AmendmentIngest:
    """One 4/A's outcome. ``other_issuer`` = screened, nothing stored; else ``link`` is what was stored.
    ``undated``: transactions left out because the filing gives them no date. ``supersede_undated``: its
    words supersede an earlier amendment and give no date that reads (``supersede_dates``)."""

    accession: str
    other_issuer: bool = False
    issuer_cik: str | None = None
    link: LinkResult | None = None
    rejected: int = 0
    rows: int = 0
    undated: int = 0
    supersede_undated: bool = False


def ingest_form4a(
    conn: psycopg.Connection,
    security_id: UUID,
    xml: str,
    accession: str,
    *,
    member_cik: str | None,
    filed_by_accession: Mapping[str, date],
    filed: date | None = None,
    accepted: datetime | None = None,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    recorded_at: datetime | None = None,
    stored: Mapping[str, list[dict[str, Any]]] | None = None,
    signal_codes: Collection[str] | None = None,
    accepted_by_accession: Mapping[str, datetime] | None = None,
) -> AmendmentIngest:
    """Parse one 4/A, screen it, link it against the security's stored Form 4 rows and append the
    filing, its link and any system decision (``write_link``) in the caller's transaction.
    ``stored`` is read here when not passed. ``accepted_by_accession`` lets the linker refuse a
    candidate made public after the amendment; without it only filing dates order them."""
    if signal_codes is None:
        signal_codes = default_signal_codes()
    parsed = parse_form4a(xml)
    member = norm_cik(member_cik)
    if member is not None and parsed.issuer_cik is not None and parsed.issuer_cik != member:
        return AmendmentIngest(accession=accession, other_issuer=True, issuer_cik=parsed.issuer_cik)
    rows: list[dict[str, Any]] = []
    rejected = 0
    undated = 0
    # the rows the sanity bound refuses (``{txn_seq: reason code}``, the Form 4 leg's own reading).
    # They stay out of the amendment record and are HELD (form '4/A'), written below beside the
    # record.
    to_hold = filing_held_rows(parsed.rows, accession, xml, accepted)
    evidence = hold_evidence(xml) if to_hold else HoldEvidence(None, None, ())
    for r in parsed.rows:
        if r.get("txn_date") is None:
            undated += 1
            continue
        if r["txn_seq"] in to_hold:
            rejected += 1
            continue
        rows.append(r)
    facts = AmendmentFacts(
        accession=accession,
        owners=parsed.owners,
        date_of_original_submission=parsed.date_of_original_submission,
        filed=filed,
        accepted=accepted,
        rows=tuple(rows),
        text=filer_text(parsed.remarks, parsed.footnotes),
    )
    held = (
        stored
        if stored is not None
        else stored_rows_by_accession(conn, security_id, tenant_id=tenant_id)
    )
    link = link_amendment(facts, held, filed_by_accession, signal_codes, accepted_by_accession)
    common: dict[str, Any] = {"tenant": tenant_id, "sid": security_id, "acc": accession}
    stamp = "%(rec)s" if recorded_at is not None else "now()"
    if recorded_at is not None:
        common["rec"] = recorded_at
    with conn.cursor() as cur:
        # the filing as filed first, then its link + the system's decision (``write_link``)
        cur.execute(
            "INSERT INTO insider_amendment (tenant_id, security_id, accession, issuer_cik, issuer_name, "
            "owners, date_of_original_submission, period_of_report, remarks, footnotes, rows, "
            "derivative_count, filed, accepted, recorded_at) VALUES (%(tenant)s, %(sid)s, %(acc)s, "
            "%(icik)s, %(iname)s, %(owners)s, %(dos)s, %(por)s, %(remarks)s, %(fn)s, %(rows)s, %(nd)s, "
            f"%(filed)s, %(accepted)s, {stamp})",  # noqa: S608 — stamp is one of two literals
            {
                **common,
                "icik": parsed.issuer_cik,
                "iname": parsed.issuer_name,
                "owners": Json([{"cik": c, "name": n} for c, n in parsed.owners]),
                "dos": parsed.date_of_original_submission,
                "por": parsed.period_of_report,
                "remarks": parsed.remarks,
                "fn": Json(list(parsed.footnotes)),
                "rows": Json([_json_row(r) for r in rows]),
                "nd": parsed.derivative_count,
                "filed": filed,
                "accepted": accepted,
            },
        )
        write_link(
            cur,
            tenant_id=tenant_id,
            security_id=security_id,
            accession=accession,
            link=link,
            signal_codes=signal_codes,
            accepted=accepted,
            rejected=rejected,
            via="ingest",
            recorded_at=recorded_at,
        )
    # the held rows, in the same transaction as the record and its link. Printed only when the row
    # is NEW to the hold table (a 4/A is stored once, so that is its one print). No change stamp:
    # the read never applies a held 4/A row.
    for r in parsed.rows:
        seq = r["txn_seq"]
        if r.get("txn_date") is None or seq not in to_hold:
            continue  # quiet: not a held row
        if write_hold(
            conn,
            tenant_id=tenant_id,
            security_id=security_id,
            accession=accession,
            txn_seq=seq,
            form=HOLD_FORM_4A,
            reason=to_hold[seq],
            row=r,
            evidence=evidence,
            filed=filed,
            accepted=accepted,
            recorded_at=recorded_at,
        ):
            why = hold_reason_text(r, accession, to_hold[seq], xml, accepted)
            print(hold_line(HOLD_FORM_4A, accession, seq, r, why))
    return AmendmentIngest(
        accession=accession,
        issuer_cik=parsed.issuer_cik,
        link=link,
        rejected=rejected,
        rows=len(rows),
        undated=undated,
        supersede_undated=supersede_dates(facts.text) == frozenset(),
    )


@dataclass
class AmendmentLegResult:
    """The 4/A leg's outcome for one security."""

    stored: list[AmendmentIngest] = field(default_factory=list)
    other_issuer: list[AmendmentIngest] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(
        default_factory=list
    )  # (accession, reason) — unparseable

    @property
    def pending(self) -> int:
        """Stored tonight and NOT settled by the system (an ambiguous link with no settling pick,
        or an unresolved row match)."""
        return sum(
            1
            for a in self.stored
            if a.link is not None
            and a.link.status == STATUS_PENDING
            and not pick_settles(a.link.pick)
        )


def accepted_times(filings: Collection[Mapping[str, str]]) -> dict[str, datetime]:
    """``accession -> SEC acceptance`` from enumerated submissions rows (``filings_of``'s shape),
    with no request. Only a listed time ``ingest.edgar.acceptance.trusted_listed`` trusts is kept;
    an untrusted one is left out, so the linker's order test falls back to filing dates rather than
    refuse a real original.
    """
    out: dict[str, datetime] = {}
    for f in filings:
        at = trusted_listed(f.get("accepted"), f.get("filed"))
        if at is not None:
            out[f["accession"]] = at
    return out


def filed_dates(
    filings: Collection[Mapping[str, str]], skips: SkipReporter | None = None, *, form: str = "4"
) -> dict[str, date]:
    """``accession -> filing date`` from enumerated submissions rows (``filings_of``'s shape, all of one
    ``form``). A row with no readable date is reported to ``skips`` and left out of the map; its filing is
    still read."""
    out: dict[str, date] = {}
    for f in filings:
        filed = filed_or_report(f.get("filed"), skips, accession=f.get("accession"), form=form)
        if filed is not None and f.get("accession") is not None:
            out[f["accession"]] = filed
    return out


def report_undated(
    skips: SkipReporter, undated: int, accession: str, *, form: str, filed: str | None
) -> None:
    """Report a Form 4 or 4/A read without ``undated`` of its trades; nothing when none was left out."""
    if undated:
        left = "1 trade" if undated == 1 else f"{undated} trades"
        skips.skip(
            FORM4_ROWS_UNDATED,
            accession,
            f"{left} left out: no transaction date",
            form=form,
            filed=filed,
        )


def ingest_amendments(
    conn: psycopg.Connection,
    client: Any,
    security_id: UUID,
    cik: str,
    ticker: str | None,
    submissions: Mapping[str, Any],
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    skips: SkipReporter | None = None,
    tolerable: Callable[[Exception], bool] | None = None,
    signal_codes: Collection[str] | None = None,
    acceptance: AcceptanceTally | None = None,
) -> AmendmentLegResult:
    """The 4/A leg for one security: every 4/A in its submissions feed not yet stored is fetched,
    parsed, screened, linked and stored, oldest first. A filing not stored, or stored without a trade,
    is reported to ``skips``. ``tolerable`` decides which errors are one filing's; anything else raises.
    Run after the Form 4 leg, so same-night originals are stored before linking.
    """
    result = AmendmentLegResult()
    if skips is None:
        skips = SkipTally().reporter(security_id=security_id, ticker=ticker)
    amendments = filings_of(dict(submissions), AMENDMENT_FORM)
    if not amendments:
        return result
    amended_on = filed_dates(amendments, skips, form=AMENDMENT_FORM)
    seen = existing_amendment_accessions(conn, security_id, tenant_id=tenant_id)
    todo = [f for f in amendments if f["accession"] not in seen]
    if not todo:
        return result
    originals = filings_of(dict(submissions), "4")
    filed_by = filed_dates(originals, skips)
    accepted_by = accepted_times(originals)  # the linker's order test reads the SAME index
    # the stored Form 4 rows, read ONCE (the Form 4 leg above already appended tonight's originals)
    held = stored_rows_by_accession(conn, security_id, tenant_id=tenant_id)
    codes = frozenset(signal_codes) if signal_codes is not None else default_signal_codes()
    for f in reversed(todo):  # the feed is newest-first
        acc = f["accession"]
        url = form4_doc_url(cik, acc, f["primary_doc"])
        doc = f["primary_doc"].rsplit("/", 1)[-1]
        try:
            xml = client.get_text(url, f"forms/{acc}/{doc}")
            resolved = resolve_filing_acceptance(client, cik, f)
            one = ingest_form4a(
                conn,
                security_id,
                xml,
                acc,
                member_cik=cik,
                filed_by_accession=filed_by,
                accepted_by_accession=accepted_by,
                filed=amended_on.get(acc),  # None: stored without a filing date, and reported
                accepted=resolved.at,
                tenant_id=tenant_id,
                stored=held,
                signal_codes=codes,
            )
        except Exception as e:
            # tolerated only BEFORE this filing's first write: parse + link run before either INSERT
            if tolerable is None or not tolerable(e):
                raise
            result.skipped.append((acc, clip_reason(e)))
            skips.skip(FORM4_UNPARSEABLE, acc, e, form=AMENDMENT_FORM, filed=f.get("filed"))
            continue
        if one.other_issuer:
            result.other_issuer.append(one)
            why = (
                f"4/A about issuer CIK {one.issuer_cik}, not this security "
                "(the member is its reporting owner)"
            )
            skips.skip(
                FORM4_OTHER_ISSUER,
                acc,
                why,
                form=AMENDMENT_FORM,
                filed=f.get("filed"),
                other_cik=one.issuer_cik,
            )
            continue
        result.stored.append(one)
        report_undated(skips, one.undated, acc, form=AMENDMENT_FORM, filed=f.get("filed"))
        if one.supersede_undated:
            skips.skip(
                FORM4A_SUPERSEDE_UNDATED,
                acc,
                "it says it replaces an earlier amendment, and no date was read in that sentence",
                form=AMENDMENT_FORM,
                filed=f.get("filed"),
            )
        if acceptance is not None:
            acceptance.add(resolved)  # counted once the 4/A is stored
    return result

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from typing import Any, NamedTuple
from uuid import UUID
from xml.etree.ElementTree import Element

import psycopg
from psycopg.types.json import Json

from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.coerce import to_float
from domain.insider_holds import SECTION_16_EPOCH_YEAR, accession_filing_year
from domain.market_time import market_date_of

# A Form 4 transactionDate is a calendar date ('YYYY-MM-DD'). Some filing agents append a UTC offset
# or a time/'Z' suffix, which ``date.fromisoformat`` rejects. The leading ``YYYY-MM-DD`` is the
# trade date the filer stated; the suffix is discarded, never used to shift the date.
# ``datetime.fromisoformat().date()`` is not a safe substitute: it rejects 'YYYY-MM-DDZ' and
# misreads a bare '-05:00' as a 5 a.m. time.
_ISO_DATE_PREFIX = re.compile(r"\d{4}-\d{2}-\d{2}")

# --- the transaction-date sanity bound ------------------------------------------------------------
# Some filings state a transaction date that cannot be true (a leading-zero year, or a year after
# the filing); real examples are committed as fixtures and pinned in ``tests/ingest/test_form4.py``.
# This is filer error, so no corrected date is invented (invariant #3; ``periodOfReport`` is not
# this row's date and can be corrupt too). The row is HELD (``insider_txn_hold``, see
# ``write_hold``) and printed once; the filing's other rows still store (invariant #9).
#
# The bound is STRUCTURAL, from the filing's own identity, never an ambient clock or a tuned
# constant:
#
# LOWER: Section 16 reporting was created by the Securities Exchange Act of 1934; no reportable
# transaction predates it. Not EDGAR's electronic-filing era: later filings legitimately report
# older transactions.
#
# UPPER: an accession ``NNNNNNNNNN-YY-NNNNNN`` names its filing year, and a Form 4 reports a
# transaction that already occurred, so the transaction cannot fall in a later year. Judged from the
# accession alone, so the repair tools, which hold only the accession, apply it unchanged.
#
# AFTER ITS OWN FILING: when the SEC acceptance is known, a transaction dated after the acceptance's
# market date cannot be true either, unless the filer, in a time zone ahead of New York, signed on
# that later date: the row is held only when it is also after the filing's last readable signature
# date. With no acceptance only the two year conditions apply.
# ``pipeline.repair_impossible_txn_dates`` (which DELETES stored rows) calls the rule without an
# acceptance, so it never deletes an after-filing row; those are held, and the read decides when
# they count (``domain.insider_holds``).
#
# The two YEAR pieces live in ``domain.insider_holds`` (the read judges a held row with them, and
# the domain never imports the ingest); the rule has one statement, ``implausible_txn_date_code``.
_SECTION_16_EPOCH_YEAR = SECTION_16_EPOCH_YEAR  # the 1934 Act created Section 16 reporting


# The rule's three outcomes as CODES — the ``reason`` a held row carries (``insider_txn_hold``, migration 0082,
# whose CHECK lists them).
HOLD_YEAR_BEFORE_1934 = "year_before_1934"
HOLD_YEAR_AFTER_FILING_YEAR = "year_after_filing_year"
HOLD_AFTER_FILING = "after_filing"

# the ``form`` a held row carries: a Form 4's own row, or a row of a Form 4/A
HOLD_FORM_4 = "4"
HOLD_FORM_4A = "4/A"


def _aware(at: datetime) -> datetime:
    """A naive acceptance read as UTC (no engine returns one)."""
    return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)


def _after_filing(txn_date: date, accepted: datetime | None, signature_date: date | None) -> bool:
    """The third condition: the acceptance is known, the date is after the acceptance's market date AND (when
    the filing has a readable signature date) after it."""
    if accepted is None or txn_date <= market_date_of(_aware(accepted)):
        return False
    return signature_date is None or txn_date > signature_date


def implausible_txn_date_code(
    txn_date: date,
    accession: str,
    *,
    accepted: datetime | None = None,
    signature_date: date | None = None,
) -> str | None:
    """THE ONE RULE, as a code: why this transaction date cannot be true (a ``HOLD_*`` code), or
    ``None`` when it is plausible. Derivation: the block comment above. ``accepted`` = the SEC
    acceptance (``None``: only the two year conditions); ``signature_date`` = the last readable
    signature date."""
    if txn_date.year < _SECTION_16_EPOCH_YEAR:
        return HOLD_YEAR_BEFORE_1934
    filing_year = accession_filing_year(accession)
    if filing_year is not None and txn_date.year > filing_year:
        return HOLD_YEAR_AFTER_FILING_YEAR
    if _after_filing(txn_date, accepted, signature_date):
        return HOLD_AFTER_FILING
    return None


def implausible_txn_date(
    txn_date: date,
    accession: str,
    *,
    accepted: datetime | None = None,
    signature_date: date | None = None,
) -> str | None:
    """Why this transaction date cannot be true, in words, or ``None`` when it is plausible.

    The ONE rule (``implausible_txn_date_code``) — imported by the ingest (which HOLDS the row instead of
    storing it), ``pipeline.backfill_insider_holds`` (which holds the rows an earlier ingest dropped) and
    ``pipeline.repair_impossible_txn_dates`` (which deletes rows already stored), so the live bound and the
    repairs can never disagree.
    """
    code = implausible_txn_date_code(
        txn_date, accession, accepted=accepted, signature_date=signature_date
    )
    if code == HOLD_YEAR_BEFORE_1934:
        return (
            f"year {txn_date.year:04d} predates the Securities Exchange Act of "
            f"{_SECTION_16_EPOCH_YEAR} — Section 16 reporting did not exist"
        )
    if code == HOLD_YEAR_AFTER_FILING_YEAR:
        return (
            f"postdates the accession's filing year {accession_filing_year(accession)} — a Form 4 "
            "reports a transaction that has already occurred"
        )
    if code == HOLD_AFTER_FILING and accepted is not None:
        signed = f", signed {signature_date.isoformat()}" if signature_date is not None else ""
        return (
            f"postdates its own filing (accepted on {market_date_of(_aware(accepted)).isoformat()}"
            f"{signed}) — a Form 4 reports a transaction that has already occurred"
        )
    return None


def held_rows(
    rows: Sequence[Mapping[str, Any]],
    accession: str,
    *,
    accepted: datetime | None = None,
    signature_date: date | None = None,
) -> dict[int, str]:
    """``{position in the filing: reason code}`` for each parsed row the rule refuses: the one
    reading of "which rows of this filing are held". The position is the ingest's ``txn_seq``
    (``parse_form4``'s order). A row with no transaction date is not in it.
    """
    out: dict[int, str] = {}
    for i, t in enumerate(rows):
        if t.get("txn_date") is None:
            continue  # quiet: this rule judges dates only, and a missing date is not an impossible one
        code = implausible_txn_date_code(
            t["txn_date"], accession, accepted=accepted, signature_date=signature_date
        )
        if code is not None:
            out[i] = code
    return out


def signature_date_of(xml: str) -> date | None:
    """The filing's LAST ``<ownerSignature><signatureDate>`` as a date, or ``None`` when it has none or it is
    not a readable date (the after-filing condition then reads the acceptance alone)."""
    try:
        text = hold_evidence(xml).signature_date
        return _txn_date(text) if text else None
    except (ET.ParseError, ValueError):
        return None  # quiet: the check then reads the acceptance time alone


def filing_held_rows(
    rows: Sequence[Mapping[str, Any]], accession: str, xml: str, accepted: datetime | None
) -> dict[int, str]:
    """``held_rows`` for one filing, as the ingest (Form 4 and 4/A) and the backfill read it: the signature
    date is read from the document only when a row is dated after the acceptance's market date (the one case
    it can change)."""
    sig: date | None = None
    if accepted is not None:
        day = market_date_of(_aware(accepted))
        if any(t.get("txn_date") is not None and t["txn_date"] > day for t in rows):
            sig = signature_date_of(xml)
    return held_rows(rows, accession, accepted=accepted, signature_date=sig)


def _txn_date(raw: str | None) -> date | None:
    """Parse a Form 4 transaction date, tolerating a spurious trailing tz-offset / time suffix.

    Returns ``None`` for an empty value. A value with no ISO date prefix goes to
    ``date.fromisoformat``, so a malformed date still raises ``ValueError`` (the ingest leg skips
    and counts that filing).
    """
    if not raw:
        return None
    s = raw.strip()
    m = _ISO_DATE_PREFIX.match(s)
    return date.fromisoformat(m.group(0) if m else s)


def _role(rel: Element | None) -> str | None:
    if rel is None:
        return None
    title = rel.findtext("officerTitle")
    if title:
        return title
    flags = []
    if rel.findtext("isDirector") in ("1", "true"):
        flags.append("Director")
    if rel.findtext("isOfficer") in ("1", "true"):
        flags.append("Officer")
    if rel.findtext("isTenPercentOwner") in ("1", "true"):
        flags.append("10% owner")
    return ", ".join(flags) or None


def _aff_10b5_1(root: ET.Element) -> bool | None:
    """The filing's Rule 10b5-1 checkbox (``<aff10b5One>``): True = a planned trade, False = present
    and clear (discretionary), None = UNKNOWN (absent, as on older filings, or unparseable). Absence
    never collapses to False: that would invent a fact (invariant #3). Document-level, so it stamps
    every row of the filing.
    """
    raw = root.findtext("aff10b5One")
    if raw is None:
        return None  # pre-2023 filing / no checkbox — UNKNOWN, never "not planned"
    v = raw.strip().lower()
    if v in ("1", "true"):
        return True
    if v in ("0", "false"):
        return False
    return None  # an unparseable value is unknown, not a guess


def _direct_indirect(t: Element) -> str | None:
    """The transaction's ``<ownershipNature><directOrIndirectOwnership>``: ``'D'`` (the reporting person's own
    shares) or ``'I'`` (held through a fund, trust, spouse, ...). Anything else — absent, empty, a value the
    SEC schema does not define — is ``None`` (unknown), never a guess: the joint-report rule
    (``domain/insider_joint_reports.py``) never merges a row without it."""
    raw = (t.findtext("ownershipNature/directOrIndirectOwnership/value") or "").strip().upper()
    return raw if raw in ("D", "I") else None


def _shares_owned_after(t: Element) -> float | None:
    """The transaction's ``<sharesOwnedFollowingTransaction>`` — the holding the trade left — or ``None`` when
    absent or not a number. Tolerant on purpose: it is evidence for the joint-report rule only, so a
    malformed value costs the row its evidence (it then never merges), never the filing its ingest.
    """
    raw = (t.findtext("postTransactionAmounts/sharesOwnedFollowingTransaction/value") or "").strip()
    try:
        v = float(raw) if raw else None
    except ValueError:
        return None  # quiet: the trade is kept; the joint-report rule never merges it
    return v if v is not None and math.isfinite(v) else None


def _text(raw: str | None) -> str | None:
    """Whitespace-collapsed text, ``None`` when empty — the filer's words as stated (never rewritten)."""
    s = " ".join((raw or "").split())
    return s or None


def _ownership_nature(el: Element) -> str | None:
    """The element's ``<ownershipNature><natureOfOwnership>`` ("By Spouse"): the filer's own
    statement of WHOSE shares it reports, or ``None`` when the filing states none.
    """
    return _text(el.findtext("ownershipNature/natureOfOwnership/value"))


def _footnotes_cited(el: Element, footnotes: dict[str, str]) -> list[str]:
    """The text of every footnote ``el`` cites (any ``<footnoteId>`` inside it — on the shares, the price, the
    nature, ...), in first-reference order, each once; a cited id the filing does not define is skipped.
    ``[]`` = the transaction cites none.
    """
    seen: list[str] = []
    for f in el.iter("footnoteId"):
        fid = f.get("id")
        if fid and fid not in seen:
            seen.append(fid)
    return [footnotes[fid] for fid in seen if footnotes.get(fid)]


def _filing_natures(root: Element) -> list[str]:
    """Every INDIRECT ownership nature the filing states on its Table I transactions AND holdings, each once,
    in document order. The internal-transfer screen's linking evidence
    (``domain/insider_internal_transfers.py``); ``[]`` = the filing states none."""
    out: list[str] = []
    for el in root.findall("nonDerivativeTable/*"):
        if _direct_indirect(el) != "I":
            continue  # quiet: the owner's own shares have no indirect nature
        nature = _ownership_nature(el)
        if nature and nature not in out:
            out.append(nature)
    return out


def _norm_cik(raw: str | None) -> str | None:
    """Normalize an EDGAR CIK for identity comparison — strip whitespace + leading zeros ('0001773751' ->
    '1773751'). Both the issuer CIK and the owner CIK come from the SAME filing (identically padded), so this
    is belt-and-suspenders; it also lets a stored CIK compare equal to an unpadded one. Empty -> None.
    """
    if not raw:
        return None
    s = raw.strip().lstrip("0")
    return s or None


def parse_form4(xml: str) -> list[dict]:
    """Parse a Form 4 ownership document: one row per non-derivative transaction, with its raw
    ``txn_code`` ('P' = open-market purchase), filing-level identity and 10b5-1 flag, and the
    evidence fields the insider screens read. Each transaction is ONE row under the first
    ``<reportingOwner>``, so a joint filing never double-counts. Empty or absent values are
    ``None``.
    """
    root = ET.fromstring(xml)
    owner = root.findtext("reportingOwner/reportingOwnerId/rptOwnerName")
    owner_cik = _norm_cik(root.findtext("reportingOwner/reportingOwnerId/rptOwnerCik"))
    issuer_name = root.findtext("issuer/issuerName")
    issuer_cik = _norm_cik(root.findtext("issuer/issuerCik"))
    # filing-level foreign trading symbol (the issuer's own dual-listed tell), stamped onto every
    # row for the ADR/dual-listed mis-attribution screen. Empty/absent -> None (a US issuer declares
    # none).
    issuer_fsym = (root.findtext("issuer/issuerForeignTradingSymbol") or "").strip() or None
    # filing-level trading symbol the FILER named, verbatim (trimmed; empty -> None).
    issuer_tsym = (root.findtext("issuer/issuerTradingSymbol") or "").strip() or None
    role = _role(root.find("reportingOwner/reportingOwnerRelationship"))
    aff = _aff_10b5_1(root)  # filing-level -> stamped onto every row below
    footnotes = {
        f.get("id"): text
        for f in root.findall("footnotes/footnote")
        if f.get("id") and (text := _text("".join(f.itertext())))
    }
    natures = _filing_natures(root)  # filing-level -> stamped onto every row below

    txns: list[dict] = []
    for t in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        shares = to_float(t.findtext("transactionAmounts/transactionShares/value"))
        price = to_float(t.findtext("transactionAmounts/transactionPricePerShare/value"))
        d = t.findtext("transactionDate/value")
        # PER-TRANSACTION security title: home-market ordinary shares vs American Depositary Shares.
        # It separates a mis-filed foreign line from the ADR we hold; per-row because ONE filing can
        # carry both. Empty/absent -> None.
        title = (t.findtext("securityTitle/value") or "").strip() or None
        txns.append(
            {
                "insider_name": owner,
                "insider_role": role,
                "txn_code": t.findtext("transactionCoding/transactionCode"),
                "shares": shares,
                "price": price,
                "usd": (shares or 0.0) * (price or 0.0),
                "txn_date": _txn_date(d),
                "acquired_disposed": t.findtext(
                    "transactionAmounts/transactionAcquiredDisposedCode/value"
                ),
                "aff_10b5_1": aff,  # filing-level; tri-state (True/False/None=unknown)
                # filing-level identity (stamped on every row) for the issuer-self screen;
                # issuer-self <=> rpt_owner_cik == issuer_cik
                "issuer_cik": issuer_cik,
                "issuer_name": issuer_name,
                "rpt_owner_cik": owner_cik,
                # the ADR/dual-listed screen inputs: per-txn title + filing-level foreign symbol
                "security_title": title,
                "issuer_foreign_symbol": issuer_fsym,
                # the filing's own issuerTradingSymbol
                "issuer_trading_symbol": issuer_tsym,
                # the per-txn ownership evidence: the joint-report rule's inputs
                "direct_indirect": _direct_indirect(t),
                "shares_owned_after": _shares_owned_after(t),
                # the filer's own words: the internal-transfer screen's linking evidence; a fresh
                # list per row (never shared)
                "ownership_nature": _ownership_nature(t),
                "txn_footnotes": _footnotes_cited(t, footnotes),
                "filing_natures": list(natures),
            }
        )
    return txns


class Form4Ingest(NamedTuple):
    """One filing's ingest outcome: rows appended, and rows the sanity bound refused that were
    NEWLY held by this call (a row already held counts 0). ``rejected`` lets a gate watch the
    aggregate; it never replaces the per-row print, because a rising counter reads as normal
    operation."""

    appended: int
    rejected: int


# --- THE HOLD -------------------------------------------------------------------------------------
# A row the rule refuses is written to ``insider_txn_hold`` instead of being dropped: the row as
# parsed, the filing's own words around it (transaction date text, period of report, signature date)
# and the filing date + acceptance the ingest resolved. It is NOT a fact and no corrected date is
# invented (invariant #3). The insider read decides when a held row counts
# (``domain.insider_holds.resolve_holds``).


class HoldEvidence(NamedTuple):
    """What the filing itself says around a held row — TEXT, as filed (surrounding whitespace
    trimmed, an empty element = ``None``), never parsed into a date: each can itself be a typo, so
    they are evidence for a later decision, never a correction.
    """

    period_of_report: str | None
    # the LAST ``<ownerSignature><signatureDate>`` when there are several
    signature_date: str | None
    # each non-derivative transaction's date text, in ``parse_form4`` order
    txn_dates: tuple[str | None, ...]


def _as_filed(raw: str | None) -> str | None:
    s = (raw or "").strip()
    return s or None


def hold_evidence(xml: str) -> HoldEvidence:
    """Read a filing's hold evidence from its ownership document. A second, separate read on purpose:
    ``parse_form4``'s rows are exactly what is stored (in ``fact_insider_txn`` and in a 4/A record's ``rows``),
    so nothing new may ride them — and this runs only for a filing with a row to hold."""
    root = ET.fromstring(xml)
    signed = [
        s for el in root.findall("ownerSignature") if (s := _as_filed(el.findtext("signatureDate")))
    ]
    return HoldEvidence(
        period_of_report=_as_filed(root.findtext("periodOfReport")),
        signature_date=signed[-1] if signed else None,
        txn_dates=tuple(
            _as_filed(t.findtext("transactionDate/value"))
            for t in root.findall("nonDerivativeTable/nonDerivativeTransaction")
        ),
    )


def _json_value(v: Any) -> Any:
    """One parsed value as JSON: a date as ISO text, a non-finite number as its text (JSON has no NaN — a held
    row must never cost its filing the ingest), everything else verbatim."""
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float) and not math.isfinite(v):
        return str(v)
    return v


def hold_row(t: Mapping[str, Any], txn_date_as_filed: str | None) -> dict[str, Any]:
    """The ``row`` a hold stores: the parsed row as ``parse_form4`` returned it (dates as ISO text) plus
    ``txn_date_as_filed``, the text of the filing's own ``<transactionDate>`` element."""
    out = {k: _json_value(v) for k, v in t.items()}
    out["txn_date_as_filed"] = txn_date_as_filed
    return out


def write_hold(
    conn: psycopg.Connection,
    *,
    tenant_id: UUID,
    security_id: UUID,
    accession: str,
    txn_seq: int,
    form: str,
    reason: str,
    row: Mapping[str, Any],
    evidence: HoldEvidence,
    filed: date | None,
    accepted: datetime | None,
    recorded_at: datetime | None = None,
) -> bool:
    """Append ONE held row in the caller's transaction (no commit here). Returns ``True`` when a row was
    written and ``False`` when this row is already held (``ON CONFLICT DO NOTHING`` on the table's natural key:
    a re-read never grows the table, and its caller prints nothing). ``recorded_at`` as the fact writers take
    it (``None`` = the database's ``now()``)."""
    as_filed = evidence.txn_dates[txn_seq] if 0 <= txn_seq < len(evidence.txn_dates) else None
    stamp = "%(rec)s" if recorded_at is not None else "now()"
    with conn.cursor() as cur:
        cur.execute(
            'INSERT INTO insider_txn_hold (tenant_id, security_id, accession, txn_seq, form, reason, "row", '
            "period_of_report_as_filed, signature_date_as_filed, filed, accepted, recorded_at) "
            "VALUES (%(tenant)s, %(sid)s, %(acc)s, %(seq)s, %(form)s, %(reason)s, %(row)s, %(por)s, "
            f"%(sig)s, %(filed)s, %(accepted)s, {stamp}) "  # noqa: S608 — stamp is one of two literals
            "ON CONFLICT (tenant_id, security_id, accession, txn_seq, form) DO NOTHING RETURNING id",
            {
                "tenant": tenant_id,
                "sid": security_id,
                "acc": accession,
                "seq": txn_seq,
                "form": form,
                "reason": reason,
                "row": Json(hold_row(row, as_filed)),
                "por": evidence.period_of_report,
                "sig": evidence.signature_date,
                "filed": filed,
                "accepted": accepted,
                "rec": recorded_at,
            },
        )
        return cur.fetchone() is not None


def hold_reason_text(
    t: Mapping[str, Any], accession: str, code: str, xml: str, accepted: datetime | None
) -> str:
    """The rule's words for one held row (``implausible_txn_date``), else its code."""
    sig = signature_date_of(xml) if code == HOLD_AFTER_FILING else None
    words = implausible_txn_date(t["txn_date"], accession, accepted=accepted, signature_date=sig)
    return words or code


def hold_line(form: str, accession: str, txn_seq: int, t: Mapping[str, Any], reason: str) -> str:
    """The ONE printed line a new hold gets (the ingest prints it only when ``write_hold`` wrote the row)."""
    kind = "insider txn" if form == HOLD_FORM_4 else f"insider {form} txn"
    return (
        f"  HELD {kind} {accession} seq={txn_seq} "
        f"{t.get('insider_name') or '?'} ({t.get('txn_code') or '?'}): "
        f"transactionDate {t['txn_date'].isoformat()} {reason}. "
        "The filing says this verbatim — the row is HELD (insider_txn_hold), not stored as a fact, and no "
        "corrected date is invented (#3)."
    )


def other_issuer_cik(xml: str, member_cik: str | None) -> str | None:
    """THE OTHER-ISSUER SCREEN: the filing's ``issuerCik`` when it is a DIFFERENT company from
    ``member_cik``, else ``None``. A company's submissions feed also lists filings it made as the
    reporting owner of another company's stock; those are not this security's insider flow.
    Keep-when-unknown: no member or issuer CIK is ``None``. An unparseable document raises
    ``ET.ParseError``.
    """
    member = _norm_cik(member_cik)
    issuer = _norm_cik(ET.fromstring(xml).findtext("issuer/issuerCik"))
    return issuer if member is not None and issuer is not None and issuer != member else None


def ingest_form4(
    conn: psycopg.Connection,
    security_id: UUID,
    xml: str,
    accession: str,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    recorded_at=None,
    accepted=None,
    member_cik: str | None = None,
    filed: date | None = None,
    dropped: list[int] | None = None,
) -> Form4Ingest:
    """Parse a Form 4 and append its transactions to ``fact_insider_txn`` (no commit here). ``filed``
    is evidence on a held row only; ``accepted`` is stamped on every row. A row the sanity bound refuses
    is HELD, never stored or clamped, and printed and counted only when newly held. ``dropped`` collects
    each row with no date. Another issuer's filing stores nothing.
    """
    count = 0
    rejected = 0
    if other_issuer_cik(xml, member_cik) is not None:
        return Form4Ingest(appended=0, rejected=0)
    rows = parse_form4(xml)
    # {txn_seq: reason code}: the rows the sanity bound refuses
    held = filing_held_rows(rows, accession, xml, accepted)
    # the filing's own words around a held row — read only for a filing with a row to hold
    evidence = hold_evidence(xml) if held else HoldEvidence(None, None, ())
    for i, t in enumerate(rows):
        if t["txn_date"] is None:
            if dropped is not None:
                dropped.append(i)
            continue
        if i in held:
            # HELD, never stored as a fact. Counted and printed only when the row is NEW to the hold
            # table, so a re-read of the same filing says nothing twice.
            if write_hold(
                conn,
                tenant_id=tenant_id,
                security_id=security_id,
                accession=accession,
                txn_seq=i,
                form=HOLD_FORM_4,
                reason=held[i],
                row=t,
                evidence=evidence,
                filed=filed,
                accepted=accepted,
                recorded_at=recorded_at,
            ):
                rejected += 1
                print(
                    hold_line(
                        HOLD_FORM_4,
                        accession,
                        i,
                        t,
                        hold_reason_text(t, accession, held[i], xml, accepted),
                    )
                )
            continue  # quiet: held in ``insider_txn_hold``, listed on Admin
        values = {
            "tenant_id": tenant_id,
            "security_id": security_id,
            "insider_name": t["insider_name"],
            "insider_role": t["insider_role"],
            "txn_code": t["txn_code"],
            "shares": t["shares"],
            "price": t["price"],
            "usd": t["usd"],
            "accession": accession,
            "valid_from": t["txn_date"],
            "txn_seq": i,  # position within the filing — distinguishes same-insider same-day txns
            # the filing's Rule 10b5-1 checkbox; NULL = unknown, never coerced to False
            "aff_10b5_1": t["aff_10b5_1"],
            # issuer + reporting-owner identity for the issuer-self screen
            # (rpt_owner_cik == issuer_cik => the company filed on itself)
            "issuer_cik": t["issuer_cik"],
            "issuer_name": t["issuer_name"],
            "rpt_owner_cik": t["rpt_owner_cik"],
            # the ADR/dual-listed screen inputs: the per-txn security title + the filing's foreign
            # trading symbol
            "security_title": t["security_title"],
            "issuer_foreign_symbol": t["issuer_foreign_symbol"],
            # the filing's own issuerTradingSymbol
            "issuer_trading_symbol": t["issuer_trading_symbol"],
            # the ownership evidence; a NULL row never merges as a joint report
            "direct_indirect": t["direct_indirect"],
            "shares_owned_after": t["shares_owned_after"],
            # the filer's own words; a NULL filing_natures links nothing as an internal transfer
            "ownership_nature": t["ownership_nature"],
            "txn_footnotes": t["txn_footnotes"],
            "filing_natures": t["filing_natures"],
        }
        if recorded_at is not None:
            values["recorded_at"] = recorded_at
        if accepted is not None:  # filing-level SEC acceptance datetime; NULL when unresolved (#9)
            values["accepted"] = accepted
        append_fact(conn, "fact_insider_txn", values)
        count += 1
    return Form4Ingest(appended=count, rejected=rejected)


def existing_accessions(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> set[str]:
    """The Form-4 accessions already HANDLED for (tenant, security), so the ingest skips them and
    a re-run appends nothing. Includes an accession with a Form 4 hold: a filing whose every row
    is held stores no fact, and holds are written in the same transaction as the good rows. Form
    4/A holds are not listed."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT accession FROM fact_insider_txn WHERE tenant_id = %(t)s AND security_id = %(s)s "
            "UNION "
            "SELECT accession FROM insider_txn_hold "
            "WHERE tenant_id = %(t)s AND security_id = %(s)s AND form = %(form)s",
            {"t": tenant_id, "s": security_id, "form": HOLD_FORM_4},
        )
        return {r["accession"] for r in cur.fetchall()}

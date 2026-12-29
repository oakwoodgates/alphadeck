"""SC 13D/G activist-stake ingest: one ``fact_activist_stake`` row per (subject security, filing).

Reads the subject's own submissions JSON, which lists every 13D/G filed about it across both
form-name eras. Every 13D/G-family filing is stored, not only the detector's cut (invariant #9).
Filer identity costs one cached document fetch per filing (``fetch_identity``); a failed fetch
stores the row with NULL filer and a later run re-versions it. ``valid_from`` is the filing's
public date (``acceptance.public_date``), never the in-document event date (invariant #1).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.session import DEFAULT_TENANT_ID
from domain.settings import get_settings
from ingest.edgar.acceptance import public_date
from ingest.edgar.form8k import filing_acceptance, filing_index_url
from ingest.edgar.submissions import SCHEDULE13_D_FORMS, form4_doc_url
from skips.kinds import SCHEDULE13_IDENTITY, SCHEDULE13_OUTBOUND, SCHEDULE13_STAKE_UNREAD
from skips.tally import SkipReporter


@dataclass(frozen=True)
class Schedule13Result:
    """One security's 13D/G ingest outcome. ``appended``: new filings stored; ``reversioned``:
    new versions of stored filings whose surface changed; ``identity_skipped``: filings whose
    identity read failed this run, kept with NULL filer; ``subject_skipped``: 13D-family filings
    that name another subject, so are not on this company's tape. Each such filing is also reported
    to the caller's ``SkipReporter``.
    """

    appended: int = 0
    reversioned: int = 0
    identity_skipped: int = 0
    subject_skipped: int = 0


def is_13d_family(form: str) -> bool:
    """13D-family (intent) vs 13G-family (passive) — the fire boundary AND the identity-depth
    boundary, decided on the exact form string across both naming eras."""
    return form in SCHEDULE13_D_FORMS


def _norm_cik(raw: str | None) -> str | None:
    """Normalize a captured CIK to EDGAR's canonical 10-digit form (deterministic compares across
    re-fetches); a non-numeric capture is discarded (None) rather than stored malformed."""
    s = (raw or "").strip()
    if not s.isdigit():
        return None
    return s.zfill(10)


def parse_structured_cover(xml_text: str, *, unread: list[str] | None = None) -> dict[str, Any]:
    """The structured-era 13D/G cover from the raw ``primary_doc.xml``: ``{filer_cik, filer_name,
    pct_owned, subject_cik}``.

    The first reporting person is the lead filer; its CIK falls back to the first ``cik`` element.
    ``pct_owned`` is the first numeric percent, else None; ``unread`` collects those not numbers.
    ``subject_cik`` is the cover's ``issuerCIK``. ``dateOfEvent`` is never read: a filing is known from its
    public date.
    """
    root = ET.fromstring(xml_text)
    filer_cik: str | None = None
    filer_name: str | None = None
    pct: float | None = None
    fallback_cik: str | None = None
    subject_cik: str | None = None
    for elem in root.iter():
        local = elem.tag.rsplit("}", 1)[-1]
        text = (elem.text or "").strip()
        if not text:
            continue  # quiet: an element with no text of its own
        if local == "reportingPersonName" and filer_name is None:
            filer_name = text
        elif local == "reportingPersonCIK" and filer_cik is None:
            filer_cik = _norm_cik(text)
        elif local == "issuerCIK" and subject_cik is None:
            subject_cik = _norm_cik(
                text
            )  # the schedule's TRUE subject (never confused with the filer)
        elif local == "cik" and fallback_cik is None:
            fallback_cik = _norm_cik(text)  # headerData filer credentials — the fallback id
        elif local == "percentOfClass" and pct is None:
            try:
                pct = float(text.rstrip("%").strip())
            except ValueError:
                pct = None  # a non-numeric percent field stays evidence-absent, never guessed
                if unread is not None:
                    unread.append(text)
    return {
        "filer_cik": filer_cik or fallback_cik,
        "filer_name": filer_name,
        "pct_owned": pct,
        "subject_cik": subject_cik,
    }


def parse_sgml_filed_by(txt: str) -> dict[str, Any]:
    """The classic-era filer identity ``{filer_cik, filer_name}`` from the SGML header's first
    ``FILED BY`` block, cut at a following ``SUBJECT COMPANY`` block so the subject's keys are never
    read as the filer's. No block: both None."""
    idx = txt.find("FILED BY")
    if idx < 0:
        return {"filer_cik": None, "filer_name": None}
    segment = txt[idx:]
    subj = segment.find("SUBJECT COMPANY")
    if subj >= 0:
        segment = segment[:subj]
    name: str | None = None
    cik: str | None = None
    for line in segment.splitlines():
        key, _, value = line.partition(":")
        k = key.strip()
        if k == "COMPANY CONFORMED NAME" and name is None:
            name = value.strip() or None
        elif k == "CENTRAL INDEX KEY" and cik is None:
            cik = _norm_cik(value)
        if name is not None and cik is not None:
            break
    return {"filer_cik": cik, "filer_name": name}


def parse_sgml_subject_cik(txt: str) -> str | None:
    """The classic-era 13D subject CIK from the SGML header's first ``SUBJECT COMPANY`` block, cut
    at a following ``FILED BY``, ``FILER:`` or ``REPORTING`` section so a filer's CIK is never read
    as the subject's. No block or no CIK: ``None``, and the caller keeps the row (invariant #9).
    """
    idx = txt.find("SUBJECT COMPANY")
    if idx < 0:
        return None
    segment = txt[idx + len("SUBJECT COMPANY") :]
    bounds = [segment.find(b) for b in ("FILED BY", "FILER:", "REPORTING") if segment.find(b) >= 0]
    if bounds:
        segment = segment[: min(bounds)]
    for line in segment.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "CENTRAL INDEX KEY":
            return _norm_cik(value)
    return None


def fetch_identity(
    client, cik: str | int, filing: dict[str, Any], *, unread: list[str] | None = None
) -> dict[str, Any] | None:
    """Fetch and parse one filing's filer identity, or ``None`` for a classic-era 13G (not fetched).

    The structured era reads the raw ``primary_doc.xml``; a classic-era 13D-family filing reads the
    ``{accession}.txt`` SGML header; both are cached under ``forms/``. The dict carries
    ``subject_cik`` (None when unresolved). Raises on a fetch or parse failure; the caller stores
    the row with NULL identity. ``unread``: ``parse_structured_cover``'s."""
    primary_doc = filing.get("primary_doc") or ""
    accession = filing["accession"]
    if primary_doc.lower().endswith(".xml"):
        doc = primary_doc.rsplit("/", 1)[-1]
        xml = client.get_text(
            form4_doc_url(cik, accession, primary_doc), f"forms/{accession}/{doc}"
        )
        return parse_structured_cover(xml, unread=unread)
    if is_13d_family(filing["form"]):
        nodash = accession.replace("-", "")
        url = f"{get_settings().sec_archives_base}/{int(cik)}/{nodash}/{accession}.txt"
        txt = client.get_text(url, f"forms/{accession}/{accession}.txt")
        return {
            **parse_sgml_filed_by(txt),
            "pct_owned": None,
            "subject_cik": parse_sgml_subject_cik(txt),
        }
    return None  # classic-era 13G: out of the bounded identity depth — NULL filer by design


def existing_schedule13(
    conn: psycopg.Connection, security_id: UUID, *, tenant_id: UUID = DEFAULT_TENANT_ID
) -> dict[str, dict[str, Any]]:
    """The LATEST stored version of each 13D/G accession for (tenant, security) — the compare
    surface (form / filed / filer / pct / other subject) the append-if-changed reads. Accession is
    the filing identity; the latest version per accession is what the as-of read would return at now, so
    "unchanged vs latest" == "the tape already says this"."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT ON (accession) accession, form, filed, filer_cik, filer_name, "
            "pct_owned, accepted, other_subject_cik FROM fact_activist_stake WHERE tenant_id = %s AND security_id = %s "
            "ORDER BY accession, recorded_at DESC, id DESC",
            (tenant_id, security_id),
        )
        return {r["accession"]: r for r in cur.fetchall()}


def _pct(value: Any) -> float | None:
    return None if value is None else float(value)


def ingest_schedule13(
    conn: psycopg.Connection,
    security_id: UUID,
    cik: str | int,
    filings: list[dict[str, Any]],
    client,
    *,
    tenant_id: UUID = DEFAULT_TENANT_ID,
    recorded_at=None,
    skips: SkipReporter | None = None,
    cache_dir: Path | None = None,
    own_ciks: Collection[str] = (),
) -> Schedule13Result:
    """Append-if-changed the 13D/G tape for one subject security; no commit here.

    ``filings`` is ``submissions.schedule13_filings`` output. A row with no filer is retried. A
    13D-family filing naming another subject is skipped; one already stored gets a version with
    ``other_subject_cik``, so every read skips it (``db.set_aside``). One about another of
    ``own_ciks`` is left to that CIK's feed. ``recorded_at`` is a test seam."""
    existing = existing_schedule13(conn, security_id, tenant_id=tenant_id)
    result_appended = 0
    result_reversioned = 0
    identity_skipped = 0
    subject_skipped = 0
    owner_cik = _norm_cik(str(cik))  # this feed's owner (the security we are ingesting FOR)
    lineage = {_norm_cik(str(c)) for c in own_ciks}
    for f in filings:
        filed = date.fromisoformat(f["filed"])
        prior = existing.get(f["accession"])
        unread: list[str] = []  # the cover's percents that are not numbers
        if prior is not None and (
            prior["filer_cik"] or prior["filer_name"] or prior["other_subject_cik"]
        ):
            # identity already on the tape — reuse it (no fetch; nothing to resolve)
            identity: dict[str, Any] | None = {
                "filer_cik": prior["filer_cik"],
                "filer_name": prior["filer_name"],
                "pct_owned": _pct(prior["pct_owned"]),
                "subject_cik": prior["other_subject_cik"],
            }
        else:
            try:
                identity = fetch_identity(client, cik, f, unread=unread)
            except Exception as e:  # noqa: BLE001 — one filing's identity failure, never the leg's
                identity = None
                identity_skipped += 1
                if skips is not None:
                    skips.skip(SCHEDULE13_IDENTITY, f["accession"], e, form=f["form"], filed=filed)
        filer_cik = identity["filer_cik"] if identity else None
        filer_name = identity["filer_name"] if identity else None
        pct_owned = identity.get("pct_owned") if identity else None
        # EDGAR lists a schedule in both the filer's and the subject's feed. A 13D-family filing
        # naming another subject was filed BY this feed's owner and belongs on that subject's tape.
        # An unresolved subject keeps the row (invariant #9). 13G-family fires nothing; not checked.
        subj = _norm_cik(identity.get("subject_cik")) if identity else None
        other_subject = subj if is_13d_family(f["form"]) and subj != owner_cik else None
        if other_subject is not None:
            subject_skipped += 1
            if skips is not None:
                skips.skip(
                    SCHEDULE13_OUTBOUND,
                    f["accession"],
                    f"subject {other_subject} is not the feed owner {owner_cik} (the owner is the filer)",
                    form=f["form"],
                    filed=filed,
                    other_cik=other_subject,
                )
            if prior is None or other_subject in lineage:
                continue  # quiet: counted just above; nothing stored to correct, or its own feed stores it
        elif unread and skips is not None:
            skips.skip(
                SCHEDULE13_STAKE_UNREAD,
                f["accession"],
                "the percent of class on the cover is not a number",
                form=f["form"],
                filed=filed,
            )
        if prior is not None and (
            prior["form"] == f["form"]
            and prior["filed"] == filed
            and prior["filer_cik"] == filer_cik
            and prior["filer_name"] == filer_name
            and _pct(prior["pct_owned"]) == pct_owned
            and prior["other_subject_cik"] == other_subject
        ):
            continue  # quiet: the stored row already says this
        accepted = filing_acceptance(f, filed, prior, cache_dir)
        values = {
            "tenant_id": tenant_id,
            "security_id": security_id,
            "form": f["form"],
            "filer_cik": filer_cik,
            "filer_name": filer_name,
            "pct_owned": pct_owned,
            "other_subject_cik": other_subject,
            "accession": f["accession"],
            "filed": filed,
            "accepted": accepted,
            "source_ref": filing_index_url(cik, f["accession"]),
            # the public date: the trusted acceptance's market-time date, else the filing date;
            # never the in-document event date
            "valid_from": public_date(accepted, filed),
        }
        if recorded_at is not None:
            values["recorded_at"] = recorded_at
        append_fact(conn, "fact_activist_stake", values)
        if prior is None:
            result_appended += 1
        else:
            result_reversioned += 1
    return Schedule13Result(
        appended=result_appended,
        reversioned=result_reversioned,
        identity_skipped=identity_skipped,
        subject_skipped=subject_skipped,
    )

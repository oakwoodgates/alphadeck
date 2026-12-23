"""Correct stored share counts whose cover date is a filer's typo (``cover_after_filing``,
imported).

A version dated after the filing it cites is a typo (``correct``: a corrected version from the cited
filing's own cover row is appended) or a later filing's count (``later_filing``: listed, nothing
written). Ratified, unmatched and unjudged facts are listed only; data tenant only, steward-decided
facts untouched. Dry run (default) is read-only and cache-only unless ``--live``; ``--apply`` takes
the repair lock.
"""

from __future__ import annotations

import argparse
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from db.bitemporal import append_fact
from db.change_stamp import mark_changed
from db.session import connect
from domain.market_time import market_today
from domain.platform_values import is_steward_email
from domain.scopes import require_write_tenant
from ingest.edgar.client import EdgarClient
from ingest.edgar.converts import clean_filing_text
from ingest.edgar.extract import companyfacts_url, cover_after_filing, screen_cover_rows
from ingest.edgar.submissions import fetch_submissions, listings
from ingest.shares import count_publication
from pipeline import platform_repair_guard as guard
from pipeline.run_lock import repair_lock_or_exit
from repositories import data_repair_repo

_log = logging.getLogger("alphadeck.repair_shares_cover_dates")

TOOL = "repair_shares_cover_dates"
TABLE = "fact_shares_outstanding"

# Provenance lives beside the other repairs' (the repo's gitignored data/ == the container's /data).
_DEFAULT_LOG_DIR = Path(__file__).resolve().parents[2] / "data" / "repairs"

# A fact's status (its latest version, judged by the rule).
CORRECT = "correct"  # a date typo on a machine-applied count: --apply appends the correction
CORRECTED = (
    "corrected"  # its latest version is on or before its filing (an earlier --apply): nothing to do
)
OPERATOR = "operator"  # a date typo the operator ratified: listed, re-ratified in the Workbench
NO_CORRECTION = "no_correction"  # a date typo whose cited filing has no single cover row of its own
LATER_FILING = (
    "later_filing"  # a later filing's genuine count under an earlier filing's URL: nothing written
)
ORIGIN_UNKNOWN = "origin_unknown"  # the count matches no companyfacts cover row: cannot tell
NOT_JUDGED = (
    "not_judged"  # the cited filing is not in the documents read (or the URL names no accession)
)
# a steward decision names a version of the fact (or one is set aside): listed, never written
STEWARD = guard.STEWARD
# the row is outside the data tenant: listed, never judged, never written
OUTSIDE = guard.OUTSIDE
STATUSES = (
    CORRECT,
    CORRECTED,
    OPERATOR,
    NO_CORRECTION,
    LATER_FILING,
    ORIGIN_UNKNOWN,
    NOT_JUDGED,
    STEWARD,
    OUTSIDE,
)
# the statuses that count as "a version dated after the filing it cites" in the summary
_DATED_AFTER = (CORRECT, CORRECTED, OPERATOR, NO_CORRECTION, LATER_FILING, ORIGIN_UNKNOWN)

# ``https://www.sec.gov/Archives/edgar/data/<cik>/<18-digit accession>/<document>``
_REF_RE = re.compile(r"/edgar/data/(\d+)/(\d{18})/([^/?#]+)")


@dataclass(frozen=True)
class Filing:
    """The cited filing's dates: SEC's filing date (what the rule judges) and its listed acceptance (evidence)."""

    filed: date
    accepted: str  # SEC's raw acceptanceDateTime ("" when only companyfacts knew the filing)
    form: str
    source: str  # "submissions" | "companyfacts"


@dataclass
class Fact:
    """One logical shares fact (one ``source_ref``) with a version dated after its filing, or not judged."""

    security_id: UUID
    ticker: str | None
    source_ref: str
    accession: str | None
    status: str
    bad: list[
        dict[str, Any]
    ]  # the versions dated after the filing, oldest first ([] when not judged)
    latest: dict[str, Any]  # the version the read picks today (latest recorded_at)
    filing: Filing | None = None
    why: str = ""
    origin: str = ""  # the companyfacts cover row(s) the latest count came from
    corrected_shares: float | None = None
    corrected_asof: date | None = None
    cover_line: str | None = None  # the cited filing's own cover sentence (display-only evidence)
    appended_id: UUID | None = None
    # (accession, acceptance) of the filing whose cover carries the corrected count
    publication: tuple[str | None, datetime | None] = (None, None)


@dataclass
class RepairResult:
    facts: list[Fact] = field(default_factory=list)
    versions_scanned: int = 0
    rows_before: int = 0
    rows_after: int = 0
    applied: bool = False
    fetched: int = 0  # documents fetched under --live

    def with_status(self, status: str) -> list[Fact]:
        return [f for f in self.facts if f.status == status]


def parse_source_ref(url: str) -> tuple[int, str, str] | None:
    """(cik, accession ``0001234567-26-012345``, document) from an EDGAR archive URL; ``None`` when it names none."""
    m = _REF_RE.search(url or "")
    if m is None:
        return None
    raw = m.group(2)
    return int(m.group(1)), f"{raw[:10]}-{raw[10:12]}-{raw[12:]}", m.group(3)


def _load(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # quiet: a fact it would judge is listed with its reason
        return None


class Docs:
    """The company documents the rule reads: the EDGAR cache on disk, and — only with a ``client`` (``--live``) —
    a fetch of an uncached one through it. One read per company."""

    def __init__(self, cache_dir: Path, client: EdgarClient | None = None) -> None:
        self.cache_dir = cache_dir
        self.client = client
        self.fetched = 0
        self._subs: dict[int, dict[str, Any] | None] = {}
        self._cf: dict[int, dict[str, Any] | None] = {}

    def _read(self, key: str, fetch) -> dict[str, Any] | None:  # noqa: ANN001 — a zero-arg callable
        doc = _load(self.cache_dir / key)
        if doc is not None or self.client is None:
            return doc
        try:
            doc = fetch()
        except Exception:  # noqa: BLE001  # quiet: the fact is listed as not judged, never guessed
            _log.warning("fetch of %s failed", key, exc_info=True)
            return None
        self.fetched += 1
        return doc

    def submissions(self, cik: int) -> dict[str, Any] | None:
        if cik not in self._subs:
            self._subs[cik] = self._read(
                f"submissions/CIK{cik:010d}.json", lambda: fetch_submissions(self.client, cik)
            )
        return self._subs[cik]

    def companyfacts(self, cik: int) -> dict[str, Any] | None:
        if cik not in self._cf:
            key = f"companyfacts/CIK{cik:010d}.json"
            self._cf[cik] = self._read(
                key, lambda: self.client.get_json(companyfacts_url(cik), key)
            )
        return self._cf[cik]

    def cover_rows(self, cik: int) -> list[dict[str, Any]]:
        node = (
            (self.companyfacts(cik) or {})
            .get("facts", {})
            .get("dei", {})
            .get("EntityCommonStockSharesOutstanding", {})
        )
        return node.get("units", {}).get("shares", [])

    def filing(self, cik: int, accession: str) -> Filing | None:
        """The filing's dates: the submissions index first (it carries the acceptance), else any companyfacts row
        of that accession (a filing past the index's ``recent`` window)."""
        recent = (self.submissions(cik) or {}).get("filings", {}).get("recent", {})
        accns = recent.get("accessionNumber", [])
        if accession in accns:
            i = accns.index(accession)
            accepts = recent.get("acceptanceDateTime", [])
            forms = recent.get("form", [])
            return Filing(
                filed=date.fromisoformat(recent["filingDate"][i]),
                accepted=accepts[i] if i < len(accepts) else "",
                form=forms[i] if i < len(forms) else "",
                source="submissions",
            )
        facts = (self.companyfacts(cik) or {}).get("facts", {})
        for concepts in facts.values():
            for node in concepts.values():
                for rows in node.get("units", {}).values():
                    for r in rows:
                        if r.get("accn") == accession and r.get("filed"):
                            return Filing(
                                filed=date.fromisoformat(r["filed"]),
                                accepted="",
                                form=r.get("form") or "",
                                source="companyfacts",
                            )
        return None

    def cover_line(self, accession: str, document: str) -> str | None:
        """The cited filing's own cover sentence ("... outstanding as of <date> was <count>"), when the document is
        cached — evidence for the reader, never an input to the correction (never fetched)."""
        path = self.cache_dir / "forms" / accession / document
        try:
            text = clean_filing_text(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:  # quiet: the sentence is extra evidence; the report omits its line
            return None
        cut = text.lower().find("part i")
        cover = text[: cut if cut > 0 else 40000]
        for m in re.finditer(r"[^.]{0,200}\boutstanding\b[^.]{0,200}", cover, re.IGNORECASE):
            s = re.sub(r"\s+", " ", m.group(0)).replace("​", "").strip()
            if re.search(r"\d{1,3}(?:,\d{3})+", s):
                return s
        return None


def _origins(docs: Docs, cik: int, shares: float, asof: date) -> list[dict[str, Any]]:
    """The companyfacts cover rows a stored count came from: the same count on the same date."""
    return [
        r
        for r in docs.cover_rows(cik)
        if r.get("end") == asof.isoformat() and float(r.get("val", -1)) == float(shares)
    ]


def _describe(rows: list[dict[str, Any]]) -> str:
    return "; ".join(
        f"{r.get('form') or 'filing'} {r.get('accn')}, filed {r.get('filed')}" for r in rows
    )


def _correction(docs: Docs, cik: int, accession: str) -> tuple[float, date] | str:
    """(count, as-of) from the cited filing's OWN cover row in companyfacts, screened by the rule; else the reason
    there is none."""
    rows, _refused = screen_cover_rows(
        [r for r in docs.cover_rows(cik) if r.get("accn") == accession]
    )
    if not rows:
        return "the cited filing has no cover row of its own in companyfacts dated on or before its filing"
    end = max(r["end"] for r in rows)
    vals = sorted({float(r["val"]) for r in rows if r["end"] == end})
    if len(vals) != 1:
        return f"the cited filing reports {len(vals)} cover counts on {end} (classes) — the operator ratifies"
    return vals[0], date.fromisoformat(end)


def _versions(conn: psycopg.Connection) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(
            f"SELECT f.*, sm.ticker FROM {TABLE} f "  # noqa: S608 — a module constant
            "LEFT JOIN security_master sm ON sm.id = f.security_id AND sm.tenant_id = f.tenant_id "
            "ORDER BY f.tenant_id, f.source_ref, f.recorded_at, f.id"
        )
        return cur.fetchall()


def _count_rows(conn: psycopg.Connection) -> int:
    with conn.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {TABLE}")  # noqa: S608 — a module constant
        return int(cur.fetchone()["n"])


def _classify(fact: Fact, docs: Docs, cik: int, today: date) -> None:
    """Set the status of a fact whose latest version is dated after its cited filing (see the module docstring)."""
    latest = fact.latest
    origins = _origins(docs, cik, float(latest["shares"]), latest["valid_from"])
    fact.origin = _describe(origins)
    genuine = [
        r
        for r in origins
        if not (
            r.get("filed")
            and cover_after_filing(latest["valid_from"], date.fromisoformat(r["filed"]))
        )
    ]
    typo = latest["valid_from"] > today or (bool(origins) and not genuine)
    if not typo:
        if genuine:
            fact.status = LATER_FILING
            fact.why = (
                f"the count is the cover of a later filing ({_describe(genuine)}), dated on or before that "
                "filing — the count is right, the citation is the earlier filing; nothing written"
            )
        else:
            fact.status = ORIGIN_UNKNOWN
            fact.why = (
                "the count matches no companyfacts cover row"
                + ("" if docs.companyfacts(cik) else " (companyfacts not read)")
                + " — a typo cannot be told from a later filing's count; nothing written"
            )
    elif latest.get("ratified_by") != "auto":
        fact.status = OPERATOR
        by = latest.get("ratified_by")
        fact.why = (
            f"ratified_by={by!r}, not machine-applied — a steward's value: the steward corrects it, never this tool"
            if is_steward_email(by)
            else f"ratified_by={by!r}, not machine-applied — the operator's decision; re-ratify in the Workbench"
        )
    else:
        got = _correction(docs, cik, fact.accession or "")
        if isinstance(got, str):
            fact.status, fact.why = NO_CORRECTION, got
        else:
            fact.status = CORRECT
            fact.corrected_shares, fact.corrected_asof = got
            # the corrected count's own publication (its cover's filing and acceptance)
            fact.publication = count_publication(
                docs.cover_rows(cik),
                listings(docs.submissions(cik) or {}),
                fact.corrected_shares,
                fact.corrected_asof,
                docs.cache_dir,
            )


def scan(
    conn: psycopg.Connection,
    *,
    cache_dir: Path | None = None,
    client: EdgarClient | None = None,
    today: date | None = None,
) -> RepairResult:
    """Read every stored version and judge each logical fact by the rule. Reads only; the caller
    owns the connection. ``client`` fetches uncached documents (``--live``). A fact outside the data
    tenant is listed ``outside_data_tenant``; a steward-decided one ``steward_decision`` when it
    would be listed.
    """
    docs = Docs(cache_dir or EdgarClient(allow_live=False).cache_dir, client)
    today = today or market_today()
    versions = _versions(conn)
    named = guard.steward_named_ids(conn, TABLE)
    by_key: dict[tuple[UUID, str], list[dict[str, Any]]] = {}
    for v in versions:
        by_key.setdefault((v["tenant_id"], v["source_ref"]), []).append(v)
    n = len(versions)
    result = RepairResult(versions_scanned=n, rows_before=n, rows_after=n)
    for (tenant, ref), vs in by_key.items():
        latest = vs[-1]  # ordered by recorded_at, id — the version the as-of read picks today
        if guard.outside_data_tenant(tenant):  # read by nobody: listed, never judged, never written
            result.facts.append(
                Fact(
                    security_id=latest["security_id"],
                    ticker=latest.get("ticker"),
                    source_ref=ref,
                    accession=(parse_source_ref(ref) or (None, None, None))[1],
                    status=OUTSIDE,
                    bad=[],
                    latest=latest,
                    why=guard.OUTSIDE_WHY.format(tenant=tenant),
                )
            )
            continue  # quiet: listed as outside the data tenant
        stewards = guard.is_stewards(vs, named)
        parsed = parse_source_ref(ref)
        filing = docs.filing(parsed[0], parsed[1]) if parsed else None
        fact = Fact(
            security_id=latest["security_id"],
            ticker=latest.get("ticker"),
            source_ref=ref,
            accession=parsed[1] if parsed else None,
            status=NOT_JUDGED,
            bad=[],
            latest=latest,
            filing=filing,
        )
        if filing is None and stewards:
            fact.status, fact.why = STEWARD, guard.STEWARD_WHY
            result.facts.append(fact)
            continue  # quiet: listed as the steward's decision
        if filing is None:  # cannot be judged: listed, never skipped silently (#9)
            fact.why = (
                "the source_ref names no EDGAR accession"
                if parsed is None
                else "the cited filing is not in the submissions index or companyfacts read"
            )
            result.facts.append(fact)
            continue  # quiet: listed as not judged, with the reason
        cik, accession, document = parsed
        fact.bad = [v for v in vs if cover_after_filing(v["valid_from"], filing.filed)]
        if not fact.bad:
            continue  # quiet: no version is dated after its filing, so nothing is wrong
        fact.cover_line = docs.cover_line(accession, document)
        if stewards:  # the steward's: never judged, never written (an undone value stays undone)
            fact.status, fact.why = STEWARD, guard.STEWARD_WHY
            result.facts.append(fact)
            continue  # quiet: listed as the steward's, with its bad versions
        if not cover_after_filing(latest["valid_from"], filing.filed):
            fact.status = CORRECTED
        else:
            _classify(fact, docs, cik, today)
        result.facts.append(fact)
    result.facts.sort(key=lambda f: (STATUSES.index(f.status), f.ticker or "", f.source_ref))
    result.fetched = docs.fetched
    return result


def _note(fact: Fact) -> str:
    old = fact.latest
    origin = f" — the companyfacts row of {fact.origin}" if fact.origin else ""
    return (
        f"Cover-page shares outstanding as of {fact.corrected_asof.isoformat()}, the cited filing's own cover row "
        f"({fact.accession}). Corrected {datetime.now(timezone.utc).date().isoformat()} by "
        f"pipeline.{TOOL}: the version it supersedes read {float(old['shares']):,.0f} as of "
        f"{old['valid_from'].isoformat()}, after this filing's date ({fact.filing.filed.isoformat()}){origin}; "
        "a cover count is never dated after its filing."
    )


def apply(conn: psycopg.Connection, result: RepairResult) -> None:
    """Append one corrected version per ``correct`` fact in ONE transaction, counting the table before and after;
    commit only when the difference equals the plan, else roll back and raise. The caller holds the lock.

    V2: each append is refused outside the data tenant (``require_write_tenant``), and every company corrected is
    stamped changed (``mark_changed``) in this transaction, before the commit.
    """
    plan = result.with_status(CORRECT)
    before = _count_rows(conn)
    for f in plan:
        old = f.latest
        require_write_tenant(TABLE, old["tenant_id"])  # platform data: the data tenant only
        f.appended_id = append_fact(
            conn,
            TABLE,
            {
                "tenant_id": old["tenant_id"],
                "security_id": old["security_id"],
                "shares": f.corrected_shares,
                "source": old["source"],
                "source_ref": old["source_ref"],
                "ratified_by": old["ratified_by"],
                "vouched": None,
                "ads_ratio": old["ads_ratio"],
                "ads_ratio_status": old["ads_ratio_status"],
                # the exact ratio and its change date ride along, or a repair would drop a fraction
                "ads_shares_per_ads": old.get("ads_shares_per_ads"),
                "ads_ratio_changes_on": old.get("ads_ratio_changes_on"),
                # 0229: the day the ratio was read and the count's share basis ride along too
                "ads_ratio_read_on": old.get("ads_ratio_read_on"),
                "count_basis_date": old.get("count_basis_date"),
                "valid_from": f.corrected_asof,
                "supersedes": old["id"],
                "note": _note(f),
                "filing_accession": f.publication[0],
                "filing_accepted": f.publication[1],
            },
        )
    # the repair holds the repair lock, not the company write lock (whose release stamps): stamp here
    mark_changed(conn, [f.security_id for f in plan])
    after = _count_rows(conn)
    if after - before != len(plan):
        conn.rollback()
        for f in plan:
            f.appended_id = None
        raise RuntimeError(
            f"count check failed: {TABLE} went {before} -> {after}, the plan was +{len(plan)} — ROLLED BACK"
        )
    conn.commit()
    result.rows_before, result.rows_after, result.applied = before, after, True


# --- provenance + report -----------------------------------------------------------------------------------


def _iso(x: date | datetime | None) -> str | None:
    return x.isoformat() if x is not None else None


def build_payload(result: RepairResult) -> dict[str, Any]:
    """The provenance payload — PURE (no I/O)."""
    return {
        "kind": TOOL,
        "at": datetime.now(timezone.utc).isoformat(),
        "applied": result.applied,
        "rows_before": result.rows_before,
        "rows_after": result.rows_after,
        "counts": {s: len(result.with_status(s)) for s in STATUSES},
        "facts": [
            {
                "ticker": f.ticker,
                "security_id": str(f.security_id),
                "source_ref": f.source_ref,
                "accession": f.accession,
                "status": f.status,
                "why": f.why or None,
                "filed": _iso(f.filing.filed) if f.filing else None,
                "accepted": f.filing.accepted if f.filing else None,
                "bad_versions": [
                    {
                        "id": str(v["id"]),
                        "shares": float(v["shares"]),
                        "valid_from": _iso(v["valid_from"]),
                        "recorded_at": _iso(v["recorded_at"]),
                        "ratified_by": v["ratified_by"],
                    }
                    for v in f.bad
                ],
                "origin": f.origin or None,
                "corrected_shares": f.corrected_shares,
                "corrected_asof": _iso(f.corrected_asof),
                "cover_line": f.cover_line,
                "appended_id": str(f.appended_id) if f.appended_id else None,
            }
            for f in result.facts
        ],
    }


def write_payload(payload: dict[str, Any], base_dir: Path | None = None) -> Path | None:
    """Write the provenance JSON to ``<base>/<utc-timestamp>-repair-shares-cover-dates.json``; return the path, or
    ``None`` fail-open (the committed rows ARE the repair; a provenance fault is logged, never raised).
    """
    base = base_dir or _DEFAULT_LOG_DIR
    try:
        base.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        path = base / f"{stamp}-repair-shares-cover-dates.json"
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path
    except OSError:  # quiet: the run prints ``provenance: None``
        _log.exception("provenance write failed (fail-open — the rows are committed)")
        return None


def report(result: RepairResult) -> None:
    for f in result.facts:
        name = f.ticker or str(f.security_id)
        print(f"  [{f.status}] {name} · {f.accession or '?'} · {f.source_ref}")
        if f.filing is not None:
            accepted = f" · SEC acceptance listed {f.filing.accepted}" if f.filing.accepted else ""
            print(
                f"      filing: {f.filing.form or '?'} filed {f.filing.filed.isoformat()}{accepted} "
                f"(from {f.filing.source})"
            )
        for v in f.bad or [f.latest]:  # a not-judged fact shows the version the read picks
            print(
                f"      stored: {float(v['shares']):,.0f} shares as of {v['valid_from'].isoformat()} "
                f"(ratified_by={v['ratified_by']}, recorded {v['recorded_at'].isoformat()}) [row {v['id']}]"
            )
        if f.origin:
            print(f"      that count is the companyfacts cover row of {f.origin}")
        if f.cover_line:
            print(f'      the cited filing\'s own cover: "{f.cover_line}"')
        if f.status == CORRECT:
            verb = "appended" if f.appended_id else "would append"
            print(
                f"      -> {verb}: {f.corrected_shares:,.0f} shares as of {f.corrected_asof.isoformat()}"
                + (f" [row {f.appended_id}]" if f.appended_id else "")
            )
        elif f.status == CORRECTED:
            print("      -> already corrected (its latest version is on or before the filing)")
        else:
            print(f"      -> {f.why}")
    c = {s: len(result.with_status(s)) for s in STATUSES}
    dated_after = sum(c[s] for s in _DATED_AFTER)
    verb = "appended" if result.applied else "would append"
    n = sum(1 for f in result.facts if f.appended_id) if result.applied else c[CORRECT]
    print(
        f"SUMMARY: {result.versions_scanned} stored version(s) scanned · {dated_after} fact(s) with a version "
        f"dated after the filing it cites: {c[CORRECT]} date typo(s) to correct, {c[CORRECTED]} already corrected, "
        f"{c[OPERATOR]} operator-ratified typo(s) (left), {c[NO_CORRECTION]} typo(s) without a correction, "
        f"{c[LATER_FILING]} later filing's count (left), {c[ORIGIN_UNKNOWN]} origin unknown (left) · "
        f"{c[NOT_JUDGED]} not judged · {c[STEWARD]} the steward's decision (left) · "
        f"{c[OUTSIDE]} outside the data tenant (left) · {verb} {n} · {result.fetched} document(s) fetched · "
        f"{TABLE} rows {result.rows_before} -> {result.rows_after}"
    )


# --- the CLI ---------------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        description="Correct fact_shares_outstanding versions whose cover date is a filer's typo (dated after "
        "its own filing). Lists every version dated after the filing it cites. Dry-run by default (read-only, "
        "cache only); --apply appends corrected versions under the repair lock."
    )
    p.add_argument(
        "--apply", action="store_true", help="append the corrected versions (default: dry-run)"
    )
    p.add_argument(
        "--live",
        action="store_true",
        help="fetch the documents that are not cached (default: cache only, no network)",
    )
    args = p.parse_args(argv)

    # a writing run excludes the nightly pass and every company writer (run_lock); exit 75 if busy
    lock = repair_lock_or_exit(holder=TOOL) if args.apply else None
    try:
        conn = connect()
        try:
            conn.read_only = not args.apply  # a dry run PHYSICALLY cannot write
            with conn.cursor() as cur:
                cur.execute("SELECT current_database() AS db")
                print(f"target DB : {cur.fetchone()['db']}")
            result = scan(conn, client=EdgarClient(allow_live=True) if args.live else None)
            if not args.apply:
                conn.rollback()
                print(f"\n=== {TOOL} — DRY-RUN (nothing written) ===")
                report(result)
                return
            print(f"\n=== {TOOL} — APPLY ===")
            try:
                apply(conn, result)
            except RuntimeError as exc:
                print(f"ABORTED: {exc}")
                raise SystemExit(1) from None
            report(result)
            provenance = write_payload(build_payload(result))
            print(f"provenance: {provenance}")
            appended = sum(1 for f in result.facts if f.appended_id)
            # the data-repair journal: one row per --apply, under the lock
            data_repair_repo.journal(
                conn,
                tool=TOOL,
                summary=f"corrected {appended} shares count(s) whose cover date was a filer's typo",
                rows_changed=appended,
                counts={s: len(result.with_status(s)) for s in STATUSES} | {"appended": appended},
                provenance=str(provenance) if provenance else None,
            )
        finally:
            conn.close()
    finally:
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    main()

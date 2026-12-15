"""The audit's read of a value's cited document (``platform_values.audit._read_cited_document``): the document
cached on its own, else the same document inside the filing's cached complete submission
(``forms/<accession>/<accession>.txt``), never a request and never another document.

What is pinned, from direct input (small hand-written SGML submissions, no company's filing):

- a document cached on its own is read as before, and the submission is never opened;
- a named exhibit absent on its own but present in a two-document submission is returned, its file name compared
  case-insensitively, the ``<TEXT>`` body as the document (an inline-XBRL ``<XBRL>`` wrapper removed);
- a submission that does not hold the named document leaves the value UNAUDITED ("the filing is cached but does not
  contain <doc>"), distinct from "filing not in the cache";
- a ``source_ref`` naming the filing's folder reads the primary document (the first ``<DOCUMENT>``) and says so;
- the steward's filing reader's bounds: a document over ``cached_filing.MAX_DOCUMENT_BYTES``, a submission over the
  multiple, or a document that is not text is not read;
- the client is cache-only: ``allow_live`` is off and no live fetch is counted;
- on the database: the audit's rows and report carry those reasons, a value read from the submission is audited, and
  the header's unaudited count equals the rows listed.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

from domain.scopes import DATA_TENANT_ID
from ingest.edgar import cached_filing
from ingest.shares import ingest_shares_outstanding
from pipeline import verify_values as cli
from platform_values import audit as au
from platform_values.verify import RecordingClient

BASE = "https://www.sec.gov/Archives/edgar/data"
ACC = "0000000901-26-000001"
NODASH = ACC.replace("-", "")
SUB_KEY = f"forms/{ACC}/{ACC}.txt"
PRIMARY = "<html><body><p>The primary document of a test filing.</p></body></html>"
EXHIBIT = "<html><body><p>An exhibit of a test filing.</p></body></html>"


def _submission(*docs: tuple[str, str, str]) -> str:
    """A complete submission as EDGAR shapes it: a header, then ``(type, filename, body)`` per document."""
    out = [
        "<SEC-DOCUMENT>0000000901-26-000001.txt : 20260301",
        "<SEC-HEADER>test header</SEC-HEADER>",
    ]
    for kind, name, body in docs:
        out += [
            "<DOCUMENT>",
            f"<TYPE>{kind}",
            "<SEQUENCE>1",
            f"<FILENAME>{name}",
            "<TEXT>",
            body,
            "</TEXT>",
            "</DOCUMENT>",
        ]
    out.append("</SEC-DOCUMENT>")
    return "\n".join(out) + "\n"


TWO_DOCS = _submission(("20-F", "test-20f.htm", PRIMARY), ("EX-99.1", "test-ex99.htm", EXHIBIT))


def _put(cache: Path, key: str, text: str) -> None:
    path = cache / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _ref(doc: str) -> str:
    return f"{BASE}/901/{NODASH}/{doc}"


def _client(cache: Path) -> RecordingClient:
    client = RecordingClient(cache_dir=cache)
    assert client.allow_live is False  # cache-only: a miss raises, nothing is fetched
    return client


def test_a_document_cached_on_its_own_is_read_and_the_submission_is_not_opened(tmp_path):
    _put(tmp_path, f"forms/{ACC}/test-ex99.htm", EXHIBIT)
    _put(tmp_path, SUB_KEY, _submission(("EX-99.1", "test-ex99.htm", "another body")))
    client = _client(tmp_path)
    raw, why, note = au._read_cited_document(client, _ref("test-ex99.htm"))
    assert (raw, why, note) == (EXHIBIT, None, None)
    assert [r["key"] for r in client.reads] == [f"forms/{ACC}/test-ex99.htm"]


def test_a_named_exhibit_is_read_from_the_cached_submission(tmp_path):
    _put(tmp_path, SUB_KEY, TWO_DOCS)
    client = _client(tmp_path)
    raw, why, note = au._read_cited_document(client, _ref("TEST-EX99.HTM"))  # case-insensitive name
    assert why is None and note is None
    assert raw is not None and raw.strip() == EXHIBIT and PRIMARY not in raw
    assert [(r["key"], r["status"]) for r in client.reads] == [
        (f"forms/{ACC}/TEST-EX99.HTM", "missing"),
        (SUB_KEY, "hit"),
    ]
    assert client.live_fetches == 0


def test_the_inline_xbrl_wrapper_is_removed(tmp_path):
    body = "<XBRL>\n<?xml version='1.0'?>\n" + PRIMARY + "\n</XBRL>"
    _put(tmp_path, SUB_KEY, _submission(("20-F", "test-20f.htm", body)))
    raw, why, _ = au._read_cited_document(_client(tmp_path), _ref("test-20f.htm"))
    assert why is None and raw is not None
    assert "<XBRL>" not in raw and raw.startswith("<?xml") and PRIMARY in raw


def test_a_named_exhibit_the_submission_lacks_stays_unaudited(tmp_path):
    _put(tmp_path, SUB_KEY, TWO_DOCS)
    raw, why, note = au._read_cited_document(_client(tmp_path), _ref("test-ex10.htm"))
    assert raw is None and note is None
    assert (
        why == f"forms/{ACC}/test-ex10.htm: the filing is cached but does not contain test-ex10.htm"
    )


def test_a_filing_not_in_the_cache_says_so(tmp_path):
    raw, why, _ = au._read_cited_document(_client(tmp_path), _ref("test-ex99.htm"))
    assert raw is None
    assert why == (
        f"forms/{ACC}/test-ex99.htm: filing not in the cache (nor its complete submission {SUB_KEY})"
    )
    # a value that cites the complete submission itself: one key, one reason
    raw, why, _ = au._read_cited_document(_client(tmp_path), _ref(f"{ACC}.txt"))
    assert raw is None and why == f"{SUB_KEY}: filing not in the cache"


def test_a_folder_reference_reads_the_primary_document_and_says_so(tmp_path):
    _put(tmp_path, SUB_KEY, TWO_DOCS)
    for ref in (f"{BASE}/901/{NODASH}/", f"{BASE}/901/{ACC}/"):
        raw, why, note = au._read_cited_document(_client(tmp_path), ref)
        assert why is None and raw is not None and raw.strip() == PRIMARY
        assert note is not None
        assert note.startswith("read the filing's primary document; the value cites the folder")
        assert "test-20f.htm" in note


def test_a_folder_reference_with_nothing_cached_stays_unaudited(tmp_path):
    raw, why, note = au._read_cited_document(_client(tmp_path), f"{BASE}/901/{NODASH}/")
    assert raw is None and note is None
    assert (
        why is not None
        and "the value cites the filing's folder and the filing is not in the cache" in why
    )


def test_an_oversized_document_in_the_submission_is_not_read(tmp_path, monkeypatch):
    big = "<html><body><p>" + "x" * 1_000 + "</p></body></html>"
    _put(
        tmp_path,
        SUB_KEY,
        _submission(("20-F", "test-20f.htm", PRIMARY), ("EX-99.1", "test-ex99.htm", big)),
    )
    # the document is over the bound; the submission is within its multiple, so it is opened and split
    assert (tmp_path / SUB_KEY).stat().st_size <= au.SUBMISSION_BOUND_MULTIPLE * 1_000
    monkeypatch.setattr(cached_filing, "MAX_DOCUMENT_BYTES", 1_000)
    raw, why, _ = au._read_cited_document(_client(tmp_path), _ref("test-ex99.htm"))
    assert raw is None and why is not None
    assert "test-ex99.htm in " + SUB_KEY + " is over" in why and "not read" in why


def test_an_oversized_submission_is_not_read(tmp_path, monkeypatch):
    _put(tmp_path, SUB_KEY, TWO_DOCS)
    # the submission bound is the multiple of the document bound: set it below the submission's size
    size = (tmp_path / SUB_KEY).stat().st_size
    monkeypatch.setattr(
        cached_filing, "MAX_DOCUMENT_BYTES", size // au.SUBMISSION_BOUND_MULTIPLE - 1
    )
    client = _client(tmp_path)
    raw, why, _ = au._read_cited_document(client, _ref("test-ex99.htm"))
    assert raw is None and why is not None and f"{SUB_KEY} is over" in why
    assert [r["key"] for r in client.reads] == [f"forms/{ACC}/test-ex99.htm"]  # never opened


def test_a_document_that_is_not_text_is_not_read(tmp_path):
    _put(
        tmp_path,
        SUB_KEY,
        _submission(("GRAPHIC", "logo.jpg", "begin 644 logo.jpg\nM_]C_X``0\nend")),
    )
    raw, why, _ = au._read_cited_document(_client(tmp_path), _ref("logo.jpg"))
    assert raw is None and why is not None and "is not a text document" in why


def test_a_folder_reference_never_reads_an_exhibit_as_the_primary_document(tmp_path):
    """The first DOCUMENT is the primary one, unfiltered: one with no file name, or an exhibit or a graphic first,
    leaves the value UNAUDITED rather than reading the next document in its place."""
    for first in (
        ("20-F", "", PRIMARY),
        ("EX-99.1", "test-ex99.htm", EXHIBIT),
        ("GRAPHIC", "logo.jpg", "x"),
    ):
        _put(tmp_path, SUB_KEY, _submission(first, ("EX-99.1", "test-ex991.htm", EXHIBIT)))
        raw, why, note = au._read_cited_document(_client(tmp_path), f"{BASE}/901/{NODASH}/")
        assert raw is None and note is None
        assert why is not None and "the filing's primary document cannot be identified" in why


def test_a_name_matched_only_by_case_must_be_the_one_document_of_that_name(tmp_path):
    two = _submission(
        ("20-F", "test-20f.htm", PRIMARY),
        ("EX-99.1", "Test-Ex99.htm", EXHIBIT),
        ("EX-99.2", "TEST-EX99.HTM", "<html>another</html>"),
    )
    _put(tmp_path, SUB_KEY, two)
    # an exact name wins over the case-insensitive matches
    raw, why, _ = au._read_cited_document(_client(tmp_path), _ref("Test-Ex99.htm"))
    assert why is None and raw is not None and raw.strip() == EXHIBIT
    # no exact name and two by case: UNAUDITED, never a pick
    raw, why, _ = au._read_cited_document(_client(tmp_path), _ref("test-ex99.htm"))
    assert raw is None
    assert (
        why
        == f"forms/{ACC}/test-ex99.htm: the filing holds more than one document named test-ex99.htm"
    )


def test_a_cut_off_submission_is_not_used(tmp_path):
    cut = TWO_DOCS[
        : TWO_DOCS.index("</DOCUMENT>", TWO_DOCS.index("test-ex99.htm"))
    ]  # stops inside the exhibit
    _put(tmp_path, SUB_KEY, cut)
    for ref in (_ref("test-20f.htm"), f"{BASE}/901/{NODASH}/"):
        raw, why, _ = au._read_cited_document(_client(tmp_path), ref)
        assert raw is None and why == f"{SUB_KEY} unreadable (incomplete submission)"
    # balanced blocks but no closing SEC-DOCUMENT line
    _put(tmp_path, SUB_KEY, TWO_DOCS.replace("</SEC-DOCUMENT>", ""))
    raw, why, _ = au._read_cited_document(_client(tmp_path), _ref("test-20f.htm"))
    assert raw is None and why == f"{SUB_KEY} unreadable (incomplete submission)"


def test_a_document_whose_text_is_not_closed_is_not_read(tmp_path):
    broken = TWO_DOCS.replace(EXHIBIT + "\n</TEXT>", EXHIBIT)
    assert broken.count("</TEXT>") == 1
    _put(tmp_path, SUB_KEY, broken)
    raw, why, _ = au._read_cited_document(_client(tmp_path), _ref("test-ex99.htm"))
    assert raw is None and why == f"{SUB_KEY} unreadable (incomplete submission)"
    # the other document of the same submission, closed, still reads
    raw, why, _ = au._read_cited_document(_client(tmp_path), _ref("test-20f.htm"))
    assert why is None and raw is not None and raw.strip() == PRIMARY


def test_a_reference_with_no_filing_cites_no_document(tmp_path):
    raw, why, note = au._read_cited_document(_client(tmp_path), "https://example.test/v1")
    assert (raw, why, note) == (None, "the value cites no EDGAR filing document", None)


# --- on the database ---------------------------------------------------------------------------------------------

ADS_COVER = (
    "Title of each class: American Depositary Shares, each representing one ordinary share. Indicate the number of "
    "outstanding shares of each of the issuer's classes of capital or common stock as of the close of the period "
    "covered by the annual report: 64,000,000 ordinary shares."
)


def _company(db, ticker: str, cik: int) -> UUID:
    sid = uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, name, cik, valid_from) VALUES (%s, %s, %s, %s, %s, %s)",
            (sid, DATA_TENANT_ID, ticker, f"{ticker} Corp", str(cik), date(2026, 1, 1)),
        )
    return sid


def test_the_audit_reads_a_cited_document_from_the_submission_and_lists_the_rest(db, tmp_path):
    cache = tmp_path / "edgar_cache"
    names = {"INSUB": 911, "MISSING": 912, "NOFILE": 913, "FOLDER": 914}
    accs = {t: f"{cik:010d}-26-000001" for t, cik in names.items()}
    page = f"<html><body><p>{ADS_COVER}</p></body></html>"
    # INSUB: only the complete submission is cached, and it holds the cited document
    _put(
        cache,
        f"forms/{accs['INSUB']}/{accs['INSUB']}.txt",
        _submission(("20-F", "insub-20f.htm", page)),
    )
    # MISSING: the submission is cached without the cited exhibit
    _put(
        cache,
        f"forms/{accs['MISSING']}/{accs['MISSING']}.txt",
        _submission(("20-F", "other.htm", page)),
    )
    # FOLDER: the value cites the folder; the submission's first document is the primary one
    _put(
        cache,
        f"forms/{accs['FOLDER']}/{accs['FOLDER']}.txt",
        _submission(("20-F", "folder-20f.htm", page), ("EX-99.1", "folder-ex99.htm", EXHIBIT)),
    )
    for t, cik in names.items():
        subs = {"filings": {"recent": {"form": ["20-F"], "accessionNumber": [accs[t]]}}}
        _put(cache, f"submissions/CIK{cik:010d}.json", json.dumps(subs))
        _put(cache, f"companyfacts/CIK{cik:010d}.json", '{"facts": {}}')
    refs = {
        "INSUB": f"{BASE}/911/{accs['INSUB'].replace('-', '')}/insub-20f.htm",
        "MISSING": f"{BASE}/912/{accs['MISSING'].replace('-', '')}/missing-ex99.htm",
        "NOFILE": f"{BASE}/913/{accs['NOFILE'].replace('-', '')}/nofile-20f.htm",
        "FOLDER": f"{BASE}/914/{accs['FOLDER'].replace('-', '')}/",
    }
    for t, cik in names.items():
        ingest_shares_outstanding(
            db, _company(db, t, cik), shares=64_000_000, source="annual-cover", source_ref=refs[t],
            event_date=date(2025, 12, 31), ratified_by="auto", ads_ratio=1, ads_ratio_status="known",
            tenant_id=DATA_TENANT_ID,
        )  # fmt: skip
    db.commit()
    lines: list[str] = []
    cli.run_audit(today=None, out=tmp_path / "audit", cache_dir=cache, echo=lines.append)
    doc = json.loads((tmp_path / "audit.json").read_text(encoding="utf-8"))
    rows = {r["ticker"]: r for r in doc["rows"]}
    assert set(rows) == set(names)
    not_cached = "ADS ratio 1 stored as known; the filing is not cached"
    # the documents read from the submission are audited: the ADS check quotes their text
    for t in ("INSUB", "FOLDER"):
        assert rows[t]["unaudited"] == []
        ads = next(f for f in rows[t]["findings"] if f["check"] == "ads-one-unproven")
        assert (
            ads["detail"] != not_cached and "each representing one ordinary share" in ads["detail"]
        )
    folder = [f for f in rows["FOLDER"]["findings"] if f["check"] == au.CITED_FOLDER]
    assert len(folder) == 1 and folder[0]["severity"] == au.INFO
    assert folder[0]["detail"].startswith(
        "read the filing's primary document; the value cites the folder"
    )
    assert au.CITED_FOLDER not in [f["check"] for f in rows["INSUB"]["findings"]]
    m_key = f"forms/{accs['MISSING']}/missing-ex99.htm"
    assert rows["MISSING"]["unaudited"] == [
        f"{m_key}: the filing is cached but does not contain missing-ex99.htm"
    ]
    n_key = f"forms/{accs['NOFILE']}/nofile-20f.htm"
    assert rows["NOFILE"]["unaudited"] == [
        f"{n_key}: filing not in the cache (nor its complete submission "
        f"forms/{accs['NOFILE']}/{accs['NOFILE']}.txt)"
    ]
    assert doc["counts"]["live_fetches"] == 0
    # the report lists every UNAUDITED row with its reason, and the header's count is the sum of those rows
    md = (tmp_path / "audit.md").read_text(encoding="utf-8")
    assert doc["counts"]["unaudited_values"] == 2
    assert "UNAUDITED (could not be read): 2" in md
    section = md.split("## UNAUDITED (2)")[1]
    listed = [ln for ln in section.splitlines() if ln.startswith("- ")]
    assert len(listed) == 2
    assert any(
        ln.startswith("- MISSING: ") and "does not contain missing-ex99.htm" in ln for ln in listed
    )
    assert any(ln.startswith("- NOFILE: ") and "filing not in the cache" in ln for ln in listed)

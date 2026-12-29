"""The Issues tab's Skipped filings card (``GET /admin/skips``, ``GET /admin/skips/{kind}``): one line per kind from
the newest finished live pass, and the list under a kind filtered, sorted and paged on the server. Artifacts are
written by the REAL artifact writer into the conftest-redirected run home; DB-backed for the company list.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import date, datetime, timezone

import pytest

from db.session import DEFAULT_TENANT_ID
from pipeline.cron_run_log import write_cron_run_log
from pipeline.ingest_skips import diff_skips
from skips.kinds import (
    DISCOVERY_NO_ENTRY,
    FILING_DATE_UNREADABLE,
    FORM4_OTHER_ISSUER,
    FORM4_UNPARSEABLE,
    INDEX_DATE_UNREADABLE,
    RUN_FILE_UNREAD,
    SCHEDULE13_OUTBOUND,
)
from skips.tally import MissingCompany, Skip
from tests.pipeline.catchup_pass_stubs import Name, covered, skipped
from workbench.discovery_skip_log import write_missing

_START = datetime(2099, 1, 3, 3, 30, tzinfo=timezone.utc)
_END = datetime(2099, 1, 3, 4, 0, tzinfo=timezone.utc)


def _security(db, ticker: str, cik: str) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, %s, %s, %s)",
            (sid, DEFAULT_TENANT_ID, ticker, cik, "2020-01-01"),
        )
    db.commit()
    return sid


def _write(run_dir, skips, previous, *, started=_START, results=()):
    return write_cron_run_log(
        list(results),
        asof=date(2099, 1, 2),
        allow_live=True,
        started_at=started,
        finished_at=started.replace(minute=59),
        base_dir=run_dir,
        skips=diff_skips(skips, previous, evaluated=True),
    )


def _missing(found_by: str = "filing search", **kw) -> MissingCompany:
    return MissingCompany(DISCOVERY_NO_ENTRY, found_by, **kw)


def _kinds(client) -> dict:
    r = client.get("/admin/skips")
    assert r.status_code == 200, r.text
    return {k["kind"]: k for k in r.json()["kinds"]}


def test_no_pass_yet_reads_every_kind_at_zero(client):
    r = client.get("/admin/skips")
    assert r.status_code == 200
    body = r.json()
    assert body["asof"] is None
    assert [k["total"] for k in body["kinds"]] == [0] * 23
    assert (body["discovery_runs"], body["discovery_newest"]) == (0, None)
    rows = client.get(f"/admin/skips/{FORM4_UNPARSEABLE}").json()
    assert rows["rows"] == [] and rows["rows_recorded"] is False


def test_one_line_per_kind_and_the_sorted_filtered_paged_list(client, db, cron_runs_dir):
    a = _security(db, "AAA", "0000000101")
    b = _security(db, "BBB", "0000000202")
    skips = [
        Skip(FORM4_UNPARSEABLE, "0000000101-26-000003", a, "AAA", "bad xml", "4", date(2026, 3, 1)),
        Skip(FORM4_UNPARSEABLE, "0000000202-26-000001", b, "BBB", "404", "4/A", date(2026, 1, 5)),
        Skip(FORM4_UNPARSEABLE, "0000000101-26-000002", a, "AAA", "bad xml", "4", date(2026, 2, 1)),
        Skip(
            FORM4_OTHER_ISSUER, "0000000101-26-000009", a, "AAA", "owner", "4", None, "0000000999"
        ),
        Skip(SCHEDULE13_OUTBOUND, "0000000202-26-000007", b, "BBB", "subject", "SCHEDULE 13D"),
    ]
    previous = {
        FORM4_UNPARSEABLE: {"0000000202-26-000001", "0000000101-26-000002"},
        FORM4_OTHER_ISSUER: {"0000000101-26-000009"},
        SCHEDULE13_OUTBOUND: set(),
    }
    _write(cron_runs_dir, skips, previous)

    kinds = _kinds(client)
    assert list(kinds) == [
        DISCOVERY_NO_ENTRY,
        FORM4_UNPARSEABLE,
        "form4_rows_undated",
        "form4a_supersede_undated",
        "schedule13_identity",
        "schedule13_stake_unread",
        FILING_DATE_UNREADABLE,
        INDEX_DATE_UNREADABLE,
        "spac_items_unread",
        "filing_list_unread",
        "fund_shares_backup",
        "price_close_refused",
        "price_range_refused",
        "price_fill_unread",
        "price_scale_unread",
        "price_protected_scale",
        "price_session_held",
        "revenue_q4_rejected",
        "share_row_unread",
        FORM4_OTHER_ISSUER,
        SCHEDULE13_OUTBOUND,
        "laggard_other_session",
        RUN_FILE_UNREAD,
    ]
    f4 = kinds[FORM4_UNPARSEABLE]
    assert (f4["total"], f4["new"], f4["tone"], f4["rows_recorded"]) == (3, 1, "loss", True)
    assert kinds[FORM4_OTHER_ISSUER]["tone"] == "correct"
    assert (kinds[SCHEDULE13_OUTBOUND]["total"], kinds[SCHEDULE13_OUTBOUND]["new"]) == (1, 1)

    body = client.get(f"/admin/skips/{FORM4_UNPARSEABLE}").json()
    assert (body["total"], body["matched"], body["forms"]) == (3, 3, ["4", "4/A"])
    first = body["rows"][0]  # newest filed first by default
    assert first["accession"] == "0000000101-26-000003" and first["new"] is True
    assert first["ticker"] == "AAA" and first["cik"] == "0000000101"
    assert first["reason"] == "bad xml"
    assert first["filing_url"].endswith("/101/000000010126000003/0000000101-26-000003-index.htm")

    def accs(query: str) -> list[str]:
        r = client.get(f"/admin/skips/{FORM4_UNPARSEABLE}?{query}")
        assert r.status_code == 200, r.text
        return [x["accession"][-1] for x in r.json()["rows"]]

    assert accs("sort=filed&dir=asc") == ["1", "2", "3"]
    assert accs("sort=company&dir=desc")[0] == "1"  # BBB
    assert accs("sort=cik&dir=asc")[-1] == "1"
    assert accs("q=bbb") == ["1"]
    assert accs("q=0000000101") == ["3", "2"]
    assert accs("form=4%2FA") == ["1"]
    assert accs("since=2026-01-10&until=2026-02-15") == ["2"]
    assert accs("new_only=true") == ["3"]
    assert accs("page_size=2&page=2") == ["1"]

    other = client.get(f"/admin/skips/{FORM4_OTHER_ISSUER}").json()["rows"][0]
    assert (
        other["reason"] is None and other["other_cik"] == "0000000999"
    )  # a correct skip keeps no reason


def test_an_artifact_from_before_the_list_reads_without_error(client, cron_runs_dir):
    """A pass written before the rows existed: the counts show, the list is marked not recorded (the card says it
    starts with the next run), and the page is empty, never an error."""
    cron_runs_dir.mkdir(parents=True)
    doc = {
        "status": "finished",
        "mode": "live",
        "asof": "2099-01-01",
        "started_at": "2099-01-02T03:30:00+00:00",
        "ingest_skips_evaluated": True,
        "ingest_skips": {
            FORM4_UNPARSEABLE: {
                "total": 2,
                "known": 1,
                "new": [{"accession": "X", "security_id": str(uuid.uuid4())}],
                "accessions": ["X", "Y"],
            }
        },
    }
    (cron_runs_dir / "20990102T033000Z.json").write_text(json.dumps(doc), encoding="utf-8")
    f4 = _kinds(client)[FORM4_UNPARSEABLE]
    assert (f4["total"], f4["new"], f4["rows_recorded"]) == (2, 1, False)
    rows = client.get(f"/admin/skips/{FORM4_UNPARSEABLE}?sort=company").json()
    assert rows["rows"] == [] and rows["rows_recorded"] is False and rows["total"] == 0


def test_the_newest_pass_is_read_and_a_cache_only_pass_is_not(client, db, cron_runs_dir):
    a = _security(db, "AAA", "0000000101")
    _write(cron_runs_dir, [Skip(FORM4_UNPARSEABLE, "OLD-1", a, "AAA", "x")], None)
    newer = _START.replace(day=4)
    _write(cron_runs_dir, [Skip(FORM4_UNPARSEABLE, "NEW-1", a, "AAA", "x")], None, started=newer)
    rows = client.get(f"/admin/skips/{FORM4_UNPARSEABLE}").json()["rows"]
    assert [r["accession"] for r in rows] == ["NEW-1"]


def test_an_unknown_kind_is_404_and_bad_queries_are_422(client):
    assert client.get("/admin/skips/not_a_kind").status_code == 404
    assert client.get(f"/admin/skips/{FORM4_UNPARSEABLE}?sort=nope").status_code == 422
    assert client.get(f"/admin/skips/{FORM4_UNPARSEABLE}?page_size=999").status_code == 422
    assert client.get(f"/admin/skips/{FORM4_UNPARSEABLE}?q=" + "x" * 500).status_code == 422


def test_a_new_loss_raises_one_nightly_issues_line_and_a_correct_skip_none(
    client, db, cron_runs_dir
):
    a = _security(db, "AAA", "0000000101")
    _write(
        cron_runs_dir,
        [
            Skip(FORM4_UNPARSEABLE, "N-1", a, "AAA", "x"),
            Skip(FORM4_UNPARSEABLE, "N-2", a, "AAA", "x"),
            Skip(FORM4_OTHER_ISSUER, "N-3", a, "AAA", "x"),
        ],
        {FORM4_UNPARSEABLE: set(), FORM4_OTHER_ISSUER: set()},
    )
    block = client.get("/admin/status").json()["nightly_issues"]
    assert block["skipped_filings_new"] == [
        {"kind": FORM4_UNPARSEABLE, "label": "Form 4s that could not be read", "new": 2}
    ]
    # the next pass sees the same filings: standing, not new, so the line drops
    _write(
        cron_runs_dir,
        [
            Skip(FORM4_UNPARSEABLE, "N-1", a, "AAA", "x"),
            Skip(FORM4_UNPARSEABLE, "N-2", a, "AAA", "x"),
        ],
        {FORM4_UNPARSEABLE: {"N-1", "N-2"}},
        started=_START.replace(day=4),
    )
    block = client.get("/admin/status").json()["nightly_issues"]
    assert block is None or block["skipped_filings_new"] == []


def test_a_catch_up_that_walked_some_theses_is_flagged_partial(client, db, cron_runs_dir):
    """A catch-up pass's skips are only the theses it walked: the card and the list say ``partial`` with the
    count covered, so a part never reads as the whole. A whole pass reads not partial."""
    a = _security(db, "AAA", "0000000101")
    walked = covered(uuid.uuid4(), asof=date(2099, 1, 2), healthy=Name("AAA", a))
    _write(
        cron_runs_dir,
        [Skip(FORM4_UNPARSEABLE, "P-1", a, "AAA", "x")],
        None,
        results=[walked, skipped(uuid.uuid4())],
    )
    body = client.get("/admin/skips").json()
    assert (body["partial"], body["theses_covered"], body["theses_total"]) == (True, 1, 2)
    rows = client.get(f"/admin/skips/{FORM4_UNPARSEABLE}").json()
    assert rows["partial"] is True and [r["accession"] for r in rows["rows"]] == ["P-1"]

    whole = covered(uuid.uuid4(), asof=date(2099, 1, 2), healthy=Name("AAA", a))
    _write(cron_runs_dir, [], None, started=_START.replace(day=4), results=[walked, whole])
    body = client.get("/admin/skips").json()
    assert (body["partial"], body["theses_covered"], body["theses_total"]) == (False, 2, 2)
    assert client.get(f"/admin/skips/{FORM4_UNPARSEABLE}").json()["partial"] is False


def test_only_listed_companies_with_no_entry_are_listed_the_rest_are_one_count(
    client, db, sec_ticker_file
):
    """Listed: SEC's ticker file has the exact CIK and the shared company list does not. The rest is a count."""
    sec_ticker_file((707, "OLDR"), (808, "SWGT"), (808, "SWGT-B"), (909, "HELD"), (9999, "WGLY"))
    _security(db, "HELD", "0000000909")
    write_missing(
        [_missing(cik="0000000707", name="Older Stray Inc", form="S-1", filed=date(2026, 1, 9))]
    )
    write_missing(
        [
            _missing(
                cik="0000000808",
                name="Stray Widgets Inc",
                form="10-K",
                filed=date(2026, 3, 4),
                accession="0000000808-26-000001",
            ),
            _missing(cik="0000000606", name="Stray Subsidiary LLC", ticker="SWGT"),
            _missing("fund radar", ticker="WGLY", name="Widget Lattice Fund"),  # no CIK to match by
            _missing(cik="0000000909", name="Now Held Inc"),
            _missing("fund radar", ticker="HELD", name="Held By Ticker"),
        ]
    )
    body = client.get("/admin/skips").json()
    line = next(k for k in body["kinds"] if k["kind"] == DISCOVERY_NO_ENTRY)
    assert (line["source"], line["tone"]) == ("discovery", "loss")
    assert (line["total"], line["new"], line["rows_recorded"]) == (2, 1, True)
    assert (body["discovery_no_ticker"], body["discovery_unchecked"]) == (2, 0)
    assert body["discovery_file_at"] is not None
    assert body["discovery_runs"] == 2 and body["asof"] is None  # no nightly pass is needed

    def names(query: str) -> list[str]:
        r = client.get(f"/admin/skips/{DISCOVERY_NO_ENTRY}?{query}")
        assert r.status_code == 200, r.text
        return [x["name"].split()[0] for x in r.json()["rows"]]

    assert names("sort=name&dir=asc") == ["Older", "Stray"]
    assert names("sort=cik&dir=desc") == ["Stray", "Older"]
    assert names("q=stray+widgets") == ["Stray"]
    assert names("form=S-1") == ["Older"]
    assert names("new_only=true") == ["Stray"]
    row = client.get(f"/admin/skips/{DISCOVERY_NO_ENTRY}?q=0000000808").json()["rows"][0]
    assert row["security_id"] is None and row["found_by"] == "filing search"
    assert row["ticker"] == "SWGT"  # the file's own first ticker
    assert row["filing_url"].endswith("/808/000000080826000001/0000000808-26-000001-index.htm")
    assert client.get("/admin/status").json()["nightly_issues"] is None  # not a nightly problem


@pytest.mark.parametrize("damage", ["missing", "not json", "empty"])
def test_a_ticker_file_that_cannot_be_read_is_not_checked_never_no_ticker(
    client, sec_ticker_file, damage
):
    write_missing([_missing(cik="0000000707", name="Stray Inc"), _missing(cik="0000000808")])
    if damage == "empty":
        sec_ticker_file()
    elif damage == "not json":
        sec_ticker_file((707, "STRY")).write_text("{", encoding="utf-8")
    body = client.get("/admin/skips").json()
    assert (body["discovery_unchecked"], body["discovery_no_ticker"]) == (2, 0)
    line = next(k for k in body["kinds"] if k["kind"] == DISCOVERY_NO_ENTRY)
    assert (line["total"], line["rows_recorded"]) == (0, False)
    got = client.get(f"/admin/skips/{DISCOVERY_NO_ENTRY}").json()
    assert (got["total"], got["rows_recorded"]) == (0, False)


def test_a_company_that_lists_later_shows_and_leaves_once_the_company_list_has_it(
    client, db, sec_ticker_file
):
    def total() -> int:
        return client.get(f"/admin/skips/{DISCOVERY_NO_ENTRY}").json()["total"]

    write_missing([_missing(cik="0000000707", name="Stray Inc")])
    sec_ticker_file((1, "OTHR"))
    assert total() == 0
    path = sec_ticker_file((1, "OTHR"), (707, "STRY"))
    os.utime(path, ns=(1, 1))  # the reader keys on the file's time
    assert total() == 1
    _security(db, "STRY", "0000000707")
    assert total() == 0


def test_the_flags_unread_inputs_are_a_line_per_kind_with_a_list(client, db, cron_runs_dir):
    """Counted once here (never on Nightly issues); a kind with nothing unread has no line."""
    from pipeline import flag_inputs
    from skips.kinds import FLAG_FUNDAMENTALS_UNREAD as KIND
    from skips.tally import UnreadInput

    body = client.get("/admin/skips").json()
    assert (body["flag_inputs_asof"], body["flag_inputs_error"]) == (None, None)

    a, b = _security(db, "AAA", "0000000101"), _security(db, "BBB", "0000000202")
    old = UnreadInput(KIND, "companyfacts/CIK0000000101.json", "The file is damaged.", a)
    rows = [old, UnreadInput(KIND, "submissions/CIK0000000202.json", "The file is missing.", b)]
    path = _write(cron_runs_dir, [], {})
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc[flag_inputs.BLOCK_KEY] = flag_inputs.build_block(rows, flag_inputs.build_block([old], None))
    path.write_text(json.dumps(doc), encoding="utf-8")

    body = client.get("/admin/skips").json()
    assert body["flag_inputs_asof"] == "2099-01-02"
    (line,) = [k for k in body["kinds"] if k["source"] == "flags"]
    assert (line["kind"], line["total"], line["new"], line["tone"]) == (KIND, 2, 1, "loss")

    def tickers(**params):
        r = client.get(f"/admin/skips/{KIND}", params=params)
        assert r.status_code == 200, r.text
        return [x["ticker"] for x in r.json()["rows"]]

    assert tickers(sort="source", dir="asc") == ["AAA", "BBB"]
    assert tickers(sort="company", dir="desc") == ["BBB", "AAA"]
    assert tickers(new_only=True) == ["BBB"]
    assert tickers(q="companyfacts") == ["AAA"]
    (row,) = client.get(f"/admin/skips/{KIND}", params={"q": "BBB"}).json()["rows"]
    assert (row["cik"], row["reason"], row["accession"]) == (
        "0000000202",
        "The file is missing.",
        None,
    )


def test_a_filing_with_no_readable_date_is_listed_with_or_without_a_company_of_ours(
    client, db, cron_runs_dir
):
    """A daily-index filing names only its CIK; a row SEC gave no accession for has no filing link."""
    a = _security(db, "AAA", "0000000101")
    acc = "0000000777-26-000001"
    _write(
        cron_runs_dir,
        [
            Skip(FILING_DATE_UNREADABLE, "no accession: 25 of AAA", a, "AAA", "blank", "25"),
            Skip(INDEX_DATE_UNREADABLE, acc, None, None, "blank", "425", cik="0000000777"),
        ],
        {},
    )
    kinds = _kinds(client)
    for key in (FILING_DATE_UNREADABLE, INDEX_DATE_UNREADABLE):
        assert (kinds[key]["total"], kinds[key]["new"], kinds[key]["tone"]) == (1, 1, "loss")
    (listed,) = client.get(f"/admin/skips/{FILING_DATE_UNREADABLE}").json()["rows"]
    assert (listed["ticker"], listed["filing_url"]) == ("AAA", None)
    (index,) = client.get(f"/admin/skips/{INDEX_DATE_UNREADABLE}").json()["rows"]
    assert (index["security_id"], index["ticker"], index["cik"]) == (None, None, "0000000777")
    assert index["filing_url"].endswith("/777/000000077726000001/0000000777-26-000001-index.htm")

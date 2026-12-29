"""The still-failing fetches derived from the run records (``pipeline/failing_fetches.py``). DB-free."""

from __future__ import annotations

from datetime import date, datetime, timezone
from uuid import UUID, uuid4

from pipeline.cron_run_log import list_run_logs, write_cron_run_log
from pipeline.daily import ThesisRunResult
from pipeline.failing_fetches import NO_STATUS, failing_fetches, short_reason
from pipeline.ingest_thesis import NameResult
from pipeline.name_errors import leg_label

A, B = str(uuid4()), str(uuid4())  # theses
X, Y = str(uuid4()), str(uuid4())  # companies
_404 = "Client error '404 Not Found' for url 'https://vendor.example/XXX?token=hush'"


def _err(sid=X, leg="form4", ticker="XXX", error=_404) -> dict:
    return {"security_id": sid, "ticker": ticker, "leg": leg, "error": error}


def _card(tid=A, errors=(), index=(), **kw) -> dict:
    return {
        "id": tid,
        "names_ingested": 2,
        "name_errors": list(errors),
        "filing_index_errors": list(index),
        **kw,
    }


def _pass(day: int, *cards, **kw) -> dict:
    return {
        "mode": "live",
        "status": "finished",
        "asof": f"2099-01-{day:02d}",
        "theses": list(cards),
        **kw,
    }


def _one(*passes):
    (row,) = failing_fetches(passes).rows
    return row


def test_every_leg_is_a_row_the_filing_index_included():
    legs = ("form4", "form8k", "schedule13", "price", "fund_shares", "master", "ingest")
    index = {"security_id": X, "ticker": "XXX", "error": _404}
    got = failing_fetches([_pass(9, _card(errors=[_err(leg=g) for g in legs], index=[index]))])
    assert {r.leg for r in got.rows} == {*legs, "filing_index"}
    assert all(leg_label(r.leg) != r.leg for r in got.rows)  # each has plain words
    assert got.asof == date(2099, 1, 9)


def test_a_row_leaves_when_the_fetch_succeeds_and_only_that_fetch():
    got = failing_fetches(
        [
            _pass(9, _card(errors=[_err(leg="price")])),
            _pass(8, _card(errors=[_err(leg="price"), _err(leg="form4")])),
        ]
    )
    assert [(r.leg, r.passes) for r in got.rows] == [("price", 2)]


def test_the_count_stops_at_the_last_clean_pass():
    row = _one(
        _pass(9, _card(errors=[_err()])),
        _pass(8, _card(errors=[_err()])),
        _pass(7, _card()),
        _pass(6, _card(errors=[_err()])),
    )
    assert (row.passes, row.at_least) == (2, False)
    assert (row.since, row.last_failed) == (date(2099, 1, 8), date(2099, 1, 9))


def test_a_failure_on_the_oldest_record_counts_as_at_least():
    row = _one(_pass(9, _card(errors=[_err()])), _pass(8, _card(errors=[_err()])))
    assert (row.passes, row.at_least) == (2, True)


def test_a_pass_that_did_not_try_the_fetch_neither_clears_nor_counts():
    silent = {
        "a catch-up skipped the card": _card(skipped="recorded on time", names_ingested=0),
        "the card's ingest raised": _card(error="ingest: boom", names_ingested=0),
        "another job held the company": _card(
            company_lock_waits=[{"security_id": X, "ingested": False}]
        ),
        "onboarding deferred it": _card(onboarding=[{"security_id": X, "deferred": True}]),
    }
    for why, card in silent.items():
        newest = _one(_pass(9, card), _pass(8, _card(errors=[_err()])), _pass(7, _card()))
        assert (newest.passes, newest.last_failed) == (1, date(2099, 1, 8)), why
        between = _one(
            _pass(9, _card(errors=[_err()])),
            _pass(8, card),
            _pass(7, _card(errors=[_err()])),
            _pass(6, _card()),
        )
        assert (between.passes, between.at_least) == (2, False), why


def test_a_lock_wait_that_ended_in_a_walk_is_a_clean_try():
    waited = _card(company_lock_waits=[{"security_id": X, "ingested": True}])
    assert failing_fetches([_pass(9, waited), _pass(8, _card(errors=[_err()]))]).rows == ()


def test_a_company_on_two_cards_is_one_row_and_either_card_can_clear_it():
    both = _pass(8, _card(A, [_err()]), _card(B, [_err()]))
    assert _one(both).passes == 1
    skipped = _card(A, skipped="recorded on time", names_ingested=0)
    assert failing_fetches([_pass(9, skipped, _card(B)), both]).rows == ()


def test_a_card_gone_from_the_roster_takes_its_rows_and_a_new_card_starts_its_count():
    old = _pass(8, _card(A, [_err()]))
    assert failing_fetches([_pass(9, _card(B)), old]).rows == ()
    row = _one(_pass(9, _card(A, [_err()]), _card(B)), _pass(8, _card(B)))
    assert (row.passes, row.at_least) == (1, False)


def test_a_card_emptied_of_its_companies_takes_its_rows():
    old = _pass(8, _card(A, [_err()]))
    assert failing_fetches([_pass(9, _card(A, names_ingested=0)), old]).rows == ()


def test_a_call_step_that_failed_after_a_clean_ingest_still_clears_a_row():
    old = _pass(8, _card(errors=[_err()]))
    assert failing_fetches([_pass(9, _card(error="call: boom")), old]).rows == ()


def test_no_live_and_unfinished_passes_say_nothing():
    failing = _pass(7, _card(errors=[_err()]))
    got = failing_fetches(
        [_pass(9, _card(), mode="no-live"), _pass(8, _card(), status="running"), failing]
    )
    assert (got.passes_read, got.asof, len(got.rows)) == (1, date(2099, 1, 7), 1)
    assert failing_fetches([_pass(9, _card(), mode="no-live")]).asof is None


def test_damaged_rows_are_counted_and_never_prove_a_fetch_clean():
    old = _pass(8, _card(errors=[_err()]))
    for damaged in (
        _pass(9, _card(errors=["?"])),
        _pass(9, _card(errors=[{"security_id": "nope", "leg": "form4"}])),
        _pass(9, _card(errors=[{"security_id": Y}])),
        _pass(9, _card(name_errors="?")),
        _pass(9, "not a card"),
        {**_pass(9), "theses": None},
    ):
        got = failing_fetches([damaged, old])
        assert (got.unreadable, len(got.rows)) == (1, 1), damaged


def test_a_record_from_before_the_filing_index_says_nothing_of_it():
    index = {"security_id": X, "ticker": "XXX", "error": _404}
    older = _card()
    del older["filing_index_errors"]
    row = _one(_pass(9, _card(index=[index])), _pass(8, older))
    assert (row.passes, row.at_least) == (1, True)


def test_the_reason_is_the_status_alone():
    assert short_reason(_404) == "404 Not Found"
    assert short_reason("Server error '503 anything a server wrote' for url") == (
        "503 Service Unavailable"
    )
    assert short_reason("'599 hush'") == "HTTP 599"
    for raw in ("duplicate key value (secret)=(hush)", "", None, "'2099 rows'"):
        assert short_reason(raw) == NO_STATUS


def test_it_reads_what_the_real_writer_writes(tmp_path):
    sid = UUID(X)

    def write(day: int, **name):
        at = datetime(2099, 1, day, 3, 30, tzinfo=timezone.utc)
        card = ThesisRunResult(thesis_id=UUID(A), name="Generic card")
        card.ingested = [NameResult("XXX", sid, 0, 0, **name)]
        write_cron_run_log(
            [card],
            asof=date(2099, 1, day),
            allow_live=True,
            started_at=at,
            finished_at=at.replace(minute=59),
            base_dir=tmp_path,
        )

    write(7)
    write(8, error=f"form8k: {_404}", leg_errors=(("form8k", _404),), filing_index_error="boom")
    got = failing_fetches(list_run_logs(base_dir=tmp_path))
    assert {(r.leg, r.passes, r.at_least, r.reason) for r in got.rows} == {
        ("form8k", 1, False, "404 Not Found"),
        ("filing_index", 1, False, NO_STATUS),
    }
    write(9)
    assert failing_fetches(list_run_logs(base_dir=tmp_path)).rows == ()

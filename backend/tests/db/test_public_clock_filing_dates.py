"""The public clock for filings dated by their SEC acceptance (F7) and share counts given a public date (F9).

- An evening 8-K re-dated by the repair (a new version: ``accepted`` + ``valid_from`` = the acceptance's market
  day) is read on MONDAY's history view, every version of the fact shares that one instant (the old version never
  wins a later read), and the backtest mirror keeps exactly that version.
- THE TWO GATES (the F6 trap): a Tuesday 8-K is never in Monday's view even with a history cutoff past its
  acceptance — ``valid_from <= asof`` still guards the day.
- A share count counts from its filing's acceptance (its ``filing_accepted``, or a restating version's), a version
  never counts before the one it replaced (the running max), and with every version visible the public pick is
  the record pick.
- S25: the ADS ratio is part of a share count's statement. A version that changes only the ratio (or its status or
  change date) never borrows the older version's filing acceptance, and never drags the older version to its own.
- The freeze ceiling reads each as it stood at the cut.

Dates: 2026-10-26 is a Monday; EDT (UTC-4). Fixed instants throughout.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal

from psycopg import sql

from db.bitemporal import append_fact, as_of
from db.public_clock import (
    _SAME_STATEMENT,
    PUBLIC_COL,
    PUBLIC_TIME,
    public_params,
    public_versions_sql,
)
from db.session import DEFAULT_TENANT_ID
from domain import ads
from domain.market_time import market_tz

T = DEFAULT_TENANT_ID
UTC = timezone.utc
FAR = datetime(2100, 1, 1, tzinfo=UTC)
MON, TUE = date(2026, 10, 26), date(2026, 10, 27)
EVENING = datetime(2026, 10, 26, 22, 5, tzinfo=UTC)  # 18:05 EDT Monday


def _end_of(d: date) -> datetime:
    """Midnight ET after ``d`` — today's history cutoff (``known_at_for_asof``)."""
    return datetime.combine(d, time(23, 59, 59), tzinfo=market_tz())


def _read(db, table, sid, asof, known_at, clock="public"):
    return as_of(db, table, security_id=sid, asof=asof, known_at=known_at, tenant_id=T, clock=clock)


def _8k(sid, accession, *, valid_from, filed, recorded_at, accepted=None):
    return {
        "tenant_id": T,
        "security_id": sid,
        "form": "8-K",
        "items": ["8.01"],
        "accession": accession,
        "filed": filed,
        "accepted": accepted,
        "source_ref": f"https://www.sec.gov/Archives/edgar/data/1/{accession}-index.htm",
        "valid_from": valid_from,
        "recorded_at": recorded_at,
    }


def _redated_8k(db, sid) -> None:
    """Stored before the rule (dated by its Tuesday filing date), then re-dated by the repair (Monday evening)."""
    append_fact(
        db,
        "fact_corporate_event",
        _8k(
            sid,
            "ACC-EVE",
            valid_from=TUE,
            filed=TUE,
            recorded_at=datetime(2026, 10, 28, tzinfo=UTC),
        ),
    )
    append_fact(
        db,
        "fact_corporate_event",
        _8k(
            sid,
            "ACC-EVE",
            valid_from=MON,
            filed=TUE,
            recorded_at=datetime(2026, 10, 31, tzinfo=UTC),
            accepted=EVENING,
        ),
    )
    db.commit()


def test_a_re_dated_8k_is_read_on_the_night_it_appeared_and_its_old_version_never_wins(
    db, security_id
):
    _redated_8k(db, security_id)
    mon = _read(db, "fact_corporate_event", security_id, MON, _end_of(MON))
    assert [(r["valid_from"], r["recorded_at"]) for r in mon] == [(MON, EVENING)]
    # a later view reads the re-dated version too — every version shares the fact's one acceptance, and the
    # newest statement wins (the old version, dated Tuesday, never returns)
    tue = _read(db, "fact_corporate_event", security_id, TUE, _end_of(TUE))
    assert [(r["valid_from"], r["accepted"], r["recorded_at"]) for r in tue] == [
        (MON, EVENING, EVENING)
    ]
    # with every version visible the public pick is the record pick
    rec = _read(db, "fact_corporate_event", security_id, TUE, FAR, clock="record")
    assert [r["id"] for r in rec] == [r["id"] for r in tue]


def test_a_tuesday_8k_never_reaches_mondays_view_whatever_the_cutoff(db, security_id):
    """The F6 trap: a cutoff later than midnight (06:00 the next session, say) admits a Tuesday-morning
    acceptance's INSTANT — the ``valid_from <= asof`` gate still keeps the Tuesday filing out of Monday.
    """
    tue_morning = datetime(2026, 10, 27, 14, 0, tzinfo=UTC)  # 10:00 EDT Tuesday
    append_fact(
        db,
        "fact_corporate_event",
        _8k(
            security_id,
            "ACC-TUE",
            valid_from=TUE,
            filed=TUE,
            recorded_at=datetime(2026, 10, 28, tzinfo=UTC),
            accepted=tue_morning,
        ),
    )
    db.commit()
    late_cutoff = datetime(2026, 10, 27, 15, 0, tzinfo=UTC)  # past the acceptance
    assert _read(db, "fact_corporate_event", security_id, MON, late_cutoff) == []
    assert [
        r["accession"] for r in _read(db, "fact_corporate_event", security_id, TUE, late_cutoff)
    ] == ["ACC-TUE"]


def test_an_8k_with_no_acceptance_counts_from_06_00_of_its_filing_day(db, security_id):
    append_fact(
        db,
        "fact_corporate_event",
        _8k(
            security_id,
            "ACC-OLD",
            valid_from=TUE,
            filed=TUE,
            recorded_at=datetime(2026, 11, 5, tzinfo=UTC),
        ),
    )
    db.commit()
    (row,) = _read(db, "fact_corporate_event", security_id, TUE, _end_of(TUE))
    # its filing day at EDGAR's open — the first instant of that day's night (F6; it was 00:00, which the night
    # before's cap, to 06:00, would have reached)
    assert row["recorded_at"] == datetime.combine(TUE, time(6), tzinfo=market_tz())


def test_the_mirror_keeps_the_re_dated_version_at_the_acceptance(db, security_id):
    from replay.export import _read_table_public

    _redated_8k(db, security_id)
    _schema, kept, counts = _read_table_public(db, "fact_corporate_event", T)
    mine = [r for r in kept if r["security_id"] == security_id]
    assert [(r["valid_from"], r["recorded_at"]) for r in mine] == [(MON, EVENING)]
    assert counts["identities_lost"] == 0
    db.commit()


def test_the_freeze_ceiling_reads_an_8k_as_it_stood_at_the_cut(db, security_id):
    _redated_8k(db, security_id)

    def instants(cut: datetime | None) -> set[datetime]:
        q = public_versions_sql(
            "fact_corporate_event",
            where=sql.SQL("tenant_id = %(t)s AND security_id = %(s)s"),
            ceiling=cut is not None,
        )
        with db.cursor() as cur:
            cur.execute(q, {"t": T, "s": security_id, **public_params(cut)})
            return {r[PUBLIC_COL] for r in cur.fetchall()}

    start_tue = datetime.combine(TUE, time(6), tzinfo=market_tz())  # the filing day's 06:00 (F6)
    assert instants(datetime(2026, 10, 29, tzinfo=UTC)) == {
        start_tue
    }  # the cut held the old version only
    assert instants(None) == {EVENING}
    db.commit()


# --- F9: share counts -----------------------------------------------------------------------------------------

REF = "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/q3.htm"
FILED_AT = datetime(2026, 8, 7, 20, 0, tzinfo=UTC)  # the 10-Q's acceptance
RATIFIED = datetime(2026, 9, 10, tzinfo=UTC)


def _shares(db, sid, shares, *, recorded_at, accepted=None, valid_from=date(2026, 8, 3)):
    append_fact(
        db,
        "fact_shares_outstanding",
        {
            "tenant_id": T,
            "security_id": sid,
            "shares": shares,
            "source": "10-q-cover",
            "source_ref": REF,
            "ratified_by": "auto",
            "valid_from": valid_from,
            "recorded_at": recorded_at,
            "filing_accession": "0000000001-26-000001" if accepted else None,
            "filing_accepted": accepted,
        },
    )
    db.commit()


def test_a_share_count_counts_from_its_filing_not_its_ratification(db, security_id):
    _shares(db, security_id, 100.0, recorded_at=RATIFIED, accepted=FILED_AT)
    between = datetime(2026, 8, 20, tzinfo=UTC)
    (row,) = _read(db, "fact_shares_outstanding", security_id, date(2026, 8, 20), between)
    assert row["recorded_at"] == FILED_AT and float(row["shares"]) == 100.0
    assert (
        _read(
            db,
            "fact_shares_outstanding",
            security_id,
            date(2026, 8, 6),
            datetime(2026, 8, 7, tzinfo=UTC),
        )
        == []
    )


def test_a_restating_version_gives_the_older_one_its_publication(db, security_id):
    """The repair appends a RESTATEMENT (same count, same date) carrying the publication: both versions are one
    statement, so both count from the filing, and the restatement (newest) is the one read."""
    _shares(db, security_id, 100.0, recorded_at=RATIFIED)  # stored before F9
    _shares(
        db, security_id, 100.0, recorded_at=datetime(2026, 10, 31, tzinfo=UTC), accepted=FILED_AT
    )
    (row,) = _read(
        db,
        "fact_shares_outstanding",
        security_id,
        date(2026, 8, 20),
        datetime(2026, 8, 20, tzinfo=UTC),
    )
    assert row["recorded_at"] == FILED_AT and row["filing_accepted"] == FILED_AT


def test_a_later_version_never_counts_before_the_one_it_replaced(db, security_id):
    """An operator override (no cover row: no publication) counts from its own ratification; the version before
    it keeps its filing's instant — the running max keeps the pick monotone."""
    _shares(db, security_id, 100.0, recorded_at=RATIFIED, accepted=FILED_AT)
    override = datetime(2026, 9, 20, tzinfo=UTC)
    _shares(db, security_id, 120.0, recorded_at=override)
    mid = _read(
        db,
        "fact_shares_outstanding",
        security_id,
        date(2026, 9, 15),
        datetime(2026, 9, 15, tzinfo=UTC),
    )
    assert [float(r["shares"]) for r in mid] == [100.0]
    late = _read(db, "fact_shares_outstanding", security_id, date(2026, 10, 1), FAR)
    assert [(float(r["shares"]), r["recorded_at"]) for r in late] == [(120.0, override)]
    rec = _read(db, "fact_shares_outstanding", security_id, date(2026, 10, 1), FAR, clock="record")
    assert [r["id"] for r in rec] == [r["id"] for r in late]


def test_an_older_filings_count_cannot_jump_ahead_of_its_predecessor(db, security_id):
    """A later version whose count is an OLDER filing's cover (its own instant earlier) is lifted to the instant
    of the version it replaced — never earlier — so the newest version still wins every later read.
    """
    _shares(db, security_id, 100.0, recorded_at=RATIFIED, accepted=FILED_AT)
    older = datetime(2026, 5, 8, 20, 0, tzinfo=UTC)  # the previous 10-Q, its cover as of 05-04
    _shares(
        db,
        security_id,
        90.0,
        recorded_at=datetime(2026, 9, 20, tzinfo=UTC),
        accepted=older,
        valid_from=date(2026, 5, 4),
    )
    (row,) = _read(db, "fact_shares_outstanding", security_id, date(2026, 10, 1), FAR)
    assert (
        float(row["shares"]) == 90.0 and row["recorded_at"] == FILED_AT
    )  # max(own 05-08, predecessor 08-07)


def test_the_freeze_ceiling_reads_a_share_count_as_it_stood_at_the_cut(db, security_id):
    _shares(db, security_id, 100.0, recorded_at=RATIFIED)
    _shares(
        db, security_id, 100.0, recorded_at=datetime(2026, 10, 31, tzinfo=UTC), accepted=FILED_AT
    )

    def instants(cut: datetime | None) -> list[datetime]:
        q = public_versions_sql(
            "fact_shares_outstanding",
            where=sql.SQL("tenant_id = %(t)s AND security_id = %(s)s"),
            ceiling=cut is not None,
        )
        with db.cursor() as cur:
            cur.execute(q, {"t": T, "s": security_id, **public_params(cut)})
            return sorted(r[PUBLIC_COL] for r in cur.fetchall())

    assert instants(datetime(2026, 10, 1, tzinfo=UTC)) == [
        RATIFIED
    ]  # before the restatement: ratification
    assert instants(None) == [FILED_AT, FILED_AT]
    db.commit()


# --- S25: the ADS ratio is part of the statement ----------------------------------------------------------------
#
# Two versions of one share-count fact are ONE statement (one publication) only when they state the same count on
# the same date WITH THE SAME ADS RATIO (``domain.ads.SHARE_KEYS``: the ratio as ``ads.ratio_of`` reads it, its
# status and its change date). A version that changes only the ratio is a different statement: it counts from its
# own filing, else from when it was written, and the version before it keeps its own filing's instant.

RATIO_FIXED = datetime(2026, 9, 20, tzinfo=UTC)  # when a ratio-only version was written
SHARES = "fact_shares_outstanding"


def _ads_version(db, sid, *, recorded_at, accepted=None, valid_from=date(2026, 8, 3), **ads_cols):
    """One version of one fact (the same ``source_ref``): the count fixed, the ADS columns as given."""
    append_fact(
        db,
        SHARES,
        {
            "tenant_id": T,
            "security_id": sid,
            "shares": 1_000_000.0,
            "source": "20-f-cover",
            "source_ref": REF,
            "ratified_by": "auto",
            "valid_from": valid_from,
            "recorded_at": recorded_at,
            "filing_accession": "0000000001-26-000001" if accepted else None,
            "filing_accepted": accepted,
            **ads_cols,
        },
    )
    db.commit()


def _count(db, sid) -> int:
    """The TABLE's rows for the security (not the read: the as-of read dedups)."""
    with db.cursor() as cur:
        cur.execute(f"SELECT count(*) AS n FROM {SHARES} WHERE security_id = %s", (sid,))
        n = cur.fetchone()["n"]
    db.commit()
    return n


def _instants(db, sid, cut: datetime | None = None) -> list[datetime]:
    """Every version's public instant, from the one SQL the history read and the backtest export share."""
    q = public_versions_sql(
        SHARES,
        where=sql.SQL("tenant_id = %(t)s AND security_id = %(s)s"),
        ceiling=cut is not None,
    )
    with db.cursor() as cur:
        cur.execute(q, {"t": T, "s": sid, **public_params(cut)})
        out = sorted(r[PUBLIC_COL] for r in cur.fetchall())
    db.commit()
    return out


def test_a_ratio_only_version_never_borrows_the_old_filings_acceptance(db, security_id):
    """LGHL-shaped: the count and its date unchanged, the ratio read again as 32,500 (was 1) with no filing of its
    own on file. Between the old filing and the new version's write, a history view reads the OLD ratio (the new
    one was not public yet); after it, the new one. Nothing is hidden: both versions stay, each with its instant.
    """
    _ads_version(
        db,
        security_id,
        recorded_at=RATIFIED,
        accepted=FILED_AT,
        ads_ratio=1,
        ads_shares_per_ads=Decimal(1),
        ads_ratio_status="known",
    )
    _ads_version(
        db,
        security_id,
        recorded_at=RATIO_FIXED,
        ads_ratio=32_500,
        ads_shares_per_ads=Decimal(32_500),
        ads_ratio_status="known",
    )
    assert _count(db, security_id) == 2

    (mid,) = _read(db, SHARES, security_id, date(2026, 9, 15), datetime(2026, 9, 15, tzinfo=UTC))
    assert ads.ratio_of(mid) == 1 and mid["recorded_at"] == FILED_AT
    (late,) = _read(db, SHARES, security_id, date(2026, 10, 1), FAR)
    assert ads.ratio_of(late) == 32_500 and late["recorded_at"] == RATIO_FIXED
    assert _instants(db, security_id) == [FILED_AT, RATIO_FIXED]
    # with every version visible the public pick is still the record pick (the live read is unchanged)
    rec = _read(db, SHARES, security_id, date(2026, 10, 1), FAR, clock="record")
    assert [r["id"] for r in rec] == [late["id"]]
    assert _count(db, security_id) == 2  # the reads wrote nothing


def test_a_later_filings_ratio_never_drags_the_old_version_to_its_acceptance(db, security_id):
    """The same fact restated with a NEW ratio carrying a later filing's acceptance R: the old version keeps its
    own acceptance A, so a view between A and R reads the old ratio (it read nothing before S25: the old version
    took R), and from R the new one."""
    later = datetime(2026, 9, 18, 20, 0, tzinfo=UTC)  # R, the later filing's acceptance
    _ads_version(
        db,
        security_id,
        recorded_at=RATIFIED,
        accepted=FILED_AT,
        ads_ratio=1,
        ads_shares_per_ads=Decimal(1),
        ads_ratio_status="known",
    )
    _ads_version(
        db,
        security_id,
        recorded_at=RATIO_FIXED,
        accepted=later,
        ads_ratio=32_500,
        ads_shares_per_ads=Decimal(32_500),
        ads_ratio_status="known",
    )
    assert _count(db, security_id) == 2

    (between,) = _read(
        db, SHARES, security_id, date(2026, 8, 20), datetime(2026, 8, 20, tzinfo=UTC)
    )
    assert ads.ratio_of(between) == 1 and between["recorded_at"] == FILED_AT
    (after,) = _read(db, SHARES, security_id, date(2026, 9, 19), datetime(2026, 9, 19, tzinfo=UTC))
    assert ads.ratio_of(after) == 32_500 and after["recorded_at"] == later
    assert _instants(db, security_id) == [FILED_AT, later]
    assert _count(db, security_id) == 2


def test_a_stated_ratio_change_date_is_its_own_statement(db, security_id):
    """BWAY-shaped: 2 ordinary shares per ADS on the 2025-12-31 count both times, the second version adding the
    stated change effective 2026-03-03 (``ads_ratio_changes_on``, which withholds or re-scales the cap). Written
    later with no filing of its own, it counts from its write, not from the 20-F's acceptance."""
    accepted = datetime(2026, 4, 15, 20, 0, tzinfo=UTC)
    first, second = datetime(2026, 5, 1, tzinfo=UTC), datetime(2026, 11, 30, tzinfo=UTC)
    common = {"valid_from": date(2025, 12, 31), "ads_ratio": 2, "ads_ratio_status": "known"}
    _ads_version(db, security_id, recorded_at=first, accepted=accepted, **common)
    _ads_version(
        db, security_id, recorded_at=second, ads_ratio_changes_on=date(2026, 3, 3), **common
    )
    (mid,) = _read(db, SHARES, security_id, date(2026, 6, 1), datetime(2026, 6, 1, tzinfo=UTC))
    assert mid["ads_ratio_changes_on"] is None and mid["recorded_at"] == accepted
    (late,) = _read(db, SHARES, security_id, date(2026, 12, 1), FAR)
    assert late["ads_ratio_changes_on"] == date(2026, 3, 3) and late["recorded_at"] == second
    assert _instants(db, security_id) == [accepted, second]
    assert _count(db, security_id) == 2


def test_an_integer_ratio_and_its_exact_restatement_are_one_statement(db, security_id):
    """A row stored before 0222 carries only the integer ``ads_ratio`` 5; the repair's restatement carries 5 in both
    columns and the filing's acceptance. ``ads.ratio_of`` reads both as 5, so they stay one statement and the old
    version counts from the filing too (the F9 rule, unchanged)."""
    _ads_version(db, security_id, recorded_at=RATIFIED, ads_ratio=5, ads_ratio_status="known")
    _ads_version(
        db,
        security_id,
        recorded_at=datetime(2026, 10, 31, tzinfo=UTC),
        accepted=FILED_AT,
        ads_ratio=5,
        ads_shares_per_ads=Decimal(5),
        ads_ratio_status="known",
    )
    assert _instants(db, security_id) == [FILED_AT, FILED_AT]
    (row,) = _read(db, SHARES, security_id, date(2026, 8, 20), datetime(2026, 8, 20, tzinfo=UTC))
    assert row["filing_accepted"] == FILED_AT and ads.ratio_of(row) == 5


def test_the_statement_key_covers_every_ads_column_a_cap_reads():
    """Every column the cap reader takes off a share row (``domain.ads.SHARE_KEYS``) is in the statement key, so a
    new ADS column cannot be left out of it silently. ``filing_accepted`` is the publication itself (0229 put it
    in ``SHARE_KEYS`` for ``ads.count_scale``), never part of the key. Pure: no database."""
    keyed = {c for cols in _SAME_STATEMENT[SHARES] for c in cols}
    assert set(ads.SHARE_KEYS) - {PUBLIC_TIME[SHARES].column} <= keyed
    assert PUBLIC_TIME[SHARES].column not in keyed
    assert {"count_basis_date", "ads_ratio_read_on"} <= keyed


def test_a_basis_only_version_never_borrows_the_old_filings_acceptance(db, security_id):
    """SMX-shaped (0229): the count and its date unchanged, a later version that only sets ``count_basis_date``
    (the steward's Fix: the count is on the post-split basis of 2026-02-17) with no filing of its own counts from
    when it was written, and the version before it keeps its own filing's instant."""
    _ads_version(db, security_id, recorded_at=RATIFIED, accepted=FILED_AT)
    _ads_version(db, security_id, recorded_at=RATIO_FIXED, count_basis_date=date(2026, 8, 10))
    assert _count(db, security_id) == 2
    (mid,) = _read(db, SHARES, security_id, date(2026, 9, 15), datetime(2026, 9, 15, tzinfo=UTC))
    assert mid["count_basis_date"] is None and mid["recorded_at"] == FILED_AT
    (late,) = _read(db, SHARES, security_id, date(2026, 10, 1), FAR)
    assert late["count_basis_date"] == date(2026, 8, 10) and late["recorded_at"] == RATIO_FIXED
    assert _instants(db, security_id) == [FILED_AT, RATIO_FIXED]
    assert _count(db, security_id) == 2


def test_a_ratio_read_day_only_version_is_its_own_statement(db, security_id):
    """A version that only adds the day its ADS ratio was read (0229) counts from its own write, never the older
    filing's acceptance."""
    common = {"ads_ratio": 20, "ads_shares_per_ads": Decimal(20), "ads_ratio_status": "known"}
    _ads_version(db, security_id, recorded_at=RATIFIED, accepted=FILED_AT, **common)
    _ads_version(
        db, security_id, recorded_at=RATIO_FIXED, ads_ratio_read_on=date(2026, 4, 30), **common
    )
    assert _instants(db, security_id) == [FILED_AT, RATIO_FIXED]
    assert _count(db, security_id) == 2


def test_the_freeze_ceiling_reads_a_ratio_only_version_as_it_stood_at_the_cut(db, security_id):
    _ads_version(
        db,
        security_id,
        recorded_at=RATIFIED,
        accepted=FILED_AT,
        ads_ratio=1,
        ads_ratio_status="known",
    )
    _ads_version(
        db, security_id, recorded_at=RATIO_FIXED, ads_ratio=32_500, ads_ratio_status="known"
    )
    assert _instants(db, security_id, datetime(2026, 9, 1, tzinfo=UTC)) == []
    assert _instants(db, security_id, datetime(2026, 9, 15, tzinfo=UTC)) == [FILED_AT]
    assert _instants(db, security_id, FAR) == [FILED_AT, RATIO_FIXED]

"""Set-aside versions: the stored fact versions every read skips, defined once.

The sources: ``fundamentals_set_aside`` (rows the quality screen would have refused); for the two
platform value tables, the version a steward wrote once an ``undo`` names that decision; for
``fact_activist_stake``, a filing a later version found to be about another company. Every as-of read
and the replay mirror skip an active set-aside before the pick, as if the bad row were never stored.
Trusted literals only."""

from __future__ import annotations

from psycopg import sql

# THE ACTIVE PREDICATE over ``fundamentals_set_aside AS s``, stated once: a set_aside no revoke references. The
# one revoke per set_aside (0062's partial unique index) and the same-version / never-a-revoke trigger make this
# single NOT EXISTS exact. The repository and every read use it, so "active" cannot mean two things.
ACTIVE_SQL = (
    "s.action = 'set_aside' "
    "AND NOT EXISTS (SELECT 1 FROM fundamentals_set_aside r WHERE r.revokes = s.id)"
)

# The fact tables a set-aside can name -> the ids of their ACTIVE set-aside versions: fundamentals (0062), and the
# two platform value tables (0205, ``_undone_steward_writes``).
_SET_ASIDE_IDS: dict[str, str] = {
    "fact_fundamentals": f"SELECT s.fact_id FROM fundamentals_set_aside s WHERE {ACTIVE_SQL}",
}


def _undone_steward_writes(fact_type: str, *, at: bool = False) -> str:
    """The steward source: the fact versions a steward approve or correct wrote that a later
    ``undo`` names. Only non-NULL ``fact_id`` values are selected, since a NULL inside ``NOT IN``
    would blank every read. ``at`` = the cut form: the decision and its undo both recorded by the
    cut."""
    cut_d = " AND d.recorded_at <= {at}" if at else ""
    cut_u = " AND u.recorded_at <= {at}" if at else ""
    return (
        "SELECT d.fact_id FROM platform_value_decision d "
        f"WHERE d.fact_type = '{fact_type}' AND d.action IN ('approve', 'correct') "
        f"AND d.fact_id IS NOT NULL{cut_d} "
        "AND EXISTS (SELECT 1 FROM platform_value_decision u "
        f"WHERE u.revokes = d.id AND u.action = 'undo'{cut_u})"
    )


# The two platform value tables (``domain.platform_values.TABLE_OF``): their set-asides are undone steward writes.
_PLATFORM_VALUE_TYPES: dict[str, str] = {
    "fact_shares_outstanding": "shares_outstanding",
    "fact_cash_burn": "cash_burn",
}
_SET_ASIDE_IDS.update({t: _undone_steward_writes(ft) for t, ft in _PLATFORM_VALUE_TYPES.items()})


def _about_another_company(*, at: bool = False) -> str:
    """The 13D source: every version of a filing recorded up to and including one that carries
    ``other_subject_cik``. A version recorded after it is read as usual. ``at`` = the cut form."""
    cut = " AND m.recorded_at <= {at}" if at else ""
    return (
        "SELECT v.id FROM fact_activist_stake m JOIN fact_activist_stake v "
        "ON v.tenant_id = m.tenant_id AND v.security_id = m.security_id "
        "AND v.accession = m.accession AND v.recorded_at <= m.recorded_at "
        f"WHERE m.other_subject_cik IS NOT NULL{cut}"
    )


_SET_ASIDE_IDS["fact_activist_stake"] = _about_another_company()


def has_set_aside(table: str) -> bool:
    """Can a stored version of ``table`` be set aside (does its read carry the exclusion)?"""
    return table in _SET_ASIDE_IDS


def active_ids_sql(table: str) -> str:
    """The SELECT of the ids of ``table``'s ACTIVE set-aside versions (a trusted literal)."""
    return _SET_ASIDE_IDS[table]


# THE SAME JUDGMENT AS IT STOOD AT A CUT (the Scoreboard editions' freeze ceiling, ``db.public_clock``): a
# set-aside counts only if it was RECORDED by the cut, and a revoke undoes it only if the revoke was recorded by
# the cut too — so a set-aside, or a revoke, written after an edition was cut can never change that edition's
# mirror (the store is append-only, so the cut reproduces). ``{at}`` is the caller's bound placeholder.
_SET_ASIDE_IDS_AT: dict[str, str] = {
    "fact_fundamentals": (
        "SELECT s.fact_id FROM fundamentals_set_aside s WHERE s.action = 'set_aside' "
        "AND s.recorded_at <= {at} AND NOT EXISTS (SELECT 1 FROM fundamentals_set_aside r "
        "WHERE r.revokes = s.id AND r.recorded_at <= {at})"
    ),
}
_SET_ASIDE_IDS_AT.update(
    {t: _undone_steward_writes(ft, at=True) for t, ft in _PLATFORM_VALUE_TYPES.items()}
)
_SET_ASIDE_IDS_AT["fact_activist_stake"] = _about_another_company(at=True)


def active_ids(table: str, *, at: sql.Composable | None = None) -> sql.Composable:
    """The ids of ``table``'s ACTIVE set-aside versions as a composable: ``at`` = None is exactly
    ``active_ids_sql`` (active now); ``at`` = a bound placeholder for a cut = active AS OF that cut.
    """
    if at is None:
        return sql.SQL(_SET_ASIDE_IDS[table])  # noqa: S608 — a module constant, never caller input
    return sql.SQL(_SET_ASIDE_IDS_AT[table]).format(at=at)  # noqa: S608 — a module constant


def exclusion_sql(
    table: str, *, alias: str | None = None, at: sql.Composable | None = None
) -> sql.Composable:
    """`` AND <id> NOT IN (<active set-aside ids>)`` for ``table`` (``<id>`` qualified by
    ``alias``), else the empty SQL, appended to a read's WHERE. Every registered list selects only
    non-NULL ids, so ``NOT IN`` is exact. ``at`` (a bound placeholder, the freeze ceiling's) judges
    the set-asides as they stood at that cut."""
    if table not in _SET_ASIDE_IDS:
        return sql.SQL("")
    col = sql.Identifier(alias, "id") if alias else sql.Identifier("id")
    return sql.SQL(" AND {col} NOT IN ({ids})").format(col=col, ids=active_ids(table, at=at))


__all__ = [
    "ACTIVE_SQL",
    "has_set_aside",
    "active_ids_sql",
    "active_ids",
    "exclusion_sql",
]

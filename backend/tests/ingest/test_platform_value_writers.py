"""V2 W2d: GUARD EVERY WRITER of the platform value tables.

A share count and cash/burn are PLATFORM VALUES (``docs/PLATFORM_VALUES.md``): one value per company for everyone,
in the data tenant, set by the machine from a clean filing (``auto``) or by the steward (their email). Every value
a user sees is chosen by ONE pick and judged by ONE state rule, and the steward's undo works by setting a version
aside. A new writer that skips those paths (writes a workspace, re-appends an undone version, mints ``operator``
rows) would quietly undo V2, so this guard fails when ANY product code writes these tables outside a short,
named allowlist. It reads source code only (AST), no database. The ``tests/dashboards/test_one_pick.py`` and
``tests/app/test_shared_master_writes.py`` pattern. The allowed writers are written down here and in
``docs/PLATFORM_VALUES.md`` ("Who writes").

Two groups of tables: the VALUE tables (``fact_shares_outstanding``, ``fact_cash_burn``) and the RECORD tables
around them (``extraction_candidate``, ``platform_value_decision``, ``steward_pin``, ``stale_company_decision``).

Value tables, three rules:

(1) ``ingest_shares_outstanding`` / ``ingest_cash_burn`` (the ingest functions: the data-tenant check, then the
    append, then the change stamp) are called only by the named writers in ``_INGEST_CALLERS``.
(2) No other product file appends to, updates, deletes from or moves rows of the two tables: a file that names
    either table (or imports the generic fact-table list ``_FACT_IDENTITY``) AND calls ``append_fact`` on it (or on
    a table it computes) or holds a write statement against it (or against a table it computes) is listed in
    ``_DIRECT_WRITERS``.
(3) No product code stamps ``ratified_by="operator"`` (the V1 word, which the state read shows as "verified")
    except ``pipeline/seed.py``.

Record tables, two rules:

(4) The append functions (``platform_value_repo.append_candidate`` / ``append_decision`` / ``append_pin`` and
    ``stale_company_repo.append``) are called only from the writer that owns each, ``_RECORD_CALLERS``: the machine
    writes candidates, the steward writes decisions, pins and stale-company decisions.
(5) No other product file holds a write statement against a record table (or a table it computes, in a file that
    names one): only the two repositories that define the appends, ``_RECORD_DEFINERS``. The V2 cutover and the
    seed write none of them (the cutover keeps these tables whole: ``pipeline/v2_cutover.py``).

A STALE entry fails too: a listed writer that no longer writes is removed, never left to cover a future one.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[2]
_TABLES = ("fact_shares_outstanding", "fact_cash_burn")
# the record tables around the values: candidates, the steward's decisions and pins, the stale-company decisions
_RECORD_TABLES = (
    "extraction_candidate",
    "platform_value_decision",
    "steward_pin",
    "stale_company_decision",
)
_INGEST_FUNCTIONS = frozenset({"ingest_shares_outstanding", "ingest_cash_burn"})
_INGEST_MODULES = ("ingest.shares", "ingest.cash_burn")

# --- (1) the callers of the ingest functions --------------------------------------------------------------------
# file -> why it may write a platform value. Each is checked to still call an ingest function (stale = fail).
_INGEST_CALLERS: dict[str, str] = {
    # the machine's AUTO writer, under the company lock, honoring the pin (``ratified_by='auto'``)
    "platform_values/machine.py": "the machine writer",
    # the steward's approve / correct (``ratified_by=<the steward's email>``), under the lock
    "platform_values/steward.py": "the steward writer",
    # the demo seed: fixed 10-Q fixtures into the data tenant, ``operator`` (allowed by migration 0206's vocabulary)
    "pipeline/seed.py": "the demo seed's fixtures",
}

# --- (2) direct writers of the two tables -----------------------------------------------------------------------
# file -> why it may write the tables directly. Each is checked to still be detected as a writer (stale = fail).
_DIRECT_WRITERS: dict[str, str] = {
    # the generic append every fact writer goes through (``INSERT INTO {table}``); it checks nothing itself
    "db/bitemporal.py": "the generic append_fact (the definition)",
    # the two ingest functions: require_write_tenant first, then the append, then mark_changed
    "ingest/shares.py": "ingest_shares_outstanding (the definition)",
    "ingest/cash_burn.py": "ingest_cash_burn (the definition)",
    # the two repairs (V2 W2d): data tenant only (require_write_tenant), never a fact a steward decision names,
    # mark_changed before the commit (pipeline/platform_repair_guard.py)
    "pipeline/repair_shares_cover_dates.py": "a guarded repair (W2d)",
    "pipeline/repair_filing_dates.py": "a guarded repair (W2d)",
    # V2 W0b: the one-time, fork-guarded move of the founding workspace's rows INTO the data tenant
    "pipeline/v2_move.py": "the W0b platform-facts move (into the data tenant only)",
    # (``pipeline/v2_reset.py``, the W10a cutover, is no longer listed: it runs the move through
    # ``v2_move.relabel_legs`` above, and since it keeps V1's history (operator decision 2026-11-19) it builds no
    # write against a computed table, so it no longer writes either table directly.)
    # NOT V2-AWARE (found by this guard; outside W2's plan): deletes byte-identical duplicate versions in every
    # ``_FACT_IDENTITY`` table, every tenant. Listed so a NEW writer still fails; its V2 rules are a follow-up.
    "pipeline/dedup_identical_versions.py": "the duplicate-version dedup (generic; follow-up)",
}

# --- (3) the V1 word ----------------------------------------------------------------------------------------------
_OPERATOR_STAMPERS: dict[str, str] = {
    "pipeline/seed.py": "the demo seed's fixtures (carried-over V1 vocabulary, allowed by 0206)",
}

# --- (4) the callers of the record appends ------------------------------------------------------------------------
# append function -> the files that may call it. ``stale_company_repo.append`` is named by its module.
_RECORD_CALLERS: dict[str, frozenset[str]] = {
    "append_candidate": frozenset({"platform_values/machine.py"}),
    "append_decision": frozenset({"platform_values/steward.py"}),
    "append_pin": frozenset({"platform_values/steward.py"}),
    "stale_company_repo.append": frozenset({"platform_values/steward.py"}),
}
_PV_REPO_APPENDS = frozenset({"append_candidate", "append_decision", "append_pin"})
_STALE_REPO = "stale_company_repo"

# --- (5) direct writers of the record tables ----------------------------------------------------------------------
# file -> why it may hold a write statement against them. Each is checked to still be detected (stale = fail).
_RECORD_DEFINERS: dict[str, str] = {
    "repositories/platform_value_repo.py": "append_candidate, append_decision, append_pin (the definitions)",
    "repositories/stale_company_repo.py": "append (the definition)",
}


def _write_sql(tables: tuple[str, ...]) -> re.Pattern[str]:
    """A write statement whose target is one of ``tables``, or a table the code computes ({...} / %s)."""
    return re.compile(
        r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(?:\s+TABLE)?|COPY)\s+"
        r"(?:ONLY\s+)?(?:\"?(?:" + "|".join(tables) + r")\b|\{|%s)",
        re.IGNORECASE,
    )


_WRITE_SQL = _write_sql(_TABLES)
_RECORD_WRITE_SQL = _write_sql(_RECORD_TABLES)


def _product_sources(root: Path) -> Iterator[Path]:
    """Every product module under ``root`` (the backend): its package directories, never tests or a venv."""
    for d in sorted(root.iterdir()):
        if (
            d.is_dir()
            and not d.name.startswith(".")
            and d.name not in ("tests", "__pycache__", "data")
            and not d.name.endswith(".egg-info")
        ):
            yield from sorted(d.rglob("*.py"))


def _rel(root: Path, p: Path) -> str:
    return p.relative_to(root).as_posix()


# --- the detectors ----------------------------------------------------------------------------------------------


def _enclosing_calls(tree: ast.AST) -> Iterator[tuple[str, ast.Call]]:
    """``(innermost function name or "<module>", call)`` for every call in ``tree``."""

    def visit(node: ast.AST, fn: str) -> Iterator[tuple[str, ast.Call]]:
        here = node.name if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) else fn
        if isinstance(node, ast.Call):
            yield here, node
        for child in ast.iter_child_nodes(node):
            yield from visit(child, here)

    yield from visit(tree, "<module>")


def ingest_calls(path: Path) -> set[str]:
    """The functions in ``path`` that call an ingest function, however it was imported (a bare or aliased name
    from ``ingest.shares`` / ``ingest.cash_burn``, or any ``<x>.ingest_shares_outstanding(...)``).
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in _INGEST_MODULES:
            names |= {a.asname or a.name for a in node.names if a.name in _INGEST_FUNCTIONS}
    found: set[str] = set()
    for fn, call in _enclosing_calls(tree):
        f = call.func
        if (isinstance(f, ast.Name) and f.id in names) or (
            isinstance(f, ast.Attribute) and f.attr in _INGEST_FUNCTIONS
        ):
            found.add(fn)
    return found


def _strings(tree: ast.AST) -> Iterator[str]:
    """Every string constant, and every f-string as its source text (so ``f"UPDATE {t} ..."`` reads whole)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value
        elif isinstance(node, ast.JoinedStr):
            yield ast.unparse(node)


def _names_a_table(tree: ast.AST, tables: tuple[str, ...] = _TABLES) -> bool:
    if any(re.search(r"\b(?:" + "|".join(tables) + r")\b", s) for s in _strings(tree)):
        return True
    return tables is _TABLES and any(
        isinstance(n, ast.ImportFrom) and any(a.name == "_FACT_IDENTITY" for a in n.names)
        for n in ast.walk(tree)
    )


def _append_fact_targets_a_table(call: ast.Call) -> bool:
    """An ``append_fact(conn, <table>, ...)`` whose table is one of the two, or one the code computes."""
    f = call.func
    name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
    if name != "append_fact":
        return False
    arg = call.args[1] if len(call.args) > 1 else None
    arg = arg or next((k.value for k in call.keywords if k.arg == "table"), None)
    if isinstance(arg, ast.Constant):
        return arg.value in _TABLES
    return (
        True  # a computed table (a constant name, a dict lookup, a parameter): assume it may be one
    )


def _module_strings(tree: ast.AST) -> dict[str, str]:
    """The module's own string constants (``TABLE = "stale_company_decision"``): a computed target ``{TABLE}`` that
    names one of them is resolved, never assumed."""
    out: dict[str, str] = {}
    for node in getattr(tree, "body", []):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            out.update({t.id: node.value.value for t in node.targets if isinstance(t, ast.Name)})
    return out


def _writes_a_table(
    text: str,
    consts: dict[str, str],
    pattern: re.Pattern[str] = _WRITE_SQL,
    tables: tuple[str, ...] = _TABLES,
) -> bool:
    """A write statement in ``text`` whose target is one of the tables, or a computed one that may be: a ``{NAME}``
    that resolves to a module constant naming another table is not (``repositories/stale_company_repo.py`` writes
    ``stale_company_decision`` through ``{TABLE}`` and only reads share counts)."""
    for m in pattern.finditer(text):
        if m.group(0).endswith("{"):
            name = re.match(r"(\w+)\}", text[m.end() :])
            if name and name.group(1) in consts and consts[name.group(1)] not in tables:
                continue
        return True
    return False


def direct_writer(path: Path) -> bool:
    """Does ``path`` write either table directly (rule 2)?"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    if not _names_a_table(tree):
        return False
    if any(_append_fact_targets_a_table(c) for _fn, c in _enclosing_calls(tree)):
        return True
    consts = _module_strings(tree)
    return any(_writes_a_table(s, consts) for s in _strings(tree))


def record_direct_writer(path: Path) -> bool:
    """Does ``path`` hold a write statement against a record table (rule 5)? A computed target counts only in a
    file that names a record table; a ``{NAME}`` resolved to a module constant naming another table does not.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    if not _names_a_table(tree, _RECORD_TABLES):
        return False
    consts = _module_strings(tree)
    return any(
        _writes_a_table(s, consts, _RECORD_WRITE_SQL, _RECORD_TABLES) for s in _strings(tree)
    )


def _stale_repo_names(tree: ast.AST) -> tuple[set[str], set[str]]:
    """``(module aliases, bare names of append)`` for ``repositories.stale_company_repo`` however it is imported,
    at module level or inside a function: ``from repositories import stale_company_repo [as x]``,
    ``import repositories.stale_company_repo as x`` and ``from repositories.stale_company_repo import append``.
    """
    mods: set[str] = set()
    bare: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "repositories":
            mods |= {a.asname or a.name for a in node.names if a.name == _STALE_REPO}
        elif isinstance(node, ast.ImportFrom) and node.module == f"repositories.{_STALE_REPO}":
            bare |= {a.asname or a.name for a in node.names if a.name == "append"}
        elif isinstance(node, ast.Import):
            mods |= {
                a.asname for a in node.names if a.name == f"repositories.{_STALE_REPO}" and a.asname
            }
    return mods, bare


def record_append_calls(path: Path) -> set[str]:
    """The record append functions ``path`` calls (the keys of ``_RECORD_CALLERS``), however imported."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    mods, bare = _stale_repo_names(tree)
    aliases = {
        (a.asname or a.name): a.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "repositories.platform_value_repo"
        for a in node.names
        if a.name in _PV_REPO_APPENDS
    }
    found: set[str] = set()
    for _fn, call in _enclosing_calls(tree):
        f = call.func
        if isinstance(f, ast.Name):
            if f.id in aliases:
                found.add(aliases[f.id])
            elif f.id in bare:
                found.add("stale_company_repo.append")
        elif isinstance(f, ast.Attribute):
            if f.attr in _PV_REPO_APPENDS:
                found.add(f.attr)
            elif f.attr == "append":
                v = f.value
                if (isinstance(v, ast.Name) and v.id in mods) or (
                    isinstance(v, ast.Attribute)
                    and v.attr == _STALE_REPO
                    and isinstance(v.value, ast.Name)
                    and v.value.id == "repositories"
                ):
                    found.add("stale_company_repo.append")
    return found


def operator_stamps(path: Path) -> list[int]:
    """The lines in ``path`` that stamp ``ratified_by="operator"``: a keyword argument, a dict entry, or a
    parameter default."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    lines: list[int] = []

    def is_operator(v: ast.AST | None) -> bool:
        return isinstance(v, ast.Constant) and v.value == "operator"

    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "ratified_by" and is_operator(node.value):
            lines.append(node.value.lineno)
        elif isinstance(node, ast.Dict):
            for k, v in zip(node.keys, node.values, strict=True):
                if isinstance(k, ast.Constant) and k.value == "ratified_by" and is_operator(v):
                    lines.append(v.lineno)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            a = node.args
            pos = [*a.posonlyargs, *a.args]
            pairs = list(zip(pos[len(pos) - len(a.defaults) :], a.defaults, strict=True))
            pairs += [(arg, d) for arg, d in zip(a.kwonlyargs, a.kw_defaults, strict=True) if d]
            lines += [d.lineno for arg, d in pairs if arg.arg == "ratified_by" and is_operator(d)]
    return sorted(lines)


# --- the checks (pure over a source tree, so the self-tests run them on a planted tree) -----------------------


def ingest_offenders(root: Path) -> list[str]:
    """``file:function`` sites calling an ingest function that rule (1) does not allow."""
    out: list[str] = []
    for p in _product_sources(root):
        rel = _rel(root, p)
        for fn in sorted(ingest_calls(p)):
            if rel in _INGEST_CALLERS:
                continue
            out.append(f"{rel}:{fn}")
    return out


def direct_offenders(root: Path) -> list[str]:
    return [
        _rel(root, p)
        for p in _product_sources(root)
        if _rel(root, p) not in _DIRECT_WRITERS and direct_writer(p)
    ]


def record_call_offenders(root: Path) -> list[str]:
    """``file:append function`` sites calling a record append from a file that does not own it (rule 4)."""
    return [
        f"{_rel(root, p)}:{name}"
        for p in _product_sources(root)
        for name in sorted(record_append_calls(p))
        if _rel(root, p) not in _RECORD_CALLERS[name]
    ]


def record_direct_offenders(root: Path) -> list[str]:
    return [
        _rel(root, p)
        for p in _product_sources(root)
        if _rel(root, p) not in _RECORD_DEFINERS and record_direct_writer(p)
    ]


def operator_offenders(root: Path) -> list[str]:
    return [
        f"{_rel(root, p)}:{line}"
        for p in _product_sources(root)
        if _rel(root, p) not in _OPERATOR_STAMPERS
        for line in operator_stamps(p)
    ]


# --- (1) -----------------------------------------------------------------------------------------------------------


def test_the_ingest_writers_are_called_only_by_named_writers():
    offenders = ingest_offenders(_BACKEND)
    assert offenders == [], (
        f"{offenders} write a share count or cash/burn: a platform value is written only by the machine writer "
        "(platform_values/machine.py) or the steward writer (platform_values/steward.py) — or name the site in "
        "this guard's allowlist with the reason"
    )


def test_every_named_ingest_caller_still_writes():
    stale = []
    for rel in _INGEST_CALLERS:
        p = _BACKEND / rel
        if not p.exists():
            stale.append(f"{rel} (missing)")
            continue
        if not ingest_calls(p):
            stale.append(f"{rel} (calls no ingest function)")
    assert stale == [], f"drop these from _INGEST_CALLERS (or restore the write): {stale}"


# --- (2) -----------------------------------------------------------------------------------------------------------


def test_the_tables_are_written_directly_only_by_named_writers():
    offenders = direct_offenders(_BACKEND)
    assert offenders == [], (
        f"{offenders} write fact_shares_outstanding / fact_cash_burn directly: go through the ingest functions "
        "from a named writer, or name the file in _DIRECT_WRITERS with the reason (and its V2 rules: the data "
        "tenant only, never over a steward's decision, the change stamp)"
    )


def test_every_named_direct_writer_still_writes():
    stale = [
        rel
        for rel in _DIRECT_WRITERS
        if not (_BACKEND / rel).exists() or not direct_writer(_BACKEND / rel)
    ]
    assert stale == [], f"drop these from _DIRECT_WRITERS: {stale}"


# --- (3) -----------------------------------------------------------------------------------------------------------


def test_only_the_seed_stamps_operator():
    offenders = operator_offenders(_BACKEND)
    assert offenders == [], (
        f"{offenders} stamp ratified_by='operator': a new platform value is 'auto' (the machine) or the steward's "
        "email, never the V1 word"
    )
    stale = [
        rel
        for rel in _OPERATOR_STAMPERS
        if not (_BACKEND / rel).exists() or not operator_stamps(_BACKEND / rel)
    ]
    assert stale == [], f"drop these from _OPERATOR_STAMPERS: {stale}"


# --- (4) and (5) --------------------------------------------------------------------------------------------------


def test_the_record_appends_are_called_only_by_their_owning_writer():
    offenders = record_call_offenders(_BACKEND)
    assert offenders == [], (
        f"{offenders} append a candidate, decision, pin or stale-company decision: the machine writer "
        "(platform_values/machine.py) writes candidates, the steward writer (platform_values/steward.py) the "
        "rest — or name the site in _RECORD_CALLERS with the reason, and in docs/PLATFORM_VALUES.md"
    )


def test_every_named_record_caller_still_calls():
    called = {
        rel: record_append_calls(_BACKEND / rel) for rel in set().union(*_RECORD_CALLERS.values())
    }
    stale = [
        f"{rel}:{name}"
        for name, files in _RECORD_CALLERS.items()
        for rel in sorted(files)
        if name not in called[rel]
    ]
    assert stale == [], f"drop these from _RECORD_CALLERS (or restore the call): {stale}"


def test_the_record_tables_are_written_directly_only_by_their_repositories():
    offenders = record_direct_offenders(_BACKEND)
    assert offenders == [], (
        f"{offenders} write extraction_candidate / platform_value_decision / steward_pin / "
        "stale_company_decision directly: go through the repository appends from the owning writer"
    )


def test_every_named_record_definer_still_writes():
    stale = [
        rel
        for rel in _RECORD_DEFINERS
        if not (_BACKEND / rel).exists() or not record_direct_writer(_BACKEND / rel)
    ]
    assert stale == [], f"drop these from _RECORD_DEFINERS: {stale}"


# --- the guard is not vacuous: a planted writer of each shape is caught -------------------------------------------


def _plant(root: Path, rel: str, body: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding="utf-8")


def test_a_planted_ingest_caller_is_caught_in_every_import_shape(tmp_path):
    _plant(
        tmp_path,
        "pipeline/rogue.py",
        "from ingest.shares import ingest_shares_outstanding\n"
        "from ingest.cash_burn import ingest_cash_burn as icb\n"
        "import ingest.shares\n"
        "from ingest import cash_burn\n"
        "def a(conn):\n    ingest_shares_outstanding(conn, 1)\n"
        "def b(conn):\n    icb(conn, 1)\n"
        "def c(conn):\n    ingest.shares.ingest_shares_outstanding(conn, 1)\n"
        "def d(conn):\n    cash_burn.ingest_cash_burn(conn, 1)\n"
        "def e(conn):\n    ingest_revenue_mix(conn, 1)\n",
    )
    assert ingest_offenders(tmp_path) == [
        "pipeline/rogue.py:a",
        "pipeline/rogue.py:b",
        "pipeline/rogue.py:c",
        "pipeline/rogue.py:d",
    ]


def test_a_named_writer_passes_and_another_caller_in_the_same_file_name_does_not(tmp_path):
    call = "from ingest.shares import ingest_shares_outstanding\n"
    _plant(
        tmp_path, "pipeline/seed.py", call + "def s(conn):\n    ingest_shares_outstanding(conn)\n"
    )
    _plant(
        tmp_path,
        "app/routers/workbench.py",
        call + "def other_route(conn):\n    ingest_shares_outstanding(conn)\n",
    )
    assert ingest_offenders(tmp_path) == ["app/routers/workbench.py:other_route"]


def test_a_planted_direct_writer_is_caught(tmp_path):
    _plant(
        tmp_path,
        "pipeline/rogue_append.py",
        "from db.bitemporal import append_fact\n"
        "def a(conn):\n    append_fact(conn, 'fact_cash_burn', {})\n",
    )
    _plant(
        tmp_path,
        "pipeline/rogue_computed.py",
        "from db.bitemporal import append_fact\nTABLE = 'fact_shares_outstanding'\n"
        "def a(conn):\n    append_fact(conn, TABLE, {})\n",
    )
    _plant(
        tmp_path,
        "pipeline/rogue_sql.py",
        "def a(cur):\n    cur.execute('DELETE FROM fact_shares_outstanding WHERE id = %s', (1,))\n",
    )
    _plant(
        tmp_path,
        "pipeline/rogue_update.py",
        "T = 'fact_cash_burn'\ndef a(cur, t):\n    cur.execute(f'UPDATE {t} SET tenant_id = %s', (1,))\n",
    )
    _plant(
        tmp_path,
        "pipeline/rogue_generic.py",
        "from db.bitemporal import _FACT_IDENTITY\n"
        "def a(cur, t):\n    cur.execute(f'DELETE FROM {t} WHERE id = 1')\n",
    )
    # not writers: another table's append, a read of ours, a write of another table in a file that reads ours
    _plant(
        tmp_path,
        "pipeline/fine.py",
        "from db.bitemporal import append_fact\n"
        "def a(conn, cur):\n    append_fact(conn, 'fact_price_eod', {})\n"
        "    cur.execute('SELECT count(*) FROM fact_cash_burn')\n"
        "    cur.execute('UPDATE thesis SET name = %s', ('x',))\n",
    )
    # a computed target resolved by the module's own constant: another table is not a write of ours (the stale
    # company store's shape), one of ours is
    _plant(
        tmp_path,
        "pipeline/own_table.py",
        "TABLE = 'stale_company_decision'\n"
        "def a(cur):\n    cur.execute('SELECT max(recorded_at) FROM fact_shares_outstanding')\n"
        "    cur.execute(f'INSERT INTO {TABLE} (id) VALUES (%s)', (1,))\n",
    )
    _plant(
        tmp_path,
        "pipeline/rogue_constant.py",
        "TABLE = 'fact_shares_outstanding'\n"
        "def a(cur):\n    cur.execute(f'INSERT INTO {TABLE} (id) VALUES (%s)', (1,))\n",
    )
    assert direct_offenders(tmp_path) == [
        "pipeline/rogue_append.py",
        "pipeline/rogue_computed.py",
        "pipeline/rogue_constant.py",
        "pipeline/rogue_generic.py",
        "pipeline/rogue_sql.py",
        "pipeline/rogue_update.py",
    ]


def test_a_planted_operator_stamp_is_caught(tmp_path):
    _plant(
        tmp_path,
        "pipeline/rogue_op.py",
        "def a(conn):\n    w(conn, ratified_by='operator')\n"
        "def b(conn):\n    return {'ratified_by': 'operator'}\n"
        "def c(conn, *, ratified_by='operator'):\n    pass\n"
        "def d(conn):\n    w(conn, ratified_by='auto')\n",
    )
    assert operator_offenders(tmp_path) == [
        "pipeline/rogue_op.py:2",
        "pipeline/rogue_op.py:4",
        "pipeline/rogue_op.py:5",
    ]


def test_a_planted_record_append_is_caught_in_every_import_shape(tmp_path):
    _plant(
        tmp_path,
        "pipeline/rogue_record.py",
        "from repositories import platform_value_repo as repo\n"
        "from repositories import stale_company_repo\n"
        "import repositories.stale_company_repo as scr\n"
        "import repositories\n"
        "from repositories.platform_value_repo import append_pin as ap\n"
        "from repositories.stale_company_repo import append as sappend\n"
        "def a(conn):\n    repo.append_candidate(conn)\n"
        "def b(conn):\n    repo.append_decision(conn)\n"
        "def c(conn):\n    ap(conn)\n"
        "def d(conn):\n    stale_company_repo.append(conn)\n"
        "def e(conn):\n    scr.append(conn)\n"
        "def f(conn):\n    repositories.stale_company_repo.append(conn)\n"
        "def g(conn):\n    sappend(conn)\n"
        "def h(conn, rows):\n    rows.append(1)\n",
    )
    _plant(
        tmp_path,
        "platform_values/steward.py",
        "from repositories import platform_value_repo as repo\n"
        "def ok(conn):\n    repo.append_decision(conn)\n    repo.append_pin(conn)\n",
    )
    _plant(
        tmp_path,
        "platform_values/machine.py",
        "from repositories import platform_value_repo as repo\n"
        "def bad(conn):\n    repo.append_decision(conn)\n",
    )
    assert record_call_offenders(tmp_path) == [
        "pipeline/rogue_record.py:append_candidate",
        "pipeline/rogue_record.py:append_decision",
        "pipeline/rogue_record.py:append_pin",
        "pipeline/rogue_record.py:stale_company_repo.append",
        "platform_values/machine.py:append_decision",
    ]


def test_a_planted_record_direct_writer_is_caught(tmp_path):
    _plant(
        tmp_path,
        "pipeline/rogue_pin.py",
        "def a(cur):\n    cur.execute('INSERT INTO steward_pin (id) VALUES (%s)', (1,))\n",
    )
    _plant(
        tmp_path,
        "pipeline/rogue_decision.py",
        "def a(cur):\n    cur.execute('DELETE FROM platform_value_decision WHERE id = %s', (1,))\n",
    )
    _plant(
        tmp_path,
        "pipeline/rogue_candidate.py",
        "def a(cur, t):\n    cur.execute('SELECT 1 FROM extraction_candidate')\n"
        "    cur.execute(f'UPDATE {t} SET reason = %s', ('x',))\n",
    )
    _plant(
        tmp_path,
        "pipeline/rogue_stale.py",
        "TABLE = 'stale_company_decision'\n"
        "def a(cur):\n    cur.execute(f'INSERT INTO {TABLE} (id) VALUES (%s)', (1,))\n",
    )
    # not writers: a read, a write of another table in a file that reads a record table, a constant naming another
    _plant(
        tmp_path,
        "pipeline/fine.py",
        "TABLE = 'thesis'\n"
        "def a(cur):\n    cur.execute('SELECT * FROM steward_pin')\n"
        "    cur.execute(f'UPDATE {TABLE} SET name = %s', ('x',))\n",
    )
    assert record_direct_offenders(tmp_path) == [
        "pipeline/rogue_candidate.py",
        "pipeline/rogue_decision.py",
        "pipeline/rogue_pin.py",
        "pipeline/rogue_stale.py",
    ]

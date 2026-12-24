"""The run manifest: the code, dials, window, clock, pin, rosters and exclusions behind a run.

The config fingerprint is ``domain.config.config_hash``, never a local re-derivation, because a
plain ``model_dump`` of a ``frozenset`` dial hashes differently per process. The exact blob it
hashed is stored, so the digest can be re-verified with ``sha256`` alone.
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from domain.config import CallConfig, _canonical_config, config_hash, short_hash
from domain.settings import get_settings

_log = logging.getLogger("alphadeck.backtest")

SCHEMA_VERSION = 1
MANIFEST_NAME = "manifest.json"

# The permanent labels every backtest surface carries. Backend-authored: the front end renders them
# and never composes them, so the caveat cannot drift between the artifact and the page.
LABELS: tuple[str, ...] = (
    "public clock — facts enter when they became public, not when this system ingested them",
    "counterfactual universe — baskets were authored in 2026 over names that had already moved; "
    "operator-ratified facts are modeled as public on their announcement date, and the ratification "
    "itself is 2026 hindsight",
    "survivorship — the baskets hold names that were alive to be added in 2026",
    "adjusted closes — split and dividend factors known later are baked into every bar",
    "recompute, not the record — these calls were never logged, notified, or acted on",
)


def resolve_code_sha() -> str | None:
    """The git SHA of the code that ran, or ``None`` when it cannot be determined.

    ``Settings.image_sha`` when set, else the checkout's ``git rev-parse HEAD``. Never
    fabricated."""
    baked = get_settings().image_sha
    if baked:
        return baked
    try:
        out = subprocess.run(  # noqa: S603,S607 — fixed argv, no shell, no caller input
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parents[2],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None  # quiet: the manifest records the code as unknown
    sha = out.stdout.strip()
    return sha if out.returncode == 0 and sha else None


class TableCounts(BaseModel):
    """One fact table's accounting through the export. Four numbers because they answer four different
    questions, and collapsing them would hide the one that matters.

    ``rows_dropped_null_clock`` counts RAW rows the public clock could not date; ``identities_lost`` counts
    whole FACTS that therefore vanished. A 47% raw-row drop with 0.67% identities lost is a healthy export
    (the dropped rows were superseded versions); a small row drop with a large identity loss is a hole in
    the tape. ``versions_collapsed`` is how many re-versions the export resolved before writing.
    ``rows_set_aside`` is how many stored versions the export left out as SET ASIDE (migration 0062 — the
    fundamentals rows the data-quality screen would have refused; the live read skips them too)."""

    rows_in: int
    rows_out: int
    rows_dropped_null_clock: int = 0
    versions_collapsed: int = 0
    identities_lost: int = 0
    rows_set_aside: int = 0


class SplitTableInfo(BaseModel):
    """The mirror's split list file (S2): the exporter wrote ``security_split.parquet`` with this many rows."""

    rows: int


class MirrorInfo(BaseModel):
    """The frozen Parquet mirror this run swept, and what it does NOT contain.

    ``excluded_tables`` + ``blind_detectors`` are a pair on purpose: naming a table that was left out is
    only half an answer, because the reader still has to work out what stopped firing. Saying both means a
    result can never be read as "that detector is inert on this tape" when the truth is "that detector had
    no tape"."""

    hash: str
    tables: dict[str, TableCounts] = Field(default_factory=dict)
    excluded_tables: list[str] = Field(default_factory=list)
    blind_detectors: list[str] = Field(default_factory=list)
    #: The split list file the exporter wrote (``security_split.parquet``), so a run directory
    #: reopened as a mirror can tell a lost file (refused) from a mirror written without one
    #: (``None``).
    split_table: SplitTableInfo | None = None


class ThesisEntry(BaseModel):
    """One thesis's identity in the run — including WHOSE roster it replayed on.

    ``roster_source`` / ``fallback_days`` / ``total_days`` come straight off the harness's ``RosterSource``
    and are the honest half: ``basket_snapshot`` history begins 2026-09-15, so for any window before that
    every thesis reads ``live_fallback`` and its membership is a labeled counterfactual. ``roster_hash``
    fingerprints the roster the run STARTED from (the live basket, ordered by ordinal then security) — read
    together with ``roster_source`` it says both which names and how point-in-time they were."""

    thesis_id: UUID
    name: str
    basket_size: int
    roster_hash: str
    #: The roster itself, in hashed order: member security ids, `None` for a row with no resolved
    #: security. Lets a later recompute rebuild the run's benchmark without a live database. Empty
    #: means "not recorded", not an empty basket; `basket_size` beside it says which.
    member_ids: list[str | None] = Field(default_factory=list)
    roster_source: str  # "snapshot" | "live_fallback" | "no_sessions"
    fallback_days: int
    total_days: int


class BacktestManifest(BaseModel):
    """Everything needed to reproduce, or to refuse to trust, one run.

    Nothing here is optional-by-accident. ``hypothesis`` and ``decision_rule`` are nullable only because a
    bare exploratory run at the default config is a legitimate thing to do; the CLI REQUIRES both the moment
    an overlay is supplied, so no run that moved a dial can exist without its pre-registration."""

    schema_version: int = SCHEMA_VERSION
    run_id: str
    # The pass this run belongs to: one id shared by every run of one curve. ``None`` for a lone
    # run.
    pass_id: str | None = None
    created_at: str
    code_sha: str | None = None

    window_start: date
    window_end: date
    # Which clock the facts entered on: "record" = recorded_at, what this system held; "public" =
    # when anyone could have known. They must never be pooled.
    clock: Literal["record", "public"] = "record"
    # HOW the transaction-axis cap moved across the sweep: "pin" = one run-wide known_at (the determinism
    # pin); "lockstep" = per-session known_at_for_asof(T, now=pin), so the fact axis tracks the roster axis.
    known_at_mode: Literal["pin", "lockstep"] = "pin"
    pin: str

    config_hash: str
    config_short: str
    # The EXACT bytes `config_hash` was computed over. Stored so the digest can be re-verified with nothing
    # but a sha256 of this string — no repo, no Pydantic, no canonical walk.
    config_canonical_json: str
    # The same content, parsed, because a human reading manifest.json should be able to see the dials. A
    # test pins the two together so they cannot drift.
    config: dict[str, Any] = Field(default_factory=dict)
    overlay_diff: dict[str, dict[str, Any]] = Field(default_factory=dict)
    overlay_path: str | None = None

    theses: list[ThesisEntry] = Field(default_factory=list)
    mirror: MirrorInfo

    # How the run was executed. Not a dial (it must not change a result), but recorded so a timing
    # can be read against the shape that produced it.
    workers: int = 1
    # The nulls' identity, so they are re-derivable from the manifest alone: K draws per episode
    # from this seed (each episode draws from its own sub-seed; see ``nulls``).
    null_draws: int = 0
    null_seed: str = ""

    hypothesis: str | None = None
    decision_rule: str | None = None
    regime: str | None = None
    labels: list[str] = Field(default_factory=lambda: list(LABELS))
    timings: dict[str, float] = Field(default_factory=dict)
    n_episodes: int = 0
    n_theses: int = 0


def canonical_config_blob(cfg: CallConfig) -> str:
    """The exact string ``domain.config.config_hash`` hashes. Reproduced from the SAME canonical walk, so
    the two cannot disagree; a test asserts ``sha256(blob) == config_hash(cfg)``."""
    return json.dumps(_canonical_config(cfg), sort_keys=True, separators=(",", ":"))


def roster_hash(security_ids: list[UUID | None]) -> str:
    """Fingerprint one thesis's roster. Ordered as the basket is ordered (ordinal), because a REORDERED
    basket is a different roster to the ranking, and ``None`` members (a row with no resolved security)
    render as a literal so a basket that loses a resolution is visibly a different roster rather than
    silently the same one."""
    payload = json.dumps([str(s) if s is not None else None for s in security_ids])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def mirror_hash(mirror_dir: str | Path) -> str:
    """Fingerprint the frozen mirror: sha256 over the sorted ``(filename, size, sha256(bytes))`` of every
    Parquet file in the run's mirror. Content-addressed, so two runs quoting the same mirror hash swept
    provably the same facts — the thing that makes a config delta attributable to the config."""
    entries = []
    for path in sorted(Path(mirror_dir).glob("*.parquet")):
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        entries.append((path.name, path.stat().st_size, digest.hexdigest()))
    return hashlib.sha256(json.dumps(entries).encode("utf-8")).hexdigest()


def slugify(text: str | None, *, fallback: str = "default", limit: int = 24) -> str:
    """A short, filesystem-safe token for the run id — lowercase, ascii-alphanumeric, dash-separated."""
    if not text:
        return fallback
    kept = [c.lower() if c.isalnum() else "-" for c in text]
    slug = "-".join(part for part in "".join(kept).split("-") if part)[:limit].strip("-")
    return slug or fallback


#: What a run id is made of, in order — named once so the error a COLLISION raises can say which parts
#: had to agree for it to happen (``store.create_run_dir``), rather than leaving a reader to infer the
#: composition from a dashed string.
RUN_ID_PARTS: tuple[str, ...] = (
    "utc timestamp (to the second)",
    "clock",
    "window start",
    "hypothesis slug",
    "config short hash",
)


def make_run_id(
    cfg: CallConfig,
    *,
    hypothesis: str | None,
    now: datetime | None = None,
    clock: str = "record",
    window_start: date | None = None,
) -> str:
    """``<utc timestamp>-<clock>-<window start>-<hypothesis slug>-<config short hash>`` (see
    ``RUN_ID_PARTS``); the window part is omitted when ``window_start`` is ``None``.

    Sortable by time. The timestamp is to the second, so two identical runs in one second collide in
    ``create_run_dir``; tests that run twice should pass distinct ``now=`` values."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    window = f"w{window_start.strftime('%Y%m%d')}-" if window_start is not None else ""
    return f"{stamp}-{slugify(clock)}-{window}{slugify(hypothesis)}-{short_hash(config_hash(cfg))}"


def make_pass_id(
    *, hypothesis: str | None, now: datetime | None = None, clock: str = "record"
) -> str:
    """The id every run of one curve shares: ``<utc timestamp>-<clock>-<hypothesis slug>``.

    No config hash, because a pass spans configs. Stamped on every manifest and registry row so the
    grouping survives without the curve file."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{slugify(clock)}-{slugify(hypothesis)}"


def write_manifest(run_dir: str | Path, manifest: BacktestManifest) -> Path:
    """Write ``manifest.json`` into the run directory."""
    path = Path(run_dir) / MANIFEST_NAME
    path.write_text(manifest.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def read_manifest(run_dir: str | Path, unread: list[str] | None = None) -> BacktestManifest | None:
    """Read a run's manifest, or ``None`` when it is absent or unreadable.

    Absent means the run did not finish. An unreadable one is logged and named in ``unread``."""
    path = Path(run_dir) / MANIFEST_NAME
    if not path.is_file():
        return None
    try:
        return BacktestManifest.model_validate_json(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - any fault: the caller is told, never failed
        _log.warning("a backtest run's manifest could not be read (%s)", type(exc).__name__)
        if unread is not None:
            unread.append(MANIFEST_NAME)
        return None


def verify_config_hash(manifest: BacktestManifest) -> bool:
    """Re-verify a manifest's config fingerprint from the manifest alone, with ``sha256``."""
    recomputed = hashlib.sha256(manifest.config_canonical_json.encode("utf-8")).hexdigest()
    return recomputed == manifest.config_hash

"""The unreadable run files that hide a job's newest run, for Admin's Skipped filings card.

One read per job, through the job's own reader, so this list and the line that shows the run agree. The nightly
pass's own records are not here: Cron health names them. File reads only.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from pipeline import (
    edition_run_log,
    extraction_run_log,
    onboarding,
    populate_master,
    term_mentions,
)
from pipeline.run_files import UnreadFile


@dataclass(frozen=True)
class HiddenRun:
    """One unreadable file: whose ``job``, and its path under ``data/``."""

    job: str
    path: str
    file: UnreadFile


def _passed_over(read: Callable[..., object]) -> list[UnreadFile]:
    unread: list[UnreadFile] = []
    read(unread=unread)
    return unread


def hidden_runs() -> list[HiddenRun]:
    found = (
        (
            edition_run_log.JOB,
            edition_run_log.EDITION_RUNS_DIR,
            _passed_over(edition_run_log.latest_edition_run),
        ),
        (
            extraction_run_log.JOB,
            extraction_run_log.EXTRACTION_RUNS_DIR,
            _passed_over(extraction_run_log.latest_extraction_run),
        ),
        (
            populate_master.JOB,
            populate_master.DEFAULT_RUNS_DIR,
            _passed_over(populate_master.latest_master_run),
        ),
        (
            onboarding.JOB,
            onboarding._DEFAULT_RUNS_DIR,
            _passed_over(lambda unread: onboarding.list_runs(limit=1, unread=unread)),
        ),
        (term_mentions.JOB, term_mentions.DEFAULT_RUNS_DIR, term_mentions.hidden_runs()),
    )
    return [
        HiddenRun(job, f.name if f.name.endswith("/") else f"{folder.name}/{f.name}", f)
        for job, folder, files in found
        for f in files
    ]

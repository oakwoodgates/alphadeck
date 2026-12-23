from __future__ import annotations

import os
import threading
import time
from pathlib import Path


class CacheMiss(Exception):
    """A requested resource isn't cached and live pulls are disabled.

    The ingestion etiquette guard: the test transport never hits the network — a cache miss with
    live pulls off raises this instead.
    """


def write_atomic(path: Path, text: str) -> None:
    """Write a cache file through a sibling temp file and one rename, so a concurrent reader sees
    the old text or the new, never a torn mix.

    Windows refuses a rename over a file another handle has open: retried briefly, then the write
    falls back to a plain overwrite.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # quiet: retried, then overwritten in place below
            time.sleep(0.01 * (attempt + 1))
    try:
        path.write_text(text, encoding="utf-8")
    finally:
        tmp.unlink(missing_ok=True)

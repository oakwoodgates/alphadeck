"""Migration file names. ``db/migrate.py`` applies the files in name order and records each name, so every file is
``NNNN_name.sql`` and no number is used twice. A gap is fine: numbers are never reused or renumbered.
"""

from __future__ import annotations

import re
from collections import Counter

from db.migrate import MIGRATIONS_DIR


def test_every_migration_has_its_own_four_digit_number():
    names = sorted(p.name for p in MIGRATIONS_DIR.iterdir() if p.is_file())
    assert names  # the folder was found
    assert [n for n in names if not re.fullmatch(r"\d{4}_[a-z0-9_]+\.sql", n)] == []
    assert [n for n, k in Counter(n[:4] for n in names).items() if k > 1] == []

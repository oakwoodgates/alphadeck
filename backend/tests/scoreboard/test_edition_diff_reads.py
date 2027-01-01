"""The reads behind the "what changed" comparison of two editions:

- ``SNAPSHOT_UNREAD_CARD_KEYS`` projects the bulky card keys away in SQL: the rows chosen are the same and the
  snapshot timeline built from them is identical, for the record (Edition 0, its honest read) and for an
  edition's pages — while the full read still carries those keys (the Scoreboard's own path is unchanged).
- Each compared thesis carries its own workspace's tenant id.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from calls.assembler import assemble_call
from db.session import DEFAULT_TENANT_ID
from domain.config import DEFAULT_CONFIG
from repositories import editions_repo
from scoreboard.record import SNAPSHOT_UNREAD_CARD_KEYS, EditionSource, RecordSource
from tests.calls.factories import insider_event
from tests.scoreboard.helpers import keys_fired, persist_thesis, record_day

CUT = datetime(2026, 7, 15, 2, 0, tzinfo=timezone.utc)


def _security(db) -> uuid.UUID:
    sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, 'DRD', %s, '2026-01-01')",
            (sid, DEFAULT_TENANT_ID, f"{sid.int % 10**10:010d}"),
        )
    db.commit()
    return sid


def test_the_lean_card_read_builds_the_same_timeline_for_the_record_and_an_edition(db):
    sid = _security(db)
    t = persist_thesis(db, sid, thesis_id=uuid.uuid4())
    conv, conf = keys_fired(sid, date(2026, 7, 9), conv_liveness=120, conf_liveness=120)
    warm = insider_event(security_id=sid, liveness=120).model_copy(
        update={"asof": date(2026, 7, 8)}
    )
    days = [
        (date(2026, 7, 8), [warm]),
        (date(2026, 7, 9), [conv, conf]),
        (date(2026, 7, 10), [conv, conf]),
    ]
    for d, ev in days:
        record_day(db, t, ev, d)
    record_day(db, t, [warm], date(2026, 7, 10), reconstructed=True)  # set aside either way
    editions_repo.publish_edition(
        db,
        tenant_id=t.tenant_id,
        number=1,
        label="first re-run",
        causes=["initial"],
        engine={"fingerprint": "f" * 64, "config_hash": "c" * 64, "code_sha": None},
        data_known_by=CUT,
        pages=[assemble_call(t, ev, d, DEFAULT_CONFIG) for d, ev in days],
        entries=[],
        computed_at=CUT,
    )
    db.commit()
    edition = editions_repo.get_by_number(db, tenant_id=t.tenant_id, number=1)
    upto = date(2026, 7, 13)
    for src in (RecordSource(), EditionSource(edition)):
        full = src.read(db, t.id, upto)
        lean = src.read(db, t.id, upto, drop_card_keys=SNAPSHOT_UNREAD_CARD_KEYS)
        assert lean.snaps == full.snaps and len(full.snaps) == 3
        # the projection really drops the keys (the full read still carries them: the Scoreboard needs them)
        armed_full = full.cards_by_asof[date(2026, 7, 9)]
        armed_lean = lean.cards_by_asof[date(2026, 7, 9)]
        assert armed_full.triggers_fired and armed_full.counter_case
        assert armed_lean.triggers_fired == [] and armed_lean.counter_case == ""
        assert armed_lean.risk_signals == []


def test_edition_diff_stamps_each_thesis_with_its_own_workspace_tenant_id(db):
    """ThesisDiff.tenant_id must carry the thesis's own workspace tenant_id, never DATA_TENANT_ID."""
    from domain.scopes import DATA_TENANT_ID
    from domain.thesis import BasketMember
    from repositories import thesis_repo
    from scoreboard.diff import edition_diff
    from tests.calls.factories import make_thesis

    ws_id = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, name, kind) VALUES (%s, %s, 'workspace')", (ws_id, "ws-diff")
        )
    db.commit()

    sid = _security(db)
    t = make_thesis(
        id=uuid.uuid4(),
        tenant_id=ws_id,
        name="Workspace Diff Thesis",
        basket=[BasketMember(ticker="DRD", role="Lead", security_id=sid)],
    )
    thesis_repo.upsert(db, t)
    db.commit()

    conv, conf = keys_fired(sid, date(2026, 7, 9), conv_liveness=120, conf_liveness=120)
    record_day(db, t, [conv, conf], date(2026, 7, 9))
    editions_repo.publish_edition(
        db,
        tenant_id=ws_id,
        number=1,
        label="ws edition",
        causes=["initial"],
        engine={"fingerprint": "f" * 64, "config_hash": "c" * 64, "code_sha": None},
        data_known_by=CUT,
        pages=[assemble_call(t, [conv, conf], date(2026, 7, 9), DEFAULT_CONFIG)],
        entries=[],
        computed_at=CUT,
    )
    db.commit()
    edition = editions_repo.get_by_number(db, tenant_id=ws_id, number=1)

    diff = edition_diff(db, before=None, after=edition, through=date(2026, 7, 13), workspace=ws_id)
    assert len(diff.theses) == 1
    assert diff.theses[0].tenant_id == ws_id
    assert diff.theses[0].tenant_id != DATA_TENANT_ID

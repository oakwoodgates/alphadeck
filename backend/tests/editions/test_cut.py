"""S7 — THE AUTOMATIC NEW-EDITION CUT, inside the nightly editions job, COUNTED AT THE TABLE.

Only two things start a trial: the rules changed (the engine fingerprint differs from the last one checked for
the current edition) or a data repair was journaled since its cut. No event: no trial, no rows. A rules trial
re-runs the edition's re-run nights at its own cut (the data held fixed): output equal in substance (a text-only
difference included) records ``trial_no_change`` once (never re-tried nightly); a change of substance (a company
armed or not, its verdict, grades or exit-by, an episode, the thesis state) cuts a new edition labeled by the
declared rule — or "unexplained change", published marked, with a page. A repair trial compares the new edition N
with every page the edition holds, on the same substance. A cut closes the old edition (frozen, inked ``running_at_close``), and the
default view moves to the newest on its own. At most one cut per night.

Every run here uses ONE worker (``trial_workers=1``): the trial then runs in-process, where a test's stand-in
for a rule change (a patched assembly) reaches it.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

import editions.cut as cut
import editions.engine as engine
import editions.nightly as nightly
from db.clock import db_now
from db.session import DEFAULT_TENANT_ID
from domain import rule_log
from domain.rule_log import RuleEntry
from domain.thesis import BasketMember
from editions.nightly import run_nightly
from editions.run import run_publish
from pipeline.call_for_thesis import call_for_thesis
from repositories import data_repair_repo, editions_repo, thesis_repo
from tests.calls.factories import make_thesis
from tests.editions.fixtures import seed_big_buy, seed_tape
from tests.editions.test_engine import _entry, real_roster
from tests.editions.test_nightly import (
    BUY_STORED,
    CUT_NIGHT,
    END,
    JOIN,
    _counts,
    _fake_derive,
    _published,
)

_REAL_ONE_PER_NIGHT = cut.one_per_night_refusal  # kept before the autouse fixture replaces it

RULE = RuleEntry(
    id="2026-10-test-window",
    date=date(2026, 10, 23),
    label="insider window widened",
    description="A test rule: the counter-case gains a sentence.",
)


class _Pager:
    """Records every notifier call (the quiet edition line and the health page)."""

    def __init__(self) -> None:
        self.health: list = []
        self.editions: list = []

    def notify_health(self, event) -> None:
        self.health.append(event)

    def notify_edition(self, event) -> None:
        self.editions.append(event)


@pytest.fixture(autouse=True)
def _not_the_same_night(monkeypatch):
    """Every edition in these tests is published TODAY, which the one-cut-per-night rule would refuse — the
    rule has its own test below (with the real function)."""
    monkeypatch.setattr(cut, "one_per_night_refusal", lambda edition, now: None)


def _new_fingerprint(monkeypatch, tag: str = "rules") -> dict:
    """A deploy that changed the rules: the running engine's fingerprint differs from the edition's."""
    real = nightly.engine_fingerprint(nightly.DEFAULT_CONFIG)
    changed = {**real, "fingerprint": (tag * 64)[:64]}
    monkeypatch.setattr(nightly, "engine_fingerprint", lambda cfg: dict(changed))
    return changed


def _change_the_output(monkeypatch, security_id) -> None:
    """A rule change that moves the calls: it arms the company from 06-22 on."""
    _arms_from_06_22(monkeypatch, security_id)


def _change_the_text(monkeypatch) -> None:
    """A change that moves every card's TEXT and no call: the counter-case gains a sentence."""
    real = engine.assemble_from_pit

    def changed(pit, thesis, night, cfg):
        card = real(pit, thesis, night, cfg)
        return card.model_copy(update={"counter_case": card.counter_case + " A new rule."})

    monkeypatch.setattr(engine, "assemble_from_pit", changed)


def _spy_trials(monkeypatch) -> list:
    calls: list = []
    real_rules, real_new = cut.rules_trial, cut.new_run

    def rules(*a, **k):
        calls.append("rules")
        return real_rules(*a, **k)

    def new(*a, **k):
        calls.append("new")
        return real_new(*a, **k)

    monkeypatch.setattr(cut, "rules_trial", rules)
    monkeypatch.setattr(cut, "new_run", new)
    return calls


def _nightly(db, tmp_path, **kw):
    return run_nightly(
        db,
        apply=True,
        end=END,
        trial_workers=1,
        cut_runs_dir=tmp_path / "cut_runs",
        notifier=kw.pop("notifier", _Pager()),
        **kw,
    )


def _events(db, edition_id, kind):
    out = editions_repo.events(db, edition_id, kind=kind)
    db.commit()
    return out


def _pages_of(db, edition_id, kind: str | None = None) -> int:
    with db.cursor() as cur:
        cur.execute(
            "SELECT count(*) AS n FROM edition_call WHERE edition_id = %s "
            "AND (%s::text IS NULL OR page_kind = %s)",
            (edition_id, kind, kind),
        )
        n = cur.fetchone()["n"]
    db.commit()
    return n


# --- no event, no trial ---------------------------------------------------------------------------------------


def test_no_rule_change_and_no_repair_runs_no_trial_and_writes_no_trial_rows(
    db, security_id, tmp_path, monkeypatch
):
    _, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    trials = _spy_trials(monkeypatch)
    before = _counts(db)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "no_event" and trials == []
    after = _counts(db)
    assert after["edition"] == before["edition"] == 1
    assert _events(db, ed.id, "trial_no_change") == []
    assert after["edition_cause"] == before["edition_cause"] == 0
    # tonight's pages go on as usual (the S5 job is untouched by an eventless night)
    assert r.n_pages == 3 and "trial" not in r.admin_line()


def test_a_zero_change_repair_is_journaled_but_starts_no_trial(
    db, security_id, tmp_path, monkeypatch
):
    _published(db, security_id, monkeypatch, tmp_path)
    data_repair_repo.journal(db, tool="repair_test", summary="found nothing to do", rows_changed=0)
    trials = _spy_trials(monkeypatch)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "no_event" and trials == []


# --- a rules change ------------------------------------------------------------------------------------------


def test_a_fingerprint_change_with_the_same_output_records_no_change_once(
    db, security_id, tmp_path, monkeypatch
):
    """The deploy changed the fingerprint but no card: no edition, one ``trial_no_change`` carrying the new
    fingerprint — and the next night runs NO trial."""
    # this scenario is "no rule was declared": pin the log empty so it does not depend on the shipped entries
    monkeypatch.setattr(rule_log, "RULE_LOG", ())
    _, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    changed = _new_fingerprint(monkeypatch)
    trials = _spy_trials(monkeypatch)
    before = _counts(db)
    rerun = _pages_of(db, ed.id, "rerun")
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "no_change" and trials == ["rules"]
    assert r.cut["rules_trial"]["pages"]["compared"] == rerun > 0  # every re-run page, re-tested
    assert r.cut["rules_trial"]["pages"]["pages_changed"] == 0
    assert r.cut["rules_trial"]["bodies"] == "frozen"  # the publish froze the thesis bodies
    after = _counts(db)
    assert after["edition"] == before["edition"] == 1  # no new edition
    (ev,) = _events(db, ed.id, "trial_no_change")
    assert ev.detail["engine"]["fingerprint"] == changed["fingerprint"]
    assert ev.detail["rule_log"] == []
    assert r.n_pages == 3  # then tonight's pages, as usual
    assert "trial: the rules changed no page — no new edition" in r.admin_line()

    again = _nightly(db, tmp_path)  # the next night: the same fingerprint was checked
    assert again.cut["status"] == "no_event" and trials == ["rules"]
    assert len(_events(db, ed.id, "trial_no_change")) == 1


def test_a_rules_change_that_moves_only_text_records_no_change_once_and_says_so(
    db, security_id, tmp_path, monkeypatch
):
    """Every re-run page differs in its words (the counter-case gains a sentence) and no call moves: no edition,
    one ``trial_no_change`` saying text differed and on how many pages, tonight's page on Edition 1, and the
    next night tries nothing."""
    monkeypatch.setattr(rule_log, "RULE_LOG", ())
    _, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _change_the_text(monkeypatch)
    trials = _spy_trials(monkeypatch)
    before = _counts(db)
    rerun = _pages_of(db, ed.id, "rerun")
    nightly_before = _pages_of(db, ed.id, "nightly")
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "no_change", r.cut
    assert trials == ["rules"]  # no substance: N never runs
    assert r.cut["rules_trial"]["pages"]["pages_changed"] == rerun > 0  # the text did differ
    assert r.cut["rules_trial"]["changed"] is False
    assert r.cut["rules_trial"]["counts"]["n_theses_changed"] == 0
    assert r.cut["text_only"] == {"rules": rerun}
    after = _counts(db)
    assert after["edition"] == before["edition"] == 1
    assert after["edition_cause"] == before["edition_cause"] == 0
    (ev,) = _events(db, ed.id, "trial_no_change")
    assert ev.detail["text_only"] == {"rules": rerun}
    # tonight's page went on the current edition
    assert r.n_pages == 3 and _pages_of(db, ed.id, "nightly") > nightly_before
    plural = "s" if rerun != 1 else ""
    assert (
        f"trial: the rules changed no call (text differed on {rerun} page{plural}) — no new edition"
        in r.admin_line()
    )
    again = _nightly(db, tmp_path)
    assert again.cut["status"] == "no_event" and trials == ["rules"]
    assert len(_events(db, ed.id, "trial_no_change")) == 1


def test_a_rules_change_that_moves_only_the_thesis_state_cuts(
    db, security_id, tmp_path, monkeypatch
):
    """The thesis state is substance: a rule that moves only the card's state (no company arms) cuts. The
    ``edition_cause`` table keys on a company, so such a cut stores no cause row (counted, not assumed).
    """
    from domain.enums import State

    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    real = engine.assemble_from_pit

    def managing(pit, thesis, night, cfg):
        card = real(pit, thesis, night, cfg)
        return card.model_copy(update={"state": State.MANAGING})

    monkeypatch.setattr(engine, "assemble_from_pit", managing)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "cut", r.cut
    assert r.cut["rules_trial"]["counts"]["n_state_nights"] > 0
    assert r.cut["rules_trial"]["counts"]["n_company_nights_changed"] == 0
    assert _counts(db)["edition_cause"] == 0


def test_a_rules_change_that_moves_only_the_watch_list_cuts(db, security_id, tmp_path, monkeypatch):
    """A company put on the watch list (``CallCard.watch_members``) and armed nowhere is substance: it cuts,
    and each changed company-night is a proven cause."""
    from domain.call import MemberCall

    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    real = engine.assemble_from_pit

    def watched(pit, thesis, night, cfg):
        card = real(pit, thesis, night, cfg)
        member = MemberCall(security_id=security_id)
        return card.model_copy(update={"watch_members": [member]})

    monkeypatch.setattr(engine, "assemble_from_pit", watched)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "cut", r.cut
    assert r.cut["rules_trial"]["counts"]["n_company_nights_changed"] > 0
    assert _counts(db)["edition_cause"] > 0


def test_a_rules_change_that_moves_only_the_card_verdict_cuts(
    db, security_id, tmp_path, monkeypatch
):
    """The card-level verdict is substance: a rule that moves only it cuts (no company row to store)."""
    from domain.enums import Verdict

    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    real = engine.assemble_from_pit

    def reworded_verdict(pit, thesis, night, cfg):
        card = real(pit, thesis, night, cfg)
        other = Verdict.WATCHING if card.verdict != Verdict.WATCHING else Verdict.NOT_YET
        return card.model_copy(update={"verdict": other})

    monkeypatch.setattr(engine, "assemble_from_pit", reworded_verdict)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "cut", r.cut
    counts = r.cut["rules_trial"]["counts"]
    assert counts["n_verdict_nights"] > 0 and counts["n_state_nights"] == 0
    assert _counts(db)["edition_cause"] == 0


def test_a_rules_run_that_lacks_a_thesis_cuts(db, security_id, tmp_path, monkeypatch):
    """The re-run produces no card for a thesis the edition holds: a change (``lost``), never "no change"."""
    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    monkeypatch.setattr(cut, "run_jobs", lambda *a, **k: {})
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "cut", r.cut
    assert r.cut["rules_trial"]["counts"]["n_theses_lost"] == 1


def test_an_older_fingerprint_version_counts_as_a_change_and_is_tried_once(
    db, security_id, tmp_path, monkeypatch
):
    """An edition stamped by fingerprint version 1 (before S7) cannot be compared: the first run tries it and
    records the version-2 fingerprint, so the next run does not."""
    _, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    real = nightly.engine_fingerprint(nightly.DEFAULT_CONFIG)
    old = editions_repo.get_by_number(db, tenant_id=DEFAULT_TENANT_ID, number=1)
    db.commit()
    legacy = dataclasses.replace(
        old, reason={**old.reason, "engine": {"fingerprint": real["fingerprint"]}}
    )
    ev = cut.detect(db, legacy, engine=real)
    db.commit()
    assert ev.rules and "fingerprint version 1" in (ev.rules_why or "")
    # the published edition itself carries version 2: nothing to try
    assert not cut.detect(db, old, engine=real).rules
    db.commit()


# --- the meta index switch is card state, frozen with the body ------------------------------------------------


def test_a_meta_index_flip_after_the_cut_is_a_card_edit_never_a_rule_change(
    db, security_id, tmp_path, monkeypatch
):
    """The publish froze the switch (off) with the thesis body. Flipping it on afterwards and then shipping a
    rules change that moves nothing: P holds the frozen switch, so the trial records no change — the flip is
    never credited to a rule."""
    monkeypatch.setattr(rule_log, "RULE_LOG", ())
    thesis, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    frozen = editions_repo.frozen_bodies(db, ed.id)
    db.commit()
    assert frozen[thesis.id]["meta_index"] is False  # frozen with the body at publish
    thesis_repo.set_meta_index(db, thesis.id, True)
    db.commit()
    _new_fingerprint(monkeypatch)
    before = _counts(db)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "no_change", r.cut
    assert r.cut["rules_trial"]["pages"]["pages_changed"] == 0
    assert _counts(db)["edition"] == before["edition"] == 1


def test_non_vacuity_the_same_flip_read_from_todays_card_changes_the_pages(
    db, security_id, tmp_path, monkeypatch
):
    """The twin: with the frozen body ignored (today's card read instead), the same flip DOES move the
    edition's pages — the fixture's big buy warms the card, and a meta index card never warms."""
    monkeypatch.setattr(rule_log, "RULE_LOG", ())
    thesis, _, _, _ = _published(db, security_id, monkeypatch, tmp_path)
    thesis_repo.set_meta_index(db, thesis.id, True)
    db.commit()
    _new_fingerprint(monkeypatch)
    monkeypatch.setattr(engine, "with_body", lambda t, body: t)
    r = _nightly(db, tmp_path)
    assert r.cut["rules_trial"]["pages"]["pages_changed"] > 0, r.cut


def test_an_edition_that_froze_no_bodies_holds_the_switch_off(
    db, security_id, tmp_path, monkeypatch
):
    """An edition published before S7 froze no bodies, and it predates the switch: P reads today's kill
    criteria and catalysts (their two fields left out) but holds the switch off, so a flip is still a card
    edit."""
    monkeypatch.setattr(rule_log, "RULE_LOG", ())
    thesis, _, _, _ = _published(db, security_id, monkeypatch, tmp_path)
    monkeypatch.setattr(cut.editions_repo, "frozen_bodies", lambda conn, edition_id: None)
    thesis_repo.set_meta_index(db, thesis.id, True)
    db.commit()
    _new_fingerprint(monkeypatch)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "no_change", r.cut
    assert r.cut["rules_trial"]["bodies"].startswith("today's")
    assert r.cut["rules_trial"]["pages"]["pages_changed"] == 0


def test_a_declared_rule_that_moves_history_cuts_a_labeled_edition_and_closes_the_old_one(
    db, security_id, tmp_path, monkeypatch
):
    thesis, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _change_the_output(monkeypatch, security_id)
    monkeypatch.setattr(rule_log, "RULE_LOG", (RULE,))
    pager = _Pager()
    old_pages = _pages_of(db, ed.id)
    before = _counts(db)

    r = _nightly(db, tmp_path, notifier=pager)
    assert r.cut["status"] == "cut", r.cut
    after = _counts(db)
    assert after["edition"] == 2 and after["calls"] == before["calls"]
    one, two = editions_repo.list_editions(db, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert two.number == 2 and two.parent_id == one.id and two.causes == ("rule_change",)
    assert (
        two.label
        == "rule change: insider window widened · includes data that arrived since Edition 1"
    )
    assert two.reason["rule_log"] == [RULE.id]
    assert two.reason["trial"]["rules"] is True and two.reason["trial"]["unexplained"] is False
    assert two.data_known_by == r.known_by and two.last_night == END
    # the old edition is CLOSED (an appended event), frozen and inked
    assert one.closed_at is not None
    (closed,) = _events(db, one.id, "closed")
    assert closed.detail["by_edition"] == 2
    assert _pages_of(db, one.id) == old_pages  # tonight's page went on the NEW edition only
    # the default view moved to the newest edition on its own (the API reads ``newest``; tests/app pins it)
    assert editions_repo.current_edition(db, tenant_id=DEFAULT_TENANT_ID).number == 2
    assert editions_repo.newest(db, tenant_id=DEFAULT_TENANT_ID).number == 2
    notice = editions_repo.cut_notice(
        db, tenant_id=DEFAULT_TENANT_ID, now=datetime.now(timezone.utc)
    )
    db.commit()
    assert notice is not None and (notice.number, notice.previous) == (2, 1)
    assert notice.line().startswith("Edition 2 · rule change: insider window widened")
    # the old edition's open episodes are inked as it closes (none open in this fixture: counted, not assumed)
    assert r.cut["new_edition"] == 2
    # one QUIET line, no page
    assert pager.health == [] and len(pager.editions) == 1
    assert "🚨" not in pager.editions[0].label and "Edition 2" in pager.editions[0].label
    assert r.admin_line().startswith("Edition 2 cut · rule change: insider window widened")
    # a join date carried over from the old edition, the thesis body frozen with the new one
    assert two.n_entries == one.n_entries
    assert editions_repo.frozen_bodies(db, two.id) is not None
    db.commit()


def test_the_trial_stores_what_it_proved_and_what_changed_reads_it_back(
    db, security_id, tmp_path, monkeypatch
):
    """A rule change that ARMS the company from 06-22 on: the rules trial proves those company-nights and the
    episode, stores them with the new edition, and the "what changed" comparison of the pair names the
    cause on every change."""
    from scoreboard.diff import edition_diff

    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    monkeypatch.setattr(rule_log, "RULE_LOG", (RULE,))
    real = engine.assemble_from_pit

    from domain.call import MemberCall
    from domain.enums import Grade, State, Verdict

    def arms(pit, thesis, night, cfg):
        card = real(pit, thesis, night, cfg)
        if night < date(2026, 6, 22):
            return card
        member = MemberCall(
            security_id=security_id,
            verdict=Verdict.CORE_ENTRY,
            conviction_grade=Grade.CORE,
            entry_grade=Grade.CORE,
            exit_by=date(2026, 9, 1),
        )
        return card.model_copy(
            update={"armed_members": [member], "state": State.ARMED, "verdict": Verdict.CORE_ENTRY}
        )

    monkeypatch.setattr(engine, "assemble_from_pit", arms)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "cut", r.cut
    one = editions_repo.get_by_number(db, tenant_id=DEFAULT_TENANT_ID, number=1)
    two = editions_repo.get_by_number(db, tenant_id=DEFAULT_TENANT_ID, number=2)
    db.commit()
    stored = _counts(db)["edition_cause"]
    assert stored > 0 and two.reason["trial"]["n_proven"] == stored
    assert two.reason["trial"]["n_company_nights_changed"] > 0
    d = edition_diff(db, before=one, after=two, through=one.last_night, workspace=DEFAULT_TENANT_ID)
    db.commit()
    assert d.causes is True
    (th,) = [t for t in d.theses if t.companies]
    (co,) = th.companies
    assert co.nights and {n.cause for n in co.nights} == {"rule_change"}
    assert co.episodes and {e.cause for e in co.episodes} == {"rule_change"}
    # the earlier pair (the record -> Edition 2) has no single trial: no cause anywhere
    zero = edition_diff(
        db, before=None, after=two, through=one.last_night, workspace=DEFAULT_TENANT_ID
    )
    db.commit()
    assert zero.causes is False
    assert {n.cause for t in zero.theses for c in t.companies for n in c.nights} <= {None}


def test_an_undeclared_change_is_published_marked_unexplained_and_pages(
    db, security_id, tmp_path, monkeypatch
):
    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _change_the_output(monkeypatch, security_id)
    pager = _Pager()
    r = _nightly(db, tmp_path, notifier=pager)
    assert r.cut["status"] == "cut" and r.cut["unexplained"] is True
    two = editions_repo.newest(db, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert two.label.startswith("unexplained change · includes data that arrived since Edition 1")
    assert two.causes == ("code_drift",)
    (page,) = pager.health  # the page, through notify_health — never the quiet line
    assert pager.editions == []
    assert "UNEXPLAINED" in page.label and "Edition 2" in page.label
    assert r.payload()["attention"] is True


# --- a data repair --------------------------------------------------------------------------------------------


def test_an_appended_repair_that_moves_only_evidence_cuts_nothing_and_says_so(
    db, security_id, tmp_path, monkeypatch
):
    """A repair's rows are stamped after the edition's cut, so only N (at now) sees them. Here the repair (a
    second big buy, public long ago) changes N's pages but no call on a night the edition covers: its cards
    differ in their words and evidence only, so no edition is cut and ``trial_no_change`` says text differed.
    (Before the cut read substance, this cut a "data repair" edition.)"""
    _, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    trials = _spy_trials(monkeypatch)
    # the repair: a second big buy, public long ago, appended now (an append-only repair)
    seed_big_buy(
        db,
        security_id,
        accession="0000000000-26-000099",
        valid_from=date(2026, 6, 22),
        accepted=datetime(2026, 6, 23, 21, 0, tzinfo=timezone.utc),
        recorded_at=db_now(db),
    )
    db.commit()
    data_repair_repo.journal(
        db, tool="repair_test", summary="appended a missed insider filing", rows_changed=1
    )
    before = _counts(db)
    r = _nightly(db, tmp_path)
    assert trials == ["new"]  # no rules trial: the fingerprint did not change
    assert r.cut["status"] == "no_change", r.cut
    n = r.cut["new_run"]["versus_previous"]["pages_changed"]
    assert n > 0 and r.cut["new_run"]["counts"]["n_theses_changed"] == 0
    assert r.cut["text_only"] == {"repair": n}
    assert _counts(db)["edition"] == before["edition"] == 1
    (ev,) = _events(db, ed.id, "trial_no_change")
    assert ev.detail["text_only"] == {"repair": n}
    assert r.n_pages == 3  # tonight's page went on Edition 1
    assert "trial: a data repair changed no call (text differed on" in r.admin_line()


def test_a_repair_that_changes_no_history_cuts_nothing_and_is_not_retried(
    db, security_id, tmp_path, monkeypatch
):
    _, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    data_repair_repo.journal(
        db, tool="repair_test", summary="re-versioned rows no call reads", rows_changed=4
    )
    trials = _spy_trials(monkeypatch)
    before = _counts(db)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "no_change" and trials == ["new"]
    assert _counts(db)["edition"] == before["edition"] == 1
    (ev,) = _events(db, ed.id, "trial_no_change")
    assert [x["summary"] for x in ev.detail["repairs"]] == ["re-versioned rows no call reads"]
    runs = tmp_path / "cut_runs"
    assert (list(runs.glob("*-cut")) if runs.exists() else []) == []  # N was a comparison: not kept
    again = _nightly(db, tmp_path)
    assert again.cut["status"] == "no_event" and trials == ["new"]


def test_a_repair_that_moves_a_call_cuts_a_data_repair_edition(
    db, security_id, tmp_path, monkeypatch
):
    """The twin: a pending repair and N arms the company from 06-22 on (a stand-in for what the repair's rows
    do to the call) — a change of substance on nights Edition 1 covers cuts a "data repair" edition.
    """
    _published(db, security_id, monkeypatch, tmp_path)
    data_repair_repo.journal(
        db, tool="repair_test", summary="appended a missed insider filing", rows_changed=1
    )
    _change_the_output(monkeypatch, security_id)
    trials = _spy_trials(monkeypatch)
    r = _nightly(db, tmp_path)
    assert trials == ["new"]  # no rules trial: the fingerprint did not change
    assert r.cut["status"] == "cut", r.cut
    assert r.cut["new_run"]["counts"]["n_company_nights_changed"] > 0
    two = editions_repo.newest(db, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert two.number == 2 and two.causes == ("data_repair",)
    assert two.label == (
        "data repair: appended a missed insider filing · includes data that arrived since Edition 1"
    )
    assert two.reason["trial"]["repair"] is True and two.reason["trial"]["rules"] is False
    # a repair proves nothing per company-night: no stored cause rows (the diff reads "data_repair")
    assert _counts(db)["edition_cause"] == 0
    assert editions_repo.get_by_number(db, tenant_id=DEFAULT_TENANT_ID, number=1).closed_at
    db.commit()


# --- the V2 cutover's journal row, after Edition 1 (keep-history plan, PR K1: characterization) -----------------
# The cutover keeps V1's history (operator decision 2026-11-19), so prod goes live with Edition 1 kept, a new
# engine fingerprint (V2's rules) AND the cutover's own journal row pending (tool ``v2_cutover``, under the data
# tenant, applied after Edition 1's cut, rows changed by the platform-facts move). These two tests pin what the
# automatic cut then does, with NO editions code change: the label's order and the stored cause depend only on
# whether that row ``deletes`` (``--orphan-purity delete``, K7).

_CUTOVER_SUMMARY = "V2 cutover: moved 4 share-count, cash/burn and purity row(s) to their V2 tenants; V1 history kept"


def _arms_from_06_22(monkeypatch, security_id) -> None:
    """A declared rule change that ARMS the company from 06-22 on, so P proves company-nights and stores a cause
    for each (the twin of ``test_the_trial_stores_what_it_proved_and_what_changed_reads_it_back``).
    """
    from domain.call import MemberCall
    from domain.enums import Grade, State, Verdict

    real = engine.assemble_from_pit

    def arms(pit, thesis, night, cfg):
        card = real(pit, thesis, night, cfg)
        if night < date(2026, 6, 22):
            return card
        member = MemberCall(
            security_id=security_id,
            verdict=Verdict.CORE_ENTRY,
            conviction_grade=Grade.CORE,
            entry_grade=Grade.CORE,
            exit_by=date(2026, 9, 1),
        )
        return card.model_copy(
            update={"armed_members": [member], "state": State.ARMED, "verdict": Verdict.CORE_ENTRY}
        )

    monkeypatch.setattr(engine, "assemble_from_pit", arms)


def _cutover_journal_row(db, *, deletes: bool) -> str:
    """The cutover's journal row as the keep-history cutover writes it: the data tenant (``DEFAULT_TENANT_ID``),
    after Edition 1's cut, the move's rows changed; ``deletes`` only with ``--orphan-purity delete``.
    """
    summary = _CUTOVER_SUMMARY + ("; deleted 1 unratified orphan purity row(s)" if deletes else "")
    data_repair_repo.journal(
        db, tool="v2_cutover", summary=summary, rows_changed=4 + int(deletes), deletes=deletes
    )
    return summary


def _stored_causes(db, edition_id) -> list[str]:
    with db.cursor() as cur:
        cur.execute("SELECT cause FROM edition_cause WHERE edition_id = %s", (edition_id,))
        out = [r["cause"] for r in cur.fetchall()]
    db.commit()
    return out


def test_a_non_deleting_cutover_row_after_edition_1_with_a_new_fingerprint_cuts_edition_2_labeled_rule_change_first(
    db, security_id, tmp_path, monkeypatch
):
    """``--orphan-purity leave``: both trials run; Edition 2 (parent Edition 1) is labeled rule change FIRST, then
    the cutover's summary as the data repair; caused by both; every company-night P proved is ``rule_change``;
    one quiet line, no page."""
    _, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _arms_from_06_22(monkeypatch, security_id)
    monkeypatch.setattr(rule_log, "RULE_LOG", (RULE,))
    summary = _cutover_journal_row(db, deletes=False)
    trials = _spy_trials(monkeypatch)
    pager = _Pager()
    r = _nightly(db, tmp_path, notifier=pager)
    assert r.cut["status"] == "cut", r.cut
    assert trials == ["rules", "new"] and r.cut["unexplained"] is False
    two = editions_repo.newest(db, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert two.number == 2 and two.parent_id == ed.id
    assert two.causes == ("rule_change", "data_repair")
    assert two.label == (
        "rule change: insider window widened · data repair: "
        + summary
        + " · includes data that arrived since Edition 1"
    )
    causes = _stored_causes(db, two.id)
    assert causes and set(causes) == {"rule_change"}
    assert pager.health == [] and len(pager.editions) == 1  # one quiet line, no page
    assert editions_repo.get_by_number(db, tenant_id=DEFAULT_TENANT_ID, number=1).closed_at
    db.commit()


def test_a_deleting_cutover_row_makes_the_rule_change_not_separated(
    db, security_id, tmp_path, monkeypatch
):
    """``--orphan-purity delete`` makes the cutover's row a DELETING repair riding the same trial: P's differences
    cannot be told apart from it, so the label leads with the data repair and every proven company-night is
    ``not_separated`` (why K7 keeps ``leave``). Still no page: the rule is declared."""
    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _arms_from_06_22(monkeypatch, security_id)
    monkeypatch.setattr(rule_log, "RULE_LOG", (RULE,))
    summary = _cutover_journal_row(db, deletes=True)
    pager = _Pager()
    r = _nightly(db, tmp_path, notifier=pager)
    assert r.cut["status"] == "cut", r.cut
    two = editions_repo.newest(db, tenant_id=DEFAULT_TENANT_ID)
    db.commit()
    assert two.number == 2 and two.causes == ("rule_change", "data_repair")
    assert two.label == (
        "data repair: "
        + summary
        + " · rule change: insider window widened · includes data that arrived since Edition 1"
    )
    causes = _stored_causes(db, two.id)
    assert causes and set(causes) == {"not_separated"}
    assert pager.health == [] and len(pager.editions) == 1


# --- the guards -----------------------------------------------------------------------------------------------


def test_at_most_one_cut_per_night(db, security_id, tmp_path, monkeypatch):
    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _change_the_output(monkeypatch, security_id)
    assert _nightly(db, tmp_path).cut["status"] == "cut"
    # a second event the same night — the real one-per-night rule now applies
    monkeypatch.setattr(cut, "one_per_night_refusal", _REAL_ONE_PER_NIGHT)
    data_repair_repo.journal(db, tool="repair_test", summary="another repair", rows_changed=2)
    before = _counts(db)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "refused" and "at most one new edition per night" in r.cut["reason"]
    assert _counts(db)["edition"] == before["edition"] == 2
    assert "no trial tonight" in r.admin_line()


def test_the_one_per_night_rule_reads_the_market_day():
    ed = editions_repo.Edition(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        number=1,
        parent_id=None,
        label="x",
        causes=("initial",),
        reason={},
        engine_fingerprint="f",
        config_hash="c",
        code_sha=None,
        data_known_by=datetime(2026, 10, 22, 23, 0, tzinfo=timezone.utc),
        first_night=date(2026, 6, 1),
        # 23:30 ET on Oct 22 (03:30 UTC on Oct 23)
        created_at=datetime(2026, 10, 23, 3, 30, tzinfo=timezone.utc),
    )
    # the same market day (Oct 22 ET), even though UTC has rolled over
    assert _REAL_ONE_PER_NIGHT(ed, datetime(2026, 10, 23, 3, 50, tzinfo=timezone.utc))
    # the next market day
    assert _REAL_ONE_PER_NIGHT(ed, datetime(2026, 10, 24, 2, 0, tzinfo=timezone.utc)) is None


def test_a_closed_edition_is_frozen(db, security_id, tmp_path, monkeypatch):
    """COUNT ITS PAGES: after the cut, and after another night, the closed edition holds exactly what it held."""
    _, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _change_the_output(monkeypatch, security_id)
    pages = _pages_of(db, ed.id)
    assert _nightly(db, tmp_path).cut["status"] == "cut"
    assert _pages_of(db, ed.id) == pages
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM edition_outcome WHERE edition_id = %s", (ed.id,))
        inked = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM edition_event WHERE edition_id = %s", (ed.id,))
        events = cur.fetchone()["n"]
    db.commit()
    later = run_nightly(
        db, apply=True, end=END + timedelta(days=3), trial_workers=1, notifier=_Pager()
    )
    assert later.edition.number == 2  # the new edition grows; the closed one never does
    assert _pages_of(db, ed.id) == pages
    with db.cursor() as cur:
        cur.execute("SELECT count(*) AS n FROM edition_outcome WHERE edition_id = %s", (ed.id,))
        assert cur.fetchone()["n"] == inked
        cur.execute("SELECT count(*) AS n FROM edition_event WHERE edition_id = %s", (ed.id,))
        assert cur.fetchone()["n"] == events
    db.commit()


def test_a_pass_that_takes_the_call_of_record_lock_before_the_write_costs_the_cut(
    db, security_id, tmp_path, monkeypatch
):
    """The lock probe is asked again just before the write: a pass that started mid-trial wins, nothing is
    written (no edition, no ``trial_no_change``), and the run directory N wrote is not kept."""
    _, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _change_the_output(monkeypatch, security_id)
    engine_now = nightly.engine_fingerprint(nightly.DEFAULT_CONFIG)
    before = _counts(db)
    with pytest.raises(cut.CutRefused, match="call-of-record lock"):
        cut.run_cut(
            db,
            apply=True,
            known_by=db_now(db),
            end=END,
            work_dir=tmp_path / "work",
            runs_dir=tmp_path / "cut_runs",
            workers=1,
            notifier=_Pager(),
            lock_probe=lambda: "cron",
            engine=engine_now,
        )
    db.rollback()
    assert _counts(db) == before and _events(db, ed.id, "trial_no_change") == []
    assert list((tmp_path / "cut_runs").glob("*-cut")) == []


def test_the_automatic_cut_writes_nothing_when_the_lock_cannot_be_read_before_its_write(
    db, security_id, tmp_path, monkeypatch, unreadable_lock
):
    """The whole nightly job refuses, exactly as when a pass took the lock mid-trial: a trial's own failure would
    page on the current edition instead."""
    _, _, _, ed = _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _change_the_output(monkeypatch, security_id)
    unreadable_lock.broken = False
    before = _counts(db)
    real = cut.publish_plan

    def then_unreadable(*a, **kw):
        unreadable_lock.broken = True
        return real(*a, **kw)

    monkeypatch.setattr(cut, "publish_plan", then_unreadable)
    with pytest.raises(nightly.NightlyRefused, match="could not tell whether"):
        _nightly(db, tmp_path)
    db.rollback()
    assert _counts(db) == before and _events(db, ed.id, "trial_no_change") == []
    assert unreadable_lock.reported() == [(nightly.HOLDER, "DivisionByZero")]


def test_the_cuts_one_write_closes_and_inks_the_old_edition_or_writes_nothing(
    db, security_id, tmp_path
):
    """``store_edition(close=E)`` — the cut's ONE transaction: the new edition (parent E), its proven causes,
    E's ``closed`` event and E's ink — an episode still RUNNING at E's last night inked ``running_at_close``.
    A fault anywhere leaves nothing (E is not closed, nothing appended)."""
    from editions.run import store_edition
    from tests.editions.test_ink import _edition

    long_sid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO security_master (id, tenant_id, ticker, cik, valid_from) "
            "VALUES (%s, %s, 'LONGCO', '0007654399', '2026-01-01')",
            (long_sid, DEFAULT_TENANT_ID),
        )
    db.commit()
    thesis, long_thesis, ed = _edition(db, security_id, long_sid=long_sid)
    pages = editions_repo.pages_for_thesis(db, ed.id, long_thesis.id, upto=date.max)
    db.commit()
    now = db_now(db)
    db.commit()
    meta = {
        "known_by": now.isoformat(),
        "created_at": now.isoformat(),
        "engine": {"fingerprint": "fp-2", "config_hash": "cfg-2", "code_sha": None},
    }
    plan = {
        "number": 2,
        "label": "rule change: x · includes data that arrived since Edition 1",
        "causes": ["rule_change"],
        "pages": pages,
        "entries": [],
        "n_pages": len(pages),
    }
    bad = [
        {"thesis_id": long_thesis.id, "security_id": long_sid, "night": pages[0].asof, "cause": "x"}
    ]
    before = _counts(db)
    with pytest.raises(ValueError):
        store_edition(
            db,
            tenant_id=DEFAULT_TENANT_ID,
            plan=plan,
            meta=meta,
            out=tmp_path,
            parent=ed,
            cause_rows=bad,
            close=ed,
        )
    assert _counts(db) == before  # all or nothing
    good = [{**bad[0], "cause": "rule_change"}]
    new_id = store_edition(
        db,
        tenant_id=DEFAULT_TENANT_ID,
        plan=plan,
        meta=meta,
        out=tmp_path,
        parent=ed,
        cause_rows=good,
        close=ed,
    )
    after = _counts(db)
    assert after["edition"] == before["edition"] + 1 and after["edition_cause"] == 1
    one = editions_repo.get_by_number(db, tenant_id=DEFAULT_TENANT_ID, number=1)
    two = editions_repo.get_by_number(db, tenant_id=DEFAULT_TENANT_ID, number=2)
    assert two.id == new_id and two.parent_id == one.id and one.closed_at is not None
    inked = editions_repo.outcomes_for_thesis(db, one.id, long_thesis.id)
    db.commit()
    assert {o.kind for o in inked.values()} == {
        "running_at_close"
    }  # its window runs past the last night
    assert after["edition_outcome"] == before["edition_outcome"] + len(inked) + len(
        editions_repo.outcomes_for_thesis(db, one.id, thesis.id)
    )
    db.commit()


def test_a_cut_waits_while_a_member_is_still_loading(db, security_id, tmp_path, monkeypatch):
    from tests.editions.test_nightly import _onboarding

    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _change_the_output(monkeypatch, security_id)
    _onboarding(db, security_id, "in_progress")
    before = _counts(db)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "deferred" and "history still loading" in r.cut["reason"]
    assert _counts(db)["edition"] == before["edition"] == 1
    assert "a new edition is due but waits" in r.admin_line()


def test_a_trial_fault_is_fail_open(db, security_id, tmp_path, monkeypatch):
    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("mirror unreadable")

    monkeypatch.setattr(cut, "rules_trial", boom)
    r = _nightly(db, tmp_path)
    assert r.cut["status"] == "failed" and "mirror unreadable" in r.cut["reason"]
    assert r.status == "done" and r.n_pages == 3  # tonight's pages still went on the edition
    assert r.payload()["attention"] is True


def test_a_dry_run_cut_writes_nothing(db, security_id, tmp_path, monkeypatch):
    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _change_the_output(monkeypatch, security_id)
    before = _counts(db)
    r = run_nightly(db, end=END, trial_workers=1, notifier=_Pager())
    assert r.cut["status"] == "cut" and r.cut["mode"] == "dry_run"
    assert _counts(db) == before
    assert "would be cut (dry run)" in r.cut["part"]


def test_the_manual_cli_is_a_dry_run_by_default(db, security_id, tmp_path, monkeypatch, capsys):
    from editions.run import main

    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    monkeypatch.setattr(cut, "engine_fingerprint", nightly.engine_fingerprint)
    monkeypatch.chdir(tmp_path)
    before = _counts(db)
    main(["cut", "--workers", "1", "--end", END.isoformat(), "--workspace", str(DEFAULT_TENANT_ID)])
    out = capsys.readouterr().out
    assert "trial (dry run): the rules changed no page" in out
    assert _counts(db) == before


# --- a workspace's own record: the platform's repairs, an empty store, a one-night store (W8a) -----------------


def _workspace(db, label: str) -> uuid.UUID:
    wid = uuid.uuid4()
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, name, kind) VALUES (%s, %s, 'workspace')", (wid, label)
        )
    db.commit()
    return wid


def _card_in(db, workspace: uuid.UUID, security_id: uuid.UUID) -> uuid.UUID:
    card = make_thesis(
        id=uuid.uuid4(),
        tenant_id=workspace,
        basket=[BasketMember(ticker="DEVCO", role="Lead developer", security_id=security_id)],
    )
    thesis_repo.upsert(db, card)
    db.commit()
    return card.id


def _publish_for(db, workspace, thesis_id, security_id, monkeypatch, tmp_path, **kw) -> None:
    roster = real_roster(db, thesis_id)
    _fake_derive(
        monkeypatch, [roster], {thesis_id: {security_id: _entry(thesis_id, security_id, JOIN)}}
    )
    run_publish(db, tmp_path / "publish", apply=True, tenant_id=workspace, **kw)


def test_a_platform_repair_journaled_under_the_data_tenant_starts_a_trial_for_a_workspace_edition(
    db, security_id, tmp_path, monkeypatch
):
    """Finding 14: every repair CLI journals under the DATA tenant (the data every workspace reads), but the
    cut read the journal under the workspace only, so a workspace's edition never saw a repair. The cut now
    reads the workspace's rows AND the data tenant's — and never another workspace's."""
    w = _workspace(db, "repair reader")
    other = _workspace(db, "someone else")
    tid = _card_in(db, w, security_id)
    seed_tape(db, security_id)
    seed_big_buy(db, security_id, recorded_at=BUY_STORED)
    db.commit()
    _publish_for(db, w, tid, security_id, monkeypatch, tmp_path, end=CUT_NIGHT)
    ed = editions_repo.current_edition(db, tenant_id=w)
    db.commit()
    assert ed is not None and ed.number == 1

    data_repair_repo.journal(db, tool="repair_test", summary="a platform repair", rows_changed=3)
    data_repair_repo.journal(
        db,
        tool="repair_test",
        summary="another workspace's repair",
        rows_changed=2,
        tenant_id=other,
    )
    events = cut.detect(db, ed, tenant_id=w)
    db.commit()
    assert [r.summary for r in events.repairs] == ["a platform repair"]
    assert [r.summary for r in events.seen] == ["a platform repair"]
    assert events.any and not events.rules


def test_the_nightly_and_the_cut_on_an_empty_store_do_nothing_and_say_so(
    db, security_id, tmp_path, monkeypatch, capsys
):
    """A workspace with a live card and no record yet: no call on record, no edition. The
    nightly adds no page, the cut tries nothing, each says so in one line, the CLIs return (exit 0), and no
    row is written anywhere."""
    from editions.run import main

    w = _workspace(db, "empty store")
    _card_in(db, w, security_id)
    before = _counts(db)
    assert before["calls"] == 0 and before["edition"] == 0

    r = _nightly(db, tmp_path, tenant_id=w)
    assert r.status == "done" and r.edition is None and r.n_pages == 0
    assert r.admin_line() == "Editions · no open edition to add pages to"
    c = cut.run_cut(
        db,
        apply=True,
        known_by=db_now(db),
        end=None,
        tenant_id=w,
        work_dir=tmp_path / "cut",
        workers=1,
    )
    assert (
        c.status == "no_edition" and c.line() == "Editions · nothing published yet, nothing to try"
    )

    monkeypatch.chdir(tmp_path)
    main(["cut", "--workers", "1", "--workspace", str(w)])
    main(["nightly", "--end", END.isoformat(), "--workspace", str(w)])
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "Editions · nothing published yet, nothing to try",
        "Editions · no open edition to add pages to",
    ]
    assert _counts(db) == before


def test_a_one_night_store_publishes_through_its_night_and_the_nightly_adds_nothing_before_it(
    db, security_id, tmp_path, monkeypatch
):
    """The workspace's record holds ONE night. Edition 1 publishes through that night (its own, found without
    ``--end``); the nightly then appends no page (the edition already holds the night) and the cut finds no
    event — no page is added for any night before the record's start."""
    w = _workspace(db, "one night")
    tid = _card_in(db, w, security_id)
    seed_tape(db, security_id)
    seed_big_buy(db, security_id, recorded_at=BUY_STORED)
    db.commit()
    call_for_thesis(db, tid, END, record=True, run_kind="cron", workspace=w)
    db.commit()
    _publish_for(db, w, tid, security_id, monkeypatch, tmp_path)
    ed = editions_repo.current_edition(db, tenant_id=w)
    db.commit()
    assert ed.number == 1 and ed.last_night == END
    pages = _pages_of(db, ed.id)

    r = _nightly(db, tmp_path, tenant_id=w)
    assert r.cut["status"] == "no_event" and r.n_pages == 0
    assert "up to date through Jul 10" in r.admin_line()
    assert _pages_of(db, ed.id) == pages  # nothing appended, before the start or after it


def test_run_cut_uses_disambiguated_tenant_cut_dir(db, security_id, tmp_path, monkeypatch):
    """``run_cut(..., apply=True)`` names its run directory with the tenant prefix and disambiguates
    existing collisions with ``-1``, ``-2``, ... instead of crashing with ``FileExistsError``."""
    _published(db, security_id, monkeypatch, tmp_path)
    _new_fingerprint(monkeypatch)
    _change_the_output(monkeypatch, security_id)

    fixed_now = datetime(2026, 7, 11, 3, 0, 0, tzinfo=timezone.utc)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is not None else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr(cut, "datetime", _FixedDatetime)

    runs_dir = tmp_path / "cut_runs"
    base_dir = runs_dir / f"20260711T030000Z-{str(DEFAULT_TENANT_ID)[:8]}-cut"
    base_dir.mkdir(parents=True)  # pre-existing directory forces -1 disambiguation

    pager = _Pager()
    res = cut.run_cut(
        db,
        apply=True,
        known_by=db_now(db),
        end=END,
        tenant_id=DEFAULT_TENANT_ID,
        work_dir=tmp_path / "work",
        runs_dir=runs_dir,
        workers=1,
        notifier=pager,
        engine=nightly.engine_fingerprint(nightly.DEFAULT_CONFIG),
    )
    assert res.status == "cut", res
    assert res.new is not None
    assert res.new.out.name == f"20260711T030000Z-{str(DEFAULT_TENANT_ID)[:8]}-cut-1"


def test_run_cut_announces_market_date_when_end_is_none(tmp_path, monkeypatch):
    """When ``end=None`` and ``known_by`` is 03:00 UTC (23:00 EDT the previous day), ``_announce`` receives
    the America/New_York market date (2026-07-10), not the UTC date (2026-07-11)."""
    from types import SimpleNamespace

    known_by = datetime(2026, 7, 11, 3, 0, 0, tzinfo=timezone.utc)
    ed = editions_repo.Edition(
        id=uuid.uuid4(),
        tenant_id=DEFAULT_TENANT_ID,
        number=1,
        parent_id=None,
        label="first re-run",
        causes=("initial",),
        reason={},
        engine_fingerprint="fp-old",
        config_hash="cfg-old",
        code_sha=None,
        data_known_by=datetime(2026, 7, 10, 0, 0, tzinfo=timezone.utc),
        first_night=date(2026, 6, 8),
        created_at=datetime(2026, 7, 10, 0, 0, tzinfo=timezone.utc),
    )
    checked = cut.Checked("fp-old", 1, frozenset(), ed.data_known_by)
    events = cut.Events(
        edition=ed,
        checked=checked,
        engine={"fingerprint": "fp-new", "config_hash": "cfg-new", "code_sha": None},
        rules=True,
        rules_why="fingerprint changed",
        declared=(),
        repairs=(),
        seen=(),
    )
    diff = cut.PageDiff(
        compared=1, differ=[{"thesis_id": "t", "night": "2026-07-10", "fields": ["x"]}]
    )
    rules_res = SimpleNamespace(
        diff=diff,
        changed=True,
        proven=lambda cause: [],
        tested={},
        as_json=lambda: {},
    )
    new_dir = tmp_path / "cut_runs" / "stub"
    new_dir.mkdir(parents=True)
    new_res = SimpleNamespace(
        out=new_dir,
        held=False,
        loading=[],
        meta={"known_by": known_by.isoformat(), "engine": dict(events.engine)},
        cards={},
        entries=[],
        versus=diff,
        changed=True,
        counts={"n_company_nights_changed": 1},
        as_json=lambda: {},
    )

    class _StubConn:
        def commit(self) -> None:
            pass

    monkeypatch.setattr(cut.editions_repo, "current_edition", lambda conn, tenant_id: ed)
    monkeypatch.setattr(cut, "detect", lambda conn, edition, **kw: events)
    monkeypatch.setattr(cut, "rules_trial", lambda conn, edition, **kw: rules_res)
    monkeypatch.setattr(cut, "new_run", lambda conn, edition, **kw: new_res)
    monkeypatch.setattr(
        cut, "publish_plan", lambda *a, **kw: {"number": 2, "label": "x", "causes": []}
    )
    monkeypatch.setattr(cut, "load_bodies", lambda out: {})
    monkeypatch.setattr(cut, "store_edition", lambda *a, **kw: uuid.uuid4())

    pager = _Pager()
    res = cut.run_cut(
        _StubConn(),
        apply=True,
        known_by=known_by,
        end=None,
        tenant_id=DEFAULT_TENANT_ID,
        work_dir=tmp_path / "work",
        runs_dir=tmp_path / "cut_runs",
        workers=1,
        notifier=pager,
    )
    assert res.status == "cut" and res.unexplained is True
    assert len(pager.health) == 1
    assert pager.health[0].asof == date(2026, 7, 10)


@pytest.mark.parametrize("unexplained", [False, True], ids=["edition-line", "drift-page"])
def test_a_failed_announce_on_the_operator_channel_reaches_the_issue_log(
    monkeypatch, ops_issue_sink, unexplained
):
    """``notifier=None``: ``_announce`` builds the env notifier with the issue-log hook; Slack answers 503 twice
    (the one retry), so ONE ``operator_slack_failed`` report with the message and the status only.
    """
    from types import SimpleNamespace

    import httpx

    import notify
    from domain.settings import get_settings

    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.example.test/env-channel")
    get_settings.cache_clear()
    monkeypatch.setattr(notify, "_sleep", lambda s: None)
    posts: list[str] = []

    def fake_post(url, **kw):
        posts.append(url)
        return httpx.Response(503, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", fake_post)
    res = cut.CutResult(
        status="cut",
        mode="apply",
        edition=SimpleNamespace(number=1),
        new=SimpleNamespace(counts={"n_company_nights_changed": 3}),
        new_number=2,
        label="E2",
        unexplained=unexplained,
    )
    try:
        cut._announce(res, None, asof=date(2026, 7, 10))
    finally:
        get_settings.cache_clear()
    assert len(posts) == 2  # the post and its one retry
    assert res.paged is unexplained and res.notified is not unexplained
    (rep,) = ops_issue_sink.reports
    assert (rep.kind, rep.subject, rep.message) == (
        "operator_slack_failed",
        notify.HEALTH_PAGE if unexplained else notify.EDITION_LINE,
        "HTTP 503",
    )

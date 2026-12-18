"""The blueprint parser and probe step cut nothing silently (#9): direct input through fake clients, no DB.

Recall wins: umbrella terms allow six, no link is cut by count, a duplicate-label link's terms merge into the first
link of that label, and whatever is still left out (a link with no usable name, terms past the per-link probe
backstop) is named in ``cut_notes`` on the blueprint the user sees. Terms are made up.
"""

from __future__ import annotations

from typing import Any

from domain.scopes import DATA_TENANT_ID
from llm.blueprint import BLUEPRINT_TOOL, draft_blueprint
from workbench import blueprint as wb_blueprint
from workbench import term_probe


class _Llm:
    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply = reply

    def draft_structured(self, *, system: str, user: str, tool: Any) -> Any:
        return self.reply


def _term(t: str) -> dict[str, str]:
    return {"term": t, "recommended_tier": "broad", "reason": "r"}


def _link(label: str, *terms: str) -> dict[str, Any]:
    return {
        "label": label,
        "descriptor": "d",
        "role": "direct",
        "why_capital_rotates": "w",
        "suggested_terms": [_term(t) for t in terms],
    }


def test_the_schema_allows_six_umbrella_terms_as_the_prompt_invites():
    assert BLUEPRINT_TOOL.schema["properties"]["umbrella_terms"]["maxItems"] == 6


def test_six_umbrella_terms_are_all_kept():
    terms = [f"gizmo {w}" for w in ("alpha", "beta", "gamma", "delta", "epsilon", "zeta")]
    bp = draft_blueprint(
        None,
        _Llm({"links": [], "umbrella_terms": [_term(t) for t in terms]}),
        "n",
        web_search=False,
    )
    assert bp is not None and [t.term for t in bp.umbrella_terms] == terms


def test_no_link_is_cut_by_count():
    links = [
        _link(f"Link {c}", f"widget {c}") for c in "ABCDEFG"
    ]  # seven, one past the prompt's six
    bp = draft_blueprint(None, _Llm({"links": links, "umbrella_terms": []}), "n", web_search=False)
    assert bp is not None and [link.label for link in bp.links] == [f"Link {c}" for c in "ABCDEFG"]
    assert bp.cut_notes == []


def test_a_duplicate_label_link_merges_its_terms_into_the_first():
    links = [
        _link("Link A", "widget one", "widget two"),
        _link("link a", "widget two", "widget three"),
    ]
    bp = draft_blueprint(None, _Llm({"links": links, "umbrella_terms": []}), "n", web_search=False)
    assert bp is not None and len(bp.links) == 1
    assert [t.term for t in bp.links[0].suggested_terms] == [
        "widget one",
        "widget two",
        "widget three",
    ]


def test_a_link_with_no_usable_name_is_named_in_cut_notes():
    links = [_link("Link A", "widget one"), _link("", "orphan widget")]
    bp = draft_blueprint(None, _Llm({"links": links, "umbrella_terms": []}), "n", web_search=False)
    assert bp is not None
    assert bp.cut_notes == [
        "A proposed link had no usable name and was left out; its terms: orphan widget."
    ]


def test_terms_past_the_probe_backstop_are_kept_unprobed_and_named(monkeypatch):
    probed: list[str] = []

    def fake_probe(conn, edgar, terms, tenant_id=DATA_TENANT_ID):
        probed.extend(terms)
        return [
            term_probe.TermProbeResult(
                term=t,
                total_hits=5,
                in_master_count=1,
                operating_hits=5,
                non_operating_hits=0,
                operating_ratio=1.0,
                will_cap_signal=False,
                will_cap_broad=False,
                sample_tickers=[],
            )
            for t in terms
        ]

    monkeypatch.setattr(wb_blueprint, "probe_terms", fake_probe)
    monkeypatch.setattr(
        wb_blueprint, "_load_anchor_item1_texts", lambda conn, tickers, tenant_id=DATA_TENANT_ID: []
    )
    many = [f"widget term {i:02d}" for i in range(14)]
    out = wb_blueprint.build_thesis_blueprint(
        None,
        None,
        _Llm({"links": [_link("Link A", *many)], "umbrella_terms": []}),
        object(),
        narrative="A narrative",
        web_search=False,
    )
    limit = wb_blueprint.MAX_PROBED_TERMS_PER_LINK
    assert limit == 12
    assert probed == many[:limit]  # the backstop: no more than 12 probes for one link
    link_terms = out.links[0].terms
    assert [t.term for t in link_terms] == many  # nothing removed
    assert all(t.probe is None for t in link_terms[limit:])  # kept, unprobed
    assert out.cut_notes == [
        "Link A: 2 term(s) past the 12-term probe limit were kept but not probed against SEC filings: "
        "widget term 12, widget term 13."
    ]


def test_a_normal_run_reports_no_cut():
    links = [_link("Link A", *[f"widget {i}" for i in range(6)])]
    bp = draft_blueprint(
        None,
        _Llm({"links": links, "umbrella_terms": [_term("gizmo")]}),
        "n",
        web_search=False,
    )
    assert bp is not None and bp.cut_notes == [] and bp.truncated is False


def _no_probe(
    monkeypatch, *, found: dict[str, Any] | None = None, lookup_fails: bool = False
) -> None:
    monkeypatch.setattr(wb_blueprint, "probe_terms", lambda *a, **kw: [])
    monkeypatch.setattr(wb_blueprint, "_load_anchor_item1_texts", lambda *a, **kw: [])

    def ids_for_tickers(conn, tickers, *, tenant_id=DATA_TENANT_ID):
        if lookup_fails:
            raise RuntimeError("master down")
        return {t: v for t, v in (found or {}).items() if t in set(tickers)}

    monkeypatch.setattr(wb_blueprint.master, "ids_for_tickers", ids_for_tickers)


def test_a_boilerplate_model_term_is_named_in_cut_notes(monkeypatch):
    _no_probe(monkeypatch)
    out = wb_blueprint.build_thesis_blueprint(
        object(),  # type: ignore[arg-type]
        None,
        _Llm(
            {
                "links": [_link("Link A", "widget lattice", "clinical trial")],
                "umbrella_terms": [_term("clinical trial"), _term("gizmo")],
            }
        ),
        object(),
        narrative="A narrative",
        web_search=False,
    )
    assert [t.term for t in out.links[0].terms] == ["widget lattice"]
    assert [t.term for t in out.umbrella_terms] == ["gizmo"]
    assert out.cut_notes == [
        "1 model-proposed term(s) left out as generic filing boilerplate: clinical trial."
    ]


def test_a_typed_anchor_not_in_the_master_is_named_in_cut_notes(monkeypatch):
    _no_probe(monkeypatch, found={"KNWN": object()})
    out = wb_blueprint.build_thesis_blueprint(
        object(),  # type: ignore[arg-type]
        None,
        _Llm({"links": [], "umbrella_terms": []}),
        object(),
        narrative="A narrative",
        anchor_tickers=["knwn", "ZZQX"],
        anchor_etfs=["ZZQE"],
        web_search=False,
    )
    assert out.cut_notes == [
        "2 anchor ticker(s) are not in the company master, so their filings are not read for terms and the "
        "commit will not add them to the card: ZZQX, ZZQE."
    ]


def test_an_anchor_lookup_fault_is_said_not_hidden(monkeypatch):
    _no_probe(monkeypatch, lookup_fails=True)
    out = wb_blueprint.build_thesis_blueprint(
        object(),  # type: ignore[arg-type]
        None,
        _Llm({"links": [], "umbrella_terms": []}),
        object(),
        narrative="A narrative",
        anchor_tickers=["ZZQX"],
        web_search=False,
    )
    assert out.cut_notes == [
        "The anchor tickers could not be checked against the company master; one not found there will not "
        "be added to the card."
    ]

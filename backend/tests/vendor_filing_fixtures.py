"""Shared pieces of the vendor filing search's tests: an EFTS body in the shape EDGAR full-text search answers,
and a fake of the ``EdgarClient.get_json`` seam that records every request.

The shape is the one read from the live service on 2026-12-06 (``hits.total.value``; per hit ``_id`` =
``"<accession>:<file name>"`` and ``_source`` with ``ciks``, ``form``, ``root_forms``, ``file_type``,
``file_date``, ``adsh``). The values are direct inputs, not a recording.
"""

from __future__ import annotations

from typing import Any

# what EFTS sent for a transient fault, with a success status (``tests/ingest/test_fulltext.py``)
ERROR_BODY = {
    "errorType": "ConnectionError",
    "errorMessage": "getaddrinfo EBUSY vpc-efts-prod-opensearchservice.example",
    "trace": ["ConnectionError: getaddrinfo EBUSY ..."],
}
ZERO_HITS = {"hits": {"total": {"value": 0, "relation": "eq"}, "hits": []}}


def hit(
    accession: str,
    document: str,
    form: str | None,
    filed: str | None,
    *,
    cik: str = "0000012345",
    file_type: str | None = None,
) -> dict[str, Any]:
    """One EFTS hit (one document of one filing)."""
    src: dict[str, Any] = {"ciks": [cik], "adsh": accession}
    if form is not None:
        src["form"] = form
        src["root_forms"] = [form]
    if file_type is not None:
        src["file_type"] = file_type
    if filed is not None:
        src["file_date"] = filed
    return {"_index": "edgar_file", "_id": f"{accession}:{document}", "_source": src}


def body(*hits: dict[str, Any], total: int | None = None) -> dict[str, Any]:
    """An EFTS search-results page holding ``hits`` (``total`` defaults to their number)."""
    return {
        "took": 12,
        "hits": {
            "total": {"value": len(hits) if total is None else total, "relation": "eq"},
            "hits": list(hits),
        },
    }


class FakeEdgar:
    """The ``get_json`` seam. ``answers`` maps a searched phrase (as it stands between the quotes of ``q``) to a
    body to return or an exception to raise; a phrase with no answer gets the zero-hit page. Like the real client
    it runs ``validate`` on the body it is about to return. ``asked`` records ``(phrase, cik, url, cache_key)``.
    """

    def __init__(self, answers: dict[str, Any] | None = None) -> None:
        self.answers = dict(answers or {})
        self.asked: list[tuple[str, str, str, str]] = []

    def get_json(self, url: str, cache_key: str, *, validate=None) -> dict[str, Any]:
        query = url.split("?", 1)[1]
        params = dict(p.split("=", 1) for p in query.split("&"))
        phrase = params["q"].removeprefix("%22").removesuffix("%22")
        self.asked.append((phrase, params["ciks"], url, cache_key))
        got = self.answers.get(phrase, ZERO_HITS)
        if isinstance(got, BaseException):
            raise got
        if validate is not None:
            validate(got)
        return got

    @property
    def phrases(self) -> list[str]:
        return [a[0] for a in self.asked]

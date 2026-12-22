from __future__ import annotations

import json

import httpx
import pytest

from domain.settings import get_settings
from ingest import CacheMiss
from securities import figi

# map_cusip — the ETF overlap's CUSIP→US-ticker crosswalk (ETF Sleeve, Slice 2a+): batched OpenFIGI
# ID_CUSIP jobs, cache-first PER CUSIP with the negative answer cached too (a stable identifier map —
# both answers are paid for once). The live transport is faked at httpx.post (imported inside the
# fetcher); the RateLimiter is nooped where a multi-chunk test would otherwise sleep out the no-key
# request spacing.


def _seed(cache_dir, cusip: str, ticker: str | None) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / f"cusip-{cusip}.json").write_text(
        json.dumps({"cusip": cusip, "ticker": ticker}), encoding="utf-8"
    )


class _NoopLimiter:
    def __init__(self, *a, **k) -> None: ...

    def acquire(self) -> None: ...


@pytest.fixture
def figi_post(monkeypatch):
    """Capture OpenFIGI POST bodies; serve a canned per-job answer (position-parallel, like the real
    /mapping). NVDA-style match for 67066G104; 'no identifier found' for everything else."""
    calls: list[dict] = []

    class _Resp:
        def __init__(self, body):
            self._body = body

        def raise_for_status(self) -> None: ...

        def json(self):
            out = []
            for job in self._body:
                if job["idValue"] == "67066G104":
                    out.append({"data": [{"ticker": "NVDA", "name": "NVIDIA CORP"}]})
                else:
                    out.append({"error": "No identifier found."})
            return out

    def _post(url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "body": json, "headers": headers})
        return _Resp(json)

    monkeypatch.setattr("httpx.post", _post)
    monkeypatch.setattr("ingest.http.RateLimiter", _NoopLimiter)
    return calls


def test_cache_first_serves_offline_and_omits_the_cached_negative(tmp_path):
    _seed(tmp_path, "67066G104", "NVDA")
    _seed(tmp_path, "11135F101", None)  # the cached NO-MATCH — asked once, never again
    got = figi.map_cusip(["67066G104", "11135F101"], cache_dir=tmp_path, allow_live=False)
    assert got == {
        "67066G104": "NVDA"
    }  # the negative is omitted, not an error (#9: shown unresolved)


def test_uncached_with_live_disabled_raises_cachemiss(tmp_path):
    _seed(tmp_path, "67066G104", "NVDA")
    with pytest.raises(CacheMiss):
        figi.map_cusip(["67066G104", "999999999"], cache_dir=tmp_path, allow_live=False)


def test_live_fetch_maps_caches_both_answers_and_never_reasks(tmp_path, figi_post):
    got = figi.map_cusip(["67066G104", "874039100"], cache_dir=tmp_path, allow_live=True)
    assert got == {"67066G104": "NVDA"}
    assert len(figi_post) == 1  # one batch POST for both jobs
    [call] = figi_post
    assert call["body"] == [
        {"idType": "ID_CUSIP", "idValue": "67066G104", "exchCode": "US"},
        {"idType": "ID_CUSIP", "idValue": "874039100", "exchCode": "US"},
    ]
    # BOTH answers cached — incl. the negative — so a re-click re-asks NOTHING
    assert json.loads((tmp_path / "cusip-67066G104.json").read_text()) == {
        "cusip": "67066G104",
        "ticker": "NVDA",
    }
    assert json.loads((tmp_path / "cusip-874039100.json").read_text())["ticker"] is None
    again = figi.map_cusip(["67066G104", "874039100"], cache_dir=tmp_path, allow_live=True)
    assert again == {"67066G104": "NVDA"}
    assert len(figi_post) == 1  # no second POST


def test_no_key_batches_in_tens_with_key_in_hundreds(tmp_path, figi_post, monkeypatch):
    cusips = [f"{i:09d}" for i in range(12)]
    monkeypatch.setattr(get_settings(), "openfigi_api_key", None)
    figi.map_cusip(cusips, cache_dir=tmp_path / "a", allow_live=True)
    assert [len(c["body"]) for c in figi_post] == [10, 2]  # the documented no-key jobs cap
    assert "X-OPENFIGI-APIKEY" not in figi_post[0]["headers"]
    figi_post.clear()
    monkeypatch.setattr(get_settings(), "openfigi_api_key", "test-key")
    figi.map_cusip(cusips, cache_dir=tmp_path / "b", allow_live=True)
    assert [len(c["body"]) for c in figi_post] == [12]  # one POST under the with-key cap
    assert figi_post[0]["headers"]["X-OPENFIGI-APIKEY"] == "test-key"


def test_a_failed_batch_keeps_the_answers_before_it_and_counts_the_rest(
    tmp_path, figi_post, monkeypatch
):
    monkeypatch.setattr(get_settings(), "openfigi_api_key", None)  # ten ids a batch
    answer = httpx.post  # the fixture's fake
    monkeypatch.setattr(
        "httpx.post",
        lambda *a, **k: (
            answer(*a, **k) if not figi_post else (_ for _ in ()).throw(OSError("down"))
        ),
    )
    cusips = ["67066G104", *(f"{i:09d}" for i in range(24))]
    with pytest.raises(figi.CusipLookupIncomplete) as err:
        figi.map_cusip(cusips, cache_dir=tmp_path, allow_live=True)
    assert (err.value.mapped, len(err.value.unanswered)) == ({"67066G104": "NVDA"}, 15)
    assert len(list(tmp_path.glob("cusip-*.json"))) == 10  # the answered batch is saved
    figi_post.clear()
    monkeypatch.setattr("httpx.post", answer)
    assert figi.map_cusip(cusips, cache_dir=tmp_path, allow_live=True) == {"67066G104": "NVDA"}
    assert sum(len(c["body"]) for c in figi_post) == 15  # only the unanswered ids are asked again


def test_a_short_answer_fails_its_batch_never_drops_an_id(tmp_path, figi_post, monkeypatch):
    class _Short:
        def raise_for_status(self) -> None: ...

        def json(self):
            return [{"error": "No identifier found."}]

    monkeypatch.setattr("httpx.post", lambda *a, **k: _Short())
    with pytest.raises(figi.CusipLookupIncomplete) as err:
        figi.map_cusip(["67066G104", "874039100"], cache_dir=tmp_path, allow_live=True)
    assert (
        err.value.unanswered == {"67066G104", "874039100"}
        and list(tmp_path.glob("cusip-*.json")) == []
    )


def test_input_is_deduped_normalized_and_blank_safe(tmp_path, figi_post):
    got = figi.map_cusip(
        ["67066g104", "67066G104", "", None, "  "],  # type: ignore[list-item]
        cache_dir=tmp_path,
        allow_live=True,
    )
    assert got == {"67066G104": "NVDA"}
    assert [len(c["body"]) for c in figi_post] == [1]  # one job — dupes/blanks never reach the wire


def test_malformed_and_traversal_cusips_are_skipped_safely(tmp_path, monkeypatch):
    cache_dir = tmp_path / "cache"
    _seed(cache_dir, "123456789", "TST1")

    live_calls: list[list[dict]] = []

    class _Resp:
        def __init__(self, body):
            self._body = body

        def raise_for_status(self) -> None: ...

        def json(self):
            return [
                (
                    {"data": [{"ticker": "DEVCO", "name": "DEVCO CORP"}]}
                    if job["idValue"] == "987654321"
                    else {"error": "No identifier found."}
                )
                for job in self._body
            ]

    def _post(url, json=None, headers=None, timeout=None):
        live_calls.append(json)
        return _Resp(json)

    monkeypatch.setattr("httpx.post", _post)
    monkeypatch.setattr("ingest.http.RateLimiter", _NoopLimiter)

    bad_inputs = [
        "../evil",
        "..\\evil",
        "N/A",
        "123/456",
        "BAD:CUSIP",
        "A B",
        "12345\x00678",
        "A" * 21,
    ]

    # Offline: valid cached CUSIP resolves, bad inputs never touch disk or trigger CacheMiss/OSError.
    got_offline = figi.map_cusip([*bad_inputs, "123456789"], cache_dir=cache_dir, allow_live=False)
    assert got_offline == {"123456789": "TST1"}
    assert not (tmp_path / "evil.json").exists()
    assert sorted(p.name for p in cache_dir.iterdir()) == ["cusip-123456789.json"]

    # Live: valid uncached CUSIP resolves via OpenFIGI; malformed values never reach the wire or disk.
    got_live = figi.map_cusip(
        [*bad_inputs, "123456789", "987654321"], cache_dir=cache_dir, allow_live=True
    )
    assert got_live == {"123456789": "TST1", "987654321": "DEVCO"}
    assert live_calls == [[{"idType": "ID_CUSIP", "idValue": "987654321", "exchCode": "US"}]]
    assert sorted(p.name for p in cache_dir.iterdir()) == [
        "cusip-123456789.json",
        "cusip-987654321.json",
    ]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cache"]

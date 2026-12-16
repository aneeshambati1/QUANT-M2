import json
from urllib.error import URLError

from quant_next.intelligence import llm_ensemble as llm
from quant_next.intelligence.llm_ensemble import (
    GeminiProvider,
    GroqProvider,
    LLMEnsemble,
    _extract_sentiment,
)


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        return self.payload[:size]


def test_gemini_key_is_only_sent_in_header():
    provider = GeminiProvider(api_key="test-secret")
    url, headers, _ = provider._build_request("news")
    assert "test-secret" not in url
    assert "key=" not in url
    assert headers["x-goog-api-key"] == "test-secret"


def test_sentiment_parser_accepts_valid_json_and_rejects_invalid_values():
    assert _extract_sentiment('prefix {"sentiment": -0.25} suffix') == -0.25
    assert _extract_sentiment('{"sentiment": 1.01}') is None
    assert _extract_sentiment('{"sentiment": NaN}') is None
    assert _extract_sentiment('{"sentiment": true}') is None
    assert _extract_sentiment('{"sentiment": "0.5"}') is None
    assert _extract_sentiment('{"sentiment": 0.2} {"sentiment": 0.9}') == 0.2


def test_transient_network_failure_is_retried(monkeypatch):
    provider = GroqProvider(api_key="key", retries=1)
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request, timeout))
        if len(calls) == 1:
            raise URLError("temporary outage")
        return _Response(b'{"ok": true}')

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: None)
    result = provider._request_json("https://example.invalid", {}, {"x": 1}, 2)
    assert result == {"ok": True}
    assert len(calls) == 2


def test_provider_circuit_breaker_blocks_then_allows_half_open_probe(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(llm.time, "monotonic", lambda: now[0])
    provider = GroqProvider(
        api_key="key", failure_threshold=1, circuit_reset_sec=5, retries=0
    )
    calls = []

    def failing(request, timeout):
        calls.append(request)
        raise URLError("offline")

    monkeypatch.setattr(llm.urllib.request, "urlopen", failing)
    assert provider._request_json("https://example.invalid", {}, {}, 1) is None
    assert provider._request_json("https://example.invalid", {}, {}, 1) is None
    assert len(calls) == 1

    now[0] += 6
    monkeypatch.setattr(
        llm.urllib.request, "urlopen",
        lambda request, timeout: _Response(b'{"ok": true}')
    )
    assert provider._request_json("https://example.invalid", {}, {}, 1) == {"ok": True}


def test_ensemble_cache_is_bounded_and_evicts_oldest():
    class Provider:
        name = "fixed"
        def __init__(self):
            self.calls = 0
        def analyze(self, text):
            self.calls += 1
            return 0.1

    provider = Provider()
    ensemble = LLMEnsemble([provider], cache_max_entries=2)
    ensemble.score("a")
    ensemble.score("b")
    ensemble.score("a")
    ensemble.score("c")
    assert len(ensemble._cache) == 2
    assert list(ensemble._cache.keys()) == ["a", "c"]
    ensemble.score("b")
    assert provider.calls == 4

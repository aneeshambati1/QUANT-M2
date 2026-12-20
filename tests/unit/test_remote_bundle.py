from email.message import Message
from io import BytesIO
from urllib.error import HTTPError
import json

import pytest

from quant_next.bot import remote_bundle
from quant_next.bot.input_bundle import PaperBundleError


class Response:
    status = 200
    def __init__(self, body, content_type="application/json"):
        self.body = body
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.headers["Content-Length"] = str(len(body))
    def __enter__(self): return self
    def __exit__(self, *args): return None
    def read(self, size=-1): return self.body[:size]


class Opener:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.request, self.timeout = response, error, None, None
    def open(self, request, timeout):
        self.request, self.timeout = request, timeout
        if self.error: raise self.error
        return self.response


def test_key_in_header_and_parse_json(monkeypatch):
    opener = Opener(Response(json.dumps({"schema_version": 1}).encode()))
    monkeypatch.setattr(remote_bundle, "build_opener", lambda *_: opener)
    result = remote_bundle.fetch_market_data_bundle("https://data.example/paper", "secret")
    assert result == {"schema_version": 1}
    assert opener.request.get_header("Authorization") == "Bearer secret"
    assert opener.request.get_header("Accept") == "application/json"


@pytest.mark.parametrize("url", [
    "http://data.example/paper",
    "https://user:pass@data.example/paper",
    "https://data.example/paper?token=x",
    "https://data.example/paper#fragment",
])
def test_rejects_insecure_url(url):
    with pytest.raises(PaperBundleError):
        remote_bundle.fetch_market_data_bundle(url, "secret")


def test_rejects_missing_key_and_invalid_header():
    with pytest.raises(PaperBundleError, match="API key"):
        remote_bundle.fetch_market_data_bundle("https://data.example/paper", "")
    with pytest.raises(PaperBundleError, match="header"):
        remote_bundle.fetch_market_data_bundle(
            "https://data.example/paper", "secret", auth_header="Authorization\r\nX-Injected"
        )


def test_http_error_does_not_echo_key(monkeypatch):
    key = "sensitive-key"
    opener = Opener(error=HTTPError("https://data.example/paper", 401, "Unauthorized", {}, BytesIO(b"no")))
    monkeypatch.setattr(remote_bundle, "build_opener", lambda *_: opener)
    with pytest.raises(PaperBundleError) as caught:
        remote_bundle.fetch_market_data_bundle("https://data.example/paper", key)
    assert key not in str(caught.value)
    assert "401" in str(caught.value)


def test_rejects_bad_content_type_oversize_and_redirect(monkeypatch):
    opener = Opener(Response(b"{}", "text/plain"))
    monkeypatch.setattr(remote_bundle, "build_opener", lambda *_: opener)
    with pytest.raises(PaperBundleError, match="application/json"):
        remote_bundle.fetch_market_data_bundle("https://data.example/paper", "key")
    opener = Opener(Response(b'{"schema_version":1}'))
    monkeypatch.setattr(remote_bundle, "build_opener", lambda *_: opener)
    with pytest.raises(PaperBundleError, match="size limit"):
        remote_bundle.fetch_market_data_bundle("https://data.example/paper", "key", max_bytes=5)
    assert remote_bundle._NoRedirectHandler().redirect_request(None, None, 302, "Found", {}, "https://elsewhere.example") is None

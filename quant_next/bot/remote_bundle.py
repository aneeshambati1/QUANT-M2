"""HTTPS JSON bundle retrieval. Secrets are never placed in URLs or logs."""
from __future__ import annotations

import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from typing import Any

from quant_next.bot.input_bundle import PaperBundleError

MAX_BUNDLE_BYTES = 20 * 1024 * 1024
_HEADER_TOKEN = re.compile(r"^[!#$%&'*+.^_|~0-9A-Za-z-]+$")
_SCHEME_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]{0,31}$")


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_market_data_bundle(
    url: str, api_key: str, *,
    auth_header: str = "Authorization",
    auth_scheme: str = "Bearer",
    timeout: int = 20,
    max_bytes: int = MAX_BUNDLE_BYTES,
) -> dict[str, Any]:
    if not isinstance(url, str) or not url.strip() or len(url) > 2048:
        raise PaperBundleError("market-data bundle URL must be a non-empty URL under 2048 characters")
    parsed = urlsplit(url)
    try:
        parsed.port
    except ValueError:
        raise PaperBundleError("market-data bundle URL contains an invalid port") from None
    if (parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment):
        raise PaperBundleError("market-data bundle URL must use HTTPS without user-info, query, or fragment")
    if not isinstance(api_key, str) or not api_key or api_key != api_key.strip():
        raise PaperBundleError("market-data API key is missing or has invalid whitespace")
    if any(character in api_key for character in "\r\n") or api_key in url:
        raise PaperBundleError("market-data API key contains invalid header characters or appears in the URL")
    if not isinstance(auth_header, str) or not _HEADER_TOKEN.fullmatch(auth_header):
        raise PaperBundleError("market-data authentication header name is invalid")
    if not isinstance(auth_scheme, str) or (auth_scheme and not _SCHEME_TOKEN.fullmatch(auth_scheme)):
        raise PaperBundleError("market-data authentication scheme is invalid")
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 120:
        raise PaperBundleError("market-data timeout must be an integer in [1, 120] seconds")
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or not 1 <= max_bytes <= MAX_BUNDLE_BYTES:
        raise PaperBundleError(f"market-data response limit must be in [1, {MAX_BUNDLE_BYTES}] bytes")

    credential = f"{auth_scheme} {api_key}" if auth_scheme else api_key
    request = Request(url, headers={
        auth_header: credential, "Accept": "application/json",
        "User-Agent": "QUANT-M2-Paper/1.0",
    }, method="GET")
    try:
        with build_opener(_NoRedirectHandler()).open(request, timeout=timeout) as response:
            if getattr(response, "status", 200) != 200:
                raise PaperBundleError("market-data API did not return HTTP 200")
            ctype = response.headers.get_content_type().lower()
            if ctype != "application/json" and not ctype.endswith("+json"):
                raise PaperBundleError("market-data API response must use application/json")
            length = response.headers.get("Content-Length")
            if length is not None:
                try:
                    content_length = int(length)
                except (TypeError, ValueError):
                    raise PaperBundleError("market-data API Content-Length is invalid") from None
                if content_length < 0:
                    raise PaperBundleError("market-data API Content-Length is invalid")
                if content_length > max_bytes:
                    raise PaperBundleError("market-data API response exceeds the size limit")
            payload = response.read(max_bytes + 1)
    except HTTPError as exc:
        raise PaperBundleError(f"market-data API request failed with HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError):
        raise PaperBundleError("market-data API request failed; check endpoint and connectivity") from None
    if len(payload) > max_bytes:
        raise PaperBundleError("market-data API response exceeds the size limit")
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PaperBundleError("market-data API response is not valid UTF-8 JSON") from None
    if not isinstance(document, dict):
        raise PaperBundleError("market-data API response must be a JSON object")
    return document

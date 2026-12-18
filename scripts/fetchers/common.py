"""Shared helpers for provider fetchers."""

from __future__ import annotations

import gzip
import http.client
import json
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

HOURS_PER_MONTH = 730

USER_AGENT = "Mozilla/5.0 (compatible; eu-cloud-prices-fetcher/1.0)"

#: Every upstream host any fetcher is permitted to contact. A fetcher cannot
#: request an arbitrary URL; adding a provider means adding its host here.
ALLOWED_HOSTS = frozenset({
    "data-api.ecb.europa.eu",
    "b0.p.awsstatic.com",
    "www.gstatic.com",
    "cloud.google.com",
    "azure.microsoft.com",
    "prices.azure.com",
    "api.ovh.com",
    "api.scaleway.com",
    "api.atlantic.cloud",
    "pim.api.stackit.cloud",
    "calculator.otc-service.com",
    "portal.exoscale.com",
    "my.nws.netways.de",
    "api.webdock.io",
    "api.verda.com",
    "api.metalstack.cloud",
    "cleura.com",
    "www.netcup.com",
    "contabo.com",
    "docs.ionos.com",
})

#: Seconds to wait before each further attempt at a request that failed
#: transiently, unless the server names a wait itself.
RETRY_WAITS = (5, 20, 60)

#: A server asking for a longer wait than this is not asked again in this run.
MAX_RETRY_WAIT = 120

#: Everything else, 403 included, is an answer rather than a hiccup.
RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})

#: The Azure retail API states its wait only in the second header.
RETRY_AFTER_HEADERS = ("Retry-After", "x-ms-ratelimit-retailprices-retry-after")

#: Keys a fetcher is allowed to own. Everything else in an existing price file
#: is hand-maintained and is preserved verbatim by ``merge_price_file``.
FETCHER_OWNED_KEYS = frozenset({
    "provider", "fetched_at", "source", "source_url", "source_zone",
    "source_region", "manual", "instances", "gpu_instances",
    "eur_usd_rate", "fx", "unknown_plan_codes",
})


class FetchError(Exception):
    """Raised when an upstream fetch or parse fails."""


def _validate_fetch_url(url: str) -> None:
    """Raise FetchError unless ``url`` uses http/https and its host is in ALLOWED_HOSTS.

    Called for both the initial URL and every redirect target, so the
    allowlist is enforced on every hop. Uses ``.hostname`` rather than
    ``netloc``, which strips port and userinfo, so "evil.com@ovh.com"
    resolves to its true target host instead of bypassing the check.
    """
    parsed = urllib.parse.urlparse(url)

    if parsed.scheme not in ("http", "https"):
        raise FetchError(f"scheme {parsed.scheme!r} is not allowed; only http and https permitted")

    host = parsed.hostname
    if host is None or host not in ALLOWED_HOSTS:
        raise FetchError(f"host {host!r} is not allowed")


class _AllowlistEnforcingHTTPRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Custom redirect handler that enforces ALLOWED_HOSTS on every hop."""

    def redirect_request(self, req, fp, code, msg, hdrs, newurl):
        _validate_fetch_url(newurl)
        return super().redirect_request(req, fp, code, msg, hdrs, newurl)


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code in RETRYABLE_STATUS
    if isinstance(exc, ssl.SSLCertVerificationError) or isinstance(
        getattr(exc, "reason", None), ssl.SSLCertVerificationError
    ):
        return False
    # URLError and every timeout or connection error are OSErrors.
    return isinstance(exc, (OSError, http.client.HTTPException))


def _retry_wait(exc: Exception, default: int) -> int:
    """Seconds to wait after ``exc``: what the server asks for, else ``default``."""
    if isinstance(exc, urllib.error.HTTPError) and exc.headers is not None:
        for header in RETRY_AFTER_HEADERS:
            value = (exc.headers.get(header) or "").strip()
            if value.isdecimal():
                return int(value)
    return default


def _http_request(url: str, headers: dict | None, timeout: int, data: bytes | None = None) -> bytes:
    """Fetch ``url`` and return the (gunzipped) body. ``data`` makes it a POST.

    Transient failures are retried. That includes POSTs: the only ones made
    here are read-only RPC calls.
    """
    _validate_fetch_url(url)

    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "gzip, deflate",
        **(headers or {}),
    })

    opener = urllib.request.build_opener(_AllowlistEnforcingHTTPRedirectHandler)
    verb = "GET" if data is None else "POST"

    for default_wait in (*RETRY_WAITS, None):
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
                    raw = gzip.decompress(raw)
                return raw
        except FetchError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported alike, only some are worth a retry
            wait = None
            if default_wait is not None and _is_transient(exc):
                wait = _retry_wait(exc, default_wait)
            if wait is None or wait > MAX_RETRY_WAIT:
                raise FetchError(f"{verb} {url} failed: {exc}") from exc
            print(f"  {verb} {url} failed ({exc}); retrying in {wait}s", file=sys.stderr)
        time.sleep(wait)
    raise AssertionError("unreachable: the last attempt returns or raises")


def http_get_json(url: str, headers: dict | None = None, *, timeout: int = 60) -> Any:
    raw = _http_request(url, headers, timeout)
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise FetchError(f"GET {url} failed: {exc}") from exc


def http_get_text(url: str, headers: dict | None = None, *, timeout: int = 120) -> str:
    """Like ``http_get_json`` but returns the decoded body as text (HTML pages)."""
    raw = _http_request(url, headers, timeout)
    try:
        return raw.decode("utf-8")
    except ValueError as exc:
        raise FetchError(f"GET {url} failed: {exc}") from exc


def http_post_json(url: str, body: Any, headers: dict | None = None, *, timeout: int = 60) -> Any:
    """POST ``body`` as JSON and return the decoded JSON response (RPC-style APIs)."""
    raw = _http_request(
        url,
        {"Content-Type": "application/json", **(headers or {})},
        timeout,
        data=json.dumps(body).encode("utf-8"),
    )
    try:
        return json.loads(raw.decode("utf-8"))
    except ValueError as exc:
        raise FetchError(f"POST {url} failed: {exc}") from exc


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def merge_price_file(existing: dict, fresh: dict) -> dict:
    """Overlay ``fresh`` onto ``existing`` without ever dropping a key.

    Every key present in ``existing`` survives unless ``fresh`` also sets
    it, in which case ``fresh``'s value wins. This protects hand-maintained,
    fetcher-less keys (e.g. ``primary_ip``) while still letting
    fetcher-owned blocks (``load_balancer``, ``block_storage``, ``egress``,
    ``object_storage``, ``control_plane_cost``) be replaced on every run.
    """
    return {**existing, **fresh}


def load_existing(name: str, prices_dir: Path) -> dict:
    path = prices_dir / f"{name}.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text())


def write_price_file(name: str, fresh: dict, prices_dir: Path) -> Path:
    path = prices_dir / f"{name}.json"
    merged = merge_price_file(load_existing(name, prices_dir), fresh)
    path.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
    return path


@dataclass
class Context:
    """Everything a fetcher needs, injected so tests can run without network."""

    prices_dir: Path
    fx: Any = None
    http_get_json: Callable[..., Any] = field(default=http_get_json)
    http_get_text: Callable[..., str] = field(default=http_get_text)
    http_post_json: Callable[..., Any] = field(default=http_post_json)

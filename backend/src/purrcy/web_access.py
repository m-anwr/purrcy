"""Anonymous web search and public-page fetch: URL policy, tier ladder, cache, budgets.

This module is the fixed core behind the ``web_search`` and ``web_fetch`` tools.
``SearchProvider`` and ``Renderer`` are the only swap points; SSRF policy, the
Tier 1 → 2 → 3 escalation ladder, caching, and per-Turn budgets live here and are
shared by every backend.
"""

from __future__ import annotations

import asyncio
import contextlib
import html as html_lib
import importlib.util
import ipaddress
import json
import re
import secrets
import socket
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from html.parser import HTMLParser
from typing import Any, Protocol, cast, runtime_checkable
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from purrcy.browser_policy import (
    BrowserConfig,
    is_cloud_metadata_host,
    normalize_origin,
)
from purrcy.config import WebConfig
from purrcy.db import Database

MAX_BODY_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5
CONNECT_TIMEOUT_SECONDS = 5.0
FETCH_TIMEOUT_SECONDS = 20.0
TIER3_TIMEOUT_SECONDS = 20.0
TIER3_TOTAL_SECONDS = 30.0
TIER3_HEARTBEAT_SECONDS = 8.0

ALLOWED_CONTENT_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "application/json",
)

SEARCH_TIMEOUT_SECONDS = 20.0
SEARCH_MAX_RESULTS_CAP = 8
SEARCH_ATTEMPTS_PER_TURN = 6
FETCH_ATTEMPTS_PER_URL_PER_TURN = 2
BLOCKED_PER_DOMAIN_PER_TURN = 3

FETCH_SUCCESS_TTL = timedelta(hours=1)
FETCH_BLOCKED_TTL = timedelta(minutes=15)
DOMAIN_TIER3_SUCCESS_STREAK = 2
DOMAIN_TIER3_PREFERRED_TTL = timedelta(days=7)
DOMAIN_TIER3_NEGATIVE_TTL = timedelta(minutes=15)
CACHE_MAX_TEXT_BYTES = 100 * 1024 * 1024

SEARCH_BREAKER_THRESHOLD = 3
SEARCH_BREAKER_WINDOW = timedelta(seconds=60)
SEARCH_BREAKER_OPEN = timedelta(minutes=5)

_TRACKING_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "ref_src",
        "ref_url",
    }
)


class WebStatus(StrEnum):
    OK = "ok"
    BLOCKED = "blocked"
    NOT_FOUND = "not_found"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    UNSUPPORTED = "unsupported"
    TOO_LARGE = "too_large"
    POLICY_DENIED = "policy_denied"
    BUSY = "busy"
    SEARCH_UNAVAILABLE = "search_unavailable"


_RETRYABLE_STATUSES = frozenset({WebStatus.TIMEOUT, WebStatus.BUSY})


@dataclass(frozen=True, slots=True)
class SearchHit:
    title: str
    url: str
    snippet: str


@dataclass(frozen=True, slots=True)
class SearchResult:
    status: WebStatus
    provider: str
    hits: tuple[SearchHit, ...] = ()
    hint: str | None = None

    @property
    def retryable(self) -> bool:
        return False


@dataclass(frozen=True, slots=True)
class FetchedPage:
    url: str
    final_url: str
    status: WebStatus
    tier: int
    title: str | None = None
    text: str = ""
    hint: str | None = None
    needs_handoff: bool = False
    cached: bool = False

    @property
    def retryable(self) -> bool:
        return self.status in _RETRYABLE_STATUSES

    def to_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": self.status.value,
            "url": self.url,
            "final_url": self.final_url,
            "tier": self.tier,
            "cached": self.cached,
            "retryable": self.retryable,
        }
        if self.title:
            payload["title"] = self.title
        if self.hint:
            payload["hint"] = self.hint
        if self.needs_handoff:
            payload["needs_handoff"] = True
        return payload


# ---------------------------------------------------------------------------
# Untrusted content delimiters
# ---------------------------------------------------------------------------

_UNTRUSTED_CLOSE_RE = re.compile(r"(?i)</\s*untrusted_web_content[^>]*>")
_UNTRUSTED_OPEN_RE = re.compile(r"(?i)<\s*untrusted_web_content\b")
_WEB_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")


def neutralize_untrusted_markers(text: str) -> str:
    """Escape delimiter-like tags inside untrusted text so a page cannot close the wrapper."""
    cleaned = _UNTRUSTED_CLOSE_RE.sub("&lt;/untrusted_web_content&gt;", text)
    return _UNTRUSTED_OPEN_RE.sub("&lt;untrusted_web_content", cleaned)


def sanitize_page_text(text: str) -> str:
    """Strip HTML comments, control characters, and zero-width characters from fetched text."""
    cleaned = _WEB_COMMENT_RE.sub("", text)
    cleaned = _CONTROL_CHARS_RE.sub("", cleaned)
    cleaned = _ZERO_WIDTH_RE.sub("", cleaned)
    return cleaned.strip()


def wrap_untrusted_content(
    text: str,
    *,
    origin: str,
    kind: str,
    nonce: str | None = None,
) -> str:
    """Wrap untrusted web text in a nonce-labeled delimiter the page cannot forge."""
    token = nonce or secrets.token_hex(8)
    safe_origin = origin.replace('"', "").replace("<", "").replace(">", "").strip() or "unknown"
    safe_kind = kind.replace('"', "").strip() or "web"
    body = neutralize_untrusted_markers(text)
    return (
        f'<untrusted_web_content id="{token}" origin="{safe_origin}" kind="{safe_kind}">\n'
        f"{body}\n"
        f"</untrusted_web_content>"
    )


# ---------------------------------------------------------------------------
# URL canonicalization and SSRF policy
# ---------------------------------------------------------------------------


def canonicalize_url(raw_url: str) -> str:
    """Normalize an http(s) URL for caching/provenance: lowercase host, no fragment/tracking."""
    cleaned = raw_url.strip()
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return cleaned
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return cleaned
    host = parts.hostname.lower().rstrip(".")
    host_display = f"[{host}]" if ":" in host else host
    try:
        port = parts.port
    except ValueError:
        port = None
    default_port = 80 if scheme == "http" else 443
    netloc = host_display if port in (None, default_port) else f"{host_display}:{port}"
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    query_pairs.sort()
    query = urlencode(query_pairs, doseq=True)
    path = parts.path or "/"
    return urlunsplit((scheme, netloc, path, query, ""))


def extract_urls_from_text(text: str) -> list[str]:
    """Extract http(s) URLs from plain text (e.g. the user's own message)."""
    found = re.findall(r"https?://[^\s<>\"'`]+", text, flags=re.IGNORECASE)
    cleaned: list[str] = []
    for raw in found:
        candidate = raw.rstrip(").,;:!?]}")
        if candidate and candidate not in cleaned:
            cleaned.append(candidate)
    return cleaned


_ORIGIN_BLOCK_REASONS: dict[str, str] = {
    "bad_scheme": "Only http(s) URLs can be fetched.",
    "userinfo": "URLs containing credentials (userinfo) are not allowed.",
    "no_host": "URL is missing a hostname.",
    "bad_port": "URL has an invalid port.",
    "metadata": "Cloud metadata and link-local hosts are unconditionally blocked.",
    "blocked_origin": "Origin is blocked by [browser].blocked_origins.",
    "nonstandard_port": "Non-standard ports require the origin in [browser].allowed_origins.",
}


@dataclass(frozen=True, slots=True)
class WebUrlDecision:
    allowed: bool
    reason: str = ""
    url: str | None = None
    origin: str | None = None
    host: str | None = None
    port: int | None = None
    origin_allowlisted: bool = False


def evaluate_web_url(raw_url: str, config: BrowserConfig) -> WebUrlDecision:
    """Apply scheme, userinfo, port, origin, and metadata checks before DNS resolution."""
    cleaned = raw_url.strip()
    if not cleaned:
        return WebUrlDecision(False, "Empty URL is not allowed.")
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return WebUrlDecision(False, "Malformed URL.")
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return WebUrlDecision(False, _ORIGIN_BLOCK_REASONS["bad_scheme"])
    if parts.username is not None or parts.password is not None:
        return WebUrlDecision(False, _ORIGIN_BLOCK_REASONS["userinfo"])
    if not parts.hostname:
        return WebUrlDecision(False, _ORIGIN_BLOCK_REASONS["no_host"])
    host = parts.hostname.lower().rstrip(".")
    try:
        port = parts.port
    except ValueError:
        return WebUrlDecision(False, _ORIGIN_BLOCK_REASONS["bad_port"])
    origin = normalize_origin(cleaned)
    if not origin:
        return WebUrlDecision(False, _ORIGIN_BLOCK_REASONS["bad_port"])
    if is_cloud_metadata_host(host):
        return WebUrlDecision(False, _ORIGIN_BLOCK_REASONS["metadata"], origin=origin, host=host)
    blocked_set = {norm for item in config.blocked_origins if (norm := normalize_origin(item))}
    if origin in blocked_set:
        return WebUrlDecision(
            False, _ORIGIN_BLOCK_REASONS["blocked_origin"], origin=origin, host=host
        )
    allowed_set = {norm for item in config.allowed_origins if (norm := normalize_origin(item))}
    allowlisted = origin in allowed_set
    default_port = 80 if scheme == "http" else 443
    if port is not None and port != default_port and not allowlisted:
        return WebUrlDecision(
            False,
            _ORIGIN_BLOCK_REASONS["nonstandard_port"],
            origin=origin,
            host=host,
            port=port,
        )
    cleaned_url = urlunsplit((scheme, parts.netloc, parts.path or "/", parts.query, ""))
    return WebUrlDecision(
        True,
        url=cleaned_url,
        origin=origin,
        host=host,
        port=port or default_port,
        origin_allowlisted=allowlisted,
    )


def is_public_host(host: str) -> bool:
    """Return True when an IP literal or hostname is public (not private/loopback/reserved)."""
    stripped = host.strip("[]")
    try:
        ip = ipaddress.ip_address(stripped)
    except ValueError:
        return host.lower().rstrip(".") != "localhost" and not host.lower().endswith(".localhost")
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_reserved
        or ip.is_multicast
    )


async def default_resolve_host(host: str, port: int) -> list[str]:
    """Resolve all A/AAAA addresses for host via the OS resolver."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for _family, _type, _proto, _canonname, sockaddr in infos:
        raw_ip = str(sockaddr[0])
        if raw_ip not in addresses:
            addresses.append(raw_ip)
    return addresses


Resolver = Callable[[str, int], Awaitable[list[str]]]


@dataclass(frozen=True, slots=True)
class DestinationCheck:
    ok: bool
    resolved_ip: str | None = None
    reason: str = ""


async def check_destination(
    decision: WebUrlDecision,
    resolver: Resolver,
) -> DestinationCheck:
    """Resolve host and reject non-public addresses unless the origin is explicitly allowlisted."""
    if not decision.allowed or decision.host is None or decision.port is None:
        return DestinationCheck(False, reason=decision.reason or "URL is not allowed.")
    try:
        addresses = await resolver(decision.host, decision.port)
    except (OSError, socket.gaierror) as exc:
        return DestinationCheck(False, reason=f"Could not resolve host: {exc}")
    if not addresses:
        return DestinationCheck(False, reason=f"Host '{decision.host}' did not resolve.")
    for ip_str in addresses:
        if not decision.origin_allowlisted and not is_public_ip_str(ip_str):
            return DestinationCheck(
                False,
                reason=(
                    f"Host '{decision.host}' resolves to non-public address '{ip_str}' "
                    "and is blocked."
                ),
            )
    return DestinationCheck(True, resolved_ip=addresses[0])


def is_public_ip_str(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str.strip("[]"))
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_reserved
        or ip.is_multicast
    )


# ---------------------------------------------------------------------------
# Tier 1: HTTP transport (curl_cffi with httpx fallback)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RawHttpResponse:
    status_code: int
    headers: dict[str, str]
    body: bytes = b""
    too_large: bool = False

    @property
    def content_type(self) -> str:
        raw = self.headers.get("content-type", "")
        return raw.split(";", 1)[0].strip().lower()


@runtime_checkable
class HttpTransport(Protocol):
    async def get(
        self,
        url: str,
        *,
        resolved_ip: str,
        timeout: float,
    ) -> RawHttpResponse: ...


class CurlCffiTransport:
    """Async curl_cffi transport with browser TLS impersonation, env proxies disabled, IP pinned."""

    async def get(self, url: str, *, resolved_ip: str, timeout: float) -> RawHttpResponse:
        from curl_cffi import CurlOpt
        from curl_cffi.requests import AsyncSession

        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        host = parts.hostname or ""
        port = parts.port or (443 if scheme == "https" else 80)
        resolve_entry = f"{host}:{port}:{resolved_ip}"
        connect_timeout = min(CONNECT_TIMEOUT_SECONDS, max(1.0, timeout))
        curl_options: dict[Any, Any] = {
            CurlOpt.RESOLVE: [resolve_entry],
            CurlOpt.CONNECTTIMEOUT: int(connect_timeout),
        }
        session_cls: Any = AsyncSession
        session: Any = session_cls(
            trust_env=False,
            allow_redirects=False,
            timeout=timeout,
            curl_options=curl_options,
            impersonate="chrome",
        )
        try:
            response: Any = await session.get(url, stream=True)
            raw_headers = cast(Mapping[Any, Any], response.headers)
            headers = {str(k).lower(): str(v) for k, v in raw_headers.items()}
            status = int(response.status_code)
            if status in (301, 302, 303, 307, 308):
                return RawHttpResponse(status_code=status, headers=headers)
            chunks: list[bytes] = []
            total = 0
            too_large = False
            stream: AsyncIterator[bytes] = cast(AsyncIterator[bytes], response.aiter_content())
            async for chunk in stream:
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_BODY_BYTES:
                    too_large = True
                    break
                chunks.append(bytes(chunk))
            return RawHttpResponse(
                status_code=status,
                headers=headers,
                body=b"".join(chunks),
                too_large=too_large,
            )
        finally:
            with contextlib.suppress(Exception):
                await session.close()


class HttpxTransport:
    """Fallback transport used only when curl_cffi cannot be imported."""

    async def get(self, url: str, *, resolved_ip: str, timeout: float) -> RawHttpResponse:
        del resolved_ip  # httpx cannot pin an IP while keeping TLS SNI; policy pre-check still ran
        import httpx

        request_timeout = httpx.Timeout(timeout, connect=min(CONNECT_TIMEOUT_SECONDS, timeout))
        async with httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=request_timeout,
        ) as client, client.stream("GET", url) as response:
            headers = {k.lower(): v for k, v in response.headers.items()}
            status = int(response.status_code)
            if status in (301, 302, 303, 307, 308):
                return RawHttpResponse(status_code=status, headers=headers)
            chunks: list[bytes] = []
            total = 0
            too_large = False
            async for chunk in response.aiter_bytes():
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_BODY_BYTES:
                    too_large = True
                    break
                chunks.append(chunk)
            return RawHttpResponse(
                status_code=status,
                headers=headers,
                body=b"".join(chunks),
                too_large=too_large,
            )


def build_default_transport() -> HttpTransport:
    """Return curl_cffi transport, degrading to httpx if the native wheel cannot load."""
    try:
        if importlib.util.find_spec("curl_cffi") is None:
            return HttpxTransport()
    except Exception:
        return HttpxTransport()
    return CurlCffiTransport()


# ---------------------------------------------------------------------------
# Tier 2: extraction and signal detection
# ---------------------------------------------------------------------------

Extractor = Callable[[str], tuple[str, str | None]]

_TITLE_RE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")
_SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style|noscript)\b[^>]*>.*?</\1>")
_TAG_RE = re.compile(r"(?s)<[^>]+>")
_SPA_MOUNT_RE = re.compile(
    r"""(?is)<(?:div|main)[^>]+id=["'](root|app|__next|__nuxt)["'][^>]*>\s*</"""
)
_NOSCRIPT_RE = re.compile(r"(?is)<noscript[^>]*>(.*?)</noscript>")
_SCRIPT_BLOCK_RE = re.compile(r"(?is)<script[^>]*>(.*?)</script>")
_ENABLE_JS_MARKERS = ("enable javascript", "javascript is required", "turn on javascript")
_CHALLENGE_STATUSES = frozenset({403, 429, 503})
_CHALLENGE_HEADERS = ("cf-mitigated", "x-datadome", "x-px-block", "akamai-grn")
_CHALLENGE_MARKERS = (
    "just a moment",
    "cf-chl",
    "challenge-platform",
    "attention required",
    "datadome",
    "px-captcha",
    "please enable cookies",
    "checking your browser",
    "access denied",
    "verify you are human",
)
_CAPTCHA_MARKERS = (
    "g-recaptcha",
    "h-captcha",
    "hcaptcha.com",
    "recaptcha/api.js",
    "challenges.cloudflare.com/turnstile",
    "cf-turnstile",
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag in ("script", "style", "noscript", "template"):
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "template") and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data.strip():
            self._chunks.append(data.strip())

    def text(self) -> str:
        return re.sub(r"\s+", " ", " ".join(self._chunks)).strip()


def _title_from_html(raw_html: str) -> str | None:
    match = _TITLE_RE.search(raw_html)
    if not match:
        return None
    title = html_lib.unescape(re.sub(r"\s+", " ", match.group(1))).strip()
    return title or None


def strip_html_text(raw_html: str) -> str:
    parser = _TextExtractor()
    with contextlib.suppress(Exception):
        parser.feed(raw_html)
    return parser.text()


def default_extract(raw_html: str) -> tuple[str, str | None]:
    """Extract readable Markdown/text and title using trafilatura, with a stdlib fallback."""
    title = _title_from_html(raw_html)
    try:
        import trafilatura
    except Exception:
        return strip_html_text(raw_html), title
    markdown: str | None = None
    try:
        markdown = trafilatura.extract(
            raw_html,
            output_format="markdown",
            include_links=False,
            include_images=False,
            include_comments=False,
            include_tables=True,
        )
        metadata: Any = trafilatura.extract_metadata(raw_html)
        if metadata and getattr(metadata, "title", None):
            title = str(metadata.title).strip() or title
    except Exception:
        markdown = None
    return (markdown or "").strip(), title


def is_challenge_response(status_code: int, headers: Mapping[str, str], body_text: str) -> bool:
    """Return True when an HTTP response looks like a WAF/anti-bot challenge worth Tier 3."""
    if status_code not in _CHALLENGE_STATUSES:
        return False
    lowered_headers = {k.lower(): v.lower() for k, v in headers.items()}
    if any(header in lowered_headers for header in _CHALLENGE_HEADERS):
        return True
    if lowered_headers.get("server", "").startswith("cloudflare"):
        body_lower = body_text.lower()
        if any(marker in body_lower for marker in _CHALLENGE_MARKERS):
            return True
    body_lower = body_text.lower()
    return any(marker in body_lower for marker in _CHALLENGE_MARKERS)


def has_captcha_widget(raw_html: str) -> bool:
    lowered = raw_html.lower()
    return any(marker in lowered for marker in _CAPTCHA_MARKERS)


_CHALLENGE_TITLE_MARKERS = (
    "just a moment",
    "attention required",
    "checking your browser",
)
_INTERSTITIAL_MARKERS = (
    "cf-browser-verification",
    "cf-challenge",
    'id="challenge-form"',
    'id="challenge-running"',
    'id="challenge-stage"',
    "challenge-platform",
    "enable javascript and cookies to continue",
)


def is_challenge_interstitial(raw_html: str) -> bool:
    """Detect a WAF/anti-bot interstitial (Cloudflare 'Just a moment…') served as a page."""
    title_match = _TITLE_RE.search(raw_html)
    if title_match:
        title = html_lib.unescape(title_match.group(1)).strip().lower()
        if any(marker in title for marker in _CHALLENGE_TITLE_MARKERS):
            return True
    lowered = raw_html.lower()
    return any(marker in lowered for marker in _INTERSTITIAL_MARKERS)


def has_spa_signal(raw_html: str) -> bool:
    """Detect likely client-rendered shells: empty mount node, noscript JS notice, script-heavy."""
    if _SPA_MOUNT_RE.search(raw_html):
        return True
    noscript_match = _NOSCRIPT_RE.search(raw_html)
    if noscript_match:
        noscript_lower = noscript_match.group(1).lower()
        if any(marker in noscript_lower for marker in _ENABLE_JS_MARKERS):
            return True
    visible = strip_html_text(_SCRIPT_STYLE_RE.sub(" ", raw_html))
    script_bytes = sum(len(block) for block in _SCRIPT_BLOCK_RE.findall(raw_html))
    return len(visible) > 0 and script_bytes > 20 * max(len(visible), 1) and len(raw_html) >= 4096


def should_escalate_to_tier3(
    *,
    status_code: int,
    headers: Mapping[str, str],
    raw_html: str,
    extracted_text: str,
    content_type: str,
) -> bool:
    """Apply the exact Tier 1/2 → Tier 3 escalation rules."""
    if content_type not in ("text/html", "application/xhtml+xml"):
        return False
    if is_challenge_response(status_code, headers, raw_html):
        return True
    if is_challenge_interstitial(raw_html):
        return True
    if status_code < 200 or status_code >= 300:
        return False
    if has_captcha_widget(raw_html):
        return False
    if len(extracted_text) < 300 and len(raw_html) >= 4096 and has_spa_signal(raw_html):
        return True
    return len(extracted_text) < 100


# ---------------------------------------------------------------------------
# Search providers
# ---------------------------------------------------------------------------


class SearchProviderError(RuntimeError):
    """Provider-level search failure (network, rate limit, malformed response)."""


@runtime_checkable
class SearchProvider(Protocol):
    name: str

    async def search(self, query: str, max_results: int) -> SearchResult: ...


class DdgsSearchProvider:
    """Free metasearch via the synchronous ``ddgs`` library, run in a worker thread."""

    name = "ddgs"

    async def search(self, query: str, max_results: int) -> SearchResult:
        def _run() -> list[dict[str, str]]:
            import importlib

            from ddgs.exceptions import DDGSException

            ddgs_mod: Any = importlib.import_module("ddgs")
            try:
                raw: Any = ddgs_mod.DDGS(timeout=int(SEARCH_TIMEOUT_SECONDS)).text(
                    query, max_results=max_results
                )
            except DDGSException as exc:
                raise SearchProviderError(str(exc) or type(exc).__name__) from exc
            except Exception as exc:
                raise SearchProviderError(f"{type(exc).__name__}: {exc}") from exc
            return cast(list[dict[str, str]], list(raw or []))

        try:
            raw_results = await asyncio.to_thread(_run)
        except SearchProviderError as exc:
            return SearchResult(
                status=WebStatus.SEARCH_UNAVAILABLE,
                provider=self.name,
                hint=f"Web search failed: {exc}",
            )
        hits: list[SearchHit] = []
        for item in raw_results:
            url = str(item.get("href") or item.get("url") or "").strip()
            if not url:
                continue
            hits.append(
                SearchHit(
                    title=str(item.get("title") or "").strip(),
                    url=url,
                    snippet=str(item.get("body") or item.get("snippet") or "").strip(),
                )
            )
        if not hits:
            return SearchResult(
                status=WebStatus.SEARCH_UNAVAILABLE,
                provider=self.name,
                hint="Web search returned no results (possibly rate limited).",
            )
        return SearchResult(
            status=WebStatus.OK,
            provider=self.name,
            hits=tuple(hits[:max_results]),
        )


class SearxngSearchProvider:
    """SearXNG JSON API provider for a user-run local/remote instance."""

    name = "searxng"

    def __init__(self, base_url: str) -> None:
        self._base_url = base_url.strip().rstrip("/")

    async def search(self, query: str, max_results: int) -> SearchResult:
        if not self._base_url.startswith(("http://", "https://")):
            return SearchResult(
                status=WebStatus.SEARCH_UNAVAILABLE,
                provider=self.name,
                hint="SearXNG URL must start with http:// or https://.",
            )
        try:
            import httpx

            async with httpx.AsyncClient(
                trust_env=False, timeout=min(SEARCH_TIMEOUT_SECONDS, 15.0)
            ) as client:
                response = await client.get(
                    f"{self._base_url}/search",
                    params={"q": query, "format": "json"},
                )
        except Exception as exc:
            return SearchResult(
                status=WebStatus.SEARCH_UNAVAILABLE,
                provider=self.name,
                hint=f"SearXNG is unreachable: {type(exc).__name__}: {exc}",
            )
        if response.status_code == 403:
            return SearchResult(
                status=WebStatus.SEARCH_UNAVAILABLE,
                provider=self.name,
                hint=(
                    "SearXNG refused the JSON API (HTTP 403). Enable "
                    "`formats: [html, json]` in its settings.yml."
                ),
            )
        if response.status_code != 200:
            return SearchResult(
                status=WebStatus.SEARCH_UNAVAILABLE,
                provider=self.name,
                hint=f"SearXNG returned HTTP {response.status_code}.",
            )
        try:
            payload = cast(dict[str, Any], response.json())
            raw_results_raw: Any = payload.get("results", [])
        except Exception:
            return SearchResult(
                status=WebStatus.SEARCH_UNAVAILABLE,
                provider=self.name,
                hint=(
                    "SearXNG returned a non-JSON response. Enable "
                    "`formats: [html, json]` in its settings.yml."
                ),
            )
        hits: list[SearchHit] = []
        if isinstance(raw_results_raw, list):
            raw_results = cast(list[Any], raw_results_raw)
            for raw_item in raw_results:
                if not isinstance(raw_item, dict):
                    continue
                item = cast(dict[str, Any], raw_item)
                url_value: Any = item.get("url")
                title_value: Any = item.get("title")
                content_value: Any = item.get("content")
                url = str(url_value or "").strip()
                if not url:
                    continue
                hits.append(
                    SearchHit(
                        title=str(title_value or "").strip(),
                        url=url,
                        snippet=str(content_value or "").strip(),
                    )
                )
        if not hits:
            return SearchResult(
                status=WebStatus.SEARCH_UNAVAILABLE,
                provider=self.name,
                hint="SearXNG returned no results.",
            )
        return SearchResult(
            status=WebStatus.OK,
            provider=self.name,
            hits=tuple(hits[:max_results]),
        )


class _CircuitBreaker:
    """Simple per-provider breaker: 3 failures in 60s opens for 5 minutes."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._failures: list[float] = []
        self._open_until: float = 0.0
        self.last_error: str | None = None

    @property
    def is_open(self) -> bool:
        return self._clock() < self._open_until

    def record_success(self) -> None:
        self._failures.clear()
        self._open_until = 0.0
        self.last_error = None

    def record_failure(self, error: str) -> None:
        now = self._clock()
        self.last_error = error
        window = SEARCH_BREAKER_WINDOW.total_seconds()
        self._failures = [t for t in self._failures if now - t < window]
        self._failures.append(now)
        if len(self._failures) >= SEARCH_BREAKER_THRESHOLD:
            self._open_until = now + SEARCH_BREAKER_OPEN.total_seconds()


class CircuitBreakingSearchProvider:
    """Wraps a provider with a breaker so repeated blocks do not become a retry storm."""

    def __init__(self, inner: SearchProvider, breaker: _CircuitBreaker) -> None:
        self._inner = inner
        self._breaker = breaker
        self.name = inner.name

    async def search(self, query: str, max_results: int) -> SearchResult:
        if self._breaker.is_open:
            return SearchResult(
                status=WebStatus.SEARCH_UNAVAILABLE,
                provider=self._inner.name,
                hint=(
                    "Web search is temporarily unavailable after repeated failures. "
                    "Tell the user search is unavailable rather than retrying."
                ),
            )
        result = await self._inner.search(query, max_results)
        if result.status == WebStatus.OK:
            self._breaker.record_success()
        else:
            self._breaker.record_failure(result.hint or "search failed")
        return result


# ---------------------------------------------------------------------------
# Tier 3: renderer seam
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RenderedPage:
    status_code: int
    final_url: str
    html: str


@runtime_checkable
class Renderer(Protocol):
    async def render(self, url: str, *, resolved_ip: str, timeout: float) -> RenderedPage: ...


StageCallback = Callable[[str], Awaitable[None]]


_EVAL_SCRIPT = (
    "() => ({html: document.documentElement.outerHTML, "
    "url: location.href, title: document.title})"
)
_EVAL_RESULT_RE = re.compile(r"### Result\s*\n(.*?)(?:\n### |\Z)", re.DOTALL)


def parse_evaluate_result(text: str) -> tuple[str, str | None, str | None]:
    """Parse the Playwright MCP browser_evaluate result block into (html, final_url, title)."""
    match = _EVAL_RESULT_RE.search(text)
    payload = match.group(1).strip() if match else ""
    if not payload:
        return "", None, None
    try:
        data = json.loads(payload)
    except ValueError:
        return "", None, None
    if not isinstance(data, dict):
        return "", None, None
    data_dict = cast(dict[str, Any], data)
    html = str(data_dict.get("html") or "")
    final_url = str(data_dict.get("url") or "").strip() or None
    title = str(data_dict.get("title") or "").strip() or None
    return html, final_url, title


class McpWebRenderer:
    """Tier 3 renderer backed by an isolated @playwright/mcp instance (Host Node drives it)."""

    def __init__(self, mcp_client: Any) -> None:
        self._mcp = mcp_client

    async def render(self, url: str, *, resolved_ip: str, timeout: float) -> RenderedPage:
        del resolved_ip, timeout  # Chromium resolves subresources; final URL is re-checked
        from purrcy.mcp_client import WEB_RENDERER_SERVER_NAME

        try:
            nav = await self._mcp.call_tool(
                WEB_RENDERER_SERVER_NAME, "browser_navigate", {"url": url}
            )
        except Exception as exc:
            raise RuntimeError(f"Tier 3 navigation failed: {exc}") from exc
        if nav.is_error:
            raise RuntimeError(f"Tier 3 navigation error: {str(nav.text)[:200]}")
        try:
            evaluated = await self._mcp.call_tool(
                WEB_RENDERER_SERVER_NAME, "browser_evaluate", {"function": _EVAL_SCRIPT}
            )
        except Exception as exc:
            raise RuntimeError(f"Tier 3 evaluation failed: {exc}") from exc
        if evaluated.is_error:
            raise RuntimeError(f"Tier 3 evaluation error: {str(evaluated.text)[:200]}")
        html, final_url, _title = parse_evaluate_result(str(evaluated.text))
        if not html:
            raise RuntimeError("Tier 3 renderer returned no HTML")
        return RenderedPage(status_code=200, final_url=final_url or url, html=html)


# ---------------------------------------------------------------------------
# WebAccess service
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class WebDiagnosticsInfo:
    enabled: bool
    search_provider: str
    search_status: str = "unknown"
    search_error: str | None = None
    searxng_configured: bool = False
    tier3_enabled: bool = True
    tier3_available: bool = False


class WebAccess:
    """Deep module behind the web_search and web_fetch tools."""

    def __init__(
        self,
        *,
        config: WebConfig,
        browser_config: BrowserConfig,
        db: Database | None = None,
        search_provider: SearchProvider | None = None,
        transport: HttpTransport | None = None,
        extractor: Extractor | None = None,
        resolver: Resolver | None = None,
        renderer: Renderer | None = None,
        now: Callable[[], datetime] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._config = config
        self._browser_config = browser_config
        self._db = db
        self._transport = transport or build_default_transport()
        self._extractor = extractor or default_extract
        self._resolver = resolver or default_resolve_host
        self._renderer = renderer
        self._now = now or (lambda: datetime.now(UTC))
        self._search_breaker = _CircuitBreaker(clock=clock)
        self._provider = self._build_provider(search_provider)

    def _build_provider(self, explicit: SearchProvider | None) -> SearchProvider:
        if explicit is not None:
            return CircuitBreakingSearchProvider(explicit, self._search_breaker)
        provider_name = self._config.search_provider
        searxng_url = self._config.searxng_url.strip()
        if provider_name == "searxng" or (provider_name == "auto" and searxng_url):
            if not searxng_url:
                return _UnavailableSearchProvider(
                    "searxng", "search_provider is 'searxng' but searxng_url is not set."
                )
            primary: SearchProvider = SearxngSearchProvider(searxng_url)
        else:
            primary = DdgsSearchProvider()
        inner: SearchProvider = primary
        if (
            isinstance(primary, SearxngSearchProvider)
            and self._config.search_fallback_to_ddgs
        ):
            inner = _FallbackSearchProvider(primary, DdgsSearchProvider())
        return CircuitBreakingSearchProvider(inner, self._search_breaker)

    # -- search -------------------------------------------------------------

    @property
    def provider_name(self) -> str:
        return self._provider.name

    async def search(
        self,
        query: str,
        max_results: int,
        *,
        context: Any = None,
    ) -> tuple[SearchResult, tuple[str, ...]]:
        """Run a search within the per-Turn search budget; return result + canonical source URLs."""
        cleaned_query = query.strip()
        if not cleaned_query:
            return (
                SearchResult(
                    status=WebStatus.SEARCH_UNAVAILABLE,
                    provider=self.provider_name,
                    hint="Search query is empty.",
                ),
                (),
            )
        if context is not None and hasattr(context, "web_search_count"):
            if context.web_search_count >= SEARCH_ATTEMPTS_PER_TURN:
                return (
                    SearchResult(
                        status=WebStatus.POLICY_DENIED,
                        provider=self.provider_name,
                        hint=(
                            f"Web search budget reached ({SEARCH_ATTEMPTS_PER_TURN} per Turn). "
                            "Answer with what you have or ask the user."
                        ),
                    ),
                    (),
                )
            context.web_search_count += 1
        capped = max(1, min(int(max_results), SEARCH_MAX_RESULTS_CAP))
        result = await self._provider.search(cleaned_query, capped)
        if result.status != WebStatus.OK:
            return result, ()
        canonical_sources: list[str] = []
        for hit in result.hits:
            decision = evaluate_web_url(hit.url, self._browser_config)
            if decision.allowed:
                canonical_sources.append(canonicalize_url(hit.url))
        return result, tuple(canonical_sources)

    # -- fetch --------------------------------------------------------------

    async def fetch(
        self,
        raw_url: str,
        *,
        context: Any = None,
        on_stage: StageCallback | None = None,
    ) -> FetchedPage:
        """Fetch one public URL through the fixed tier ladder and budgets."""
        decision = evaluate_web_url(raw_url, self._browser_config)
        if not decision.allowed or decision.url is None:
            return FetchedPage(
                url=raw_url,
                final_url=raw_url,
                status=WebStatus.POLICY_DENIED,
                tier=0,
                hint=decision.reason,
            )
        canonical = canonicalize_url(decision.url)
        if self._db is not None:
            cached = await self._cache_get(canonical)
            if cached is not None:
                return cached
        if context is not None and hasattr(context, "web_fetch_attempts"):
            attempts = context.web_fetch_attempts.get(canonical, 0)
            if attempts >= FETCH_ATTEMPTS_PER_URL_PER_TURN:
                return FetchedPage(
                    url=decision.url,
                    final_url=decision.url,
                    status=WebStatus.POLICY_DENIED,
                    tier=0,
                    hint=(
                        "Fetch budget reached for this URL in this Turn. Do not retry; "
                        "use another source or tell the user."
                    ),
                )
            domain = decision.host or ""
            if context.web_blocked_domains.get(domain, 0) >= BLOCKED_PER_DOMAIN_PER_TURN:
                self._count_attempt(context, canonical)
                return FetchedPage(
                    url=decision.url,
                    final_url=decision.url,
                    status=WebStatus.POLICY_DENIED,
                    tier=0,
                    hint=(
                        f"Blocked-domain budget reached for {domain} in this Turn. "
                        "Stop trying this site and try another source."
                    ),
                )
            context.web_fetch_attempts[canonical] = attempts + 1
        page = await self._fetch_inner(decision, canonical, on_stage=on_stage)
        if (
            context is not None
            and hasattr(context, "web_blocked_domains")
            and decision.host
            and page.status == WebStatus.BLOCKED
        ):
            context.web_blocked_domains[decision.host] = (
                context.web_blocked_domains.get(decision.host, 0) + 1
            )
        if self._db is not None and page.status in (WebStatus.OK, WebStatus.BLOCKED):
            await self._cache_put(canonical, page)
        return page

    @staticmethod
    def _count_attempt(context: Any, canonical: str) -> None:
        if hasattr(context, "web_fetch_attempts"):
            context.web_fetch_attempts[canonical] = (
                context.web_fetch_attempts.get(canonical, 0) + 1
            )

    async def _fetch_inner(
        self,
        decision: WebUrlDecision,
        canonical: str,
        *,
        on_stage: StageCallback | None = None,
    ) -> FetchedPage:
        assert decision.url is not None and decision.host is not None and decision.port is not None
        request_url = decision.url
        domain_pref = (
            await self._domain_preference(decision.host) if self._db is not None else (False, False)
        )
        preferred_tier3, tier3_negatively_cached = domain_pref
        tier3_usable = (
            self._config.tier3_enabled
            and self._renderer is not None
            and not tier3_negatively_cached
        )
        tier3_tried = False
        if preferred_tier3 and tier3_usable:
            tier3_tried = True
            page = await self._tier3(decision.url, canonical, on_stage=on_stage)
            if page is not None:
                return page
            # Tier 3 failed: fall through to the HTTP ladder.

        tier1 = await self._tier1_and_2(decision)
        if isinstance(tier1, FetchedPage):
            return tier1
        status_code, headers, raw_html, extracted_text, title, content_type, final_url = tier1
        needs_tier3 = should_escalate_to_tier3(
            status_code=status_code,
            headers=headers,
            raw_html=raw_html,
            extracted_text=extracted_text,
            content_type=content_type,
        )
        if needs_tier3 and tier3_usable and not tier3_tried:
            tier3 = await self._tier3(final_url, canonical, on_stage=on_stage)
            if tier3 is not None:
                return tier3
        challenge_page = is_challenge_response(
            status_code, headers, raw_html
        ) or is_challenge_interstitial(raw_html)
        if 200 <= status_code < 300 and extracted_text.strip() and not challenge_page:
            return FetchedPage(
                url=request_url,
                final_url=final_url,
                status=WebStatus.OK,
                tier=2,
                title=title,
                text=sanitize_page_text(extracted_text),
            )
        if not needs_tier3 and not challenge_page:
            return FetchedPage(
                url=request_url,
                final_url=final_url,
                status=self._status_for_http(status_code),
                tier=2,
                title=title,
                text=sanitize_page_text(extracted_text),
                hint=self._hint_for_http(status_code),
                needs_handoff=status_code in (401, 403),
            )
        return FetchedPage(
            url=request_url,
            final_url=final_url,
            status=WebStatus.BLOCKED,
            tier=3 if tier3_usable else 2,
            hint=(
                "Site requires a browser or manual verification we could not complete. "
                "Don't retry; try another source or offer Browser Handoff."
            ),
            needs_handoff=True,
        )

    # -- Tier 1 + 2 ---------------------------------------------------------

    async def _tier1_and_2(
        self,
        decision: WebUrlDecision,
    ) -> (
        tuple[int, dict[str, str], str, str, str | None, str, str]
        | FetchedPage
    ):
        assert decision.url is not None and decision.host is not None and decision.port is not None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + FETCH_TIMEOUT_SECONDS
        current_url = decision.url
        current_decision = decision
        redirects = 0
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return FetchedPage(
                    url=decision.url,
                    final_url=current_url,
                    status=WebStatus.TIMEOUT,
                    tier=1,
                    hint="Fetch timed out after 20 seconds.",
                )
            dest = await check_destination(current_decision, self._resolver)
            if not dest.ok or dest.resolved_ip is None:
                return FetchedPage(
                    url=decision.url,
                    final_url=current_url,
                    status=WebStatus.POLICY_DENIED,
                    tier=0,
                    hint=dest.reason or "Destination blocked by SSRF policy.",
                )
            try:
                response = await asyncio.wait_for(
                    self._transport.get(
                        current_url,
                        resolved_ip=dest.resolved_ip,
                        timeout=max(1.0, remaining),
                    ),
                    timeout=remaining,
                )
            except TimeoutError:
                return FetchedPage(
                    url=decision.url,
                    final_url=current_url,
                    status=WebStatus.TIMEOUT,
                    tier=1,
                    hint="Fetch timed out.",
                )
            except Exception as exc:
                return FetchedPage(
                    url=decision.url,
                    final_url=current_url,
                    status=WebStatus.UNREACHABLE,
                    tier=1,
                    hint=f"Network error: {type(exc).__name__}: {exc}",
                )
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                redirects += 1
                if not location:
                    return FetchedPage(
                        url=decision.url,
                        final_url=current_url,
                        status=WebStatus.UNREACHABLE,
                        tier=1,
                        hint="Redirect response was missing a Location header.",
                    )
                if redirects > MAX_REDIRECTS:
                    return FetchedPage(
                        url=decision.url,
                        final_url=current_url,
                        status=WebStatus.BLOCKED,
                        tier=1,
                        hint=f"Too many redirects (limit {MAX_REDIRECTS}).",
                    )
                next_url = urljoin(current_url, location)
                if current_url.startswith("https://") and next_url.startswith("http://"):
                    return FetchedPage(
                        url=decision.url,
                        final_url=current_url,
                        status=WebStatus.POLICY_DENIED,
                        tier=1,
                        hint="Redirect from https to http is refused.",
                    )
                next_decision = evaluate_web_url(next_url, self._browser_config)
                if not next_decision.allowed or next_decision.url is None:
                    return FetchedPage(
                        url=decision.url,
                        final_url=current_url,
                        status=WebStatus.POLICY_DENIED,
                        tier=1,
                        hint=f"Blocked redirect: {next_decision.reason}",
                    )
                current_url = next_decision.url
                current_decision = next_decision
                continue
            break

        if response.too_large:
            return FetchedPage(
                url=decision.url,
                final_url=current_url,
                status=WebStatus.TOO_LARGE,
                tier=1,
                hint="Response body exceeded 5 MB.",
            )
        content_type = response.content_type
        if content_type and content_type not in ALLOWED_CONTENT_TYPES:
            return FetchedPage(
                url=decision.url,
                final_url=current_url,
                status=WebStatus.UNSUPPORTED,
                tier=1,
                hint=f"Unsupported content type '{content_type}'.",
            )
        charset = _charset_from_content_type(response.headers.get("content-type", ""))
        try:
            body_text = response.body.decode(charset, errors="replace")
        except LookupError:
            body_text = response.body.decode("utf-8", errors="replace")

        if not body_text.strip():
            extracted_text, title = "", None
            final_content_type = content_type or "text/html"
        elif content_type in ("text/html", "application/xhtml+xml") or (
            not content_type and "<html" in body_text[:2048].lower()
        ):
            extracted_text, title = self._extractor(body_text)
            title = title or _title_from_html(body_text)
            final_content_type = content_type or "text/html"
        else:
            extracted_text = body_text
            try:
                if content_type == "application/json":
                    extracted_text = json.dumps(json.loads(body_text), indent=2, ensure_ascii=False)
            except ValueError:
                pass
            title = None
            final_content_type = content_type or "text/plain"

        return (
            response.status_code,
            response.headers,
            body_text,
            extracted_text,
            title,
            final_content_type,
            current_url,
        )

    # -- Tier 3 -------------------------------------------------------------

    async def _tier3(
        self,
        url: str,
        canonical: str,
        *,
        on_stage: StageCallback | None = None,
    ) -> FetchedPage | None:
        if not self._config.tier3_enabled or self._renderer is None:
            return None
        decision = evaluate_web_url(url, self._browser_config)
        if not decision.allowed or decision.host is None or decision.port is None:
            return None
        dest = await check_destination(decision, self._resolver)
        if not dest.ok or dest.resolved_ip is None:
            return None
        host = decision.host
        await self._report_stage(on_stage, f"Opening {host} in a browser…")
        heartbeat = (
            asyncio.create_task(self._tier3_heartbeat(on_stage, host))
            if on_stage is not None
            else None
        )
        try:
            rendered = await asyncio.wait_for(
                self._renderer.render(
                    url,
                    resolved_ip=dest.resolved_ip,
                    timeout=TIER3_TIMEOUT_SECONDS,
                ),
                timeout=TIER3_TOTAL_SECONDS,
            )
        except Exception:
            await self._record_tier3_outcome(host, success=False)
            return None
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await heartbeat

        # Re-validate the final URL after navigation (residual DNS-rebinding risk accepted).
        final_decision = evaluate_web_url(rendered.final_url, self._browser_config)
        if not final_decision.allowed or final_decision.url is None:
            await self._record_tier3_outcome(decision.host, success=False)
            return FetchedPage(
                url=url,
                final_url=rendered.final_url,
                status=WebStatus.POLICY_DENIED,
                tier=3,
                hint=f"Navigation ended at a blocked destination: {final_decision.reason}",
            )
        final_dest = await check_destination(final_decision, self._resolver)
        if not final_dest.ok:
            await self._record_tier3_outcome(decision.host, success=False)
            return FetchedPage(
                url=url,
                final_url=rendered.final_url,
                status=WebStatus.POLICY_DENIED,
                tier=3,
                hint="Navigation ended at a non-public destination.",
            )

        raw_html = rendered.html
        if (
            rendered.status_code >= 400
            or has_captcha_widget(raw_html)
            or is_challenge_interstitial(raw_html)
        ):
            await self._record_tier3_outcome(decision.host, success=False)
            return None
        extracted_text, title = self._extractor(raw_html)
        title = title or _title_from_html(raw_html)
        if len(extracted_text.strip()) < 100:
            visible = strip_html_text(raw_html)
            if len(visible) > len(extracted_text):
                extracted_text = visible
        text = sanitize_page_text(extracted_text)
        if not text:
            await self._record_tier3_outcome(decision.host, success=False)
            return None
        await self._record_tier3_outcome(decision.host, success=True)
        return FetchedPage(
            url=url,
            final_url=rendered.final_url,
            status=WebStatus.OK,
            tier=3,
            title=title,
            text=text,
        )

    @staticmethod
    async def _report_stage(on_stage: StageCallback | None, label: str) -> None:
        if on_stage is None:
            return
        with contextlib.suppress(Exception):
            await on_stage(label)

    async def _tier3_heartbeat(self, on_stage: StageCallback, host: str) -> None:
        try:
            while True:
                await asyncio.sleep(TIER3_HEARTBEAT_SECONDS)
                await self._report_stage(on_stage, f"Still loading {host}…")
        except asyncio.CancelledError:
            return

    # -- HTTP status mapping ------------------------------------------------

    @staticmethod
    def _status_for_http(status_code: int) -> WebStatus:
        if 200 <= status_code < 300:
            return WebStatus.OK
        if status_code in (401, 403, 429, 451):
            return WebStatus.BLOCKED
        if status_code in (404, 410):
            return WebStatus.NOT_FOUND
        return WebStatus.UNREACHABLE

    @staticmethod
    def _hint_for_http(status_code: int) -> str | None:
        if 200 <= status_code < 300:
            return None
        if status_code in (401, 403, 429, 451):
            return (
                "Site refused automated access. Don't retry; try another source, "
                "or offer Browser Handoff if the user needs that page."
            )
        if status_code in (404, 410):
            return "Page not found."
        return f"Site returned HTTP {status_code}."

    # -- cache --------------------------------------------------------------

    async def _cache_get(self, canonical: str) -> FetchedPage | None:
        if self._db is None:
            return None
        try:
            cursor = await self._db.connection.execute(
                "SELECT final_url, status, tier, title, text, hint, needs_handoff, expires_at "
                "FROM web_fetch_cache WHERE canonical_url = ?",
                (canonical,),
            )
            row = await cursor.fetchone()
            await cursor.close()
        except Exception:
            return None
        if row is None:
            return None
        if _parse_dt(str(row["expires_at"])) <= self._now():
            return None
        return FetchedPage(
            url=canonical,
            final_url=str(row["final_url"]),
            status=WebStatus(str(row["status"])),
            tier=int(row["tier"]),
            title=str(row["title"]) if row["title"] is not None else None,
            text=str(row["text"]),
            hint=str(row["hint"]) if row["hint"] is not None else None,
            needs_handoff=bool(row["needs_handoff"]),
            cached=True,
        )

    async def _cache_put(self, canonical: str, page: FetchedPage) -> None:
        if self._db is None:
            return
        now = self._now()
        ttl = FETCH_SUCCESS_TTL if page.status == WebStatus.OK else FETCH_BLOCKED_TTL
        try:
            await self._db.connection.execute(
                "INSERT INTO web_fetch_cache "
                "(canonical_url, final_url, status, tier, title, text, hint, needs_handoff, "
                "fetched_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(canonical_url) DO UPDATE SET final_url = excluded.final_url, "
                "status = excluded.status, tier = excluded.tier, title = excluded.title, "
                "text = excluded.text, hint = excluded.hint, "
                "needs_handoff = excluded.needs_handoff, fetched_at = excluded.fetched_at, "
                "expires_at = excluded.expires_at",
                (
                    canonical,
                    page.final_url,
                    page.status.value,
                    page.tier,
                    page.title,
                    page.text,
                    page.hint,
                    int(page.needs_handoff),
                    now.isoformat(),
                    (now + ttl).isoformat(),
                ),
            )
            await self._db.connection.execute(
                "DELETE FROM web_fetch_cache WHERE expires_at <= ?",
                (now.isoformat(),),
            )
            await self._prune_cache_size()
            await self._db.connection.commit()
        except Exception:
            return

    async def _prune_cache_size(self) -> None:
        assert self._db is not None
        cursor = await self._db.connection.execute(
            "SELECT COALESCE(SUM(LENGTH(CAST(text AS BLOB))), 0) AS total FROM web_fetch_cache"
        )
        row = await cursor.fetchone()
        await cursor.close()
        total = int(row["total"]) if row is not None else 0
        if total <= CACHE_MAX_TEXT_BYTES:
            return
        await self._db.connection.execute(
            "DELETE FROM web_fetch_cache WHERE canonical_url IN ("
            "SELECT canonical_url FROM web_fetch_cache ORDER BY fetched_at ASC LIMIT 50)"
        )

    # -- per-domain tier memory ---------------------------------------------

    async def _domain_preference(self, host: str) -> tuple[bool, bool]:
        """Return (prefer_tier3, tier3_negatively_cached)."""
        if self._db is None:
            return False, False
        domain = host.lower().rstrip(".")
        try:
            cursor = await self._db.connection.execute(
                "SELECT preferred_tier, tier3_blocked_until, updated_at FROM web_domain_tier "
                "WHERE domain = ?",
                (domain,),
            )
            row = await cursor.fetchone()
            await cursor.close()
        except Exception:
            return False, False
        if row is None:
            return False, False
        now = self._now()
        preferred = (
            int(row["preferred_tier"]) == 3
            and now - _parse_dt(str(row["updated_at"])) < DOMAIN_TIER3_PREFERRED_TTL
        )
        blocked_until_raw = row["tier3_blocked_until"]
        blocked = (
            blocked_until_raw is not None and _parse_dt(str(blocked_until_raw)) > now
        )
        return preferred, blocked

    async def _record_tier3_outcome(self, host: str, *, success: bool) -> None:
        if self._db is None:
            return
        domain = host.lower().rstrip(".")
        now = self._now()
        try:
            cursor = await self._db.connection.execute(
                "SELECT preferred_tier, consecutive_tier3_successes FROM web_domain_tier "
                "WHERE domain = ?",
                (domain,),
            )
            row = await cursor.fetchone()
            await cursor.close()
            preferred = int(row["preferred_tier"]) if row is not None else 0
            streak = int(row["consecutive_tier3_successes"]) if row is not None else 0
            blocked_until: str | None = None
            if success:
                streak += 1
                if streak >= DOMAIN_TIER3_SUCCESS_STREAK:
                    preferred = 3
                blocked_until = None
            else:
                streak = 0
                preferred = 0
                blocked_until = (now + DOMAIN_TIER3_NEGATIVE_TTL).isoformat()
            await self._db.connection.execute(
                "INSERT INTO web_domain_tier "
                "(domain, preferred_tier, consecutive_tier3_successes, tier3_blocked_until, "
                "updated_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(domain) DO UPDATE SET preferred_tier = excluded.preferred_tier, "
                "consecutive_tier3_successes = excluded.consecutive_tier3_successes, "
                "tier3_blocked_until = excluded.tier3_blocked_until, "
                "updated_at = excluded.updated_at",
                (domain, preferred, streak, blocked_until, now.isoformat()),
            )
            await self._db.connection.commit()
        except Exception:
            return

    # -- diagnostics --------------------------------------------------------

    def diagnostics(self) -> WebDiagnosticsInfo:
        return WebDiagnosticsInfo(
            enabled=self._config.enabled,
            search_provider=self._provider.name,
            search_status="open" if self._search_breaker.is_open else "ok",
            search_error=self._search_breaker.last_error,
            searxng_configured=bool(self._config.searxng_url.strip()),
            tier3_enabled=self._config.tier3_enabled,
            tier3_available=self._renderer is not None,
        )


class _UnavailableSearchProvider:
    """Configured provider that cannot run (e.g. searxng selected without a URL)."""

    def __init__(self, name: str, reason: str) -> None:
        self.name = name
        self._reason = reason

    async def search(self, query: str, max_results: int) -> SearchResult:
        del query, max_results
        return SearchResult(
            status=WebStatus.SEARCH_UNAVAILABLE,
            provider=self.name,
            hint=self._reason,
        )


class _FallbackSearchProvider:
    """Explicit opt-in fallback: try primary; on failure, try the secondary provider."""

    def __init__(self, primary: SearchProvider, secondary: SearchProvider) -> None:
        self._primary = primary
        self._secondary = secondary
        self.name = primary.name

    async def search(self, query: str, max_results: int) -> SearchResult:
        result = await self._primary.search(query, max_results)
        if result.status == WebStatus.OK:
            return result
        return await self._secondary.search(query, max_results)


def _charset_from_content_type(content_type: str) -> str:
    match = re.search(r"(?i)charset=([a-z0-9_\-]+)", content_type)
    return match.group(1) if match else "utf-8"


def _parse_dt(raw: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed


def seeded_web_sources_from_text(text: str, browser_config: BrowserConfig) -> tuple[str, ...]:
    """Canonical form of URLs the user pasted, used as web_fetch provenance."""
    sources: list[str] = []
    for raw in extract_urls_from_text(text):
        decision = evaluate_web_url(raw, browser_config)
        if decision.allowed and decision.url is not None:
            sources.append(canonicalize_url(decision.url))
    return tuple(sources)


def provider_for_config(config: WebConfig) -> str:
    """Human-readable provider label for diagnostics when no WebAccess is wired."""
    if config.search_provider == "searxng" or (
        config.search_provider == "auto" and config.searxng_url.strip()
    ):
        return "searxng"
    return "ddgs"


"""Browser automation origin/redirect policy, credential-path guardrails, and secret redaction."""

from __future__ import annotations

import ipaddress
import json
import os
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from purrcy.config import BrowserConfig
from purrcy.mcp_client import DEFAULT_REDACTED_URL_PARAMS
from purrcy.paths import HostPaths
from purrcy.traces import sanitize_text

NAVIGATION_BROWSER_TOOLS: frozenset[str] = frozenset(
    {
        "browser_navigate",
        "browser_navigate_back",
    }
)
STANDARD_UI_BROWSER_TOOLS: frozenset[str] = frozenset(
    {
        "browser_click",
        "browser_type",
        "browser_fill_form",
        "browser_select_option",
        "browser_hover",
        "browser_drag",
        "browser_drop",
        "browser_press_key",
    }
)
HIGH_RISK_BROWSER_TOOLS: frozenset[str] = frozenset(
    {
        "browser_evaluate",
        "browser_file_upload",
        "browser_handle_dialog",
        "browser_network_request",
    }
)
WEB_TAINT_RISK_BADGE = "Web-tainted"

_REDACTED_URL_PARAM_SET: frozenset[str] = frozenset(DEFAULT_REDACTED_URL_PARAMS)

_METADATA_HOSTNAMES: frozenset[str] = frozenset(
    {
        "metadata.google.internal",
        "metadata.goog",
        "metadata",
        "instance-data",
    }
)

_SENSITIVE_HOME_REL_PATHS: tuple[str, ...] = (
    ".ssh",
    ".gnupg",
    ".aws",
    ".config/gcloud",
    ".azure",
    ".kube",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".docker/config.json",
    ".git-credentials",
    "Library/Keychains",
)

_SENSITIVE_SYSTEM_PATHS: tuple[Path, ...] = (
    Path("/etc/shadow"),
    Path("/etc/gshadow"),
    Path("/etc/sudoers"),
)

_ARIA_REF_LINE_RE = re.compile(r"^\s*-\s+(.+?)\s+\[ref=([A-Za-z0-9_-]+)\]", re.MULTILINE)
_SENSITIVE_FIELD_RE = re.compile(
    r"(?i)\b(?:password|passwd|pwd|passcode|passphrase|secret|token|api[_ -]?key|"
    r"access[_ -]?key|auth|otp|2fa|mfa|pin|cvv|cvc|ssn|credit[_ -]?card)\b"
)
_HTTP_URL_RE = re.compile(r"https?://[^\s'\"<>)\]]+")
_SENSITIVE_HEADER_LINE_RE = re.compile(
    r"(?im)^(\s*(?:authorization|cookie|set-cookie|proxy-authorization|x-api-key)\s*:\s*).*$"
)
_SENSITIVE_JSON_HEADER_RE = re.compile(
    r'(?i)("(?:authorization|cookie|set-cookie|proxy-authorization|x-api-key)"\s*:\s*)"(?:\\.|[^"\\])*"'
)
_EXTRA_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED]",
    ),
    (
        re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),
        "[REDACTED]",
    ),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (
        re.compile(r"(?i)((?:set-)?cookie\s*[:=]\s*)[^\n\r;\"'}]+"),
        r"\1[REDACTED]",
    ),
)

_EVALUATE_PREVIEW_MAX_BYTES = 4096


@dataclass(frozen=True, slots=True)
class UrlPolicyDecision:
    """Outcome of evaluating a navigation or post-redirect browser URL."""

    status: Literal["allow", "require_approval", "hard_block"]
    origin: str | None
    host: str | None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class BrowserApprovalPreview:
    """Structured Approval Gate metadata for browser actions."""

    action_summary: str
    detail: str
    grant_scope_label: str | None = None
    risk_badge: str | None = None


def _empty_origin_set() -> set[str]:
    return set()


def _empty_count_map() -> dict[str, int]:
    return {}


@dataclass(slots=True)
class BrowserExecutionContext:
    """Per-Turn or per-Agent-Task browser origin, site-interaction grant, and web-taint state.

    Also carries per-Turn web-tool provenance and budgets: URLs the model may fetch without
    an Approval Gate (from the user's message or prior **Web Search** results in this Turn),
    fetch attempt counts per canonical URL, blocked counts per domain, and the search count.
    """

    approved_origins: set[str] = field(default_factory=_empty_origin_set)
    approved_interaction_origins: set[str] = field(default_factory=_empty_origin_set)
    local_turn_grants: set[str] = field(default_factory=_empty_origin_set)
    web_tainted: bool = False
    web_source_urls: set[str] = field(default_factory=_empty_origin_set)
    web_fetch_attempts: dict[str, int] = field(default_factory=_empty_count_map)
    web_blocked_domains: dict[str, int] = field(default_factory=_empty_count_map)
    web_search_count: int = 0

    def mark_web_tainted(self) -> None:
        self.web_tainted = True

    def mark_untrusted_content_tainted(self) -> None:
        """Mark the Turn or Routine as tainted by Untrusted External Content (ADR-0011/0019)."""
        self.web_tainted = True

    def register_web_sources(self, canonical_urls: Sequence[str]) -> None:
        for url in canonical_urls:
            cleaned = url.strip()
            if cleaned:
                self.web_source_urls.add(cleaned)

    def is_web_source(self, canonical_url: str) -> bool:
        return canonical_url in self.web_source_urls

    def grant_navigation_origin(self, raw_url_or_origin: str) -> str | None:
        norm = normalize_origin(raw_url_or_origin)
        if norm:
            self.approved_origins.add(norm)
            return norm
        return None

    def grant_site_interaction_origin(self, raw_url_or_origin: str) -> str | None:
        norm = normalize_origin(raw_url_or_origin)
        if norm:
            self.approved_interaction_origins.add(norm)
            return norm
        return None


def redact_url_query(raw_url: str) -> str:
    """Redact sensitive query parameters from a URL while preserving scheme, host, and path."""
    cleaned = raw_url.strip()
    if not cleaned:
        return cleaned
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return cleaned
    if not parts.query:
        return cleaned
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    redacted_pairs = [
        (k, "[REDACTED]" if k.lower() in _REDACTED_URL_PARAM_SET else v) for k, v in pairs
    ]
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(redacted_pairs), parts.fragment)
    )


def normalize_origin(raw_url: str) -> str:
    """Normalize an http(s) URL or origin string to lowercase scheme://host[:non-default-port]."""
    cleaned = raw_url.strip()
    if not cleaned:
        return ""
    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname.lower().rstrip(".")
    try:
        port = parts.port
    except ValueError:
        return ""
    is_ipv6 = ":" in host
    host_display = f"[{host}]" if is_ipv6 else host
    if port is None or (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        return f"{scheme}://{host_display}"
    return f"{scheme}://{host_display}:{port}"


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    stripped = host.strip("[]")
    try:
        ip = ipaddress.ip_address(stripped)
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    return ip


def is_cloud_metadata_host(host: str) -> bool:
    lowered = host.lower().rstrip(".")
    if lowered in _METADATA_HOSTNAMES:
        return True
    ip = _parse_ip(lowered)
    if ip is None:
        return False
    return ip.is_link_local


_is_cloud_metadata_host = is_cloud_metadata_host


def is_non_public_ip(host: str) -> bool:
    """Return True when host (an IP literal) is non-public per SSRF policy."""
    lowered = host.lower().rstrip(".")
    if lowered == "localhost" or lowered.endswith(".localhost"):
        return True
    ip = _parse_ip(lowered)
    if ip is None:
        return False
    return bool(
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_unspecified
        or ip.is_reserved
        or ip.is_multicast
    )


def _is_loopback_or_private_host(host: str) -> bool:
    lowered = host.lower().rstrip(".")
    if lowered == "localhost" or lowered.endswith(".localhost"):
        return True
    ip = _parse_ip(lowered)
    if ip is None:
        return False
    return bool(ip.is_loopback or ip.is_private or ip.is_unspecified or ip.is_reserved)


def evaluate_navigation_url(
    raw_url: str,
    config: BrowserConfig,
    *,
    approved_origins: Collection[str] | None = None,
    allow_about_blank: bool = False,
) -> UrlPolicyDecision:
    """Evaluate a browser URL against hard-block rules, config allow/block lists, and grants."""
    cleaned = raw_url.strip()
    if not cleaned:
        return UrlPolicyDecision(
            status="hard_block",
            origin=None,
            host=None,
            reason="Empty URL is not allowed.",
        )

    if cleaned.lower() == "about:blank":
        if allow_about_blank:
            return UrlPolicyDecision(status="allow", origin="about:blank", host=None)
        return UrlPolicyDecision(
            status="hard_block",
            origin=None,
            host=None,
            reason="Scheme 'about:' is blocked for browser navigation.",
        )

    try:
        parts = urlsplit(cleaned)
    except ValueError:
        return UrlPolicyDecision(
            status="hard_block",
            origin=None,
            host=None,
            reason="Malformed URL.",
        )

    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        return UrlPolicyDecision(
            status="hard_block",
            origin=None,
            host=None,
            reason=f"Unsafe URL scheme '{scheme or 'missing'}' is hard-blocked.",
        )

    if not parts.hostname:
        return UrlPolicyDecision(
            status="hard_block",
            origin=None,
            host=None,
            reason="URL is missing a hostname.",
        )

    host = parts.hostname.lower().rstrip(".")
    origin = normalize_origin(cleaned)
    if not origin:
        return UrlPolicyDecision(
            status="hard_block",
            origin=None,
            host=host,
            reason="Invalid URL port or origin.",
        )

    if _is_cloud_metadata_host(host):
        return UrlPolicyDecision(
            status="hard_block",
            origin=origin,
            host=host,
            reason=f"Cloud metadata or link-local host '{host}' is unconditionally blocked.",
        )

    blocked_set = {norm for item in config.blocked_origins if (norm := normalize_origin(item))}
    if origin in blocked_set:
        return UrlPolicyDecision(
            status="hard_block",
            origin=origin,
            host=host,
            reason=f"Origin '{origin}' is blocked by [browser].blocked_origins.",
        )

    allowed_set = {norm for item in config.allowed_origins if (norm := normalize_origin(item))}
    if origin in allowed_set:
        return UrlPolicyDecision(status="allow", origin=origin, host=host)

    if _is_loopback_or_private_host(host):
        return UrlPolicyDecision(
            status="hard_block",
            origin=origin,
            host=host,
            reason=(
                f"Loopback or private-network host '{host}' is blocked unless explicitly "
                "allowlisted in [browser].allowed_origins."
            ),
        )

    approved_set: set[str] = (
        {norm for item in approved_origins if (norm := normalize_origin(item))}
        if approved_origins
        else set()
    )
    if origin in approved_set:
        return UrlPolicyDecision(status="allow", origin=origin, host=host)

    return UrlPolicyDecision(
        status="require_approval",
        origin=origin,
        host=host,
        reason=f"Navigation to unapproved origin '{origin}' requires user approval.",
    )


def check_credential_upload_path(
    raw_path: str | Path,
    *,
    host_paths: HostPaths | None = None,
    home_dir: Path | None = None,
    purrcy_home: str | Path | None = None,
) -> str | None:
    """Return a hard-block reason if raw_path resolves to a sensitive credential location."""
    try:
        resolved = Path(raw_path).expanduser().resolve()
    except OSError:
        return f"Unable to resolve upload path '{raw_path}'."

    blocked_roots: list[tuple[Path, str]] = []
    home = (home_dir or Path.home()).expanduser().resolve()

    for rel in _SENSITIVE_HOME_REL_PATHS:
        blocked_roots.append(((home / rel).resolve(), f"~/{rel}"))

    for sys_path in _SENSITIVE_SYSTEM_PATHS:
        blocked_roots.append((sys_path.resolve(), str(sys_path)))

    env_purrcy_home = purrcy_home if purrcy_home is not None else os.environ.get("PURRCY_HOME")
    if env_purrcy_home:
        blocked_roots.append((Path(env_purrcy_home).expanduser().resolve(), "PURRCY_HOME"))

    if host_paths is not None:
        for hp, label in (
            (host_paths.browser_profile_dir, "browser-profile"),
            (host_paths.config_dir, "Purrcy config_dir"),
            (host_paths.data_dir, "Purrcy data_dir"),
            (host_paths.state_dir, "Purrcy state_dir"),
        ):
            blocked_roots.append((hp.expanduser().resolve(), label))

    for root, label in blocked_roots:
        if resolved == root or resolved.is_relative_to(root):
            return (
                f"Uploading files from sensitive credential location ({label}) "
                "is unconditionally blocked."
            )
    return None


def check_credential_read_path(
    raw_path: str | Path,
    *,
    home_dir: Path | None = None,
) -> str | None:
    """Return a hard-block reason if raw_path resolves to a sensitive credential location.

    Unlike check_credential_upload_path this covers only credential roots, not
    Purrcy's own directories (those are gated by path zone, not hard-blocked).
    """
    try:
        resolved = Path(raw_path).expanduser().resolve()
    except OSError:
        return f"Unable to resolve path '{raw_path}'."

    home = (home_dir or Path.home()).expanduser().resolve()
    for rel in _SENSITIVE_HOME_REL_PATHS:
        root = (home / rel).resolve()
        if resolved == root or resolved.is_relative_to(root):
            return f"Reading credential location (~/{rel}) is unconditionally blocked."
    for sys_path in _SENSITIVE_SYSTEM_PATHS:
        root = sys_path.resolve()
        if resolved == root or resolved.is_relative_to(root):
            return f"Reading credential location ({sys_path}) is unconditionally blocked."
    return None


def is_path_within_dir(
    raw_path: str | Path,
    *,
    root_dir: Path | None,
    default_working_dir: Path | None = None,
    allow_root_dir: bool = False,
) -> bool:
    """Return True iff raw_path canonically resolves inside the given root directory."""
    if root_dir is None:
        return False
    raw_str = str(raw_path).strip()
    if not raw_str:
        return False
    try:
        canonical_root = root_dir.expanduser().resolve()
        candidate = Path(raw_str).expanduser()
        if not candidate.is_absolute():
            base = default_working_dir if default_working_dir is not None else Path.cwd()
            candidate = base / candidate
        resolved = candidate.resolve()
    except OSError:
        return False
    if not resolved.is_relative_to(canonical_root):
        return False
    return allow_root_dir or resolved != canonical_root


@dataclass(frozen=True, slots=True)
class BrowserDownloadRecord:
    """Metadata for a file saved into Purrcy's configured browser-downloads directory."""

    path: str
    filename: str
    byte_size: int


def snapshot_downloads_dir(downloads_dir: Path | None) -> dict[Path, tuple[int, int]]:
    """Capture a lightweight (mtime_ns, size) snapshot of regular files in downloads_dir."""
    if downloads_dir is None:
        return {}
    try:
        canonical_root = downloads_dir.expanduser().resolve()
        if not canonical_root.is_dir():
            return {}
        snapshot: dict[Path, tuple[int, int]] = {}
        for entry in canonical_root.rglob("*"):
            try:
                if entry.is_symlink() or not entry.is_file():
                    continue
                resolved = entry.resolve()
                if not resolved.is_relative_to(canonical_root):
                    continue
                stat = resolved.stat()
                snapshot[resolved] = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                continue
        return snapshot
    except OSError:
        return {}


def detect_browser_downloads(
    *,
    downloads_dir: Path | None,
    before_snapshot: Mapping[Path, tuple[int, int]],
    raw_output_text: str,
) -> list[BrowserDownloadRecord]:
    """Detect files downloaded during a browser tool call with path, filename, and byte size."""
    if downloads_dir is None:
        return []
    try:
        canonical_root = downloads_dir.expanduser().resolve()
    except OSError:
        return []

    after_snapshot = snapshot_downloads_dir(canonical_root)
    detected: dict[Path, BrowserDownloadRecord] = {}

    for path, (mtime_ns, size) in after_snapshot.items():
        prev = before_snapshot.get(path)
        if prev is None or prev != (mtime_ns, size):
            detected[path] = BrowserDownloadRecord(
                path=str(path),
                filename=path.name,
                byte_size=size,
            )

    if raw_output_text:
        for path, (_, size) in after_snapshot.items():
            if path not in detected and str(path) in raw_output_text:
                detected[path] = BrowserDownloadRecord(
                    path=str(path),
                    filename=path.name,
                    byte_size=size,
                )

    return sorted(detected.values(), key=lambda rec: rec.path)


def format_browser_downloads_summary(records: Sequence[BrowserDownloadRecord]) -> str:
    """Format detected browser downloads with exact path, filename, and byte size."""
    if not records:
        return ""
    lines = ["Downloaded files:"]
    for rec in records:
        lines.append(
            f"- filename: {rec.filename} | path: {rec.path} | byte_size: {rec.byte_size} bytes"
        )
    return "\n".join(lines)


def is_safe_downloads_glob(raw_glob: object) -> bool:
    """Return False if a file_list glob pattern could traverse outside the target directory."""
    if raw_glob is None:
        return True
    if not isinstance(raw_glob, str):
        return False
    pattern = raw_glob.strip()
    if not pattern:
        return True
    if pattern.startswith(("/", "\\", "~")):
        return False
    return ".." not in Path(pattern).parts


def parse_snapshot_refs(snapshot_text: str) -> dict[str, str]:
    """Extract a map of ref -> human-readable ARIA role/label from a Playwright snapshot."""
    refs: dict[str, str] = {}
    for match in _ARIA_REF_LINE_RE.finditer(snapshot_text):
        label = match.group(1).strip().rstrip(":")
        ref = match.group(2).strip()
        if ref and label:
            refs[ref] = label
    return refs


def _is_sensitive_field_hint(
    *,
    ref: str | None = None,
    element: str | None = None,
    field_name: str | None = None,
    field_type: str | None = None,
    ref_map: Mapping[str, str] | None = None,
) -> bool:
    candidates: list[str] = []
    if field_type and field_type.strip().lower() == "password":
        return True
    if ref and ref_map and ref in ref_map:
        candidates.append(ref_map[ref])
    if element:
        candidates.append(element)
    if field_name:
        candidates.append(field_name)
    if field_type:
        candidates.append(field_type)
    return any(_SENSITIVE_FIELD_RE.search(c) for c in candidates)


def _redact_embedded_urls(text: str) -> str:
    return _HTTP_URL_RE.sub(lambda m: redact_url_query(m.group(0)), text)


def redact_secret_text(text: str) -> str:
    """Scrub secret patterns, cookies, and sensitive URL query params from text."""
    cleaned = _redact_embedded_urls(text)
    cleaned = sanitize_text(cleaned)
    for pattern, replacement in _EXTRA_SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def redact_browser_output(tool_name: str, raw_text: str) -> str:
    """Apply layer-1 and layer-2 secret redaction to browser tool outputs."""
    cleaned = _redact_embedded_urls(raw_text)
    if tool_name in (
        "browser_network_requests",
        "browser_network_request",
        "browser_evaluate",
        "browser_console_messages",
    ):
        cleaned = _SENSITIVE_HEADER_LINE_RE.sub(r"\1[REDACTED]", cleaned)
        cleaned = _SENSITIVE_JSON_HEADER_RE.sub(r'\1"[REDACTED]"', cleaned)
        cleaned = redact_secret_text(cleaned)
    else:
        cleaned = sanitize_text(cleaned)
    return cleaned


def redact_browser_tool_args(
    tool_name: str,
    args: Mapping[str, Any],
    *,
    ref_map: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Return a copy of browser tool args with sensitive URLs and secret inputs masked."""
    result: dict[str, Any] = dict(args)

    raw_url = result.get("url")
    if isinstance(raw_url, str) and raw_url.strip():
        result["url"] = redact_url_query(raw_url)

    if tool_name == "browser_type":
        raw_ref = result.get("ref")
        ref_str = raw_ref if isinstance(raw_ref, str) else None
        raw_el = result.get("element")
        el_str = raw_el if isinstance(raw_el, str) else None
        raw_text = result.get("text")
        if isinstance(raw_text, str):
            if _is_sensitive_field_hint(ref=ref_str, element=el_str, ref_map=ref_map):
                result["text"] = "[REDACTED]"
            else:
                result["text"] = redact_secret_text(raw_text)

    elif tool_name == "browser_fill_form":
        raw_fields = result.get("fields")
        if isinstance(raw_fields, list):
            cleaned_fields: list[Any] = []
            for raw_item in cast(list[Any], raw_fields):
                if not isinstance(raw_item, dict):
                    cleaned_fields.append(raw_item)
                    continue
                item = dict(cast(dict[str, Any], raw_item))
                f_ref = item.get("ref") if isinstance(item.get("ref"), str) else None
                f_name = item.get("name") if isinstance(item.get("name"), str) else None
                f_type = item.get("type") if isinstance(item.get("type"), str) else None
                f_val = item.get("value")
                if isinstance(f_val, str):
                    if _is_sensitive_field_hint(
                        ref=f_ref, field_name=f_name, field_type=f_type, ref_map=ref_map
                    ):
                        item["value"] = "[REDACTED]"
                    else:
                        item["value"] = redact_secret_text(f_val)
                cleaned_fields.append(item)
            result["fields"] = cleaned_fields

    return result


def _truncate_utf8(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    marker = "\n... [truncated at 4 KB] ...\n"
    budget = max(0, max_bytes - len(marker.encode("utf-8")))
    head = raw[:budget].decode("utf-8", errors="ignore")
    return f"{head}{marker}"


def _host_from_url(raw_url: str | None) -> str | None:
    if not raw_url:
        return None
    try:
        parts = urlsplit(raw_url.strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return None
    return parts.hostname.lower()


def build_browser_approval_preview(
    tool_name: str,
    args: Mapping[str, Any],
    *,
    active_url: str | None = None,
    ref_map: Mapping[str, str] | None = None,
) -> BrowserApprovalPreview:
    """Build (action_summary, detail, grant_scope_label, risk_badge) for browser Approval Gates."""
    safe_args = redact_browser_tool_args(tool_name, args, ref_map=ref_map)
    redacted_active = redact_url_query(active_url) if active_url else None
    active_host = _host_from_url(redacted_active)

    if tool_name in NAVIGATION_BROWSER_TOOLS or (
        tool_name == "browser_tabs" and str(args.get("action", "")).lower() in ("create", "new")
    ):
        target_url = safe_args.get("url")
        target_str = str(target_url).strip() if isinstance(target_url, str) else ""
        target_host = _host_from_url(target_str) or active_host
        if tool_name == "browser_navigate_back":
            summary = f"Navigate back from {active_host}" if active_host else "Navigate back"
            detail = (
                f"origin: {normalize_origin(redacted_active or '') or 'unknown'}\n"
                f"url: {redacted_active or '(unknown)'}"
            )
            return BrowserApprovalPreview(action_summary=summary, detail=detail)
        if tool_name == "browser_tabs":
            summary = f"Open new tab on {target_host}" if target_host else "Open new browser tab"
            detail = f"action: create\nurl: {target_str or '(blank)'}"
            return BrowserApprovalPreview(action_summary=summary, detail=detail)
        summary = f"Navigate to {target_host}" if target_host else "Navigate browser"
        origin_str = normalize_origin(target_str) or "unknown"
        detail = f"origin: {origin_str}\nurl: {target_str or '(missing)'}"
        return BrowserApprovalPreview(action_summary=summary, detail=detail)

    if tool_name in STANDARD_UI_BROWSER_TOOLS:
        grant_label = f"Approve on {active_host} (this task)" if active_host else None
        lines: list[str] = []
        if redacted_active:
            lines.append(f"origin: {normalize_origin(redacted_active) or 'unknown'}")
            lines.append(f"url: {redacted_active}")

        raw_ref = safe_args.get("ref")
        if isinstance(raw_ref, str) and raw_ref.strip():
            resolved = ref_map.get(raw_ref) if ref_map else None
            if resolved:
                lines.append(f"target: {resolved} [ref={raw_ref}]")
            else:
                lines.append(f"target: [ref={raw_ref}]")

        if tool_name == "browser_type":
            typed = safe_args.get("text", "")
            lines.append(f"text: {typed}")
        elif tool_name == "browser_fill_form":
            raw_fields = safe_args.get("fields")
            if isinstance(raw_fields, list):
                for raw_item in cast(list[Any], raw_fields):
                    if isinstance(raw_item, dict):
                        item = cast(dict[str, Any], raw_item)
                        f_ref = item.get("ref")
                        resolved = (
                            ref_map.get(f_ref) if isinstance(f_ref, str) and ref_map else None
                        )
                        label = resolved or item.get("name") or "(field)"
                        ref_suffix = f" [ref={f_ref}]" if isinstance(f_ref, str) else ""
                        lines.append(f"field: {label}{ref_suffix} = {item.get('value', '')}")
        elif tool_name == "browser_select_option":
            lines.append(f"values: {safe_args.get('values')}")
        elif tool_name == "browser_press_key":
            lines.append(f"key: {safe_args.get('key', '')}")
        elif tool_name in ("browser_drag", "browser_drop"):
            start_ref = safe_args.get("startRef")
            end_ref = safe_args.get("endRef")
            if start_ref:
                s_label = ref_map.get(str(start_ref)) if ref_map else None
                lines.append(f"from: {s_label or ''} [ref={start_ref}]".strip())
            if end_ref:
                e_label = ref_map.get(str(end_ref)) if ref_map else None
                lines.append(f"to: {e_label or ''} [ref={end_ref}]".strip())

        verb_map = {
            "browser_click": "Click",
            "browser_type": "Type into",
            "browser_fill_form": "Fill form on",
            "browser_select_option": "Select option on",
            "browser_hover": "Hover on",
            "browser_drag": "Drag on",
            "browser_drop": "Drop on",
            "browser_press_key": "Press key on",
        }
        verb = verb_map.get(tool_name, tool_name)
        summary = f"{verb} {active_host}" if active_host else f"{verb} browser page"
        return BrowserApprovalPreview(
            action_summary=summary,
            detail=_truncate_utf8("\n".join(lines) or json.dumps(safe_args, indent=2), 4096),
            grant_scope_label=grant_label,
            risk_badge=None,
        )

    if tool_name == "browser_evaluate":
        snippet = str(safe_args.get("function") or safe_args.get("expression") or "").strip()
        capped_snippet = _truncate_utf8(snippet, _EVALUATE_PREVIEW_MAX_BYTES)
        header = (
            f"origin: {normalize_origin(redacted_active or '') or 'unknown'}\n"
            f"url: {redacted_active or '(unknown)'}\n---\n"
        )
        summary = f"Run JavaScript on {active_host}" if active_host else "Run JavaScript in browser"
        return BrowserApprovalPreview(
            action_summary=summary,
            detail=f"{header}{capped_snippet}",
            grant_scope_label=None,
            risk_badge="High risk",
        )

    if tool_name == "browser_file_upload":
        raw_paths = safe_args.get("paths")
        path_list: list[str] = []
        if isinstance(raw_paths, list):
            path_list = [
                str(Path(str(p)).expanduser().resolve()) for p in cast(list[Any], raw_paths)
            ]
        elif isinstance(raw_paths, str) and raw_paths.strip():
            path_list = [str(Path(raw_paths).expanduser().resolve())]
        lines = [
            f"origin: {normalize_origin(redacted_active or '') or 'unknown'}",
            f"url: {redacted_active or '(unknown)'}",
            "files:",
            *[f"  - {p}" for p in path_list],
        ]
        summary = (
            f"Upload {len(path_list)} file(s) to {active_host}"
            if active_host
            else f"Upload {len(path_list)} file(s)"
        )
        return BrowserApprovalPreview(
            action_summary=summary,
            detail="\n".join(lines),
            grant_scope_label=None,
            risk_badge="High risk",
        )

    if tool_name == "browser_handle_dialog":
        accept = bool(safe_args.get("accept", False))
        prompt_text = safe_args.get("promptText")
        lines = [
            f"origin: {normalize_origin(redacted_active or '') or 'unknown'}",
            f"url: {redacted_active or '(unknown)'}",
            f"action: {'accept' if accept else 'dismiss'}",
        ]
        if isinstance(prompt_text, str) and prompt_text:
            lines.append(f"promptText: {redact_secret_text(prompt_text)}")
        summary = (
            f"{'Accept' if accept else 'Dismiss'} dialog on {active_host}"
            if active_host
            else f"{'Accept' if accept else 'Dismiss'} browser dialog"
        )
        return BrowserApprovalPreview(
            action_summary=summary,
            detail="\n".join(lines),
            grant_scope_label=None,
            risk_badge="High risk",
        )

    if tool_name == "browser_network_request":
        req_url = str(safe_args.get("url") or redacted_active or "(unknown)")
        lines = [
            f"origin: {normalize_origin(redacted_active or '') or 'unknown'}",
            f"request: {req_url}",
        ]
        summary = (
            f"Inspect full network request on {active_host}"
            if active_host
            else "Inspect full browser network request"
        )
        return BrowserApprovalPreview(
            action_summary=summary,
            detail="\n".join(lines),
            grant_scope_label=None,
            risk_badge="High risk",
        )

    return BrowserApprovalPreview(
        action_summary=f"Run {tool_name}",
        detail=_truncate_utf8(json.dumps(safe_args, indent=2, sort_keys=True), 4096),
        grant_scope_label=None,
        risk_badge=None,
    )

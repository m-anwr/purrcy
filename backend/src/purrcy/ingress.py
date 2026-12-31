"""Passive Host Node ingress and endpoint discovery (no managed tunnel processes)."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import shutil
import socket
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal, cast
from urllib.parse import urlparse

from purrcy.config import HostConfig
from purrcy.contracts import HostEndpoint, IngressDiagnostics

CommandRunner = Callable[[list[str], Mapping[str, str], float], Awaitable[tuple[int, str, str]]]
WhichFn = Callable[[str], str | None]
LanIpResolver = Callable[[], str | None]

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_WILDCARD_HOSTS = frozenset({"0.0.0.0", "::", ""})
_TAILSCALE_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


async def _default_run_command(
    args: list[str],
    env: Mapping[str, str],
    timeout: float,
) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=dict(env),
    )
    try:
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return (124, "", "timed out")
    return (
        int(proc.returncode or 0),
        stdout_b.decode("utf-8", errors="replace"),
        stderr_b.decode("utf-8", errors="replace"),
    )


def _default_detect_lan_ip() -> str | None:
    """Best-effort primary non-loopback, non-Tailscale IPv4 address for LAN pairing."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 80))
            ip_str = str(sock.getsockname()[0]).strip()
            ip_obj = ipaddress.ip_address(ip_str)
            if not ip_obj.is_loopback and ip_obj not in _TAILSCALE_CGNAT_NET:
                return ip_str
    except OSError:
        pass
    return None


def is_loopback_url(url: str) -> bool:
    """Return True when the URL points at a loopback host (127.0.0.1, localhost, ::1)."""
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").strip().lower()
    if host in _LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _proxy_targets_port(proxy_value: str, expected_port: int) -> bool:
    """Return True if a Tailscale Serve/Funnel Proxy target points at expected_port."""
    raw = proxy_value.strip()
    if not raw:
        return False
    candidate = raw if "://" in raw else f"http://{raw}"
    parsed = urlparse(candidate)
    if parsed.port is not None:
        return parsed.port == expected_port
    if parsed.scheme == "http":
        return expected_port == 80
    if parsed.scheme == "https":
        return expected_port == 443
    return False


def _format_https_host_port(host_port: str) -> str | None:
    """Format a Tailscale Web map key like 'box.tail.ts.net:443' into an https:// URL."""
    raw = host_port.strip().rstrip("/")
    if not raw:
        return None
    if ":" in raw and not raw.endswith("]"):
        host, port_str = raw.rsplit(":", 1)
        host = host.strip().rstrip(".")
        port_str = port_str.strip()
        if not host:
            return None
        if port_str == "443":
            return f"https://{host}"
        if port_str.isdigit():
            return f"https://{host}:{port_str}"
    cleaned = raw.rstrip(".")
    return f"https://{cleaned}" if cleaned else None


def _parse_tailscale_serve_endpoints(
    serve_payload: dict[str, Any],
    expected_port: int,
) -> list[HostEndpoint]:
    """Extract Tailscale Funnel and Serve HTTPS endpoints proxying expected_port."""
    web_raw = serve_payload.get("Web")
    if not isinstance(web_raw, dict):
        return []
    allow_funnel_raw = serve_payload.get("AllowFunnel")
    allow_funnel = (
        cast(dict[str, Any], allow_funnel_raw) if isinstance(allow_funnel_raw, dict) else {}
    )

    funnel_endpoints: list[HostEndpoint] = []
    serve_endpoints: list[HostEndpoint] = []

    for host_port_key, config_raw in cast(dict[str, Any], web_raw).items():
        if not isinstance(config_raw, dict):
            continue
        handlers_raw = cast(dict[str, Any], config_raw).get("Handlers")
        if not isinstance(handlers_raw, dict):
            continue
        matches_port = False
        for handler_raw in cast(dict[str, Any], handlers_raw).values():
            if not isinstance(handler_raw, dict):
                continue
            proxy_val = cast(dict[str, Any], handler_raw).get("Proxy")
            if isinstance(proxy_val, str) and _proxy_targets_port(proxy_val, expected_port):
                matches_port = True
                break
        if not matches_port:
            continue
        url = _format_https_host_port(host_port_key)
        if not url:
            continue
        if bool(allow_funnel.get(host_port_key)):
            funnel_endpoints.append(
                HostEndpoint(
                    url=url,
                    label="Tailscale Funnel (public)",
                    source="tailscale_funnel",
                    scope="public",
                )
            )
        else:
            serve_endpoints.append(
                HostEndpoint(
                    url=url,
                    label="Tailscale Serve (tailnet)",
                    source="tailscale_serve",
                    scope="tailnet",
                )
            )

    return [*funnel_endpoints, *serve_endpoints]


async def discover_ingress(
    config: HostConfig,
    *,
    env: Mapping[str, str] | None = None,
    which_fn: WhichFn | None = None,
    run_cmd: CommandRunner | None = None,
    detect_lan_ip: LanIpResolver | None = None,
    timeout_seconds: float = 2.0,
) -> IngressDiagnostics:
    """Passively inspect config, Tailscale Serve/Funnel, and local bindings for reachable URLs."""
    resolved_env = os.environ if env is None else env
    path_env = resolved_env.get("PATH")

    def _default_which(name: str) -> str | None:
        return shutil.which(name, path=path_env)

    find_bin: WhichFn = _default_which if which_fn is None else which_fn
    exec_cmd = _default_run_command if run_cmd is None else run_cmd
    lan_ip_fn = _default_detect_lan_ip if detect_lan_ip is None else detect_lan_ip

    bind_host = config.server.host.strip() or "127.0.0.1"
    bind_port = config.server.port
    configured_public_url = config.server.public_url.strip().rstrip("/") or None

    endpoints: list[HostEndpoint] = []
    seen_urls: set[str] = set()

    def _add(ep: HostEndpoint) -> None:
        normalized = ep.url.strip().rstrip("/")
        if not normalized or normalized in seen_urls:
            return
        seen_urls.add(normalized)
        endpoints.append(ep.model_copy(update={"url": normalized}))

    # 1. Explicit public_url from [server].public_url
    if configured_public_url:
        _add(
            HostEndpoint(
                url=configured_public_url,
                label="Configured public URL",
                source="config",
                scope="public",
            )
        )

    # 2. Passive Tailscale inspection
    tailscale_status: Literal["not_installed", "stopped", "running", "serving", "funneling"] = (
        "not_installed"
    )
    tailscale_dns_name: str | None = None
    tailscale_ipv4: str | None = None
    tailscale_https_found = False

    tailscale_bin = find_bin("tailscale")
    if tailscale_bin:
        tailscale_status = "stopped"
        try:
            rc, stdout, _ = await exec_cmd(
                [tailscale_bin, "status", "--json"],
                resolved_env,
                timeout_seconds,
            )
            if rc == 0 and stdout.strip():
                status_obj: Any = json.loads(stdout)
                if isinstance(status_obj, dict):
                    status_dict = cast(dict[str, Any], status_obj)
                    backend_state = status_dict.get("BackendState")
                    if backend_state == "Running":
                        tailscale_status = "running"
                        self_raw = status_dict.get("Self")
                        if isinstance(self_raw, dict):
                            self_dict = cast(dict[str, Any], self_raw)
                            dns_raw = self_dict.get("DNSName")
                            if isinstance(dns_raw, str) and dns_raw.strip():
                                tailscale_dns_name = dns_raw.strip().rstrip(".") or None
                            ips_raw = self_dict.get("TailscaleIPs")
                            if isinstance(ips_raw, list):
                                for ip_item in cast(list[Any], ips_raw):
                                    if isinstance(ip_item, str) and ":" not in ip_item:
                                        tailscale_ipv4 = ip_item.strip()
                                        break
        except Exception:
            pass

        if tailscale_status == "running":
            try:
                rc, stdout, _ = await exec_cmd(
                    [tailscale_bin, "serve", "status", "--json"],
                    resolved_env,
                    timeout_seconds,
                )
                if rc == 0 and stdout.strip():
                    serve_obj: Any = json.loads(stdout)
                    if isinstance(serve_obj, dict):
                        ts_endpoints = _parse_tailscale_serve_endpoints(
                            cast(dict[str, Any], serve_obj),
                            bind_port,
                        )
                        for ep in ts_endpoints:
                            tailscale_https_found = True
                            if ep.source == "tailscale_funnel":
                                tailscale_status = "funneling"
                            elif tailscale_status != "funneling":
                                tailscale_status = "serving"
                            _add(ep)
            except Exception:
                pass

    # 3. Direct LAN / Tailnet HTTP endpoints only when bound to a non-loopback address
    bind_lower = bind_host.lower()
    if bind_lower in _WILDCARD_HOSTS:
        lan_ip = lan_ip_fn()
        if lan_ip:
            _add(
                HostEndpoint(
                    url=f"http://{lan_ip}:{bind_port}",
                    label="LAN (same Wi-Fi/router)",
                    source="lan",
                    scope="lan",
                )
            )
        if tailscale_ipv4 and not tailscale_https_found:
            _add(
                HostEndpoint(
                    url=f"http://{tailscale_ipv4}:{bind_port}",
                    label="Tailscale (direct HTTP)",
                    source="tailnet_http",
                    scope="tailnet",
                )
            )
    elif bind_lower not in _LOOPBACK_HOSTS:
        formatted_host = (
            f"[{bind_host}]" if ":" in bind_host and not bind_host.startswith("[") else bind_host
        )
        _add(
            HostEndpoint(
                url=f"http://{formatted_host}:{bind_port}",
                label="LAN (bound address)",
                source="lan",
                scope="lan",
            )
        )

    # 4. Localhost (always available on the workstation; link-only in `purrcy pair`)
    _add(
        HostEndpoint(
            url=f"http://127.0.0.1:{bind_port}",
            label="Localhost (this machine only)",
            source="local",
            scope="local",
        )
    )

    return IngressDiagnostics(
        bind_host=bind_host,
        bind_port=bind_port,
        public_url=configured_public_url,
        tailscale_status=tailscale_status,
        tailscale_dns_name=tailscale_dns_name,
        endpoints=endpoints,
    )

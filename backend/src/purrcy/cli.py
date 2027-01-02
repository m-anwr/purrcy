"""CLI entrypoint for the Purrcy Host Node."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
from pathlib import Path
from typing import Any, cast

import segno
import uvicorn

from purrcy.admin_ipc import build_pairing_deep_link, send_admin_request
from purrcy.app import create_app
from purrcy.browser_handoff import run_browser_login
from purrcy.browser_runtime import (
    inspect_browser_runtime,
    install_browser_runtime,
    reset_browser_profile,
)
from purrcy.config import load_config_readonly, load_or_create_config
from purrcy.contracts import DiagnosticsResponse, export_contracts, validate_mascot_manifest
from purrcy.db import Database
from purrcy.ingress import is_loopback_url
from purrcy.ops import (
    install_host_service,
    run_doctor,
    uninstall_host_service,
)
from purrcy.paths import resolve_paths
from purrcy.skills import SkillManager
from purrcy.web_access import FetchedPage, WebAccess, WebStatus


def _call_admin_socket(
    sock_path: Path,
    payload: dict[str, Any],
    fallback_error: str,
) -> dict[str, Any] | None:
    try:
        resp = send_admin_request(sock_path, payload)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return None
    if not resp.get("ok"):
        print(f"Error: {resp.get('error', fallback_error)}", file=sys.stderr)
        return None
    return resp


def _render_qr_terminal(url: str) -> str:
    qr = segno.make(url)
    buf = io.StringIO()
    qr.terminal(out=buf, compact=True)
    return buf.getvalue()


def _query_live_browser_diagnostics(
    sock_path: Path,
) -> tuple[str | None, str | None]:
    """Query running Host Node over admin.sock for live browser status and active lease owner."""
    if not sock_path.exists():
        return None, None
    try:
        resp = send_admin_request(sock_path, {"action": "diagnostics"}, timeout=2.0)
    except Exception:
        return None, None
    if not resp.get("ok"):
        return None, None
    diag_raw = resp.get("diagnostics")
    if not isinstance(diag_raw, dict):
        return None, None
    diag = cast(dict[str, Any], diag_raw)
    browser_raw = diag.get("browser")
    if not isinstance(browser_raw, dict):
        return None, None
    browser = cast(dict[str, Any], browser_raw)
    status_val = browser.get("status")
    owner_val = browser.get("active_lease_owner")
    live_status = status_val if status_val in ("running", "handed_off") else None
    lease_owner = str(owner_val) if isinstance(owner_val, str) and owner_val else None
    return live_status, lease_owner


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="purrcy", description="Purrcy Host Node CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("start", help="Start the Purrcy Host Node")
    subparsers.add_parser("init", help="Initialize default config.toml")

    status_parser = subparsers.add_parser(
        "status",
        help="Query live Host Node diagnostics over admin.sock",
    )
    status_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print raw diagnostics JSON",
    )

    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Verify Python/deps, SecretStore, ingress/Tailscale, lockfile, and config validity",
    )
    doctor_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print doctor results as JSON",
    )

    service_parser = subparsers.add_parser(
        "service",
        help="Manage the user background service (systemd --user on Linux, launchd on macOS)",
    )
    service_sub = service_parser.add_subparsers(dest="service_command", required=True)
    service_sub.add_parser(
        "install",
        help="Install and start the user background service (systemd --user or macOS launchd)",
    )
    service_sub.add_parser(
        "uninstall",
        help="Stop and remove the user background service (systemd --user or macOS launchd)",
    )

    pair_parser = subparsers.add_parser(
        "pair",
        help="Generate a 5-minute single-use Pairing Code and terminal QR deep link",
    )
    pair_parser.add_argument(
        "--pwa-url",
        type=str,
        default=None,
        help="Override the PWA base URL used in the pairing QR deep link",
    )
    pair_parser.add_argument(
        "--host-url",
        type=str,
        default=None,
        help="Use this exact Host Node URL instead of prompting from detected endpoints",
    )

    devices_parser = subparsers.add_parser("devices", help="Manage Paired Devices")
    devices_sub = devices_parser.add_subparsers(dest="devices_command", required=True)
    devices_sub.add_parser("list", help="List Paired Devices")
    revoke_parser = devices_sub.add_parser("revoke", help="Revoke a Paired Device by ID")
    revoke_parser.add_argument("device_id", type=str, help="Paired Device ID to revoke")
    devices_sub.add_parser("prune", help="Delete all revoked Paired Devices")

    push_parser = subparsers.add_parser("push", help="Manage Web Push (VAPID)")
    push_sub = push_parser.add_subparsers(dest="push_command", required=True)
    push_reset_parser = push_sub.add_parser(
        "reset-keys",
        help="Rotate VAPID keys (invalidates every Push Subscription on all devices)",
    )
    push_reset_parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip the confirmation prompt",
    )

    browser_parser = subparsers.add_parser(
        "browser",
        help="Manage Purrcy browser automation runtime and Browser Profile",
    )
    browser_sub = browser_parser.add_subparsers(dest="browser_command", required=True)
    browser_sub.add_parser(
        "install",
        help="Install pinned @playwright/mcp and Playwright-managed Chromium under Purrcy data dir",
    )
    browser_status_parser = browser_sub.add_parser(
        "status",
        help="Inspect browser runtime readiness, versions, Browser Profile, and active lease",
    )
    browser_status_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print browser status as JSON",
    )
    browser_reset_parser = browser_sub.add_parser(
        "reset-profile",
        help="Wipe and recreate the dedicated Browser Profile directory (0700)",
    )
    browser_reset_parser.add_argument(
        "--force",
        action="store_true",
        help="Reset even if an active browser lease is currently held",
    )
    browser_login_parser = browser_sub.add_parser(
        "login",
        help="Open a headed workstation browser on Purrcy's dedicated Browser Profile to sign in",
    )
    browser_login_parser.add_argument(
        "url",
        nargs="?",
        default=None,
        help="Optional starting URL to open in the headed browser window",
    )

    web_parser = subparsers.add_parser(
        "web",
        help="Debug the web_search and web_fetch tools",
    )
    web_sub = web_parser.add_subparsers(dest="web_command", required=True)
    web_fetch_parser = web_sub.add_parser(
        "fetch",
        help="Fetch a URL through the fixed web fetch ladder and print tier/timings",
    )
    web_fetch_parser.add_argument("url", type=str, help="Absolute http(s) URL to fetch")
    web_fetch_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print the fetch result as JSON",
    )

    skills_parser = subparsers.add_parser(
        "skills",
        help="Manage the Host Node skill catalog",
    )
    skills_sub = skills_parser.add_subparsers(dest="skills_command", required=True)
    skills_sub.add_parser("list", help="List installed skills")
    skills_sub.add_parser(
        "update-bundled",
        help="Deliberately refresh bundled skill copies (e.g. find-skills) from this release",
    )

    export_parser = subparsers.add_parser(
        "export-contracts",
        help="Export deterministic OpenAPI and WebSocket JSON Schema contracts",
    )
    export_parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("../shared"),
        help="Target directory for exported schema artifacts",
    )

    validate_parser = subparsers.add_parser(
        "validate-mascot",
        help="Validate exported mascot manifest against MascotState",
    )
    validate_parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("../web-client/public/mascot/manifest.json"),
        help="Path to web-client/public/mascot/manifest.json",
    )

    args = parser.parse_args(argv)

    if args.command == "init":
        paths = resolve_paths()
        paths.ensure_dirs()
        load_or_create_config(paths.config_file)
        SkillManager(paths.skills_dir).seed_bundled()
        print(f"Initialized config at {paths.config_file}")
        return 0

    if args.command == "skills":
        paths = resolve_paths()
        manager = SkillManager(paths.skills_dir)
        if args.skills_command == "update-bundled":
            updated = manager.update_bundled()
            if updated:
                print(f"Refreshed bundled skills: {', '.join(updated)}")
            else:
                print("No bundled skills shipped with this release.")
            return 0
        infos = manager.scan()
        if not infos:
            print(f"No skills installed in {manager.skills_dir}")
            return 0
        for info in infos:
            marker = " (bundled)" if info.bundled else ""
            description = info.description.strip().replace("\n", " ")
            if len(description) > 100:
                description = description[:99].rstrip() + "…"
            print(f"{info.name}{marker}: {description}")
        return 0

    if args.command == "export-contracts":
        openapi_path, ws_path = export_contracts(args.output_dir)
        print(f"Exported {openapi_path} and {ws_path}")
        return 0

    if args.command == "validate-mascot":
        validate_mascot_manifest(args.manifest)
        print(f"Mascot manifest valid: {args.manifest}")
        return 0

    if args.command == "pair":
        paths = resolve_paths()
        req: dict[str, Any] = {"action": "pair.create"}
        if args.pwa_url:
            req["pwa_origin"] = args.pwa_url
        if args.host_url:
            req["host_url"] = args.host_url
        resp = _call_admin_socket(paths.admin_sock, req, "Failed to generate Pairing Code")
        if resp is None:
            return 1

        code = str(resp["code"])
        expires_at = str(resp["expires_at"])
        pwa_origin = str(resp.get("pwa_origin") or "https://app.purrcy.ai")
        bind_port = int(resp.get("bind_port") or 8787)
        raw_endpoints = cast(list[dict[str, Any]], resp.get("endpoints") or [])

        chosen_url = str(resp["host_url"])
        chosen_scope = "local" if is_loopback_url(chosen_url) else "public"
        chosen_label: str | None = None

        if not args.host_url and raw_endpoints:
            selected_idx = 0
            if len(raw_endpoints) > 1 and sys.stdin.isatty():
                print("Select a Host Node endpoint to pair with:")
                for idx, ep in enumerate(raw_endpoints, start=1):
                    ep_label = str(ep.get("label") or ep.get("source") or "Endpoint")
                    ep_url = str(ep.get("url") or "")
                    no_qr_note = " (link only, no QR)" if ep.get("scope") == "local" else ""
                    print(f"  [{idx}] {ep_label} — {ep_url}{no_qr_note}")
                while True:
                    try:
                        raw_choice = input(f"Choice [1-{len(raw_endpoints)}] (default 1): ").strip()
                    except EOFError:
                        raw_choice = ""
                    if not raw_choice:
                        selected_idx = 0
                        break
                    if raw_choice.isdigit():
                        parsed_idx = int(raw_choice)
                        if 1 <= parsed_idx <= len(raw_endpoints):
                            selected_idx = parsed_idx - 1
                            break
                    print(f"Please enter a number between 1 and {len(raw_endpoints)}.")

            chosen = raw_endpoints[selected_idx]
            chosen_url = str(chosen.get("url") or chosen_url)
            chosen_scope = str(chosen.get("scope") or chosen_scope)
            chosen_label = str(chosen.get("label") or "") or None
            deep_link = build_pairing_deep_link(pwa_origin, chosen_url, code)
        else:
            deep_link = str(resp["deep_link"])

        if chosen_scope == "local" or is_loopback_url(chosen_url):
            print("Open this link on this machine to pair (no QR code for localhost):")
            print(f"Pairing link:  {deep_link}")
            print(f"Host Node URL: {chosen_url}")
            print(f"Pairing Code:  {code}")
            print(f"Expires at:    {expires_at} (single-use, 5 minutes)")
            has_remote = any(ep.get("scope") != "local" for ep in raw_endpoints)
            if not has_remote and not args.host_url:
                print(
                    f"Tip: To pair from a phone, run 'tailscale serve --bg {bind_port}' (tailnet), "
                    f"'tailscale funnel --bg {bind_port}' (public), or set host = \"0.0.0.0\" in "
                    "config.toml for LAN."
                )
        else:
            header = (
                f"Scan this QR code with your phone ({chosen_label}) "
                "or open the link below to pair:"
                if chosen_label
                else "Scan this QR code with your phone or open the link below to pair:"
            )
            print(header)
            print(_render_qr_terminal(deep_link))
            print(f"Pairing link:  {deep_link}")
            print(f"Host Node URL: {chosen_url}")
            print(f"Pairing Code:  {code}")
            print(f"Expires at:    {expires_at} (single-use, 5 minutes)")
        return 0

    if args.command == "devices":
        paths = resolve_paths()
        if args.devices_command == "list":
            resp = _call_admin_socket(
                paths.admin_sock,
                {"action": "devices.list"},
                "Failed to list devices",
            )
            if resp is None:
                return 1
            devices = cast(list[dict[str, Any]], resp.get("devices", []))
            if not devices:
                print("No Paired Devices.")
                return 0
            for dev in devices:
                status_label = "revoked" if dev.get("revoked_at") else "active"
                print(
                    f"{dev['device_id']}  {dev['device_name']}  [{status_label}]  "
                    f"last_seen={dev['last_seen_at']}"
                )
            return 0

        if args.devices_command == "revoke":
            resp = _call_admin_socket(
                paths.admin_sock,
                {"action": "devices.revoke", "device_id": args.device_id},
                "Failed to revoke Paired Device",
            )
            if resp is None or not resp.get("revoked"):
                print(
                    f"Error: Paired Device '{args.device_id}' was not found.",
                    file=sys.stderr,
                )
                return 1
            print(f"Revoked Paired Device {args.device_id}")
            return 0

        if args.devices_command == "prune":
            resp = _call_admin_socket(
                paths.admin_sock,
                {"action": "devices.prune"},
                "Failed to prune revoked Paired Devices",
            )
            if resp is None:
                return 1
            deleted_count = int(resp.get("deleted_count", 0))
            label = "Paired Device" if deleted_count == 1 else "Paired Devices"
            print(f"Deleted {deleted_count} revoked {label}.")
            return 0

    if args.command == "push":
        paths = resolve_paths()
        if args.push_command == "reset-keys":
            if not args.yes:
                answer = input(
                    "Rotating VAPID keys invalidates every Push Subscription; "
                    "each device must re-enable notifications. Continue? [y/N] "
                )
                if answer.strip().lower() not in ("y", "yes"):
                    print("Aborted.")
                    return 1
            resp = _call_admin_socket(
                paths.admin_sock,
                {"action": "push.reset_keys"},
                "Failed to reset VAPID keys",
            )
            if resp is None:
                return 1
            deleted = int(resp.get("deleted_subscriptions", 0))
            print(
                f"VAPID keys reset; deleted {deleted} Push Subscription(s). "
                "New keys are generated on next use. Re-enable notifications on each device."
            )
            return 0

    if args.command == "status":
        paths = resolve_paths()
        resp = _call_admin_socket(
            paths.admin_sock,
            {"action": "diagnostics"},
            "Failed to query Host Node diagnostics",
        )
        if resp is None:
            return 1
        diag_raw = resp.get("diagnostics", {})
        if args.as_json:
            print(json.dumps(diag_raw, indent=2, sort_keys=True))
            return 0
        diag = DiagnosticsResponse.model_validate(diag_raw)
        remote_eps = [ep for ep in diag.ingress.endpoints if ep.scope != "local"]
        if remote_eps:
            ingress_summary = ", ".join(f"{ep.url} [{ep.scope}]" for ep in remote_eps)
        else:
            ingress_summary = (
                f"local-only ({diag.ingress.bind_host}:{diag.ingress.bind_port}; "
                f"tailscale={diag.ingress.tailscale_status})"
            )
        print(f"Purrcy Host Node v{diag.version} — {diag.status}")
        print(f"  Ingress:      {ingress_summary}")
        print(
            f"  SQLite:       {'ready' if diag.sqlite.ready else 'degraded'} "
            f"(schema v{diag.sqlite.schema_version})"
        )
        print(f"  Qdrant:       {'ready' if diag.qdrant.ready else 'degraded'}")
        print(
            f"  Embedder:     {'ready' if diag.embedder.ready else 'warming up'} "
            f"({diag.embedder.provider}: {diag.embedder.model_name})"
        )
        print(
            f"  SecretStore:  {'ready' if diag.secret_store.ready else 'degraded'} "
            f"({diag.secret_store.backend})"
        )
        print(
            f"  Active model: {diag.model.active_model or '(not configured)'} "
            f"[provider={diag.model.active_provider or 'none'}]"
        )
        print(
            f"  Memory queue: extraction_depth={diag.memory_queue.extraction_queue_depth}, "
            f"summarization_pending={diag.memory_queue.summarization_pending}"
        )
        lease_suffix = (
            f" [lease={diag.browser.active_lease_owner}]" if diag.browser.active_lease_owner else ""
        )
        print(
            f"  Browser:      {diag.browser.status} (channel={diag.browser.channel}){lease_suffix}"
        )
        tier3_label = "available" if diag.web.tier3_available else "unavailable"
        print(
            f"  Web:          {diag.web.search_provider} [{diag.web.search_status}] "
            f"tier3={tier3_label}"
        )
        ext = diag.extensions
        runtimes = ", ".join(
            name
            for name, available in (("npx", ext.npx_available), ("uvx", ext.uvx_available))
            if available
        )
        print(
            f"  Extensions:   skills={ext.skills_installed}, "
            f"mcp_servers={ext.mcp_installed} ({ext.mcp_enabled_servers} enabled, "
            f"{ext.mcp_tool_count} tools), runtimes={runtimes or 'none'}"
        )
        return 0

    if args.command == "web":
        paths = resolve_paths()
        cfg = load_config_readonly(paths.config_file)
        if args.web_command == "fetch":
            import time as _time

            async def _run_web_fetch() -> tuple[FetchedPage, int]:
                db = Database(paths.db_file)
                await db.open()
                started = _time.monotonic()
                try:
                    access = WebAccess(
                        config=cfg.web,
                        browser_config=cfg.browser,
                        db=db,
                    )
                    page = await access.fetch(args.url)
                finally:
                    await db.close()
                return page, int((_time.monotonic() - started) * 1000)

            page, duration_ms = asyncio.run(_run_web_fetch())
            if args.as_json:
                print(
                    json.dumps(
                        {
                            **page.to_payload(),
                            "duration_ms": duration_ms,
                            "text_preview": page.text[:500],
                        },
                        indent=2,
                        sort_keys=True,
                    )
                )
            else:
                print(
                    f"status={page.status.value} tier={page.tier} "
                    f"cached={'true' if page.cached else 'false'} duration_ms={duration_ms}"
                )
                print(f"url: {page.final_url}")
                if page.title:
                    print(f"title: {page.title}")
                if page.hint:
                    print(f"hint: {page.hint}")
                if page.text:
                    print("preview:")
                    print(page.text[:500])
            return 0 if page.status == WebStatus.OK else 1

    if args.command == "browser":
        paths = resolve_paths()
        cfg = load_config_readonly(paths.config_file)

        if args.browser_command == "install":
            result = install_browser_runtime(paths, cfg)
            if not result.ok:
                print(f"Error: {result.message}", file=sys.stderr)
                if result.hint:
                    print(f"Hint: {result.hint}", file=sys.stderr)
                return 1
            print(result.message)
            return 0

        if args.browser_command == "status":
            live_status_raw, lease_owner = _query_live_browser_diagnostics(paths.admin_sock)
            live_status = live_status_raw if live_status_raw in ("running", "handed_off") else None
            st = inspect_browser_runtime(
                paths,
                cfg,
                active_lease_owner=lease_owner,
                live_status=live_status,
            )
            if args.as_json:
                print(json.dumps(st.to_dict(), indent=2, sort_keys=True))
                return 0
            print(f"Browser Automation: {st.status}")
            print(f"  Channel:          {st.channel}")
            print(f"  Node.js:          {st.node_version or '(not found)'}")
            print(
                f"  @playwright/mcp:  {st.installed_playwright_mcp_version or '(not installed)'} "
                f"(pinned: {st.playwright_mcp_version})"
            )
            print(f"  Browser Profile:  {st.profile_dir} ({st.profile_size_bytes} bytes)")
            print(f"  Active lease:     {st.active_lease_owner or 'none'}")
            if st.install_hint:
                print(f"  Hint:             {st.install_hint}")
            return 0

        if args.browser_command == "reset-profile":
            _live_status, lease_owner = _query_live_browser_diagnostics(paths.admin_sock)
            reset_res = reset_browser_profile(
                paths,
                force=bool(args.force),
                active_lease_owner=lease_owner,
            )
            if not reset_res.ok:
                print(f"Error: {reset_res.message}", file=sys.stderr)
                return 1
            print(reset_res.message)
            return 0

        if args.browser_command == "login":
            login_res = asyncio.run(run_browser_login(paths, cfg, url=args.url))
            if not login_res.ok:
                print(f"Error: {login_res.message}", file=sys.stderr)
                return 1
            print(login_res.message)
            return 0

        return 1

    if args.command == "doctor":
        checks = run_doctor()
        if args.as_json:
            print(
                json.dumps(
                    [{"name": c.name, "status": c.status, "detail": c.detail} for c in checks],
                    indent=2,
                )
            )
        else:
            for check in checks:
                badge = check.status.upper()
                print(f"[{badge}] {check.name}: {check.detail}")
        return 0 if all(c.ok for c in checks) else 1

    if args.command == "service":
        if args.service_command == "install":
            result = install_host_service()
            if result.manager == "launchd":
                print(f"Installed launchd LaunchAgent at {result.unit_path}")
                if not result.activated:
                    print(
                        f"Note: launchctl did not complete ({result.activation_note}). "
                        "You can also run 'purrcy start' in the foreground."
                    )
            else:
                print(f"Installed systemd user unit at {result.unit_path}")
                if not result.activated:
                    print(
                        f"Note: systemctl --user did not complete ({result.activation_note}). "
                        "You can enable it manually with: "
                        "systemctl --user enable --now purrcy.service\n"
                        "On WSL2 or minimal Linux without systemd --user, "
                        "run 'purrcy start' instead."
                    )
            if result.next_step_note:
                print(result.next_step_note)
            return 0
        if args.service_command == "uninstall":
            manager, unit_path, ok, note = uninstall_host_service()
            if manager == "launchd":
                print(f"Removed launchd LaunchAgent {unit_path}")
                if not ok:
                    print(f"Note: launchctl reported: {note}")
            else:
                print(f"Removed systemd user unit {unit_path}")
                if not ok:
                    print(f"Note: systemctl --user reported: {note}")
            return 0

    if args.command == "start":
        paths = resolve_paths()
        paths.ensure_dirs()
        cfg = load_or_create_config(paths.config_file)
        app = create_app()
        server_config = uvicorn.Config(
            app,
            host=cfg.server.host,
            port=cfg.server.port,
            log_level=cfg.logging.level.lower(),
            timeout_graceful_shutdown=10,
        )
        server = uvicorn.Server(server_config)
        server.run()
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

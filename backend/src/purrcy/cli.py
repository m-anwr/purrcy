"""CLI entrypoint for the Purrcy Host Node."""

from __future__ import annotations

import argparse
import io
import json
import sys
from pathlib import Path
from typing import Any, cast

import segno
import uvicorn

from purrcy.admin_ipc import send_admin_request
from purrcy.app import create_app
from purrcy.config import load_or_create_config
from purrcy.contracts import DiagnosticsResponse, export_contracts, validate_mascot_manifest
from purrcy.ops import (
    install_systemd_service,
    run_doctor,
    uninstall_systemd_service,
)
from purrcy.paths import resolve_paths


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
        help="Verify Python/deps, SecretStore, tunnel binary, lockfile, and config validity",
    )
    doctor_parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print doctor results as JSON",
    )

    service_parser = subparsers.add_parser(
        "service",
        help="Manage the systemd --user service for the Purrcy Host Node",
    )
    service_sub = service_parser.add_subparsers(dest="service_command", required=True)
    service_sub.add_parser("install", help="Write and enable ~/.config/systemd/user/purrcy.service")
    service_sub.add_parser(
        "uninstall",
        help="Disable and remove ~/.config/systemd/user/purrcy.service",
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

    devices_parser = subparsers.add_parser("devices", help="Manage Paired Devices")
    devices_sub = devices_parser.add_subparsers(dest="devices_command", required=True)
    devices_sub.add_parser("list", help="List Paired Devices")
    revoke_parser = devices_sub.add_parser("revoke", help="Revoke a Paired Device by ID")
    revoke_parser.add_argument("device_id", type=str, help="Paired Device ID to revoke")
    devices_sub.add_parser("prune", help="Delete all revoked Paired Devices")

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
        default=Path("../assets/mascot/exported/manifest.json"),
        help="Path to assets/mascot/exported/manifest.json",
    )

    args = parser.parse_args(argv)

    if args.command == "init":
        paths = resolve_paths()
        paths.ensure_dirs()
        load_or_create_config(paths.config_file)
        print(f"Initialized config at {paths.config_file}")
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
        resp = _call_admin_socket(paths.admin_sock, req, "Failed to generate Pairing Code")
        if resp is None:
            return 1

        deep_link = str(resp["deep_link"])
        host_url = str(resp["host_url"])
        code = str(resp["code"])
        expires_at = str(resp["expires_at"])

        print("Scan this QR code with your phone or open the link below to pair:")
        print(_render_qr_terminal(deep_link))
        print(f"Pairing link: {deep_link}")
        print(f"Host Node URL: {host_url}")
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
        tunnel_url_suffix = f" ({diag.tunnel.public_url})" if diag.tunnel.public_url else ""
        print(f"Purrcy Host Node v{diag.version} — {diag.status}")
        print(f"  Tunnel:       {diag.tunnel.provider} [{diag.tunnel.status}]{tunnel_url_suffix}")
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
        return 0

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
            result = install_systemd_service()
            print(f"Installed systemd user unit at {result.unit_path}")
            if not result.systemctl_ok:
                print(
                    f"Note: systemctl --user did not complete ({result.systemctl_note}). "
                    "You can enable it manually with: systemctl --user enable --now purrcy.service"
                )
            print(
                "To keep Purrcy running after logout, enable lingering with:\n"
                f"  {result.linger_command}"
            )
            return 0
        if args.service_command == "uninstall":
            unit_path, ok, note = uninstall_systemd_service()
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

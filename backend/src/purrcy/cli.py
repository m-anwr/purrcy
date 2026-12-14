"""CLI entrypoint for the Purrcy Host Node."""

from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path
from typing import Any, cast

import segno
import uvicorn

from purrcy.admin_ipc import send_admin_request
from purrcy.app import create_app
from purrcy.config import load_or_create_config
from purrcy.contracts import export_contracts, validate_mascot_manifest
from purrcy.paths import resolve_paths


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
        try:
            resp = send_admin_request(paths.admin_sock, req)
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        if not resp.get("ok"):
            print(f"Error: {resp.get('error', 'Failed to generate Pairing Code')}", file=sys.stderr)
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
            try:
                resp = send_admin_request(paths.admin_sock, {"action": "devices.list"})
            except Exception as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            if not resp.get("ok"):
                print(f"Error: {resp.get('error', 'Failed to list devices')}", file=sys.stderr)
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
            try:
                resp = send_admin_request(
                    paths.admin_sock,
                    {"action": "devices.revoke", "device_id": args.device_id},
                )
            except Exception as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            if not resp.get("ok") or not resp.get("revoked"):
                print(
                    f"Error: Paired Device '{args.device_id}' was not found.",
                    file=sys.stderr,
                )
                return 1
            print(f"Revoked Paired Device {args.device_id}")
            return 0

    if args.command == "start":
        paths = resolve_paths()
        paths.ensure_dirs()
        cfg = load_or_create_config(paths.config_file)
        app = create_app()
        uvicorn.run(app, host=cfg.server.host, port=cfg.server.port)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

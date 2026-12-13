"""CLI entrypoint for the Purrcy Host Node."""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from purrcy.app import create_app
from purrcy.config import load_or_create_config
from purrcy.contracts import export_contracts, validate_mascot_manifest
from purrcy.paths import resolve_paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="purrcy", description="Purrcy Host Node CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("start", help="Start the Purrcy Host Node")
    subparsers.add_parser("init", help="Initialize default config.toml")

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

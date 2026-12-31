"""Dump the real public surface of the Purrcy Host Node as JSON.

Used by `website/scripts/verify-docs.mjs` to check that the hand-written
Reference pages cover every CLI subcommand/flag, `config.toml` key and
`PURRCY_*` environment variable (and nothing stale).

Run with: uv run --project ../backend python scripts/introspect_surface.py
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

import purrcy
from purrcy import cli, config

ENV_NAME_RE = re.compile(r"PURRCY_[A-Z0-9_]*[A-Z0-9]")


def capture_parser() -> argparse.ArgumentParser:
    """Build the real argparse parser by intercepting `parse_args` in `cli.main`."""
    captured: list[argparse.ArgumentParser] = []

    def fake_parse_args(self: argparse.ArgumentParser, *_a: object, **_k: object) -> None:
        captured.append(self)
        raise SystemExit(0)

    original = argparse.ArgumentParser.parse_args
    argparse.ArgumentParser.parse_args = fake_parse_args  # type: ignore[method-assign]
    try:
        try:
            cli.main([])
        except SystemExit:
            pass
    finally:
        argparse.ArgumentParser.parse_args = original  # type: ignore[method-assign]
    return captured[0]


def walk(parser: argparse.ArgumentParser, path: list[str]) -> list[dict]:
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if subs:
        out: list[dict] = []
        for name, sub in subs[0].choices.items():
            out.extend(walk(sub, [*path, name]))
        return out
    options = sorted(
        s
        for a in parser._actions
        if a.option_strings and not isinstance(a, argparse._HelpAction)
        for s in a.option_strings
    )
    positionals = [
        a.dest for a in parser._actions if not a.option_strings and a.dest != "help"
    ]
    return [{"command": " ".join(path), "positionals": positionals, "options": options}]


def config_fields() -> list[dict]:
    env_by_field = {(s, k): env for env, (s, k, _t) in config._ENV_MAP.items()}
    seeded = tomllib.loads(config.DEFAULT_CONFIG_TOML)
    fields = []
    for section, section_info in config.HostConfig.model_fields.items():
        model = section_info.annotation
        for key, info in model.model_fields.items():
            default = info.get_default(call_default_factory=True)
            fields.append(
                {
                    "section": section,
                    "key": key,
                    "default": default,
                    "seededDefault": seeded.get(section, {}).get(key),
                    "env": env_by_field.get((section, key)),
                }
            )
    return fields


def other_env_vars(mapped: set[str]) -> list[str]:
    found: set[str] = set()
    for path in Path(purrcy.__file__).parent.rglob("*.py"):
        found.update(ENV_NAME_RE.findall(path.read_text(encoding="utf-8")))
    return sorted(found - mapped)


def main() -> int:
    parser = capture_parser()
    mapped = set(config._ENV_MAP)
    surface = {
        "commands": sorted(walk(parser, []), key=lambda c: c["command"]),
        "config": config_fields(),
        "otherEnvVars": other_env_vars(mapped),
    }
    json.dump(surface, sys.stdout, indent=2, default=str)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

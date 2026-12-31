"""Shell segment parser and built-in safe-command set for the Balanced/Auto policy.

Replaces the metacharacter-rejecting allowlist matcher (ADR-0003) with per-segment
evaluation of pipelines and chains (ADR-0011). Every segment must independently
pass the built-in read-only set or the configured allowlist; a destructive-pattern
floor forces a gate regardless of allowlist. Anything unparseable gates.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from pathlib import Path

from purrcy.browser_policy import check_credential_read_path

SAFE_COMMANDS: frozenset[str] = frozenset(
    {
        # File & directory listing / reading
        "ls",
        "cat",
        "head",
        "tail",
        "tac",
        "wc",
        "stat",
        "file",
        "tree",
        "find",
        "fd",
        "realpath",
        "readlink",
        "basename",
        "dirname",
        # Text processing & comparison
        "echo",
        "printf",
        "jq",
        "rg",
        "grep",
        "egrep",
        "fgrep",
        "zgrep",
        "zcat",
        "sort",
        "uniq",
        "cut",
        "tr",
        "paste",
        "fold",
        "fmt",
        "column",
        "nl",
        "rev",
        "comm",
        "join",
        "expand",
        "unexpand",
        "diff",
        "cmp",
        "strings",
        "hexdump",
        "od",
        "pdfinfo",
        "pdftotext",
        # Checksums
        "md5sum",
        "sha1sum",
        "sha256sum",
        "sha512sum",
        "b2sum",
        "cksum",
        # Process, system & hardware inspection
        "ps",
        "pgrep",
        "pidof",
        "df",
        "du",
        "free",
        "uptime",
        "uname",
        "arch",
        "nproc",
        "hostname",
        "date",
        "cal",
        "ncal",
        "whoami",
        "id",
        "groups",
        "who",
        "w",
        "last",
        "lsblk",
        "lscpu",
        "lsusb",
        "lspci",
        "lsmod",
        "lsof",
        "journalctl",
        "systemctl",
        # Shell navigation, lookup & no-ops
        "pwd",
        "cd",
        "which",
        "whereis",
        "type",
        "sleep",
        "true",
        "false",
        "test",
        "[",
        # VCS (read-only subcommands gated in _builtin_safe)
        "git",
    }
)

_GIT_READONLY_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "status",
        "log",
        "diff",
        "show",
        "rev-parse",
        "describe",
        "ls-files",
        "ls-tree",
        "cat-file",
        "blame",
        "shortlog",
        "grep",
        "merge-base",
        "rev-list",
        "name-rev",
        "check-ignore",
    }
)
_GIT_BRANCH_LIST_FLAGS: frozenset[str] = frozenset(
    {"-a", "-r", "-v", "-vv", "--all", "--remotes", "--list", "--show-current", "--verbose"}
)
_GIT_TAG_LIST_FLAGS: frozenset[str] = frozenset({"-l", "--list", "-n", "--sort"})
_GIT_REMOTE_READONLY_SUBCOMMANDS: frozenset[str] = frozenset({"show", "get-url"})
_FIND_BLOCKED_FLAGS: frozenset[str] = frozenset(
    {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}
)
_FD_BLOCKED_FLAGS: frozenset[str] = frozenset({"-x", "--exec", "-X", "--exec-batch"})
_JOURNALCTL_BLOCKED_PREFIXES: tuple[str, ...] = (
    "--vacuum-size",
    "--vacuum-time",
    "--vacuum-files",
    "--rotate",
    "--flush",
    "--relinquish-var",
    "--sync",
    "--update-catalog",
    "--setup-keys",
)
_SYSTEMCTL_READONLY_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "status",
        "is-active",
        "is-enabled",
        "is-failed",
        "list-units",
        "list-unit-files",
        "list-timers",
        "list-sockets",
        "show",
        "cat",
        "list-dependencies",
    }
)
_SHELL_KEYWORDS: frozenset[str] = frozenset(
    {
        "for",
        "do",
        "done",
        "if",
        "then",
        "else",
        "elif",
        "fi",
        "while",
        "until",
        "case",
        "esac",
        "in",
        "select",
        "function",
        "time",
        "!",
        "{",
        "}",
    }
)

_OUTPUT_REDIRECT_OPS: frozenset[str] = frozenset({">", ">>", "2>", "2>>", "&>", "&>>"})
_DUP_REDIRECT_OPS: frozenset[str] = frozenset({">&", "2>&"})
_REDIRECT_OPS: frozenset[str] = _OUTPUT_REDIRECT_OPS | _DUP_REDIRECT_OPS | frozenset({"<"})

_WORD_BREAK = frozenset(" \t\r")
_SEGMENT_BREAK = frozenset(";\n")

# Leading per-command env overrides that cannot alter program behavior.
# Anything else (PATH, LD_PRELOAD, NODE_OPTIONS, ...) still gates.
_SAFE_ENV_VARS: frozenset[str] = frozenset(
    {
        "TZ",
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "LC_CTYPE",
        "LC_TIME",
        "LC_NUMERIC",
        "LC_COLLATE",
        "LC_MONETARY",
        "LC_MESSAGES",
        "LC_PAPER",
        "LC_NAME",
        "LC_ADDRESS",
        "LC_TELEPHONE",
        "LC_MEASUREMENT",
        "LC_IDENTIFICATION",
        "TERM",
        "COLORTERM",
        "NO_COLOR",
        "FORCE_COLOR",
        "CLICOLOR",
        "CLICOLOR_FORCE",
        "COLUMNS",
        "LINES",
        "PAGER",
        "LESS",
        "GIT_PAGER",
        "GIT_OPTIONAL_LOCKS",
        "GREP_COLORS",
        "TESSDATA_PREFIX",
    }
)

_DOLLAR_EXPANSION_STARTERS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_0123456789{(*@#?-$!"
)

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _strip_safe_env_assignments(words: list[str]) -> list[str]:
    while words and _ENV_ASSIGN_RE.match(words[0]):
        name = words[0].split("=", 1)[0]
        if name not in _SAFE_ENV_VARS:
            break
        words = words[1:]
    return words


def _tokenize_segments(command: str) -> list[list[str]] | None:
    """Split a command into segments of shell tokens, or None when it must gate.

    Redirect operators appear as standalone tokens followed by their target.
    Unquoted ``$`` expansion, backticks, subshells, background ``&``, and
    heredocs return None (gate). Single-quoted text is fully literal.
    """
    segments: list[list[str]] = []
    tokens: list[str] = []
    current: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(command)

    def flush_word() -> None:
        if current:
            tokens.append("".join(current))
            current.clear()

    def flush_segment() -> None:
        flush_word()
        if tokens:
            segments.append(list(tokens))
            tokens.clear()

    while i < n:
        ch = command[i]
        if in_single:
            if ch == "'":
                in_single = False
            else:
                current.append(ch)
            i += 1
            continue
        if in_double:
            if ch == '"':
                in_double = False
                i += 1
                continue
            if ch == "`":
                return None
            if ch == "$":
                next_ch = command[i + 1] if i + 1 < n else ""
                if next_ch in _DOLLAR_EXPANSION_STARTERS:
                    return None
                current.append(ch)
                i += 1
                continue
            if ch == "\\" and i + 1 < n and command[i + 1] in '"\\$`':
                current.append(command[i + 1])
                i += 2
                continue
            current.append(ch)
            i += 1
            continue
        # Unquoted context.
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            current.append(command[i + 1])
            i += 2
            continue
        if ch in "$`":
            return None
        if ch in "(){}":
            return None
        if ch in _SEGMENT_BREAK:
            flush_segment()
            i += 1
            continue
        if ch == "|":
            flush_segment()
            i += 2 if i + 1 < n and command[i + 1] == "|" else 1
            continue
        if ch == "&":
            if i + 1 < n and command[i + 1] == "&":
                flush_segment()
                i += 2
                continue
            if i + 1 < n and command[i + 1] == ">":
                flush_word()
                op = "&>"
                i += 2
                if i < n and command[i] == ">":
                    op = "&>>"
                    i += 1
                tokens.append(op)
                continue
            return None  # background execution
        if ch in "<>":
            fd = ""
            if current and "".join(current).isdigit():
                fd = "".join(current)
                current.clear()
            flush_word()
            op = ch
            if i + 1 < n and command[i + 1] == ch:
                op += ch
                i += 1
            if op == "<<":
                return None  # heredoc
            if i + 1 < n and command[i + 1] == "&" and ch == ">":
                tokens.append(f"{fd}>&")
                i += 2
                continue
            tokens.append(f"{fd}{op}")
            i += 1
            continue
        if ch in _WORD_BREAK:
            flush_word()
            i += 1
            continue
        current.append(ch)
        i += 1

    if in_single or in_double:
        return None
    flush_segment()
    return segments


def _is_rm_recursive_force(words: Sequence[str]) -> bool:
    if not words or words[0] != "rm":
        return False
    recursive = False
    force = False
    for arg in words[1:]:
        if arg == "--recursive":
            recursive = True
        elif arg == "--force":
            force = True
        elif arg.startswith("-") and not arg.startswith("--"):
            recursive = recursive or "r" in arg or "R" in arg
            force = force or "f" in arg
    return recursive and force


def _matches_floor(words: Sequence[str], *, scratch_dir: Path, working_dir: Path) -> bool:
    """Return True when a segment matches the destructive/privilege floor (forces a gate)."""
    if not words:
        return True
    cmd = words[0]
    if cmd in ("sudo", "doas", "dd"):
        return True
    if (
        cmd == "git"
        and len(words) >= 2
        and words[1] == "push"
        and any(
            a in ("-f", "--force", "--force-with-lease") or a.startswith("--force=")
            for a in words[2:]
        )
    ):
        return True
    if _is_rm_recursive_force(words):
        targets = [a for a in words[1:] if not a.startswith("-")]
        if not targets:
            return True
        for target in targets:
            candidate = Path(target).expanduser()
            if not candidate.is_absolute():
                candidate = working_dir / candidate
            resolved = candidate.resolve()
            if not (resolved == scratch_dir or resolved.is_relative_to(scratch_dir)):
                return True
    return False


def _has_sort_output_flag(args: Sequence[str]) -> bool:
    for arg in args:
        if arg == "--":
            break
        if arg == "-o" or arg == "--output" or arg.startswith("--output="):
            return True
        if arg.startswith("-") and not arg.startswith("--") and "o" in arg[1:]:
            return True
    return False


def _uniq_has_output_file(args: Sequence[str]) -> bool:
    """Return True when uniq is given both INPUT and OUTPUT positional files."""
    positional = 0
    skip_next = False
    after_double_dash = False
    value_flags = {"-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars"}
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if after_double_dash:
            positional += 1
            continue
        if arg == "--":
            after_double_dash = True
            continue
        if arg in value_flags:
            skip_next = True
            continue
        if arg.startswith("-") and arg != "-":
            continue
        positional += 1
    return positional >= 2


def _builtin_safe(words: Sequence[str]) -> bool:
    cmd = words[0]
    if cmd not in SAFE_COMMANDS:
        return False
    args = words[1:]
    if cmd == "git":
        if not args:
            return False
        sub = args[0]
        if sub in _GIT_READONLY_SUBCOMMANDS:
            return True
        if sub == "branch":
            return all(a in _GIT_BRANCH_LIST_FLAGS for a in args[1:])
        if sub == "tag":
            return not args[1:] or all(
                a in _GIT_TAG_LIST_FLAGS or a.startswith("--sort=") for a in args[1:]
            )
        if sub == "remote":
            if not args[1:] or all(a in ("-v", "--verbose") for a in args[1:]):
                return True
            return args[1] in _GIT_REMOTE_READONLY_SUBCOMMANDS
        return False
    if cmd == "find":
        return not any(a in _FIND_BLOCKED_FLAGS for a in args)
    if cmd == "fd":
        return not any(
            a in _FD_BLOCKED_FLAGS
            or a.startswith("--exec=")
            or a.startswith("--exec-batch=")
            for a in args
        )
    if cmd == "sort":
        return not _has_sort_output_flag(args)
    if cmd == "uniq":
        return not _uniq_has_output_file(args)
    if cmd == "date":
        return not any(a in ("-s", "--set") or a.startswith("--set=") for a in args)
    if cmd == "rg":
        return not any(
            a in ("--pre", "--hostname-bin")
            or a.startswith("--pre=")
            or a.startswith("--hostname-bin=")
            for a in args
        )
    if cmd == "journalctl":
        return not any(
            a == prefix or a.startswith(f"{prefix}=")
            for a in args
            for prefix in _JOURNALCTL_BLOCKED_PREFIXES
        )
    if cmd == "systemctl":
        sub = next((a for a in args if not a.startswith("-")), None)
        return sub in _SYSTEMCTL_READONLY_SUBCOMMANDS
    if cmd == "pdftotext":
        positionals = [a for a in args if not a.startswith("-") or a == "-"]
        return len(positionals) >= 2 and positionals[-1] == "-"
    return True


def _allowlisted(words: Sequence[str], allowlist_prefixes: Sequence[str]) -> bool:
    for raw_prefix in allowlist_prefixes:
        prefix_str = raw_prefix.strip()
        if not prefix_str:
            continue
        try:
            prefix_tokens = shlex.split(prefix_str)
        except ValueError:
            continue
        if not prefix_tokens or len(words) < len(prefix_tokens):
            continue
        if list(words[: len(prefix_tokens)]) == prefix_tokens:
            return True
    return False


def _redirects_safe(
    redirects: Sequence[tuple[str, str]],
    *,
    scratch_dir: Path,
    working_dir: Path,
) -> bool:
    for op, target in redirects:
        if op in _DUP_REDIRECT_OPS:
            if target not in ("1", "2"):
                return False
            continue
        if op == "<":
            candidate = Path(target).expanduser()
            if not candidate.is_absolute():
                candidate = working_dir / candidate
            if check_credential_read_path(candidate.resolve()) is not None:
                return False
            continue
        # Output redirection: free only into the Scratch Directory or /dev/null.
        if target == "/dev/null":
            continue
        candidate = Path(target).expanduser()
        if not candidate.is_absolute():
            candidate = working_dir / candidate
        resolved = candidate.resolve()
        if not (resolved == scratch_dir or resolved.is_relative_to(scratch_dir)):
            return False
    return True


def shell_needs_gate(
    command: str,
    *,
    allowlist_prefixes: Sequence[str],
    scratch_dir: Path,
    working_dir: Path,
    extra_prefixes: Sequence[str] = (),
) -> bool:
    """Return True when a shell command must open an Approval Gate at Balanced/Auto.

    Every segment of a pipeline or chain must independently be built-in safe or
    allowlisted (including Standing Approval / Turn Grant prefixes passed via
    ``extra_prefixes``); the destructive floor and non-scratch output
    redirections force a gate even for allowlisted commands. Unparseable input
    gates.
    """
    stripped = command.strip()
    if not stripped:
        return True
    segments = _tokenize_segments(stripped)
    if not segments:
        return True
    prefixes = [*allowlist_prefixes, *extra_prefixes]
    for tokens in segments:
        words: list[str] = []
        redirects: list[tuple[str, str]] = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok in _REDIRECT_OPS:
                if i + 1 >= len(tokens):
                    return True
                redirects.append((tok, tokens[i + 1]))
                i += 2
                continue
            words.append(tok)
            i += 1
        words = _strip_safe_env_assignments(words)
        if not words:
            continue  # bare safe env assignments are a no-op in a fresh shell
        if _matches_floor(words, scratch_dir=scratch_dir, working_dir=working_dir):
            return True
        if not _redirects_safe(redirects, scratch_dir=scratch_dir, working_dir=working_dir):
            return True
        if not (_builtin_safe(words) or _allowlisted(words, prefixes)):
            return True
    return False


_SUBCOMMAND_TOOLS: frozenset[str] = frozenset(
    {
        "git",
        "npm",
        "pnpm",
        "yarn",
        "cargo",
        "docker",
        "kubectl",
        "uv",
        "pip",
        "brew",
        "gh",
        "systemctl",
    }
)


def _segment_prefix(words: Sequence[str]) -> str | None:
    if not words:
        return None
    cmd = words[0]
    if cmd in _SHELL_KEYWORDS or _ENV_ASSIGN_RE.match(cmd):
        return None
    if cmd in _SUBCOMMAND_TOOLS and len(words) > 1 and not words[1].startswith("-"):
        return f"{cmd} {words[1]}"
    return cmd


def command_prefix(command: str) -> str | None:
    """Extract the Standing Approval prefix for a command (cmd, or cmd + subcommand)."""
    stripped = command.strip()
    if not stripped:
        return None
    try:
        tokens = shlex.split(stripped)
    except ValueError:
        return None
    return _segment_prefix(_strip_safe_env_assignments(tokens))


def shell_gated_prefixes(
    command: str,
    *,
    allowlist_prefixes: Sequence[str],
    scratch_dir: Path,
    working_dir: Path,
    extra_prefixes: Sequence[str] = (),
) -> list[str] | None:
    """Return unique command prefixes for segments that still gate, or None if ungrantable.

    Returns ``None`` when the command is unparseable, hits the destructive floor,
    has an unsafe output redirect, or contains an ungrantable segment (e.g. a
    shell keyword or unsafe env assignment). Returns ``[]`` when nothing gates.
    """
    stripped = command.strip()
    if not stripped:
        return None
    segments = _tokenize_segments(stripped)
    if not segments:
        return None
    prefixes = [*allowlist_prefixes, *extra_prefixes]
    missing: list[str] = []
    seen: set[str] = set()
    for tokens in segments:
        words: list[str] = []
        redirects: list[tuple[str, str]] = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok in _REDIRECT_OPS:
                if i + 1 >= len(tokens):
                    return None
                redirects.append((tok, tokens[i + 1]))
                i += 2
                continue
            words.append(tok)
            i += 1
        words = _strip_safe_env_assignments(words)
        if not words:
            continue
        if _matches_floor(words, scratch_dir=scratch_dir, working_dir=working_dir):
            return None
        if not _redirects_safe(redirects, scratch_dir=scratch_dir, working_dir=working_dir):
            return None
        if _builtin_safe(words) or _allowlisted(words, prefixes):
            continue
        prefix = _segment_prefix(words)
        if prefix is None:
            return None
        if prefix not in seen:
            seen.add(prefix)
            missing.append(prefix)
    return missing


def shell_matches_floor(command: str, *, scratch_dir: Path, working_dir: Path) -> bool:
    """Return True when any segment matches the destructive floor (or is unparseable)."""
    segments = _tokenize_segments(command.strip())
    if not segments:
        return True
    for tokens in segments:
        words = [t for t in tokens if t not in _REDIRECT_OPS]
        if _matches_floor(words, scratch_dir=scratch_dir, working_dir=working_dir):
            return True
    return False

"""Tests for Autonomy Levels, Scratch Directory, path zones, and the shell segment parser."""

from __future__ import annotations

import json
import stat
from pathlib import Path

from purrcy.autonomy import (
    DEFAULT_AUTONOMY_LEVEL,
    classify_path,
    ensure_scratch_dir,
    get_autonomy_level,
    resolve_scratch_dir,
    set_autonomy_level,
)
from purrcy.browser_policy import check_credential_read_path
from purrcy.config import ToolsConfig
from purrcy.db import Database
from purrcy.paths import resolve_paths
from purrcy.shell_policy import shell_needs_gate
from purrcy.tools import LocalToolRunner


def _runner(tmp_path: Path, *, allowlist: list[str] | None = None) -> LocalToolRunner:
    paths = resolve_paths({"PURRCY_HOME": str(tmp_path / "purrcy_home")})
    paths.ensure_dirs()
    work_dir = tmp_path / "work"
    work_dir.mkdir(exist_ok=True)
    return LocalToolRunner(
        db=Database(paths.db_file),
        config=ToolsConfig(
            default_working_dir=str(work_dir),
            shell_allowlist_prefixes=allowlist or [],
        ),
        paths=paths,
        scratch_dir=tmp_path / "scratch",
        env={},
    )


# --- Autonomy Level setting ---


async def test_autonomy_level_defaults_to_balanced_and_round_trips(tmp_path: Path) -> None:
    paths = resolve_paths({"PURRCY_HOME": str(tmp_path / "purrcy_home")})
    paths.ensure_dirs()
    db = Database(paths.db_file)
    await db.open()
    try:
        level, updated_at = await get_autonomy_level(db)
        assert level == DEFAULT_AUTONOMY_LEVEL == "balanced"
        assert updated_at is None

        now = await set_autonomy_level(db, "careful")
        level, updated_at = await get_autonomy_level(db)
        assert level == "careful"
        assert updated_at == now
    finally:
        await db.close()


async def test_runner_refreshes_autonomy_level_from_db(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    await runner._db.open()  # pyright: ignore[reportPrivateUsage]
    try:
        assert runner.autonomy_level == "balanced"
        await set_autonomy_level(runner._db, "careful")  # pyright: ignore[reportPrivateUsage]
        assert await runner.refresh_autonomy_level() == "careful"
        assert runner.autonomy_level == "careful"
    finally:
        await runner._db.close()  # pyright: ignore[reportPrivateUsage]


# --- Scratch Directory ---


def test_scratch_dir_resolution_and_permissions(tmp_path: Path) -> None:
    assert (
        resolve_scratch_dir({"PURRCY_SCRATCH_DIR": str(tmp_path / "s")})
        == (tmp_path / "s").resolve()
    )
    assert resolve_scratch_dir({}).name.startswith("purrcy-")

    scratch = tmp_path / "scratch"
    ensure_scratch_dir(scratch)
    assert stat.S_IMODE(scratch.stat().st_mode) == 0o700
    ensure_scratch_dir(scratch)  # idempotent


# --- Path zones ---


def test_classify_path_zones(tmp_path: Path) -> None:
    paths = resolve_paths({"PURRCY_HOME": str(tmp_path / "purrcy_home")})
    scratch = tmp_path / "scratch"
    home = tmp_path / "home"

    def zone(p: Path) -> str:
        return classify_path(p, scratch_dir=scratch, host_paths=paths, home_dir=home)

    assert zone(scratch / "out.txt") == "scratch"
    assert zone(paths.config_file) == "config_file"
    assert zone(paths.db_file) == "purrcy_protected"
    assert zone(paths.browser_profile_dir / "Cookies") == "purrcy_protected"
    assert zone(paths.skills_dir / "x" / "SKILL.md") == "purrcy_protected"
    assert zone(paths.logs_dir / "purrcy.log") == "purrcy_readable"
    assert zone(home / ".ssh" / "id_rsa") == "credential"
    assert zone(tmp_path / "elsewhere.txt") == "other"


def test_credential_read_block(tmp_path: Path) -> None:
    home = tmp_path / "home"
    assert check_credential_read_path(home / ".ssh" / "id_rsa", home_dir=home) is not None
    assert check_credential_read_path(Path("/etc/shadow")) is not None
    assert check_credential_read_path(home / "notes.txt", home_dir=home) is None
    # Purrcy's own dirs are zone-gated, not credential-hard-blocked.
    paths = resolve_paths({"PURRCY_HOME": str(tmp_path / "purrcy_home")})
    assert check_credential_read_path(paths.config_file, home_dir=home) is None


# --- Runner gate policy per level ---


async def test_file_write_scratch_free_at_balanced_gated_at_careful(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    await runner._db.open()  # pyright: ignore[reportPrivateUsage]
    try:
        scratch_file = {"path": str(runner.scratch_dir / "note.txt"), "content": "hi"}
        outside_file = {"path": str(tmp_path / "work" / "note.txt"), "content": "hi"}

        assert runner.needs_approval("file_write", scratch_file) is False
        assert runner.needs_approval("file_write", outside_file) is True

        await set_autonomy_level(runner._db, "careful")  # pyright: ignore[reportPrivateUsage]
        await runner.refresh_autonomy_level()
        assert runner.needs_approval("file_write", scratch_file) is True
    finally:
        await runner._db.close()  # pyright: ignore[reportPrivateUsage]


async def test_protected_reads_gate_at_balanced_free_at_careful(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    await runner._db.open()  # pyright: ignore[reportPrivateUsage]
    try:
        assert runner._paths is not None  # pyright: ignore[reportPrivateUsage]
        db_read = {"path": str(runner._paths.db_file)}  # pyright: ignore[reportPrivateUsage]
        config_read = {"path": str(runner._paths.config_file)}  # pyright: ignore[reportPrivateUsage]
        normal_read = {"path": str(tmp_path / "work" / "notes.txt")}

        assert runner.needs_approval("file_read", db_read) is True
        assert runner.needs_approval("file_list", {"path": str(runner._paths.data_dir)}) is True  # pyright: ignore[reportPrivateUsage]
        assert runner.needs_approval("file_read", config_read) is False
        assert runner.needs_approval("file_read", normal_read) is False

        await set_autonomy_level(runner._db, "careful")  # pyright: ignore[reportPrivateUsage]
        await runner.refresh_autonomy_level()
        assert runner.needs_approval("file_read", db_read) is False
    finally:
        await runner._db.close()  # pyright: ignore[reportPrivateUsage]


def test_credential_reads_hard_blocked_at_every_level(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    block = runner.check_pre_approval_block("file_read", {"path": "~/.ssh/id_rsa"})
    assert block is not None
    assert "blocked_credential_path" in block
    block = runner.check_pre_approval_block("file_list", {"path": "~/.aws"})
    assert block is not None
    assert runner.check_pre_approval_block("file_read", {"path": "notes.txt"}) is None


async def test_shell_safe_chain_free_at_balanced_gated_at_careful(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    await runner._db.open()  # pyright: ignore[reportPrivateUsage]
    try:
        chain = {"command": "ls | head -5 && git status"}
        assert runner.needs_approval("shell_run", chain) is False
        assert runner.needs_approval("shell_run", {"command": "touch x"}) is True

        await set_autonomy_level(runner._db, "careful")  # pyright: ignore[reportPrivateUsage]
        await runner.refresh_autonomy_level()
        assert runner.needs_approval("shell_run", chain) is True
    finally:
        await runner._db.close()  # pyright: ignore[reportPrivateUsage]


# --- Shell segment parser ---


def _gate(command: str, tmp_path: Path, *, allowlist: list[str] | None = None) -> bool:
    return shell_needs_gate(
        command,
        allowlist_prefixes=allowlist or [],
        scratch_dir=tmp_path / "scratch",
        working_dir=tmp_path / "work",
    )


def test_parser_safe_commands_and_chains(tmp_path: Path) -> None:
    assert _gate("ls -la", tmp_path) is False
    assert _gate("ls | head -5", tmp_path) is False
    assert _gate("cat a.txt | grep foo | wc -l", tmp_path) is False
    assert _gate("git status && git diff", tmp_path) is False
    assert _gate("git log --oneline -5", tmp_path) is False
    assert _gate("git branch -a", tmp_path) is False
    assert _gate("find . -name '*.py'", tmp_path) is False
    assert _gate("ps aux | grep purrcy", tmp_path) is False
    assert _gate("ls\npwd", tmp_path) is False
    assert _gate("echo hello", tmp_path) is False
    assert (
        _gate("printf '%s\\n' hello | sort -u | uniq -c | cut -d' ' -f1 | tr a-z A-Z", tmp_path)
        is False
    )
    assert _gate("cd /tmp && sleep 1 && pgrep -af purrcy", tmp_path) is False
    assert _gate("stat foo.txt && file foo.txt && sha256sum foo.txt", tmp_path) is False
    assert _gate("free -h && uptime && nproc && lscpu", tmp_path) is False
    assert _gate("fd -e py .", tmp_path) is False
    assert _gate("git rev-parse HEAD && git tag -l && git remote -v", tmp_path) is False
    assert _gate("systemctl --user status purrcy && journalctl -u purrcy -n 50", tmp_path) is False
    assert (
        _gate(
            "mytool tasks list 2>&1 | jq -r '.tasks[]?' | head -20", tmp_path, allowlist=["mytool"]
        )
        is False
    )
    assert _gate("echo hi > ~/notes.txt", tmp_path) is True


def test_parser_gates_unsafe_segments(tmp_path: Path) -> None:
    assert _gate("ls; rm -rf /", tmp_path) is True
    assert _gate("ls | sh", tmp_path) is True
    assert _gate("cat $(evil)", tmp_path) is True
    assert _gate("cat `evil`", tmp_path) is True
    assert _gate('cat "$HOME/x"', tmp_path) is True
    assert _gate("ls & ", tmp_path) is True
    assert _gate("(ls)", tmp_path) is True
    assert _gate("cat <<EOF", tmp_path) is True
    assert _gate("git commit -m x", tmp_path) is True
    assert _gate("git push", tmp_path) is True
    assert _gate("git branch -D feature", tmp_path) is True
    assert _gate("find . -delete", tmp_path) is True
    assert _gate("find . -exec rm {} ;", tmp_path) is True
    assert _gate("date -s '2020-01-01'", tmp_path) is True
    assert _gate("rg --pre evil pattern", tmp_path) is True
    assert _gate("sort -o out.txt in.txt", tmp_path) is True
    assert _gate("sort -uo out.txt in.txt", tmp_path) is True
    assert _gate("sort --output=out.txt in.txt", tmp_path) is True
    assert _gate("uniq in.txt out.txt", tmp_path) is True
    assert _gate("fd -e py -x rm", tmp_path) is True
    assert _gate("fd --exec=rm .", tmp_path) is True
    assert _gate("git tag v1.0", tmp_path) is True
    assert _gate("git remote add evil https://evil.example", tmp_path) is True
    assert _gate("systemctl restart purrcy", tmp_path) is True
    assert _gate("journalctl --vacuum-time=1d", tmp_path) is True
    assert _gate("sed -i 's/a/b/' file.txt", tmp_path) is True
    assert _gate("FOO=bar ls", tmp_path) is True
    assert _gate("", tmp_path) is True
    assert _gate("ls 'unterminated", tmp_path) is True


def test_command_prefix_rejects_shell_keywords() -> None:
    from purrcy.shell_policy import command_prefix

    for kw in ("for", "do", "done", "if", "then", "fi", "while"):
        assert command_prefix(f"{kw} x in 1 2") is None
    assert command_prefix("git commit -m hi") == "git commit"
    assert command_prefix("sqlite3 app.db 'SELECT 1'") == "sqlite3"


def test_parser_quoting_keeps_operators_literal(tmp_path: Path) -> None:
    assert _gate("grep 'a && b' file.txt", tmp_path) is False
    assert _gate('grep "a; b" file.txt', tmp_path) is False
    assert _gate("grep 'cost$' file.txt", tmp_path) is False
    assert _gate("ls a\\;b", tmp_path) is False


def test_parser_safe_env_overrides(tmp_path: Path) -> None:
    assert _gate("TZ=Africa/Cairo date '+%Y-%m-%d %A %H:%M %Z'", tmp_path) is False
    assert _gate("date '+%Y-%m-%d %H:%M:%S %Z'; TZ=Africa/Cairo date '+%A'", tmp_path) is False
    assert _gate("LC_ALL=C grep foo file.txt", tmp_path) is False
    assert _gate("NO_COLOR=1 ls", tmp_path) is False
    assert _gate("TZ=UTC", tmp_path) is False
    # Behavior-altering or unknown env overrides still gate.
    assert _gate("LD_PRELOAD=evil.so ls", tmp_path) is True
    assert _gate("PATH=/evil ls", tmp_path) is True
    assert _gate("NODE_OPTIONS=--require evil.js ls", tmp_path) is True
    assert _gate("FOO=bar ls", tmp_path) is True
    assert _gate("TZ=x sudo ls", tmp_path) is True


def test_parser_redirections(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    assert _gate(f"ls > {scratch / 'out.txt'}", tmp_path) is False
    assert _gate(f"ls 2> {scratch / 'err.txt'}", tmp_path) is False
    assert _gate("ls 2>&1 | head", tmp_path) is False
    assert _gate("ls > /dev/null", tmp_path) is False
    assert _gate("ls > /tmp/elsewhere.txt", tmp_path) is True
    assert _gate("ls > out.txt", tmp_path) is True
    assert _gate("cat < notes.txt", tmp_path) is False
    assert _gate("cat < ~/.ssh/id_rsa", tmp_path) is True


def test_parser_allowlist_segments_and_floor(tmp_path: Path) -> None:
    assert _gate("echo hi && echo there", tmp_path, allowlist=["echo"]) is False
    assert _gate("echo hi && touch x", tmp_path, allowlist=["echo"]) is True
    # Floor forces a gate even when allowlisted.
    assert _gate("sudo ls", tmp_path, allowlist=["sudo"]) is True
    assert _gate("rm -rf /", tmp_path, allowlist=["rm"]) is True
    assert _gate("git push --force", tmp_path, allowlist=["git"]) is True
    assert _gate("dd if=/dev/zero of=/dev/sda", tmp_path, allowlist=["dd"]) is True
    scratch = tmp_path / "scratch"
    assert _gate(f"rm -rf {scratch / 'old'}", tmp_path, allowlist=["rm"]) is False


def test_parser_output_redirect_gates_even_allowlisted(tmp_path: Path) -> None:
    assert _gate("echo hi > ~/notes.txt", tmp_path, allowlist=["echo"]) is True
    scratch = tmp_path / "scratch"
    assert _gate(f"echo hi > {scratch / 'x.txt'}", tmp_path, allowlist=["echo"]) is False


def test_scratch_prompt_block_mentions_path(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    block = runner.scratch_prompt_block()
    assert str(runner.scratch_dir) in block
    assert json.dumps(block)  # plain text, serializable


# --- Standing Approvals and Turn Grants ---


async def test_standing_approval_crud_and_shell_origin(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    await runner._db.open()  # pyright: ignore[reportPrivateUsage]
    try:
        from purrcy.autonomy import add_standing_approval, remove_standing_approval

        args = {"command": "touch out.txt"}
        assert runner.needs_approval("shell_run", args) is True

        item = runner.standing_grant_for("shell_run", args)
        assert item is not None and item.kind == "shell_prefix" and item.value == "touch"
        await add_standing_approval(runner._db, item)  # pyright: ignore[reportPrivateUsage]
        await runner.refresh_autonomy_level()

        needs, origin = runner.gate_decision("shell_run", args)
        assert needs is False and origin == "standing_approval"
        # Floor still gates even with a standing approval.
        assert runner.needs_approval("shell_run", {"command": "sudo touch x"}) is True

        await remove_standing_approval(runner._db, "shell_prefix", "touch")  # pyright: ignore[reportPrivateUsage]
        await runner.refresh_autonomy_level()
        assert runner.needs_approval("shell_run", args) is True
    finally:
        await runner._db.close()  # pyright: ignore[reportPrivateUsage]


async def test_turn_grant_scoped_to_context(tmp_path: Path) -> None:
    from purrcy.browser_policy import BrowserExecutionContext

    runner = _runner(tmp_path)
    await runner._db.open()  # pyright: ignore[reportPrivateUsage]
    try:
        args = {"command": "touch out.txt"}
        key = runner.turn_grant_key("shell_run", args)
        assert key == "shell:touch"

        ctx = BrowserExecutionContext()
        assert runner.gate_decision("shell_run", args, browser_context=ctx) == (True, "user")
        ctx.local_turn_grants.add(key)
        assert runner.gate_decision("shell_run", args, browser_context=ctx) == (
            False,
            "turn_grant",
        )
        # A fresh context (next Turn) has no grant.
        assert runner.needs_approval("shell_run", args) is True
    finally:
        await runner._db.close()  # pyright: ignore[reportPrivateUsage]


async def test_write_grants_and_protected_floor(tmp_path: Path) -> None:
    from purrcy.autonomy import add_standing_approval

    runner = _runner(tmp_path)
    await runner._db.open()  # pyright: ignore[reportPrivateUsage]
    try:
        target = tmp_path / "work" / "sub" / "note.txt"
        args = {"path": str(target), "content": "x"}
        item = runner.standing_grant_for("file_write", args)
        assert item is not None and item.kind == "write_path"
        assert item.value == str(target.parent)

        await add_standing_approval(runner._db, item)  # pyright: ignore[reportPrivateUsage]
        await runner.refresh_autonomy_level()
        assert runner.gate_decision("file_write", args) == (False, "standing_approval")
        sibling = {"path": str(tmp_path / "work" / "other.txt"), "content": "x"}
        assert runner.needs_approval("file_write", sibling) is True

        # Protected paths never offer grants and stay gated.
        assert runner._paths is not None  # pyright: ignore[reportPrivateUsage]
        protected = {"path": str(runner._paths.config_file), "content": "x"}  # pyright: ignore[reportPrivateUsage]
        assert runner.standing_grant_for("file_write", protected) is None
        assert runner.grant_labels("file_write", protected) == (None, None)
        assert runner.is_hard_floor("file_write", protected) is True
    finally:
        await runner._db.close()  # pyright: ignore[reportPrivateUsage]


def test_grant_labels_suppressed_for_floor_commands(tmp_path: Path) -> None:
    runner = _runner(tmp_path)
    assert runner.grant_labels("shell_run", {"command": "sudo ls"}) == (None, None)
    assert runner.grant_labels("shell_run", {"command": "touch x"}) == (
        "Always allow `touch`",
        "Allow for this task",
    )
    assert runner.grant_labels("shell_run", {"command": "git commit -m x"}) == (
        "Always allow `git commit`",
        "Allow for this task",
    )
    assert runner.grant_labels("skill_install", {"name": "x"}) == (None, None)


def test_hard_floor_classification(tmp_path: Path) -> None:
    from purrcy.browser_policy import BrowserExecutionContext

    runner = _runner(tmp_path)
    assert runner.is_hard_floor("shell_run", {"command": "sudo ls"}) is True
    assert runner.is_hard_floor("shell_run", {"command": "touch x"}) is False
    assert runner.is_hard_floor("skill_install", {"name": "x"}) is True
    tainted = BrowserExecutionContext()
    tainted.mark_web_tainted()
    assert runner.is_hard_floor("shell_run", {"command": "touch x"}, tainted) is True


# --- Approval Judge ---


def test_judge_verdict_parsing() -> None:
    from purrcy.approval_judge import _parse_verdict  # pyright: ignore[reportPrivateUsage]

    assert _parse_verdict('{"verdict": "allow", "reason": "matches intent"}') == (
        True,
        "matches intent",
    )
    assert _parse_verdict('```json\n{"verdict": "ask", "reason": "unsure"}\n```')[0] is False
    assert _parse_verdict("not json")[0] is False
    assert _parse_verdict('{"verdict": "reject"}')[0] is False
    assert _parse_verdict('{"verdict": "ALLOW"}')[0] is True


async def test_judge_timeout_and_error_fall_back_to_ask() -> None:
    import asyncio

    from purrcy.approval_judge import judge_action

    class _SlowRouter:
        async def complete(self, role: str, messages: list[dict[str, str]]) -> str:
            await asyncio.sleep(10)
            return '{"verdict": "allow"}'

    class _BrokenRouter:
        async def complete(self, role: str, messages: list[dict[str, str]]) -> str:
            raise RuntimeError("provider down")

    import purrcy.approval_judge as judge_mod

    original = judge_mod.JUDGE_TIMEOUT_SECONDS
    judge_mod.JUDGE_TIMEOUT_SECONDS = 0.05
    try:
        allow, reason = await judge_action(
            router=_SlowRouter(),  # pyright: ignore[reportArgumentType]
            tool_name="shell_run",
            args={"command": "touch x"},
            intent_text="create a file",
        )
        assert allow is False and "timed out" in reason
    finally:
        judge_mod.JUDGE_TIMEOUT_SECONDS = original

    allow, reason = await judge_action(
        router=_BrokenRouter(),  # pyright: ignore[reportArgumentType]
        tool_name="shell_run",
        args={"command": "touch x"},
        intent_text="create a file",
    )
    assert allow is False and "unavailable" in reason


def test_shell_literal_dollar_in_double_quotes_and_pdf_tools(tmp_path: Path) -> None:
    from purrcy.shell_policy import shell_matches_floor, shell_needs_gate

    scratch = tmp_path / "scratch"
    scratch.mkdir()

    # Literal regex end-of-line anchor `$` before closing `"` must not trigger expansion gating
    assert not shell_needs_gate(
        'grep -v "^\\s*$" notes.txt | head -80',
        allowlist_prefixes=[],
        scratch_dir=scratch,
        working_dir=tmp_path,
    )
    # Actual parameter / command expansions inside double quotes still gate
    assert shell_needs_gate(
        'echo "$HOME"',
        allowlist_prefixes=[],
        scratch_dir=scratch,
        working_dir=tmp_path,
    )
    assert shell_needs_gate(
        'echo "$(id)"',
        allowlist_prefixes=[],
        scratch_dir=scratch,
        working_dir=tmp_path,
    )
    # pdfinfo and stdout-only pdftotext are read-only safe; writing to a file still gates
    assert not shell_needs_gate(
        "pdfinfo sample.pdf && pdftotext sample.pdf - | head -40",
        allowlist_prefixes=[],
        scratch_dir=scratch,
        working_dir=tmp_path,
    )
    assert shell_needs_gate(
        "pdftotext sample.pdf out.txt",
        allowlist_prefixes=[],
        scratch_dir=scratch,
        working_dir=tmp_path,
    )
    # Complex OCR chain in scratch dir must not falsely trip the hard floor
    ocr_cmd = (
        f"cd {scratch} && pdftoppm -r 450 -gray -png -f 8 -l 8 /tmp/in.pdf h8 "
        f"&& TESSDATA_PREFIX={scratch}/td tesseract h8-08.png stdout -l eng --psm 11 2>/dev/null "
        f'| grep -v "^\\s*$" | head -80'
    )
    assert not shell_matches_floor(ocr_cmd, scratch_dir=scratch, working_dir=tmp_path)


def test_chained_shell_grants_single_and_multi_command(tmp_path: Path) -> None:
    from purrcy.browser_policy import BrowserExecutionContext

    runner = _runner(tmp_path)
    scratch = runner.scratch_dir

    # Single non-safe command in a chain with safe `cd` and `head` offers both standing + task grant
    single_chain = f"cd {scratch} && pdftoppm -png /tmp/in.pdf p1 | head -20"
    standing_label, task_label = runner.grant_labels("shell_run", {"command": single_chain})
    assert standing_label == "Always allow `pdftoppm`"
    assert task_label == "Allow for this task"
    assert runner.turn_grant_keys("shell_run", {"command": single_chain}) == ["shell:pdftoppm"]

    # Multi-command chain offers "Allow for this task" covering all gated prefixes, not standing
    ocr_chain = (
        f"cd {scratch} && pdftoppm -r 450 -gray -png -f 8 -l 8 /tmp/in.pdf h8 "
        f"&& TESSDATA_PREFIX={scratch}/td tesseract h8-08.png stdout -l eng --psm 11 2>/dev/null "
        f'| grep -v "^\\s*$" | head -80'
    )
    standing_label, task_label = runner.grant_labels("shell_run", {"command": ocr_chain})
    assert standing_label is None
    assert task_label == "Allow for this task"
    keys = runner.turn_grant_keys("shell_run", {"command": ocr_chain})
    assert keys == ["shell:pdftoppm", "shell:tesseract"]

    # Once granted for the task, subsequent pages auto-approve via turn_grant
    ctx = BrowserExecutionContext()
    ctx.local_turn_grants.update(keys)
    needs_gate, origin = runner.gate_decision(
        "shell_run", {"command": ocr_chain}, browser_context=ctx
    )
    assert needs_gate is False
    assert origin == "turn_grant"

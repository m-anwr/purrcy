"""Offline tests for the skill runtime, bundled find-skills, and gated install (ADR-0010)."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from typing import Any

import pytest

import purrcy.skills as skills_module
from purrcy.browser_policy import BrowserExecutionContext
from purrcy.config import SkillsConfig, ToolsConfig
from purrcy.db import Database
from purrcy.paths import HostPaths
from purrcy.skills import (
    MAX_CATALOG_SKILLS,
    PreparedSkillInstall,
    SkillInstallError,
    SkillManager,
    SkillSearchHit,
    SkillStatus,
    compute_skill_content_hash,
    extract_skill_files,
    parse_skill_frontmatter,
)
from purrcy.tools import LocalToolRunner

SKILL_MD = """---
name: demo-skill
description: A demo skill for tests.
---

# Demo Skill

Do the demo thing.
"""


class FakeCatalog:
    def __init__(self, hits: list[SkillSearchHit] | None = None) -> None:
        self.hits = hits or []
        self.calls: list[str] = []
        self.error: SkillInstallError | None = None

    async def search(self, query: str, *, limit: int = 8) -> list[SkillSearchHit]:
        del limit
        self.calls.append(query)
        if self.error is not None:
            raise self.error
        return self.hits


def _host_paths(tmp_path: Path) -> HostPaths:
    return HostPaths(
        config_dir=tmp_path / "config",
        data_dir=tmp_path / "data",
        state_dir=tmp_path / "state",
        cache_dir=tmp_path / "cache",
        runtime_dir=None,
    )


def _manager(tmp_path: Path, catalog: FakeCatalog | None = None) -> SkillManager:
    return SkillManager(
        tmp_path / "data" / "skills",
        bundled_dir=tmp_path / "bundled",
        catalog=catalog or FakeCatalog(),
    )


def _write_skill(root: Path, name: str, *, description: str = "desc", body: str = "Body.") -> Path:
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\n{body}\n", encoding="utf-8"
    )
    return directory


def _tarball(entries: dict[str, bytes], *, symlinks: dict[str, str] | None = None) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
        for name, target in (symlinks or {}).items():
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = target
            archive.addfile(info)
    return buffer.getvalue()


def _repo_tarball(
    skill_name: str = "demo-skill", *, extra: dict[str, bytes] | None = None
) -> bytes:
    entries = {
        f"repo-main/skills/{skill_name}/SKILL.md": SKILL_MD.replace(
            "name: demo-skill", f"name: {skill_name}"
        ).encode("utf-8"),
        "repo-main/README.md": b"repo readme",
    }
    for rel, content in (extra or {}).items():
        entries[f"repo-main/skills/{skill_name}/{rel}"] = content
    return _tarball(entries)


def _runner(
    tmp_path: Path,
    manager: SkillManager,
    *,
    enabled: bool = True,
) -> LocalToolRunner:
    return LocalToolRunner(
        db=Database(tmp_path / "runner.db"),
        config=ToolsConfig(),
        paths=_host_paths(tmp_path),
        skills_config=SkillsConfig(enabled=enabled),
        skill_manager=manager,
    )


# --- frontmatter -------------------------------------------------------------------


def test_parse_frontmatter_flat_and_quoted() -> None:
    name, description, body = parse_skill_frontmatter(SKILL_MD)
    assert name == "demo-skill"
    assert description == "A demo skill for tests."
    assert body.startswith("# Demo Skill")
    quoted = '---\nname: "x-y"\ndescription: \'Has: colon\'\n---\nBody'
    name, description, _ = parse_skill_frontmatter(quoted)
    assert name == "x-y"
    assert description == "Has: colon"


def test_parse_frontmatter_block_scalar_and_missing() -> None:
    text = "---\nname: folded\ndescription: >\n  line one\n  line two\n---\nBody"
    name, description, _ = parse_skill_frontmatter(text)
    assert name == "folded"
    assert description == "line one line two"
    name, description, body = parse_skill_frontmatter("no frontmatter here")
    assert name == ""
    assert description == ""
    assert body == "no frontmatter here"


# --- scan / catalog / load ----------------------------------------------------------


def test_scan_catalog_trim_and_cap(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    root = manager.skills_dir
    _write_skill(root, "alpha", description="x" * 400)
    for idx in range(MAX_CATALOG_SKILLS + 5):
        _write_skill(root, f"skill-{idx:03d}")
    infos = manager.scan()
    assert len(infos) == MAX_CATALOG_SKILLS + 6
    catalog = manager.catalog_text()
    listed = [line for line in catalog.splitlines() if line.startswith("- ")]
    assert len(listed) == MAX_CATALOG_SKILLS
    alpha_line = next(line for line in listed if line.startswith("- alpha:"))
    assert len(alpha_line) <= len("- alpha: ") + 250
    assert "skill_load" in catalog


def test_catalog_empty_when_no_skills(tmp_path: Path) -> None:
    assert _manager(tmp_path).catalog_text() == ""


def test_load_returns_body_and_supporting_files(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    directory = _write_skill(manager.skills_dir, "demo-skill")
    (directory / "references").mkdir()
    (directory / "references" / "guide.md").write_text("guide", encoding="utf-8")
    text = manager.load("demo-skill")
    assert "# Demo Skill" in text or "Body." in text
    assert "references/guide.md" in text
    with pytest.raises(SkillInstallError) as exc:
        manager.load("missing-skill")
    assert exc.value.status == SkillStatus.NOT_FOUND
    with pytest.raises(SkillInstallError) as exc:
        manager.load("../escape")
    assert exc.value.status == SkillStatus.POLICY_DENIED


# --- bundled seeding ----------------------------------------------------------------


def test_seed_bundled_never_overwrites_and_update_refreshes(tmp_path: Path) -> None:
    bundled = tmp_path / "bundled"
    _write_skill(bundled, "find-skills", description="bundled original")
    manager = _manager(tmp_path)
    assert manager.seed_bundled() == ["find-skills"]
    target = manager.skills_dir / "find-skills" / "SKILL.md"
    target.write_text("user modified", encoding="utf-8")
    assert manager.seed_bundled() == []
    assert target.read_text(encoding="utf-8") == "user modified"
    assert manager.scan()[0].bundled is True
    assert manager.update_bundled() == ["find-skills"]
    assert "bundled original" in target.read_text(encoding="utf-8")


def test_real_bundled_find_skills_ships() -> None:
    manager = SkillManager(Path("/nonexistent-skills-dir"))
    assert "find-skills" in manager.bundled_names()
    bundled_md = skills_module.BUNDLED_SKILLS_DIR / "find-skills" / "SKILL.md"
    text = bundled_md.read_text(encoding="utf-8")
    assert "skill_search" in text
    assert "skill_install" in text
    assert "npx skills add" not in text
    assert "npx skills find" not in text
    assert (skills_module.BUNDLED_SKILLS_DIR / "find-skills" / "LICENSE").is_file()


# --- extraction safety ---------------------------------------------------------------


def test_extract_single_skill_folder_only() -> None:
    tarball = _repo_tarball(extra={"references/guide.md": b"guide"})
    files, description = extract_skill_files(tarball, "demo-skill")
    assert set(files) == {"SKILL.md", "references/guide.md"}
    assert description == "A demo skill for tests."
    assert b"repo readme" not in files.values()


def test_extract_rejects_traversal_and_symlinks() -> None:
    good = "repo-main/skills/demo-skill/SKILL.md"
    traversal = _tarball(
        {good: SKILL_MD.encode(), "repo-main/skills/demo-skill/../../evil": b"evil"}
    )
    with pytest.raises(SkillInstallError) as exc:
        extract_skill_files(traversal, "demo-skill")
    assert exc.value.status == SkillStatus.POLICY_DENIED
    symlinked = _tarball(
        {good: SKILL_MD.encode()},
        symlinks={"repo-main/skills/demo-skill/link": "/etc/passwd"},
    )
    with pytest.raises(SkillInstallError) as exc:
        extract_skill_files(symlinked, "demo-skill")
    assert exc.value.status == SkillStatus.POLICY_DENIED


def test_extract_not_found_and_caps() -> None:
    with pytest.raises(SkillInstallError) as exc:
        extract_skill_files(_repo_tarball(), "other-skill")
    assert exc.value.status == SkillStatus.NOT_FOUND
    big = _tarball(
        {
            "repo-main/skills/demo-skill/SKILL.md": SKILL_MD.encode(),
            "repo-main/skills/demo-skill/big.bin": b"x"
            * (skills_module.SKILL_EXTRACT_MAX_BYTES + 1),
        }
    )
    with pytest.raises(SkillInstallError) as exc:
        extract_skill_files(big, "demo-skill")
    assert exc.value.status == SkillStatus.TOO_LARGE
    many_entries = {
        f"repo-main/skills/demo-skill/f{idx}": b"x"
        for idx in range(skills_module.SKILL_EXTRACT_MAX_FILES + 1)
    }
    many_entries["repo-main/skills/demo-skill/SKILL.md"] = SKILL_MD.encode()
    with pytest.raises(SkillInstallError) as exc:
        extract_skill_files(_tarball(many_entries), "demo-skill")
    assert exc.value.status == SkillStatus.TOO_LARGE


def test_content_hash_deterministic() -> None:
    files = {"SKILL.md": b"a", "docs/b.md": b"b"}
    reversed_files = dict(reversed(list(files.items())))
    assert compute_skill_content_hash(files) == compute_skill_content_hash(reversed_files)
    assert compute_skill_content_hash(files) != compute_skill_content_hash({"SKILL.md": b"a"})


# --- prepare / commit install ---------------------------------------------------------


async def test_prepare_stages_without_writing_then_commit_installs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = FakeCatalog(
        [SkillSearchHit("demo-skill", "acme/skills", "demo-skill", 1234, "https://skills.sh/x")]
    )
    manager = _manager(tmp_path, catalog)
    commit = "a" * 40

    async def fake_download(source: str, ref: str) -> tuple[bytes, str]:
        assert source == "acme/skills"
        return _repo_tarball(extra={"references/guide.md": b"guide"}), commit

    monkeypatch.setattr(skills_module, "download_skill_tarball", fake_download)
    prepared = await manager.prepare_install("acme/skills", "demo-skill")
    assert prepared.commit == commit
    assert prepared.installs == 1234
    assert prepared.is_update is False
    assert not (manager.skills_dir / "demo-skill").exists()
    detail = prepared.approval_detail()
    assert "references/guide.md" in detail
    assert commit in detail

    payload = json.loads(manager.commit_install(prepared))
    assert payload["status"] == "ok"
    assert (manager.skills_dir / "demo-skill" / "SKILL.md").is_file()
    lock = manager.read_lock()
    entry = lock["skills"]["demo-skill"]
    assert entry["commit"] == commit
    assert entry["content_hash"] == prepared.content_hash


async def test_update_shows_commit_and_changed_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path)
    old_commit = "b" * 40
    new_commit = "c" * 40
    tarballs = iter(
        [
            (_repo_tarball(extra={"references/guide.md": b"v1"}), old_commit),
            (_repo_tarball(extra={"references/guide.md": b"v2"}), new_commit),
        ]
    )

    async def fake_download(source: str, ref: str) -> tuple[bytes, str]:
        return next(tarballs)

    monkeypatch.setattr(skills_module, "download_skill_tarball", fake_download)
    first = await manager.prepare_install("acme/skills", "demo-skill")
    manager.commit_install(first)
    second = await manager.prepare_install("acme/skills", "demo-skill")
    assert second.is_update is True
    assert second.old_commit == old_commit
    assert second.changed_files == ("references/guide.md",)
    detail = second.approval_detail()
    assert f"{old_commit} -> {new_commit}" in detail


async def test_bundled_name_conflict_and_catalog_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundled = tmp_path / "bundled"
    _write_skill(bundled, "find-skills")
    manager = _manager(tmp_path)
    manager.seed_bundled()

    async def fake_download(source: str, ref: str) -> tuple[bytes, str]:
        return _repo_tarball("find-skills"), "d" * 40

    monkeypatch.setattr(skills_module, "download_skill_tarball", fake_download)
    with pytest.raises(SkillInstallError) as exc:
        await manager.prepare_install("vercel-labs/skills", "find-skills")
    assert exc.value.status == SkillStatus.NAME_CONFLICT

    for idx in range(MAX_CATALOG_SKILLS):
        _write_skill(manager.skills_dir, f"skill-{idx:03d}")
    with pytest.raises(SkillInstallError) as exc:
        await manager.prepare_install("acme/skills", "demo-skill")
    assert exc.value.status == SkillStatus.POLICY_DENIED
    assert "full" in exc.value.hint


async def test_prepare_rejects_bad_source_and_name(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    with pytest.raises(SkillInstallError) as exc:
        await manager.prepare_install("https://evil.example.com/x", "demo-skill")
    assert exc.value.status == SkillStatus.POLICY_DENIED
    with pytest.raises(SkillInstallError) as exc:
        await manager.prepare_install("acme/skills", "../escape")
    assert exc.value.status == SkillStatus.POLICY_DENIED


# --- tool runner integration -----------------------------------------------------------


async def test_tool_schemas_and_catalog_block(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    _write_skill(manager.skills_dir, "demo-skill")
    runner = _runner(tmp_path, manager)
    foreground = {
        schema["function"]["name"] for schema in runner.get_foreground_tool_schemas()
    }
    agent = {schema["function"]["name"] for schema in runner.get_agent_task_tool_schemas()}
    assert {"skill_load", "skill_search", "skill_install"} <= foreground
    assert "skill_load" in agent
    assert "skill_search" not in agent
    assert "skill_install" not in agent
    assert "demo-skill" in runner.skill_catalog_block()

    disabled = _runner(tmp_path, manager, enabled=False)
    assert disabled.skills_enabled is False
    assert disabled.skill_catalog_block() == ""
    disabled_names = {
        schema["function"]["name"] for schema in disabled.get_foreground_tool_schemas()
    }
    assert not ({"skill_load", "skill_search", "skill_install"} & disabled_names)
    result = await disabled.execute("skill_load", {"name": "demo-skill"})
    assert result.ok is False
    assert json.loads(result.llm_output)["status"] == "policy_denied"


async def test_skill_load_tool_execution(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    _write_skill(manager.skills_dir, "demo-skill")
    runner = _runner(tmp_path, manager)
    assert runner.needs_approval("skill_load", {"name": "demo-skill"}) is False
    result = await runner.execute("skill_load", {"name": "demo-skill"})
    assert result.ok is True
    assert "Body." in result.llm_output
    missing = await runner.execute("skill_load", {"name": "nope"})
    assert missing.ok is False
    assert json.loads(missing.llm_output)["status"] == "not_found"


async def test_skill_search_wraps_untrusted_and_taints(tmp_path: Path) -> None:
    catalog = FakeCatalog(
        [SkillSearchHit("demo-skill", "acme/skills", "demo-skill", 42, "https://skills.sh/x")]
    )
    manager = _manager(tmp_path, catalog)
    runner = _runner(tmp_path, manager)
    context = BrowserExecutionContext()
    assert runner.needs_approval("skill_search", {"query": "demo"}) is False
    result = await runner.execute("skill_search", {"query": "demo"}, browser_context=context)
    assert result.ok is True
    assert "<untrusted_web_content" in result.llm_output
    assert "acme/skills" in result.llm_output
    assert context.web_tainted is True
    empty = await runner.execute("skill_search", {"query": "  "})
    assert empty.ok is False
    assert json.loads(empty.llm_output)["status"] == "policy_denied"
    catalog.error = SkillInstallError(SkillStatus.UNREACHABLE, "down", retryable=True)
    failed = await runner.execute("skill_search", {"query": "demo"})
    assert failed.ok is False
    payload = json.loads(failed.llm_output)
    assert payload["status"] == "unreachable"
    assert payload["retryable"] is True


async def test_install_requires_approval_and_commits_staged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path)
    runner = _runner(tmp_path, manager)
    commit = "e" * 40

    async def fake_download(source: str, ref: str) -> tuple[bytes, str]:
        return _repo_tarball(), commit

    monkeypatch.setattr(skills_module, "download_skill_tarball", fake_download)
    args = {"source": "acme/skills", "skill": "demo-skill"}
    await runner.prepare_approval_preview("skill_install", args)
    assert runner.needs_approval("skill_install", args) is True
    preview = runner.build_approval_request("skill_install", args)
    assert preview.action_summary == "Install skill demo-skill from acme/skills"
    assert commit in preview.detail
    assert "SKILL.md" in preview.detail
    result = await runner.execute("skill_install", args)
    assert result.ok is True
    assert json.loads(result.llm_output)["status"] == "ok"
    assert (manager.skills_dir / "demo-skill" / "SKILL.md").is_file()


async def test_failed_prepare_skips_gate_and_returns_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(tmp_path)
    runner = _runner(tmp_path, manager)

    async def fake_download(source: str, ref: str) -> tuple[bytes, str]:
        raise SkillInstallError(SkillStatus.NOT_FOUND, "repo gone")

    monkeypatch.setattr(skills_module, "download_skill_tarball", fake_download)
    args = {"source": "acme/skills", "skill": "demo-skill"}
    await runner.prepare_approval_preview("skill_install", args)
    assert runner.needs_approval("skill_install", args) is False
    result = await runner.execute("skill_install", args)
    assert result.ok is False
    assert json.loads(result.llm_output)["status"] == "not_found"
    assert not (manager.skills_dir / "demo-skill").exists()


async def test_install_and_search_are_foreground_only(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    runner = _runner(tmp_path, manager)
    for tool_name, args in (
        ("skill_search", {"query": "demo"}),
        ("skill_install", {"source": "acme/skills", "skill": "demo-skill"}),
    ):
        result = await runner.execute(tool_name, args, is_foreground=False)
        assert result.ok is False
        payload: dict[str, Any] = json.loads(result.llm_output)
        assert payload["status"] == "policy_denied"
    _write_skill(manager.skills_dir, "demo-skill")
    loaded = await runner.execute("skill_load", {"name": "demo-skill"}, is_foreground=False)
    assert loaded.ok is True


def test_content_hash_matches_prepared_property() -> None:
    prepared = PreparedSkillInstall(
        source="acme/skills",
        skill_name="demo-skill",
        ref="HEAD",
        commit="f" * 40,
        description="",
        installs=None,
        files={"SKILL.md": b"x"},
    )
    assert prepared.content_hash == compute_skill_content_hash(prepared.files)
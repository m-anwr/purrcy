"""Packaging verification tests for the Purrcy Host Node wheel and sdist."""

from __future__ import annotations

import shutil
import subprocess
import tarfile
import tomllib
import zipfile
from email.parser import Parser
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from purrcy.config import DEFAULT_CONFIG_TOML, HostConfig

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent


def _build_distributions(out_dir: Path) -> tuple[Path, Path]:
    """Build sdist and wheel via uv build (preferring offline cache)."""
    uv_bin = shutil.which("uv")
    assert uv_bin is not None, "uv executable must be available on PATH"

    base_cmd = [uv_bin, "build", "--out-dir", str(out_dir)]
    result = subprocess.run(
        [*base_cmd, "--offline"],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        result = subprocess.run(
            base_cmd,
            cwd=BACKEND_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
    assert result.returncode == 0, (
        f"uv build failed (exit {result.returncode}):\n"
        f"stdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )

    sdists = sorted(out_dir.glob("purrcy-*.tar.gz"))
    wheels = sorted(out_dir.glob("purrcy-*.whl"))
    assert len(sdists) == 1, f"Expected 1 sdist, found {sdists}"
    assert len(wheels) == 1, f"Expected 1 wheel, found {wheels}"
    return sdists[0], wheels[0]


@pytest.fixture(scope="module")
def built_distributions(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    out_dir = tmp_path_factory.mktemp("purrcy-dist")
    return _build_distributions(out_dir)


def test_wheel_metadata_contains_pypi_fields(
    built_distributions: tuple[Path, Path],
) -> None:
    _, wheel_path = built_distributions

    with zipfile.ZipFile(wheel_path) as zf:
        metadata_names = [n for n in zf.namelist() if n.endswith(".dist-info/METADATA")]
        assert len(metadata_names) == 1, f"Expected 1 METADATA file, found {metadata_names}"
        raw_metadata = zf.read(metadata_names[0]).decode("utf-8")

    msg = Parser().parsestr(raw_metadata)

    assert msg["Name"] == "purrcy"
    assert msg["Version"] == "0.1.1"
    assert msg["License-Expression"] == "Apache-2.0"
    assert msg["Description-Content-Type"] == "text/markdown"

    body = msg.get_payload()
    assert isinstance(body, str) and len(body.strip()) > 0
    assert "Purrcy" in body
    assert "purrcy.ai" in body

    project_urls = set(msg.get_all("Project-URL") or [])
    assert "Homepage, https://purrcy.ai" in project_urls
    assert "Documentation, https://purrcy.ai/docs/" in project_urls
    assert "Repository, https://github.com/m-anwr/purrcy" in project_urls
    assert "Issues, https://github.com/m-anwr/purrcy/issues" in project_urls

    classifiers = set(msg.get_all("Classifier") or [])
    assert "Programming Language :: Python :: 3.12" in classifiers
    assert "Operating System :: POSIX :: Linux" in classifiers
    assert "Operating System :: MacOS :: MacOS X" in classifiers
    # PEP 639: PyPI rejects combining License-Expression with License :: classifiers.
    assert not any(c.startswith("License ::") for c in classifiers)


def test_wheel_bundles_all_migrations(
    built_distributions: tuple[Path, Path],
) -> None:
    _, wheel_path = built_distributions
    migrations_dir = BACKEND_DIR / "src" / "purrcy" / "migrations"
    expected = {f"purrcy/migrations/{p.name}" for p in migrations_dir.glob("*.sql")}
    assert expected, "Expected at least one SQL migration in source tree"

    with zipfile.ZipFile(wheel_path) as zf:
        bundled = set(zf.namelist())

    missing = expected - bundled
    assert not missing, f"Migrations missing from built wheel: {sorted(missing)}"


def test_wheel_bundles_builtin_skills(
    built_distributions: tuple[Path, Path],
) -> None:
    _, wheel_path = built_distributions
    skills_dir = BACKEND_DIR / "src" / "purrcy" / "bundled_skills"
    expected = {
        f"purrcy/bundled_skills/{p.relative_to(skills_dir).as_posix()}"
        for p in skills_dir.rglob("*")
        if p.is_file()
    }
    assert "purrcy/bundled_skills/find-skills/SKILL.md" in expected

    with zipfile.ZipFile(wheel_path) as zf:
        bundled = set(zf.namelist())

    missing = expected - bundled
    assert not missing, f"Built-in Skills missing from built wheel: {sorted(missing)}"


def test_sdist_includes_readme_and_pyproject(
    built_distributions: tuple[Path, Path],
) -> None:
    sdist_path, wheel_path = built_distributions

    with tarfile.open(sdist_path, "r:gz") as tf:
        names = set(tf.getnames())

    assert any(n.endswith("/pyproject.toml") for n in names)
    assert any(n.endswith("/README.md") for n in names)
    assert any(n.endswith("/LICENSE") for n in names)
    assert any(n.endswith("/NOTICE") for n in names)

    with zipfile.ZipFile(wheel_path) as zf:
        wheel_names = set(zf.namelist())

    assert any(n.endswith(".dist-info/licenses/LICENSE") for n in wheel_names)
    assert any(n.endswith(".dist-info/licenses/NOTICE") for n in wheel_names)


def test_default_secret_store_is_keyring_and_no_env_example() -> None:
    assert HostConfig().security.secret_store == "keyring"

    parsed = tomllib.loads(DEFAULT_CONFIG_TOML)
    assert parsed["security"]["secret_store"] == "keyring"

    assert not (REPO_ROOT / ".env.example").exists()
    assert not (BACKEND_DIR / ".env.example").exists()


def test_release_workflow_configures_pypi_trusted_publishing() -> None:
    workflow_path = REPO_ROOT / ".github" / "workflows" / "release.yml"
    assert workflow_path.is_file(), "Expected .github/workflows/release.yml to exist"

    raw_workflow: Any = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    assert isinstance(raw_workflow, dict)
    workflow = cast(dict[Any, Any], raw_workflow)

    # PyYAML parses unquoted `on:` as boolean True in YAML 1.1.
    on_block: Any = workflow.get("on") or workflow.get(True)
    assert isinstance(on_block, dict)
    push_block: Any = cast(dict[Any, Any], on_block).get("push", {})
    assert isinstance(push_block, dict)
    tags: Any = cast(dict[Any, Any], push_block).get("tags", [])
    assert isinstance(tags, list) and "v*" in tags and "android-v*" in tags

    jobs: Any = workflow.get("jobs", {})
    assert isinstance(jobs, dict)
    jobs_map = cast(dict[str, Any], jobs)
    assert "publish-pypi" in jobs_map
    assert "android-release" in jobs_map
    publish_job = cast(dict[str, Any], jobs_map["publish-pypi"])
    android_job = cast(dict[str, Any], jobs_map["android-release"])
    assert "refs/tags/v" in str(publish_job.get("if", ""))
    assert "refs/tags/android-v" in str(android_job.get("if", ""))

    env: Any = publish_job.get("environment")
    env_name: Any = cast(dict[str, Any], env)["name"] if isinstance(env, dict) else env
    assert env_name == "pypi"

    permissions = cast(dict[str, Any], publish_job.get("permissions", {}))
    assert permissions.get("id-token") == "write"

    steps = cast(list[Any], publish_job.get("steps", []))
    publish_steps = [
        cast(dict[str, Any], step)
        for step in steps
        if isinstance(step, dict)
        and str(cast(dict[str, Any], step).get("uses", "")).startswith(
            "pypa/gh-action-pypi-publish@release/v1"
        )
    ]
    assert len(publish_steps) == 1
    with_block = cast(dict[str, Any], publish_steps[0].get("with", {}))
    assert with_block.get("packages-dir") == "backend/dist"

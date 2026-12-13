"""Tests for host plugin hooks (hooks.json, session-start.sh) and SKILL.md specs."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
HOSTS = (
    ("claude", "agent-claude"),
    ("workbuddy", "agent-workbuddy"),
    ("zcode", "agent-zcode"),
)
SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
SLUG_EXTRACT_RE = re.compile(r"Workspace project slug: (\S+)")
FORBIDDEN_DASHES = ("\u2014", "\u2013")


def _require_sh() -> str:
    sh = shutil.which("sh")
    if not sh:
        pytest.skip("POSIX sh not available on this platform")
    return sh


def _require_git() -> str:
    git = shutil.which("git")
    if not git:
        pytest.skip("git not available on this platform")
    return git


def _run_hook(
    host: str,
    cwd: Path,
    *,
    project_env: str | None = None,
) -> dict:
    sh = _require_sh()
    script = REPO_ROOT / "integrations" / host / "hooks" / "session-start.sh"
    env = os.environ.copy()
    env.pop("COMPOUND_MEMORY_PROJECT", None)
    if project_env is not None:
        env["COMPOUND_MEMORY_PROJECT"] = project_env

    proc = subprocess.run(
        [sh, str(script)],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, (
        f"{host} session-start.sh failed (rc={proc.returncode}): stderr={proc.stderr!r}"
    )
    data = json.loads(proc.stdout)
    assert isinstance(data, dict)
    hook_out = data.get("hookSpecificOutput")
    assert isinstance(hook_out, dict)
    assert hook_out.get("hookEventName") == "SessionStart"
    assert isinstance(hook_out.get("additionalContext"), str)
    return data


@pytest.mark.parametrize(("host", "_agent_id"), HOSTS)
def test_hooks_json_session_start_entry(host: str, _agent_id: str) -> None:
    hooks_path = REPO_ROOT / "integrations" / host / "hooks" / "hooks.json"
    data = json.loads(hooks_path.read_text(encoding="utf-8"))
    session_start = data["hooks"]["SessionStart"]
    assert isinstance(session_start, list) and len(session_start) == 1
    matcher = session_start[0]["matcher"]
    assert isinstance(matcher, str) and "startup" in matcher.split("|")
    assert any("session-start.sh" in h.get("command", "") for h in session_start[0]["hooks"])

    script_path = REPO_ROOT / "integrations" / host / "hooks" / "session-start.sh"
    assert script_path.is_file()
    if os.name != "nt":
        assert os.access(script_path, os.X_OK), f"{script_path} must be executable"


@pytest.mark.parametrize(("host", "agent_id"), HOSTS)
def test_session_start_non_git_dir_omits_project_slug(host: str, agent_id: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        data = _run_hook(host, Path(tmp))
    ctx = data["hookSpecificOutput"]["additionalContext"]
    assert agent_id in ctx
    assert "memory_search" in ctx
    assert "memory_feedback" in ctx
    assert "Workspace project slug:" not in ctx


@pytest.mark.parametrize(("host", "agent_id"), HOSTS)
def test_session_start_git_repo_normalizes_project_slug(host: str, agent_id: str) -> None:
    git = _require_git()
    with tempfile.TemporaryDirectory() as tmp:
        repo_dir = Path(tmp) / "My_Demo_Repo"
        repo_dir.mkdir()
        init = subprocess.run(
            [git, "init", "-q"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        assert init.returncode == 0, init.stderr

        data = _run_hook(host, repo_dir)

    ctx = data["hookSpecificOutput"]["additionalContext"]
    assert agent_id in ctx
    assert "Workspace project slug: my-demo-repo" in ctx
    assert 'project="my-demo-repo"' in ctx
    match = SLUG_EXTRACT_RE.search(ctx)
    assert match is not None
    assert SLUG_RE.match(match.group(1))


@pytest.mark.parametrize(("host", "_agent_id"), HOSTS)
@pytest.mark.parametrize(
    ("raw_env", "expected_slug"),
    [
        ("Custom_Proj", "custom-proj"),
        ("billing-api", "billing-api"),
    ],
)
def test_session_start_env_overrides_git_repo_name(
    host: str,
    _agent_id: str,
    raw_env: str,
    expected_slug: str,
) -> None:
    git = _require_git()
    with tempfile.TemporaryDirectory() as tmp:
        repo_dir = Path(tmp) / "My_Demo_Repo"
        repo_dir.mkdir()
        init = subprocess.run(
            [git, "init", "-q"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        assert init.returncode == 0, init.stderr

        data = _run_hook(host, repo_dir, project_env=raw_env)

    ctx = data["hookSpecificOutput"]["additionalContext"]
    assert f"Workspace project slug: {expected_slug}" in ctx
    assert f'project="{expected_slug}"' in ctx
    assert "my-demo-repo" not in ctx
    match = SLUG_EXTRACT_RE.search(ctx)
    assert match is not None
    assert SLUG_RE.match(match.group(1))


@pytest.mark.parametrize(("host", "_agent_id"), HOSTS)
@pytest.mark.parametrize(
    ("raw_env", "expected_slug"),
    [
        ('"; rm -rf /', "rm-rf"),
        (r'a"b\c', "a-b-c"),
        ('"; \\', None),
    ],
)
def test_session_start_sanitizes_dangerous_env_values(
    host: str,
    _agent_id: str,
    raw_env: str,
    expected_slug: str | None,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        data = _run_hook(host, Path(tmp), project_env=raw_env)

    ctx = data["hookSpecificOutput"]["additionalContext"]
    if expected_slug is None:
        assert "Workspace project slug:" not in ctx
    else:
        assert f"Workspace project slug: {expected_slug}" in ctx
        assert f'project="{expected_slug}"' in ctx
        match = SLUG_EXTRACT_RE.search(ctx)
        assert match is not None
        assert SLUG_RE.match(match.group(1))


def test_root_skill_md_covers_new_capabilities_and_has_no_dashes() -> None:
    root_skill = REPO_ROOT / "skills" / "compound-memory" / "SKILL.md"
    text = root_skill.read_text(encoding="utf-8")

    for dash in FORBIDDEN_DASHES:
        assert dash not in text, f"root SKILL.md contains forbidden dash {dash!r}"

    for token in (
        "types",
        "lesson_role",
        "project",
        "extract --since",
        "extract-apply",
        "skill-export-status",
        "claude-project",
        "claude-user",
    ):
        assert token in text, f"root SKILL.md missing {token!r}"


@pytest.mark.parametrize(("host", "_agent_id"), HOSTS)
def test_plugin_thin_skill_md_covers_search_filters_and_has_no_dashes(
    host: str,
    _agent_id: str,
) -> None:
    skill_path = REPO_ROOT / "integrations" / host / "skills" / "compound-memory" / "SKILL.md"
    text = skill_path.read_text(encoding="utf-8")

    for dash in FORBIDDEN_DASHES:
        assert dash not in text, f"{host} SKILL.md contains forbidden dash {dash!r}"

    for token in ("project", "types", "lesson_role"):
        assert token in text, f"{host} SKILL.md missing {token!r}"

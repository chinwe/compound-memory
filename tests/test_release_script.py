"""Tests for scripts/release.py."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
RELEASE_SCRIPT = REPO_ROOT / "scripts" / "release.py"
CURRENT_VERSION = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def _run_release(*args: str, repo_root: Path | None = None) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, str(RELEASE_SCRIPT)]
    if repo_root is not None:
        cmd.extend(["--repo-root", str(repo_root)])
    cmd.extend(args)
    return subprocess.run(cmd, cwd=str(REPO_ROOT), capture_output=True, text=True, check=False)


def _copy_release_fixture(dst: Path) -> Path:
    dst.mkdir(parents=True, exist_ok=True)
    for rel in ("pyproject.toml", "server.json", "CHANGELOG.md"):
        shutil.copy2(REPO_ROOT / rel, dst / rel)
    for rel_dir in (".claude-plugin", ".codebuddy-plugin", "integrations"):
        shutil.copytree(REPO_ROOT / rel_dir, dst / rel_dir)
    (dst / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(REPO_ROOT / "scripts" / "validate_plugins.py", dst / "scripts" / "validate_plugins.py")
    return dst


def test_check_current_repo_passes() -> None:
    proc = _run_release("check", "--version", CURRENT_VERSION, "--allow-dirty", "--skip-checks", "--json")
    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["version"] == CURRENT_VERSION
    assert payload["failed"] == []


def test_check_fails_on_version_mismatch_and_missing_changelog(tmp_path: Path) -> None:
    repo = _copy_release_fixture(tmp_path / "repo")

    mismatch = _run_release(
        "check", "--version", "9.9.9", "--allow-dirty", "--skip-checks", "--json", repo_root=repo
    )
    assert mismatch.returncode == 1
    mismatch_data = json.loads(mismatch.stdout)
    assert mismatch_data["ok"] is False
    assert "pyproject_version" in mismatch_data["failed"]
    assert "server_json_version" in mismatch_data["failed"]
    assert "changelog" in mismatch_data["failed"]

    (repo / "CHANGELOG.md").write_text(
        f"# Changelog\n\n## Unreleased\n\n## {CURRENT_VERSION} - 2026-12-12\n\n", encoding="utf-8"
    )
    empty_changelog = _run_release(
        "check", "--version", CURRENT_VERSION, "--allow-dirty", "--skip-checks", "--json", repo_root=repo
    )
    assert empty_changelog.returncode == 1
    empty_data = json.loads(empty_changelog.stdout)
    assert empty_data["failed"] == ["changelog"]


def test_bump_dry_run_has_zero_disk_mutations(tmp_path: Path) -> None:
    repo = _copy_release_fixture(tmp_path / "repo")
    tracked = [
        repo / "pyproject.toml",
        repo / "server.json",
        repo / "CHANGELOG.md",
        repo / ".claude-plugin" / "marketplace.json",
        repo / ".codebuddy-plugin" / "marketplace.json",
        repo / "integrations" / "claude" / ".claude-plugin" / "plugin.json",
        repo / "integrations" / "workbuddy" / ".codebuddy-plugin" / "plugin.json",
        repo / "integrations" / "zcode" / ".zcode-plugin" / "plugin.json",
    ]
    before = {p: p.read_bytes() for p in tracked}

    proc = _run_release(
        "bump",
        "--version",
        "9.9.0",
        "--claude-version",
        "9.1.0",
        "--workbuddy-version",
        "9.2.0",
        "--date",
        "2026-12-15",
        "--dry-run",
        "--json",
        repo_root=repo,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["dry_run"] is True
    assert set(payload["files"]) == {
        "pyproject.toml",
        "server.json",
        "CHANGELOG.md",
        ".claude-plugin/marketplace.json",
        ".codebuddy-plugin/marketplace.json",
        "integrations/claude/.claude-plugin/plugin.json",
        "integrations/workbuddy/.codebuddy-plugin/plugin.json",
        "integrations/zcode/.zcode-plugin/plugin.json",
    }

    after = {p: p.read_bytes() for p in tracked}
    assert after == before


def test_bump_updates_manifests_and_is_idempotent(tmp_path: Path) -> None:
    repo = _copy_release_fixture(tmp_path / "repo")

    first = _run_release(
        "bump",
        "--version",
        "9.9.0",
        "--claude-version",
        "9.1.0",
        "--workbuddy-version",
        "9.2.0",
        "--date",
        "2026-12-15",
        "--no-lock",
        "--json",
        repo_root=repo,
    )
    assert first.returncode == 0, first.stderr or first.stdout
    first_data = json.loads(first.stdout)
    assert first_data["ok"] is True
    assert first_data["validate_plugins"]["ok"] is True

    server_data = json.loads((repo / "server.json").read_text(encoding="utf-8"))
    assert server_data["version"] == "9.9.0"
    assert all(p["version"] == "9.9.0" for p in server_data["packages"])

    claude_manifest = json.loads(
        (repo / "integrations" / "claude" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
    )
    wb_manifest = json.loads(
        (repo / "integrations" / "workbuddy" / ".codebuddy-plugin" / "plugin.json").read_text(encoding="utf-8")
    )
    zcode_manifest = json.loads(
        (repo / "integrations" / "zcode" / ".zcode-plugin" / "plugin.json").read_text(encoding="utf-8")
    )
    assert claude_manifest["version"] == "9.1.0"
    assert wb_manifest["version"] == "9.2.0"
    assert zcode_manifest["version"] == "9.2.0"

    check_after = _run_release(
        "check", "--version", "9.9.0", "--allow-dirty", "--skip-checks", "--json", repo_root=repo
    )
    assert check_after.returncode == 0, check_after.stdout

    second = _run_release(
        "bump",
        "--version",
        "9.9.0",
        "--claude-version",
        "9.1.0",
        "--workbuddy-version",
        "9.2.0",
        "--date",
        "2026-12-15",
        "--no-lock",
        "--json",
        repo_root=repo,
    )
    assert second.returncode == 0, second.stderr or second.stdout
    second_data = json.loads(second.stdout)
    assert second_data["ok"] is True
    assert second_data["files"] == []


def test_notes_extracts_version_and_fails_on_unknown(tmp_path: Path) -> None:
    proc = _run_release("notes", "--version", "0.5.13")
    assert proc.returncode == 0, proc.stderr
    assert "ExportTargetSpec" in proc.stdout
    assert "## 0.5.12" not in proc.stdout

    out_file = tmp_path / "release-notes.md"
    to_file = _run_release("notes", "--version", "0.5.13", "--out", str(out_file))
    assert to_file.returncode == 0, to_file.stderr
    assert out_file.read_text(encoding="utf-8").strip() == proc.stdout.strip()

    missing = _run_release("notes", "--version", "9.9.9")
    assert missing.returncode == 1
    assert "9.9.9" in missing.stderr

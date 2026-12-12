#!/usr/bin/env python3
"""Release metadata verification, version bump, and changelog notes extraction."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

CLAUDE_MARKETPLACE = Path(".claude-plugin/marketplace.json")
CODEBUDDY_MARKETPLACE = Path(".codebuddy-plugin/marketplace.json")
CLAUDE_PLUGIN_MANIFEST = Path("integrations/claude/.claude-plugin/plugin.json")
WORKBUDDY_PLUGIN_MANIFEST = Path("integrations/workbuddy/.codebuddy-plugin/plugin.json")
ZCODE_PLUGIN_MANIFEST = Path("integrations/zcode/.zcode-plugin/plugin.json")


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "detail": self.detail}


@dataclass(frozen=True)
class PlannedChange:
    file: str
    field: str
    old: str | None
    new: str
    changed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "field": self.field,
            "old": self.old,
            "new": self.new,
            "changed": self.changed,
        }


def is_valid_semver(version: str) -> bool:
    return bool(SEMVER_RE.match(version))


def read_pyproject_version(repo_root: Path) -> str:
    data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    project = data.get("project")
    if not isinstance(project, dict) or not isinstance(project.get("version"), str):
        raise ValueError("pyproject.toml missing [project].version")
    return project["version"]


def _section_heading_re(version: str) -> re.Pattern[str]:
    return re.compile(
        rf"^##\s+{re.escape(version)}(?:\s+-\s+\d{{4}}-\d{{2}}-\d{{2}})?\s*$"
    )


def extract_changelog_notes(changelog_text: str, version: str) -> str | None:
    lines = changelog_text.splitlines()
    heading_re = _section_heading_re(version)
    start_idx: int | None = None
    for idx, line in enumerate(lines):
        if heading_re.match(line):
            start_idx = idx + 1
            break
    if start_idx is None:
        return None
    body_lines: list[str] = []
    for line in lines[start_idx:]:
        if re.match(r"^##\s+", line):
            break
        body_lines.append(line)
    body = "\n".join(body_lines).strip()
    return body if body else None


def _run_subprocess(
    cmd: list[str],
    cwd: Path,
    *,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return -1, "", f"{type(exc).__name__}: {exc}"
    return proc.returncode, proc.stdout, proc.stderr


def _tail_error(stdout: str, stderr: str, rc: int) -> str:
    lines = (stderr or stdout or "").strip().splitlines()
    return lines[-1] if lines else f"exited with code {rc}"


def _check_git_clean(repo_root: Path) -> CheckResult:
    env = dict(os.environ)
    env["GIT_CEILING_DIRECTORIES"] = str(repo_root.resolve().parent)
    rc, stdout, stderr = _run_subprocess(
        ["git", "-C", str(repo_root), "status", "--porcelain"],
        cwd=repo_root,
        env=env,
    )
    if rc != 0:
        return CheckResult("git_clean", False, _tail_error(stdout, stderr, rc))
    dirty_lines = [line for line in stdout.splitlines() if line.strip()]
    if dirty_lines:
        return CheckResult(
            "git_clean",
            False,
            f"working tree has {len(dirty_lines)} uncommitted change(s)",
        )
    return CheckResult("git_clean", True, "working tree clean")


def _check_pyproject(repo_root: Path, version: str) -> CheckResult:
    try:
        actual = read_pyproject_version(repo_root)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        return CheckResult("pyproject_version", False, str(exc))
    if actual != version:
        return CheckResult(
            "pyproject_version",
            False,
            f"pyproject.toml version {actual!r} != {version!r}",
        )
    return CheckResult("pyproject_version", True, f"pyproject.toml == {version}")


def _check_server_json(repo_root: Path, version: str) -> CheckResult:
    path = repo_root / "server.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return CheckResult("server_json_version", False, f"server.json invalid: {exc}")
    if not isinstance(data, dict):
        return CheckResult("server_json_version", False, "server.json must be a JSON object")

    mismatches: list[str] = []
    top_version = data.get("version")
    if top_version != version:
        mismatches.append(f"version={top_version!r}")
    packages = data.get("packages")
    if not isinstance(packages, list) or not packages:
        mismatches.append("packages missing or empty")
    else:
        for idx, pkg in enumerate(packages):
            pkg_ver = pkg.get("version") if isinstance(pkg, dict) else None
            if pkg_ver != version:
                mismatches.append(f"packages[{idx}].version={pkg_ver!r}")

    if mismatches:
        return CheckResult(
            "server_json_version",
            False,
            f"expected {version!r}, found {', '.join(mismatches)}",
        )
    return CheckResult(
        "server_json_version",
        True,
        f"server.json top-level and {len(packages)} package(s) == {version}",
    )


def _check_changelog(repo_root: Path, version: str) -> CheckResult:
    path = repo_root / "CHANGELOG.md"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return CheckResult("changelog", False, str(exc))
    notes = extract_changelog_notes(text, version)
    if notes is None:
        return CheckResult(
            "changelog",
            False,
            f"CHANGELOG.md missing non-empty '## {version}' section",
        )
    return CheckResult("changelog", True, f"CHANGELOG.md has section for {version}")


def _check_validate_plugins(repo_root: Path, python_exe: str) -> CheckResult:
    script = repo_root / "scripts" / "validate_plugins.py"
    if not script.is_file():
        script = REPO_ROOT / "scripts" / "validate_plugins.py"
    rc, stdout, stderr = _run_subprocess(
        [python_exe, str(script), str(repo_root)],
        cwd=repo_root,
    )
    if rc != 0:
        return CheckResult("validate_plugins", False, _tail_error(stdout, stderr, rc))
    return CheckResult("validate_plugins", True, "plugin/marketplace validation ok")


def _check_verify(repo_root: Path, python_exe: str) -> CheckResult:
    script = repo_root / "scripts" / "verify.py"
    if not script.is_file():
        script = REPO_ROOT / "scripts" / "verify.py"
    rc, stdout, stderr = _run_subprocess(
        [python_exe, str(script), "--mode", "checks", "--json"],
        cwd=repo_root,
    )
    if rc != 0:
        return CheckResult("verify_checks", False, _tail_error(stdout, stderr, rc))
    return CheckResult("verify_checks", True, "verify.py --mode checks passed")


def run_check(
    *,
    version: str | None = None,
    allow_dirty: bool = False,
    skip_checks: bool = False,
    repo_root: Path = REPO_ROOT,
    python_exe: str = sys.executable,
) -> dict[str, Any]:
    resolved_version = version
    if resolved_version is None:
        try:
            resolved_version = read_pyproject_version(repo_root)
        except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
            res = CheckResult("pyproject_version", False, str(exc))
            return {
                "command": "check",
                "version": None,
                "ok": False,
                "checks": [res.to_dict()],
                "failed": [res.name],
            }

    checks: list[CheckResult] = []
    if is_valid_semver(resolved_version):
        checks.append(CheckResult("semver", True, resolved_version))
    else:
        checks.append(
            CheckResult("semver", False, f"invalid semver: {resolved_version!r} (expected X.Y.Z)")
        )

    if not allow_dirty:
        checks.append(_check_git_clean(repo_root))

    checks.append(_check_pyproject(repo_root, resolved_version))
    checks.append(_check_server_json(repo_root, resolved_version))
    checks.append(_check_changelog(repo_root, resolved_version))
    checks.append(_check_validate_plugins(repo_root, python_exe))

    if not skip_checks:
        checks.append(_check_verify(repo_root, python_exe))

    failed = [c.name for c in checks if not c.ok]
    return {
        "command": "check",
        "version": resolved_version,
        "ok": not failed,
        "checks": [c.to_dict() for c in checks],
        "failed": failed,
    }


def _update_pyproject_text(text: str, new_version: str) -> tuple[str, str]:
    in_project = False
    lines = text.splitlines(keepends=True)
    old_version: str | None = None
    out: list[str] = []
    replaced = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_project = stripped == "[project]"
        if in_project and not replaced:
            match = re.match(r'^(\s*version\s*=\s*")([^"]+)(".*)$', line.rstrip("\r\n"))
            if match:
                old_version = match.group(2)
                newline = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
                out.append(f"{match.group(1)}{new_version}{match.group(3)}{newline}")
                replaced = True
                continue
        out.append(line)

    if old_version is None:
        raise ValueError("pyproject.toml missing [project].version")
    return "".join(out), old_version


def _update_changelog_text(text: str, version: str, release_date: str) -> tuple[str, bool]:
    if any(_section_heading_re(version).match(line) for line in text.splitlines()):
        return text, False

    new_block = f"## {version} - {release_date}\n\n- TODO: summarize changes for {version}.\n\n"
    lines = text.splitlines(keepends=True)

    for idx, line in enumerate(lines):
        if re.match(r"^##\s+\d+\.\d+\.\d+", line):
            return "".join(lines[:idx]) + new_block + "".join(lines[idx:]), True

    suffix = "" if (not text or text.endswith("\n")) else "\n"
    sep = "\n" if text and not text.endswith("\n\n") else ""
    return f"{text}{suffix}{sep}{new_block}", True


def _format_json(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _resolve_uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "uv"
    return str(fallback) if fallback.is_file() else None


def run_bump(
    *,
    version: str,
    claude_version: str | None = None,
    workbuddy_version: str | None = None,
    release_date: str | None = None,
    dry_run: bool = False,
    no_lock: bool = False,
    repo_root: Path = REPO_ROOT,
    python_exe: str = sys.executable,
) -> dict[str, Any]:
    for label, val in (
        ("--version", version),
        ("--claude-version", claude_version),
        ("--workbuddy-version", workbuddy_version),
    ):
        if val is not None and not is_valid_semver(val):
            return {
                "command": "bump",
                "version": version,
                "dry_run": dry_run,
                "ok": False,
                "error": f"invalid semver for {label}: {val!r} (expected X.Y.Z)",
                "changes": [],
                "files": [],
            }

    date_str = release_date or dt.date.today().isoformat()
    if not DATE_RE.match(date_str):
        return {
            "command": "bump",
            "version": version,
            "dry_run": dry_run,
            "ok": False,
            "error": f"invalid --date: {date_str!r} (expected YYYY-MM-DD)",
            "changes": [],
            "files": [],
        }

    planned_writes: dict[Path, str] = {}
    changes: list[PlannedChange] = []

    pyproject_path = repo_root / "pyproject.toml"
    pyproject_text = pyproject_path.read_text(encoding="utf-8")
    new_pyproject, old_pyproject_ver = _update_pyproject_text(pyproject_text, version)
    pyproject_changed = new_pyproject != pyproject_text
    changes.append(
        PlannedChange("pyproject.toml", "project.version", old_pyproject_ver, version, pyproject_changed)
    )
    if pyproject_changed:
        planned_writes[pyproject_path] = new_pyproject

    server_path = repo_root / "server.json"
    server_text = server_path.read_text(encoding="utf-8")
    server_data = json.loads(server_text)
    server_changed = False
    old_server_ver = server_data.get("version")
    if old_server_ver != version:
        server_data["version"] = version
        server_changed = True
    changes.append(
        PlannedChange("server.json", "version", old_server_ver, version, old_server_ver != version)
    )
    for idx, pkg in enumerate(server_data.get("packages", [])):
        old_pkg_ver = pkg.get("version")
        if old_pkg_ver != version:
            pkg["version"] = version
            server_changed = True
        changes.append(
            PlannedChange(
                "server.json",
                f"packages[{idx}].version",
                old_pkg_ver,
                version,
                old_pkg_ver != version,
            )
        )
    if server_changed:
        planned_writes[server_path] = _format_json(server_data)

    claude_market_path = repo_root / CLAUDE_MARKETPLACE
    claude_market_data: dict[str, Any] | None = None
    claude_market_dirty = False

    def load_claude_market() -> dict[str, Any]:
        nonlocal claude_market_data
        if claude_market_data is None:
            claude_market_data = json.loads(claude_market_path.read_text(encoding="utf-8"))
        return claude_market_data

    if claude_version is not None:
        plugin_path = repo_root / CLAUDE_PLUGIN_MANIFEST
        plugin_data = json.loads(plugin_path.read_text(encoding="utf-8"))
        old_ver = plugin_data.get("version")
        changed = old_ver != claude_version
        if changed:
            plugin_data["version"] = claude_version
            planned_writes[plugin_path] = _format_json(plugin_data)
        changes.append(
            PlannedChange(
                CLAUDE_PLUGIN_MANIFEST.as_posix(), "version", old_ver, claude_version, changed
            )
        )

        market = load_claude_market()
        for entry in market.get("plugins", []):
            if entry.get("name") == "compound-memory" or entry.get("source") == "./integrations/claude":
                old_entry_ver = entry.get("version")
                entry_changed = old_entry_ver != claude_version
                if entry_changed:
                    entry["version"] = claude_version
                    claude_market_dirty = True
                changes.append(
                    PlannedChange(
                        CLAUDE_MARKETPLACE.as_posix(),
                        "plugins[compound-memory].version",
                        old_entry_ver,
                        claude_version,
                        entry_changed,
                    )
                )

    if workbuddy_version is not None:
        wb_plugin_path = repo_root / WORKBUDDY_PLUGIN_MANIFEST
        wb_plugin_data = json.loads(wb_plugin_path.read_text(encoding="utf-8"))
        old_wb_ver = wb_plugin_data.get("version")
        wb_changed = old_wb_ver != workbuddy_version
        if wb_changed:
            wb_plugin_data["version"] = workbuddy_version
            planned_writes[wb_plugin_path] = _format_json(wb_plugin_data)
        changes.append(
            PlannedChange(
                WORKBUDDY_PLUGIN_MANIFEST.as_posix(),
                "version",
                old_wb_ver,
                workbuddy_version,
                wb_changed,
            )
        )

        cb_market_path = repo_root / CODEBUDDY_MARKETPLACE
        cb_market_data = json.loads(cb_market_path.read_text(encoding="utf-8"))
        cb_market_dirty = False
        for entry in cb_market_data.get("plugins", []):
            if entry.get("name") == "compound-memory" or entry.get("source") == "./integrations/workbuddy":
                old_entry_ver = entry.get("version")
                entry_changed = old_entry_ver != workbuddy_version
                if entry_changed:
                    entry["version"] = workbuddy_version
                    cb_market_dirty = True
                changes.append(
                    PlannedChange(
                        CODEBUDDY_MARKETPLACE.as_posix(),
                        "plugins[compound-memory].version",
                        old_entry_ver,
                        workbuddy_version,
                        entry_changed,
                    )
                )
        if cb_market_dirty:
            planned_writes[cb_market_path] = _format_json(cb_market_data)

        zc_plugin_path = repo_root / ZCODE_PLUGIN_MANIFEST
        zc_plugin_data = json.loads(zc_plugin_path.read_text(encoding="utf-8"))
        old_zc_ver = zc_plugin_data.get("version")
        zc_changed = old_zc_ver != workbuddy_version
        if zc_changed:
            zc_plugin_data["version"] = workbuddy_version
            planned_writes[zc_plugin_path] = _format_json(zc_plugin_data)
        changes.append(
            PlannedChange(
                ZCODE_PLUGIN_MANIFEST.as_posix(),
                "version",
                old_zc_ver,
                workbuddy_version,
                zc_changed,
            )
        )

        market = load_claude_market()
        for entry in market.get("plugins", []):
            if entry.get("name") == "compound-memory-zcode" or entry.get("source") == "./integrations/zcode":
                old_entry_ver = entry.get("version")
                entry_changed = old_entry_ver != workbuddy_version
                if entry_changed:
                    entry["version"] = workbuddy_version
                    claude_market_dirty = True
                changes.append(
                    PlannedChange(
                        CLAUDE_MARKETPLACE.as_posix(),
                        "plugins[compound-memory-zcode].version",
                        old_entry_ver,
                        workbuddy_version,
                        entry_changed,
                    )
                )

    if claude_market_dirty and claude_market_data is not None:
        planned_writes[claude_market_path] = _format_json(claude_market_data)

    changelog_path = repo_root / "CHANGELOG.md"
    changelog_text = changelog_path.read_text(encoding="utf-8")
    new_changelog, changelog_changed = _update_changelog_text(changelog_text, version, date_str)
    changes.append(
        PlannedChange(
            "CHANGELOG.md",
            f"section[{version}]",
            "present" if not changelog_changed else "missing",
            f"## {version} - {date_str}",
            changelog_changed,
        )
    )
    if changelog_changed:
        planned_writes[changelog_path] = new_changelog

    touched_files = sorted({c.file for c in changes if c.changed})
    report: dict[str, Any] = {
        "command": "bump",
        "version": version,
        "date": date_str,
        "dry_run": dry_run,
        "ok": True,
        "changes": [c.to_dict() for c in changes],
        "files": touched_files,
    }

    if dry_run:
        return report

    for path, content in planned_writes.items():
        path.write_text(content, encoding="utf-8")

    if not no_lock:
        uv_bin = _resolve_uv()
        if uv_bin is None:
            report["ok"] = False
            report["error"] = "uv executable not found (pass --no-lock to skip)"
            return report
        rc, stdout, stderr = _run_subprocess([uv_bin, "lock"], cwd=repo_root)
        if rc != 0:
            report["ok"] = False
            report["error"] = f"uv lock failed: {_tail_error(stdout, stderr, rc)}"
            return report

    plugin_check = _check_validate_plugins(repo_root, python_exe)
    report["validate_plugins"] = plugin_check.to_dict()
    if not plugin_check.ok:
        report["ok"] = False
        report["error"] = f"validate_plugins failed: {plugin_check.detail}"
    return report


def run_notes(
    *,
    version: str,
    out_path: Path | None = None,
    repo_root: Path = REPO_ROOT,
) -> tuple[bool, str]:
    if not is_valid_semver(version):
        return False, f"invalid semver: {version!r} (expected X.Y.Z)"
    changelog_path = repo_root / "CHANGELOG.md"
    try:
        text = changelog_path.read_text(encoding="utf-8")
    except OSError as exc:
        return False, str(exc)
    body = extract_changelog_notes(text, version)
    if body is None:
        return False, f"CHANGELOG.md missing non-empty '## {version}' section"
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(body + "\n", encoding="utf-8")
    return True, body


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="release.py",
        description="Automated release checker, version bumper, and changelog notes extractor.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help=argparse.SUPPRESS,
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_check = sub.add_parser("check", help="Verify release metadata and manifests.")
    p_check.add_argument("--version", default=None, help="Target semver X.Y.Z (default: pyproject.toml)")
    p_check.add_argument("--allow-dirty", action="store_true", help="Skip clean git working tree check")
    p_check.add_argument("--skip-checks", action="store_true", help="Skip scripts/verify.py --mode checks")
    p_check.add_argument("--json", dest="as_json", action="store_true", help="Output JSON report")

    p_bump = sub.add_parser("bump", help="Bump versions across release manifests and CHANGELOG.md.")
    p_bump.add_argument("--version", required=True, help="Target package semver X.Y.Z")
    p_bump.add_argument("--claude-version", default=None, help="Target Claude plugin semver A.B.C")
    p_bump.add_argument("--workbuddy-version", default=None, help="Target WorkBuddy/ZCode plugin semver D.E.F")
    p_bump.add_argument("--date", default=None, help="Release date YYYY-MM-DD (default: today)")
    p_bump.add_argument("--dry-run", action="store_true", help="Preview changes without modifying disk")
    p_bump.add_argument("--no-lock", action="store_true", help="Skip running uv lock after bump")
    p_bump.add_argument("--json", dest="as_json", action="store_true", help="Output JSON report")

    p_notes = sub.add_parser("notes", help="Extract release notes for a version from CHANGELOG.md.")
    p_notes.add_argument("--version", required=True, help="Target semver X.Y.Z")
    p_notes.add_argument("--out", type=Path, default=None, help="Write notes to file instead of stdout")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root: Path = args.repo_root.resolve()

    if args.subcommand == "check":
        report = run_check(
            version=args.version,
            allow_dirty=args.allow_dirty,
            skip_checks=args.skip_checks,
            repo_root=repo_root,
        )
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            for item in report["checks"]:
                status = "OK" if item["ok"] else "FAIL"
                print(f"[{status}] {item['name']}: {item['detail']}")
            verdict = "PASS" if report["ok"] else "FAIL"
            print(f"release check ({report['version']}): {verdict}")
        return 0 if report["ok"] else 1

    if args.subcommand == "bump":
        report = run_bump(
            version=args.version,
            claude_version=args.claude_version,
            workbuddy_version=args.workbuddy_version,
            release_date=args.date,
            dry_run=args.dry_run,
            no_lock=args.no_lock,
            repo_root=repo_root,
        )
        if args.as_json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            if not report["ok"] and report.get("error"):
                print(f"error: {report['error']}", file=sys.stderr)
            prefix = "[dry-run] " if report["dry_run"] else ""
            for ch in report["changes"]:
                state = "update" if ch["changed"] else "unchanged"
                print(f"{prefix}{state} {ch['file']} ({ch['field']}): {ch['old']} -> {ch['new']}")
        return 0 if report["ok"] else 1

    if args.subcommand == "notes":
        ok, payload = run_notes(version=args.version, out_path=args.out, repo_root=repo_root)
        if not ok:
            print(f"error: {payload}", file=sys.stderr)
            return 1
        if args.out is None:
            print(payload)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

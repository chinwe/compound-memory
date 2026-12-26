"""Tests for scripts/verify.py and scripts/equivalence_smoke.py."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str) -> ModuleType:
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_script_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


verify = _load_script("verify")
equivalence_smoke = _load_script("equivalence_smoke")


def _ok_result(step: verify.Step, _cwd: Path) -> verify.StepResult:
    return verify.StepResult(
        name=step.name,
        cmd=step.cmd,
        returncode=0,
        elapsed_s=0.01,
        ok=True,
    )


def _fail_result(step: verify.Step, _cwd: Path) -> verify.StepResult:
    return verify.StepResult(
        name=step.name,
        cmd=step.cmd,
        returncode=1,
        elapsed_s=0.01,
        ok=False,
        error="mock failure",
    )


def _inconclusive_result(step: verify.Step, _cwd: Path) -> verify.StepResult:
    return verify.StepResult(
        name=step.name,
        cmd=step.cmd,
        returncode=-1,
        elapsed_s=0.01,
        ok=False,
        inconclusive=True,
        error="OSError: mock spawn failure",
    )


class TestBuildSteps:
    def test_checks_mode_steps(self) -> None:
        steps = verify.build_steps("checks", repo_root=REPO_ROOT, python_exe=sys.executable)
        assert [s.name for s in steps] == [
            "mypy",
            "check_git_calls",
            "check_write_lock",
            "check_confidence_evidence",
            "check_batch_index",
            "validate_plugins",
            "equivalence_smoke",
            "eval_retrieval",
        ]
        assert "--no-tlc" in steps[2].cmd
        assert "--no-tlc" in steps[3].cmd
        assert "--no-tlc" in steps[4].cmd
        assert "--baseline" in steps[-1].cmd
        assert "--quiet" in steps[-1].cmd
        assert "--no-incremental" in steps[0].cmd
        assert "src/compound_memory" in steps[0].cmd

    def test_fast_mode_default_and_custom_pytest_target(self) -> None:
        default_steps = verify.build_steps("fast", repo_root=REPO_ROOT, python_exe=sys.executable)
        assert [s.name for s in default_steps] == [
            "mypy",
            "check_git_calls",
            "check_write_lock",
            "check_confidence_evidence",
            "check_batch_index",
            "validate_plugins",
            "equivalence_smoke",
            "eval_retrieval",
            "pytest_fast",
        ]
        assert "tests/contracts/" in default_steps[-1].cmd

        custom_steps = verify.build_steps(
            "fast",
            pytest_target="tests/test_verify_scripts.py",
            repo_root=REPO_ROOT,
            python_exe=sys.executable,
        )
        assert "tests/test_verify_scripts.py" in custom_steps[-1].cmd

    def test_full_mode_with_and_without_wheel(self) -> None:
        base_steps = verify.build_steps("full", repo_root=REPO_ROOT, python_exe=sys.executable)
        assert [s.name for s in base_steps] == [
            "pytest_full",
            "mypy",
            "check_git_calls",
            "check_write_lock",
            "check_confidence_evidence",
            "check_batch_index",
            "validate_plugins",
            "equivalence_smoke",
            "eval_retrieval",
        ]
        assert "tests/" in base_steps[0].cmd

        wheel_steps = verify.build_steps(
            "full",
            include_wheel=True,
            repo_root=REPO_ROOT,
            python_exe=sys.executable,
        )
        assert [s.name for s in wheel_steps] == [
            "pytest_full",
            "mypy",
            "check_git_calls",
            "check_write_lock",
            "check_confidence_evidence",
            "check_batch_index",
            "validate_plugins",
            "equivalence_smoke",
            "eval_retrieval",
            "wheel_smoke",
        ]
        assert wheel_steps[-1].cmd[0] == "bash"


class TestLoopRunner:
    def test_loop_stops_on_first_pass(self) -> None:
        calls: list[str] = []

        def runner(step: verify.Step, cwd: Path) -> verify.StepResult:
            calls.append(step.name)
            return _ok_result(step, cwd)

        report = verify.run_loop("checks", max_iters=3, runner=runner, quiet=True)
        assert report["mode"] == "loop"
        assert report["verdict"] == "VERIFIED"
        assert len(report["iterations"]) == 1
        assert report["failed_steps"] == []
        assert calls == [
            "mypy",
            "check_git_calls",
            "check_write_lock",
            "check_confidence_evidence",
            "check_batch_index",
            "validate_plugins",
            "equivalence_smoke",
            "eval_retrieval",
        ]

    def test_loop_exhausts_max_iters_as_not_verified(self) -> None:
        on_fail_calls: list[str] = []

        def shell_runner(cmd: str, _cwd: Path) -> tuple[int, str | None]:
            on_fail_calls.append(cmd)
            return 0, None

        report = verify.run_loop(
            "checks",
            max_iters=3,
            on_fail_cmd="echo retry",
            runner=_fail_result,
            shell_runner=shell_runner,
            quiet=True,
        )
        assert report["verdict"] == "NOT_VERIFIED"
        assert len(report["iterations"]) == 3
        assert on_fail_calls == ["echo retry", "echo retry"]
        assert report["failed_steps"] == [
            "mypy",
            "check_git_calls",
            "check_write_lock",
            "check_confidence_evidence",
            "check_batch_index",
            "validate_plugins",
            "equivalence_smoke",
            "eval_retrieval",
        ]

    def test_loop_recovers_after_on_fail_cmd(self) -> None:
        attempt = 0

        def runner(step: verify.Step, cwd: Path) -> verify.StepResult:
            nonlocal attempt
            if step.name == "mypy":
                attempt += 1
            if attempt == 1 and step.name == "mypy":
                return _fail_result(step, cwd)
            return _ok_result(step, cwd)

        on_fail_calls: list[str] = []

        def shell_runner(cmd: str, _cwd: Path) -> tuple[int, str | None]:
            on_fail_calls.append(cmd)
            return 0, None

        report = verify.run_loop(
            "checks",
            max_iters=3,
            on_fail_cmd="echo fix",
            runner=runner,
            shell_runner=shell_runner,
            quiet=True,
        )
        assert report["verdict"] == "VERIFIED"
        assert len(report["iterations"]) == 2
        assert on_fail_calls == ["echo fix"]

    def test_inconclusive_verdict(self) -> None:
        report = verify.run_loop(
            "checks",
            max_iters=1,
            runner=_inconclusive_result,
            quiet=True,
        )
        assert report["verdict"] == "INCONCLUSIVE"


class TestTrailAndCli:
    def test_trail_creates_header_and_appends_rows(self, tmp_path: Path) -> None:
        trail = tmp_path / "runs" / "trail.tsv"
        verify.append_trail(
            trail,
            mode="fast",
            verdict="VERIFIED",
            elapsed_s=1.234,
            git_sha="abc1234",
            failed_steps=[],
            timestamp="2026-12-12T00:00:00+00:00",
        )
        verify.append_trail(
            trail,
            mode="full",
            verdict="NOT_VERIFIED",
            elapsed_s=4.5,
            git_sha="abc1234",
            failed_steps=["mypy", "pytest_full"],
            timestamp="2026-12-12T00:01:00+00:00",
        )
        lines = trail.read_text(encoding="utf-8").splitlines()
        assert lines == [
            "timestamp\tmode\tverdict\telapsed_s\tgit_sha\tfailed_steps",
            "2026-12-12T00:00:00+00:00\tfast\tVERIFIED\t1.234\tabc1234\t",
            "2026-12-12T00:01:00+00:00\tfull\tNOT_VERIFIED\t4.500\tabc1234\tmypy,pytest_full",
        ]

    def test_invalid_max_iters_fails_cleanly(self, capsys: pytest.CaptureFixture[str]) -> None:
        code = verify.main(["--mode", "loop", "--max-iters", "0"])
        assert code == 2
        err = capsys.readouterr().err
        assert "--max-iters" in err

    def test_main_json_and_trail_with_mocked_runner(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        trail = tmp_path / "verify-trail.tsv"
        monkeypatch.setattr(verify, "run_step", lambda step, cwd, quiet=False: _ok_result(step, cwd))
        code = verify.main(["--mode", "checks", "--json", "--trail", str(trail)])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["mode"] == "checks"
        assert payload["verdict"] == "VERIFIED"
        assert len(trail.read_text(encoding="utf-8").splitlines()) == 2


class TestEquivalenceSmokeLive:
    def test_run_smoke_end_to_end(self) -> None:
        report = equivalence_smoke.run_smoke()
        assert report["ok"] is True, report
        expected_checks = {
            "cli:init",
            "cli:write",
            "cli:link",
            "cli:search_filtered_with_neighbor",
            "cli:feedback",
            "cli:explain",
            "cli:stats",
            "cli:doctor",
            "cli:review_queue_and_resolve",
            "cli:extract_and_apply",
            "cli:dream",
            "cli:skill_export_status",
            "mcp:list_tools",
            "mcp:memory_write",
            "mcp:memory_link",
            "mcp:memory_search",
            "mcp:memory_get",
            "mcp:memory_feedback",
        }
        assert expected_checks.issubset(set(report["checks"]))
        assert report["elapsed_s"] >= 0

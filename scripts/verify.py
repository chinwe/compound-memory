#!/usr/bin/env python3
"""Canonical verification gate and bounded loop runner for compound-memory."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[1]
TRAIL_HEADER = "timestamp\tmode\tverdict\telapsed_s\tgit_sha\tfailed_steps\n"


@dataclass(frozen=True)
class Step:
    name: str
    cmd: list[str]


@dataclass(frozen=True)
class StepResult:
    name: str
    cmd: list[str]
    returncode: int
    elapsed_s: float
    ok: bool
    inconclusive: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "name": self.name,
            "cmd": self.cmd,
            "returncode": self.returncode,
            "elapsed_s": self.elapsed_s,
            "ok": self.ok,
        }
        if self.inconclusive:
            out["inconclusive"] = True
        if self.error:
            out["error"] = self.error
        return out


StepRunner = Callable[[Step, Path], StepResult]
ShellRunner = Callable[[str, Path], tuple[int, str | None]]


def resolve_tool_cmd(tool_name: str, python_exe: str = sys.executable) -> list[str]:
    bin_dir = Path(python_exe).parent
    for candidate_name in (tool_name, f"{tool_name}.exe"):
        candidate = bin_dir / candidate_name
        if candidate.is_file():
            return [str(candidate)]
    return [python_exe, "-m", tool_name]


def build_steps(
    mode: str,
    *,
    pytest_target: str | None = None,
    include_wheel: bool = False,
    repo_root: Path = REPO_ROOT,
    python_exe: str = sys.executable,
) -> list[Step]:
    mypy_cmd = resolve_tool_cmd("mypy", python_exe) + [
        "--no-incremental",
        "src/compound_memory",
    ]
    pytest_base = resolve_tool_cmd("pytest", python_exe)
    checks_steps = [
        Step("mypy", mypy_cmd),
        Step("check_git_calls", [python_exe, str(repo_root / "scripts" / "check_git_calls.py")]),
        Step(
            "check_write_lock",
            [
                python_exe,
                str(repo_root / "verification" / "feedback-write-lock" / "check.py"),
                "--no-tlc",
            ],
        ),
        Step(
            "check_confidence_evidence",
            [
                python_exe,
                str(repo_root / "verification" / "confidence-evidence" / "check.py"),
                "--no-tlc",
            ],
        ),
        Step(
            "check_batch_index",
            [
                python_exe,
                str(repo_root / "verification" / "batch-index-consistency" / "check.py"),
                "--no-tlc",
            ],
        ),
        Step("validate_plugins", [python_exe, str(repo_root / "scripts" / "validate_plugins.py")]),
        Step("equivalence_smoke", [python_exe, str(repo_root / "scripts" / "equivalence_smoke.py")]),
        Step(
            "eval_retrieval",
            [
                python_exe,
                str(repo_root / "scripts" / "eval_retrieval.py"),
                "--baseline",
                str(repo_root / "docs" / "eval" / "results" / "retrieval-baseline.json"),
                "--quiet",
            ],
        ),
    ]

    if mode == "checks":
        return checks_steps

    if mode == "fast":
        target = pytest_target if pytest_target else "tests/contracts/"
        return checks_steps + [Step("pytest_fast", pytest_base + [target, "-q"])]

    if mode == "full":
        steps = [Step("pytest_full", pytest_base + ["tests/", "-q"])] + checks_steps
        if include_wheel:
            steps.append(
                Step("wheel_smoke", ["bash", str(repo_root / "scripts" / "wheel_smoke.sh")])
            )
        return steps

    raise ValueError(f"unsupported mode: {mode}")


def run_step(step: Step, cwd: Path, *, quiet: bool = False) -> StepResult:
    started = time.monotonic()
    try:
        proc = subprocess.run(
            step.cmd,
            cwd=str(cwd),
            capture_output=quiet,
            text=True,
            check=False,
        )
    except OSError as exc:
        elapsed = round(time.monotonic() - started, 3)
        return StepResult(
            name=step.name,
            cmd=step.cmd,
            returncode=-1,
            elapsed_s=elapsed,
            ok=False,
            inconclusive=True,
            error=f"{type(exc).__name__}: {exc}",
        )
    elapsed = round(time.monotonic() - started, 3)
    error = None
    if proc.returncode != 0 and quiet:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        error = tail[-1] if tail else f"exited with code {proc.returncode}"
    return StepResult(
        name=step.name,
        cmd=step.cmd,
        returncode=proc.returncode,
        elapsed_s=elapsed,
        ok=proc.returncode == 0,
        error=error,
    )


def _run_shell_cmd(cmd: str, cwd: Path, *, quiet: bool = False) -> tuple[int, str | None]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            shell=True,
            capture_output=quiet,
            text=True,
            check=False,
        )
    except OSError as exc:
        return -1, f"{type(exc).__name__}: {exc}"
    if proc.returncode != 0 and quiet:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return proc.returncode, tail[-1] if tail else f"exited with code {proc.returncode}"
    return proc.returncode, None


def compute_verdict(results: list[StepResult]) -> str:
    if any(r.inconclusive for r in results):
        return "INCONCLUSIVE"
    if all(r.ok for r in results):
        return "VERIFIED"
    return "NOT_VERIFIED"


def run_once(
    mode: str,
    *,
    pytest_target: str | None = None,
    include_wheel: bool = False,
    repo_root: Path = REPO_ROOT,
    python_exe: str = sys.executable,
    runner: StepRunner | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    steps = build_steps(
        mode,
        pytest_target=pytest_target,
        include_wheel=include_wheel,
        repo_root=repo_root,
        python_exe=python_exe,
    )
    step_runner: StepRunner = (
        runner if runner is not None else (lambda s, c: run_step(s, c, quiet=quiet))
    )
    started = time.monotonic()
    results: list[StepResult] = []
    for step in steps:
        if not quiet:
            print(f"[verify] running {step.name}: {' '.join(step.cmd)}", file=sys.stderr)
        res = step_runner(step, repo_root)
        results.append(res)
        status = "OK" if res.ok else ("INCONCLUSIVE" if res.inconclusive else "FAIL")
        print(
            f"[verify] {step.name}: {status} ({res.elapsed_s:.2f}s)",
            file=sys.stderr,
        )
    elapsed = round(time.monotonic() - started, 3)
    verdict = compute_verdict(results)
    failed = [r.name for r in results if not r.ok]
    return {
        "mode": mode,
        "verdict": verdict,
        "steps": [r.to_dict() for r in results],
        "failed_steps": failed,
        "elapsed_s": elapsed,
    }


def run_loop(
    target: str,
    *,
    max_iters: int = 3,
    on_fail_cmd: str | None = None,
    pytest_target: str | None = None,
    include_wheel: bool = False,
    repo_root: Path = REPO_ROOT,
    python_exe: str = sys.executable,
    runner: StepRunner | None = None,
    shell_runner: ShellRunner | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    if max_iters < 1:
        raise ValueError("--max-iters must be >= 1")

    sh_runner: ShellRunner = (
        shell_runner
        if shell_runner is not None
        else (lambda cmd, c: _run_shell_cmd(cmd, c, quiet=quiet))
    )
    started = time.monotonic()
    iterations: list[dict[str, Any]] = []
    final_verdict = "NOT_VERIFIED"
    last_failed: list[str] = []

    for idx in range(1, max_iters + 1):
        print(f"[verify] loop iteration {idx}/{max_iters} (target={target})", file=sys.stderr)
        run_report = run_once(
            target,
            pytest_target=pytest_target,
            include_wheel=include_wheel,
            repo_root=repo_root,
            python_exe=python_exe,
            runner=runner,
            quiet=quiet,
        )
        iter_record: dict[str, Any] = {
            "iteration": idx,
            "verdict": run_report["verdict"],
            "steps": run_report["steps"],
            "failed_steps": run_report["failed_steps"],
            "elapsed_s": run_report["elapsed_s"],
        }
        final_verdict = run_report["verdict"]
        last_failed = run_report["failed_steps"]

        if final_verdict == "VERIFIED":
            iterations.append(iter_record)
            break

        if idx < max_iters and on_fail_cmd:
            print(f"[verify] running on-fail-cmd: {on_fail_cmd}", file=sys.stderr)
            rc, err = sh_runner(on_fail_cmd, repo_root)
            iter_record["on_fail_cmd"] = {"cmd": on_fail_cmd, "returncode": rc}
            if err:
                iter_record["on_fail_cmd"]["error"] = err
        iterations.append(iter_record)

    elapsed = round(time.monotonic() - started, 3)
    return {
        "mode": "loop",
        "target": target,
        "verdict": final_verdict,
        "iterations": iterations,
        "failed_steps": last_failed,
        "elapsed_s": elapsed,
    }


def current_git_sha(repo_root: Path = REPO_ROOT) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return "unknown"
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else "unknown"


def append_trail(
    trail_path: Path,
    *,
    mode: str,
    verdict: str,
    elapsed_s: float,
    git_sha: str,
    failed_steps: list[str],
    timestamp: str | None = None,
) -> None:
    trail_path.parent.mkdir(parents=True, exist_ok=True)
    needs_header = not trail_path.exists() or trail_path.stat().st_size == 0
    ts = timestamp or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    failed_col = ",".join(failed_steps)
    row = f"{ts}\t{mode}\t{verdict}\t{elapsed_s:.3f}\t{git_sha}\t{failed_col}\n"
    with trail_path.open("a", encoding="utf-8") as fh:
        if needs_header:
            fh.write(TRAIL_HEADER)
        fh.write(row)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="verify.py",
        description="Canonical verification gate and bounded loop runner.",
    )
    parser.add_argument(
        "--mode",
        choices=["checks", "fast", "full", "loop"],
        default="fast",
        help="verification mode (default: fast)",
    )
    parser.add_argument(
        "--target",
        choices=["checks", "fast", "full"],
        default="fast",
        help="target mode used inside --mode loop (default: fast)",
    )
    parser.add_argument(
        "--max-iters",
        type=int,
        default=3,
        help="maximum iterations for --mode loop (must be >= 1, default: 3)",
    )
    parser.add_argument(
        "--on-fail-cmd",
        default=None,
        help="optional shell command run between failed loop iterations",
    )
    parser.add_argument(
        "--pytest-target",
        default=None,
        help="optional pytest path override for --mode fast",
    )
    parser.add_argument(
        "--include-wheel",
        action="store_true",
        help="include wheel_smoke.sh in --mode full",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="emit structured JSON report to stdout",
    )
    parser.add_argument(
        "--trail",
        default=None,
        help="append verification run row to a TSV trail file",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.max_iters < 1:
        print("error: --max-iters must be >= 1", file=sys.stderr)
        return 2

    quiet_steps = args.as_json or args.mode == "loop"
    if args.mode == "loop":
        report = run_loop(
            args.target,
            max_iters=args.max_iters,
            on_fail_cmd=args.on_fail_cmd,
            pytest_target=args.pytest_target,
            include_wheel=args.include_wheel,
            quiet=quiet_steps,
        )
    else:
        report = run_once(
            args.mode,
            pytest_target=args.pytest_target,
            include_wheel=args.include_wheel,
            quiet=quiet_steps,
        )

    if args.trail:
        append_trail(
            Path(args.trail),
            mode=args.mode,
            verdict=report["verdict"],
            elapsed_s=report["elapsed_s"],
            git_sha=current_git_sha(),
            failed_steps=report["failed_steps"],
        )

    if args.as_json or args.mode == "loop":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        failed_msg = f" failed={','.join(report['failed_steps'])}" if report["failed_steps"] else ""
        print(f"verify mode={args.mode} verdict={report['verdict']} elapsed_s={report['elapsed_s']}{failed_msg}")

    if report["verdict"] == "VERIFIED":
        return 0
    if report["verdict"] == "INCONCLUSIVE":
        return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())

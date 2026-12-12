#!/usr/bin/env python3
"""End-to-end equivalence smoke harness driving real CLI and real 5-tool MCP server."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import anyio
import mcp

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from compound_memory import server as cm_server  # noqa: E402

EXPECTED_MCP_TOOLS = {
    "memory_write",
    "memory_search",
    "memory_get",
    "memory_link",
    "memory_feedback",
}


def _cli_env(store_root: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["COMPOUND_MEMORY_AGENT_ID"] = "equiv-smoke"
    env["COMPOUND_MEMORY_ROOT"] = str(store_root)
    env.pop("COMPOUND_MEMORY_PROJECT", None)
    pythonpath = env.get("PYTHONPATH", "")
    parts = [str(SRC_DIR)] + ([pythonpath] if pythonpath else [])
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def _run_cli(
    store_root: Path,
    args: list[str],
    *,
    expect_code: int = 0,
) -> tuple[Any, str]:
    cmd = [sys.executable, "-m", "compound_memory.cli", "--root", str(store_root), *args]
    proc = subprocess.run(
        cmd,
        cwd=str(REPO_ROOT),
        env=_cli_env(store_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != expect_code:
        raise RuntimeError(
            f"CLI {' '.join(args)} exited {proc.returncode} (expected {expect_code})\n"
            f"stdout: {proc.stdout}\nstderr: {proc.stderr}"
        )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"CLI {' '.join(args)} produced non-JSON stdout: {proc.stdout!r}"
        ) from exc
    return payload, proc.stderr


def _session_line(role: str, text: str) -> str:
    block_type = "input_text" if role == "user" else "output_text"
    return json.dumps(
        {
            "type": "message",
            "role": role,
            "content": [{"type": block_type, "text": text}],
        },
        ensure_ascii=False,
    )


def _set_mtime_days_ago(path: Path, days_ago: int) -> None:
    target = dt.datetime.now() - dt.timedelta(days=days_ago)
    ts = target.timestamp()
    os.utime(path, (ts, ts))


def _run_cli_flow(base: Path, checks: list[str]) -> None:
    store_root = base / "cli-store"

    init_out, _ = _run_cli(store_root, ["init"])
    assert init_out.get("ok") is True, f"init failed: {init_out}"
    checks.append("cli:init")

    fact_a, _ = _run_cli(
        store_root,
        [
            "write",
            "Production gateway uses Envoy proxy in ap-southeast-1",
            "fact",
            "equiv-smoke",
            "--key",
            "gateway-proxy",
        ],
    )
    decision, _ = _run_cli(
        store_root,
        [
            "write",
            "Avoid bypassing Envoy proxy health checks during rollout",
            "decision",
            "equiv-smoke",
            "--lesson-role",
            "avoid",
        ],
    )
    skill, _ = _run_cli(
        store_root,
        [
            "write",
            "Run pre-deploy Envoy proxy verification before cutting traffic",
            "skill",
            "equiv-smoke",
            "--key",
            "envoy-rollout-check",
        ],
    )
    fact_b, _ = _run_cli(
        store_root,
        [
            "write",
            "Production gateway uses Envoy proxy in us-west-2",
            "fact",
            "equiv-smoke",
            "--key",
            "gateway-proxy",
        ],
    )
    assert fact_a["id"] and decision["id"] and skill["id"] and fact_b["id"]
    assert decision.get("lesson_role") == "avoid"
    assert skill.get("key") == "envoy-rollout-check"
    assert fact_b.get("conflict") is True, f"expected key conflict: {fact_b}"
    checks.append("cli:write")

    link_out, _ = _run_cli(store_root, ["link", decision["id"], fact_a["id"]])
    assert link_out.get("found") is True and fact_a["id"] in link_out.get("links", []), (
        f"link failed: {link_out}"
    )
    checks.append("cli:link")

    hits, _ = _run_cli(
        store_root,
        [
            "search",
            "Envoy proxy",
            "--type",
            "decision",
            "--lesson-role",
            "avoid",
        ],
    )
    assert isinstance(hits, list) and len(hits) == 1, f"expected 1 filtered hit: {hits}"
    assert hits[0]["id"] == decision["id"]
    neighbor_ids = [n["id"] for n in hits[0].get("neighbors", [])]
    assert fact_a["id"] in neighbor_ids, f"expected linked fact neighbor in {neighbor_ids}"
    checks.append("cli:search_filtered_with_neighbor")

    fb_out, _ = _run_cli(
        store_root,
        ["feedback", decision["id"], "equiv-smoke", "--outcome", "success"],
    )
    assert fb_out.get("found") is True and fb_out["uses"] >= 1
    checks.append("cli:feedback")

    explain_out, _ = _run_cli(store_root, ["explain", decision["id"]])
    assert explain_out.get("found") is True
    assert explain_out.get("evidence", {}).get("success_count", 0) >= 1, f"unexpected explain: {explain_out}"
    checks.append("cli:explain")

    stats_out, _ = _run_cli(store_root, ["stats"])
    assert stats_out.get("attestation", {}).get("attested") is True
    assert stats_out.get("total", 0) >= 4
    checks.append("cli:stats")

    doctor_out, _ = _run_cli(store_root, ["doctor"])
    assert doctor_out.get("ok") is True, f"doctor failed: {doctor_out}"
    checks.append("cli:doctor")

    queue_before, _ = _run_cli(store_root, ["review-queue"])
    assert isinstance(queue_before, list) and len(queue_before) >= 1, (
        f"expected conflict in queue: {queue_before}"
    )
    resolve_out, _ = _run_cli(store_root, ["review-resolve", fact_a["id"]])
    assert resolve_out.get("resolved", 0) >= 1 or fact_a["id"] in resolve_out.get("archived", [])
    queue_after, _ = _run_cli(store_root, ["review-queue"])
    assert queue_after == [], f"expected empty queue after resolve: {queue_after}"
    checks.append("cli:review_queue_and_resolve")

    sessions_dir = base / "sessions" / "proj-smoke"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    old_session = sessions_dir / "old-session.jsonl"
    recent_session = sessions_dir / "recent-session.jsonl"
    old_session.write_text(
        _session_line("user", "<user_query>We decided to use legacy monolith queue</user_query>"),
        encoding="utf-8",
    )
    recent_session.write_text(
        _session_line("user", "<user_query>We decided to use sqlite-vec for local search</user_query>"),
        encoding="utf-8",
    )
    _set_mtime_days_ago(old_session, 30)
    _set_mtime_days_ago(recent_session, 0)

    extract_out, _ = _run_cli(store_root, ["extract", str(base / "sessions"), "--since", "7d"])
    assert extract_out.get("sessions") == 1, f"expected 1 recent session: {extract_out}"
    assert extract_out.get("candidates", 0) >= 1, f"expected >=1 candidate: {extract_out}"
    manifest_path = Path(extract_out["out"])
    assert manifest_path.exists()

    dry_out, _ = _run_cli(
        store_root,
        [
            "extract-apply",
            "--candidates",
            str(manifest_path),
            "--source",
            "equiv-smoke",
            "--dry-run",
        ],
    )
    assert dry_out.get("dry_run") is True
    assert len(dry_out.get("planned", [])) >= 1
    assert dry_out.get("applied") == []

    apply_out, _ = _run_cli(
        store_root,
        [
            "extract-apply",
            "--candidates",
            str(manifest_path),
            "--source",
            "equiv-smoke",
        ],
    )
    assert apply_out.get("dry_run") is False
    assert len(apply_out.get("applied", [])) >= 1

    reapply_out, _ = _run_cli(
        store_root,
        [
            "extract-apply",
            "--candidates",
            str(manifest_path),
            "--source",
            "equiv-smoke",
        ],
    )
    assert reapply_out.get("applied") == []
    assert len(reapply_out.get("skipped", [])) >= 1
    assert any(item.get("reason") == "already-in-store" for item in reapply_out["skipped"])
    checks.append("cli:extract_and_apply")

    dream_out, _ = _run_cli(store_root, ["dream"])
    assert "distill" in dream_out and "decay_signals" in dream_out
    checks.append("cli:dream")

    export_dir = base / "exported-skills"
    export_dir.mkdir(parents=True, exist_ok=True)
    export_status_out, _ = _run_cli(
        store_root,
        ["skill-export-status", "--target", "dir", "--out", str(export_dir)],
    )
    assert export_status_out.get("target") == "dir"
    checks.append("cli:skill_export_status")


def _mcp_payload(result: Any) -> dict[str, Any]:
    if getattr(result, "is_error", False):
        text = result.content[0].text if result.content else "unknown error"
        raise RuntimeError(f"MCP tool returned error: {text}")
    return json.loads(result.content[0].text)


async def _run_mcp_flow_async(store_root: Path, checks: list[str]) -> None:
    prev_store = cm_server._store
    try:
        cm_server.configure(store_root, git=True, agent_id="equiv-smoke")
        async with mcp.Client(cm_server.mcp) as client:
            tools_res = await client.list_tools()
            tool_names = {t.name for t in tools_res.tools}
            assert tool_names == EXPECTED_MCP_TOOLS, (
                f"MCP tool surface mismatch: got {sorted(tool_names)}, "
                f"expected {sorted(EXPECTED_MCP_TOOLS)}"
            )
            checks.append("mcp:list_tools")

            decision = _mcp_payload(
                await client.call_tool(
                    "memory_write",
                    {
                        "content": "Avoid mutating global cache without a write lock",
                        "type": "decision",
                        "source": "equiv-smoke",
                        "lesson_role": "avoid",
                    },
                )
            )
            fact = _mcp_payload(
                await client.call_tool(
                    "memory_write",
                    {
                        "content": "Global cache uses flock on POSIX and msvcrt on Windows",
                        "type": "fact",
                        "source": "equiv-smoke",
                    },
                )
            )
            assert decision["id"] and fact["id"]
            assert decision.get("lesson_role") == "avoid"
            checks.append("mcp:memory_write")

            linked = _mcp_payload(
                await client.call_tool(
                    "memory_link",
                    {"id_a": decision["id"], "id_b": fact["id"]},
                )
            )
            assert linked.get("found") is True and fact["id"] in linked.get("links", []), (
                f"MCP link failed: {linked}"
            )
            checks.append("mcp:memory_link")

            search_out = _mcp_payload(
                await client.call_tool(
                    "memory_search",
                    {
                        "query": "global cache",
                        "types": ["decision"],
                        "lesson_role": "avoid",
                    },
                )
            )
            assert search_out["count"] == 1, f"expected 1 MCP hit: {search_out}"
            hit = search_out["hits"][0]
            assert hit["id"] == decision["id"]
            neighbor_ids = [n["id"] for n in hit.get("neighbors", [])]
            assert fact["id"] in neighbor_ids, f"expected linked fact neighbor in {neighbor_ids}"
            checks.append("mcp:memory_search")

            got = _mcp_payload(
                await client.call_tool("memory_get", {"mem_id": decision["id"]})
            )
            assert got.get("found") is True
            assert fact["id"] in [n["id"] for n in got.get("neighbors", [])]
            checks.append("mcp:memory_get")

            fb = _mcp_payload(
                await client.call_tool(
                    "memory_feedback",
                    {
                        "mem_id": decision["id"],
                        "agent": "equiv-smoke",
                        "outcome": "success",
                    },
                )
            )
            assert fb.get("found") is True and fb["uses"] >= 1
            checks.append("mcp:memory_feedback")
    finally:
        cm_server._store = prev_store


def run_smoke() -> dict[str, Any]:
    started = time.monotonic()
    checks: list[str] = []
    try:
        with tempfile.TemporaryDirectory(prefix="cm-equiv-smoke-") as tmp:
            base = Path(tmp)
            _run_cli_flow(base, checks)
            anyio.run(_run_mcp_flow_async, base / "mcp-store", checks)
        elapsed = round(time.monotonic() - started, 3)
        return {"ok": True, "checks": checks, "elapsed_s": elapsed}
    except Exception as exc:  # noqa: BLE001
        elapsed = round(time.monotonic() - started, 3)
        return {
            "ok": False,
            "checks": checks,
            "elapsed_s": elapsed,
            "error": f"{type(exc).__name__}: {exc}",
        }


def main() -> int:
    report = run_smoke()
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

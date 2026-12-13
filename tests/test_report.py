"""Tests for read-only report module and CLI report subcommand."""

from __future__ import annotations

import datetime as dt
import io
import json
import subprocess
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from compound_memory.cli import main as cli_main
from compound_memory.report import build_report, render_html, render_markdown
from compound_memory.storage import MemoryStore


def _file_snapshot(root: Path) -> set[str]:
    return {
        str(p.relative_to(root))
        for p in root.rglob("*")
        if ".git" not in p.parts
    }


def _git_commit_count(root: Path) -> int:
    proc = subprocess.run(
        ["git", "rev-list", "--count", "HEAD"],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    )
    return int(proc.stdout.strip())


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli_main(argv)
    return code, out.getvalue(), err.getvalue()


def _seed_mixed_store(root: Path) -> tuple[MemoryStore, dict[str, str]]:
    day = dt.date(2026, 6, 1)
    store = MemoryStore(root, clock=lambda: day)

    m1 = store.write(
        "Use parameterized SQL queries everywhere",
        "fact",
        "claude",
        key="sql-safety",
        project="backend",
    )["id"]
    store.feedback(m1, "claude", outcome="success")
    store.feedback(m1, "codex", outcome="success")
    store.feedback(m1, "cursor", outcome="success")

    m2 = store.write(
        "Avoid force push on main branch",
        "decision",
        "codex",
        key="no-force-push",
        project="backend",
        lesson_role="avoid",
    )["id"]
    store.feedback(m2, "codex", outcome="success")
    store.feedback(m2, "claude", outcome="failure")

    m3 = store.write(
        "Legacy token endpoint retires in Q1",
        "fact",
        "claude",
        key="legacy-token",
        valid_until="2026-03-31",
    )["id"]
    store.feedback(m3, "cursor", outcome="contradiction")

    m4 = store.write(
        "Old deploy script archived after migration",
        "episode",
        "cursor",
    )["id"]
    store.feedback(m4, "cursor", outcome="obsolete")

    m5 = store.write(
        "Primary DB host is db1.internal",
        "fact",
        "claude",
        key="db-host",
    )["id"]
    m6 = store.write(
        "Primary DB host is db2.internal",
        "fact",
        "codex",
        key="db-host",
    )["id"]
    store.feedback(m5, "claude", outcome="failure")
    store.feedback(m5, "codex", outcome="failure")

    store.link(m1, m2)
    store.link(m1, m5)
    store.link(m2, m5)

    return store, {"m1": m1, "m2": m2, "m3": m3, "m4": m4, "m5": m5, "m6": m6}


class TestBuildReportEmpty:
    def test_empty_store_is_readonly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "mem"
            day = dt.date(2026, 6, 1)
            store = MemoryStore(root, clock=lambda: day)

            before_files = _file_snapshot(root)
            before_commits = _git_commit_count(root)

            report = build_report(store, now=day)

            assert _file_snapshot(root) == before_files
            assert _git_commit_count(root) == before_commits
            assert report["ns"] == "_shared"
            assert report["generated_at"] == "2026-06-01"
            assert report["top_n"] == 10
            assert report["overview"]["total"] == 0
            assert report["overview"]["active"] == 0
            assert report["overview"]["archived"] == 0
            assert report["overview"]["avg_confidence"] == 0.0
            assert report["overview"]["cross_validated"] == 0
            assert report["overview"]["expired_active"] == 0
            assert report["overview"]["review_queue_entries"] == 0
            assert report["hosts"] == []
            assert report["top_memories"] == {"most_used": [], "most_linked": []}
            assert report["hotspots"] == {
                "high_failure": [],
                "avoid_lessons": [],
                "expired_active": [],
                "review_queue": [],
            }


class TestBuildReportMixed:
    def test_mixed_scenario_exact_counts_and_ordering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "mem"
            store, ids = _seed_mixed_store(root)
            day = dt.date(2026, 6, 1)

            before_files = _file_snapshot(root)
            before_commits = _git_commit_count(root)

            report = build_report(store, now=day)

            assert _file_snapshot(root) == before_files
            assert _git_commit_count(root) == before_commits

            ov = report["overview"]
            assert ov["total"] == 6
            assert ov["active"] == 5
            assert ov["archived"] == 1
            assert ov["cross_validated"] == 1
            assert ov["by_type"] == {"decision": 1, "episode": 1, "fact": 4}
            assert ov["by_project"] == {"_global": 4, "backend": 2}
            assert ov["lesson_roles"] == {"avoid": 1, "lesson": 0}
            assert ov["expired_active"] == 1
            assert ov["review_queue_entries"] == 2
            assert ov["total_uses"] == 9
            assert ov["total_links"] == 6

            hosts = report["hosts"]
            assert [h["host"] for h in hosts] == ["claude", "codex", "cursor"]
            by_host: dict[str, dict[str, Any]] = {h["host"]: h for h in hosts}

            assert by_host["claude"]["written"] == 3
            assert by_host["claude"]["active_written"] == 3
            assert by_host["claude"]["archived_written"] == 0
            assert by_host["claude"]["validated"] == 1
            assert by_host["claude"]["cross_host_validations"] == 0
            assert by_host["claude"]["failures"] == 2
            assert by_host["claude"]["contradictions"] == 1

            assert by_host["codex"]["written"] == 2
            assert by_host["codex"]["active_written"] == 2
            assert by_host["codex"]["archived_written"] == 0
            assert by_host["codex"]["validated"] == 2
            assert by_host["codex"]["cross_host_validations"] == 1
            assert by_host["codex"]["failures"] == 1
            assert by_host["codex"]["contradictions"] == 0

            assert by_host["cursor"]["written"] == 1
            assert by_host["cursor"]["active_written"] == 0
            assert by_host["cursor"]["archived_written"] == 1
            assert by_host["cursor"]["validated"] == 1
            assert by_host["cursor"]["cross_host_validations"] == 1
            assert by_host["cursor"]["failures"] == 0
            assert by_host["cursor"]["contradictions"] == 0

            most_used = report["top_memories"]["most_used"]
            assert [item["id"] for item in most_used] == [
                ids["m1"],
                ids["m2"],
                ids["m5"],
                ids["m3"],
            ]
            assert [item["uses"] for item in most_used] == [3, 2, 2, 1]

            most_linked = report["top_memories"]["most_linked"]
            assert [item["id"] for item in most_linked] == [
                ids["m1"],
                ids["m2"],
                ids["m5"],
            ]
            assert [item["links_count"] for item in most_linked] == [2, 2, 2]

            hot = report["hotspots"]
            assert [item["id"] for item in hot["high_failure"]] == [
                ids["m5"],
                ids["m2"],
                ids["m3"],
            ]
            assert [item["id"] for item in hot["avoid_lessons"]] == [ids["m2"]]
            assert [item["id"] for item in hot["expired_active"]] == [ids["m3"]]
            assert len(hot["review_queue"]) == 2
            assert any("conflict `_shared/fact/db-host`" in line for line in hot["review_queue"])
            assert any(f"contradiction {ids['m3']}" in line for line in hot["review_queue"])

    def test_top_n_limits_lists_and_rejects_non_positive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "mem"
            store, _ = _seed_mixed_store(root)

            report = build_report(store, top_n=2, now=dt.date(2026, 6, 1))
            assert len(report["top_memories"]["most_used"]) == 2
            assert len(report["top_memories"]["most_linked"]) == 2
            assert len(report["hotspots"]["high_failure"]) == 2

            with pytest.raises(ValueError):
                build_report(store, top_n=0)
            with pytest.raises(ValueError):
                build_report(store, top_n=-3)


class TestPrivateNamespacePermissions:
    def test_private_ns_requires_owner_reader(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "mem"
            day = dt.date(2026, 6, 1)
            store = MemoryStore(root, clock=lambda: day)
            store.write("shared conflict 1", "fact", "claude", key="shared-k")
            store.write("shared conflict 2", "fact", "codex", key="shared-k")
            store.write("private note", "fact", "zcode", ns="agent-zcode")

            with pytest.raises(PermissionError):
                build_report(store, ns="agent-zcode")
            with pytest.raises(PermissionError):
                build_report(store, ns="agent-zcode", reader="other")

            report = build_report(store, ns="agent-zcode", reader="zcode", now=day)
            assert report["ns"] == "agent-zcode"
            assert report["overview"]["total"] == 1
            assert report["overview"]["review_queue_entries"] == 0
            assert report["hotspots"]["review_queue"] == []


class TestRenderers:
    def test_markdown_and_html_escape_script_tags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "mem"
            day = dt.date(2026, 6, 1)
            store = MemoryStore(root, clock=lambda: day)
            xss = "<script>alert(1)</script> & <b>bold</b>"
            m1 = store.write(xss, "fact", "claude", key="xss-case")["id"]
            store.write("second <script>alert(2)</script>", "fact", "codex", key="xss-case")
            store.feedback(m1, "claude", outcome="failure")

            report = build_report(store, now=day)
            md = render_markdown(report)
            assert "# Compound Memory Report (_shared)" in md
            assert "## Overview" in md
            assert "## Host Contributions" in md
            assert "## Top Memories" in md
            assert "## Health Hotspots" in md
            assert "claude" in md
            assert "\u2014" not in md
            assert "\u2013" not in md

            html_out = render_html(report)
            assert "<!doctype html>" in html_out.lower()
            assert "<script" not in html_out.lower()
            assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out
            assert "&lt;script&gt;alert(2)&lt;/script&gt;" in html_out
            assert "&amp; &lt;b&gt;bold&lt;/b&gt;" in html_out
            assert "\u2014" not in html_out
            assert "\u2013" not in html_out


class TestCliReport:
    def test_cli_formats_top_out_and_invalid_top(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "mem"
            _seed_mixed_store(root)

            code, out, err = _run_cli(["--root", str(root), "report", "--format", "json", "--top", "3"])
            assert code == 0, err
            payload = json.loads(out)
            assert payload["ns"] == "_shared"
            assert payload["top_n"] == 3
            assert len(payload["top_memories"]["most_used"]) == 3

            code, out, err = _run_cli(["--root", str(root), "report", "--format", "markdown", "--top", "3"])
            assert code == 0, err
            assert "# Compound Memory Report (_shared)" in out

            code, out, err = _run_cli(["--root", str(root), "report", "--format", "html", "--top", "3"])
            assert code == 0, err
            assert "<!doctype html>" in out.lower()
            assert "<script" not in out.lower()

            out_file = Path(tmp) / "reports" / "health.html"
            code, out, err = _run_cli([
                "--root",
                str(root),
                "report",
                "--format",
                "html",
                "--top",
                "3",
                "--out",
                str(out_file),
            ])
            assert code == 0, err
            meta = json.loads(out)
            assert meta == {"written": str(out_file), "format": "html", "ns": "_shared"}
            saved = out_file.read_text(encoding="utf-8")
            assert "<!doctype html>" in saved.lower()

            code, out, err = _run_cli(["--root", str(root), "report", "--top", "0"])
            assert code == 2
            assert out == ""
            err_payload = json.loads(err)
            assert "error" in err_payload

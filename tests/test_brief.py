"""Behavioral tests for read-only session-start brief and CLI brief subcommand."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
from pathlib import Path

import pytest

from compound_memory.brief import build_brief, render_markdown
from compound_memory.cli import main as cli_main
from compound_memory.storage import MemoryStore

TODAY = dt.date(2026, 12, 13)


def _make_store(root: Path, *, agent_id: str | None = None, git: bool = False) -> MemoryStore:
    return MemoryStore(root, git=git, clock=lambda: TODAY, agent_id=agent_id)


def test_empty_store_brief_shape_and_markdown() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        brief = build_brief(store, now=TODAY)

        assert brief["ns"] == "_shared"
        assert brief["project"] is None
        assert brief["generated_at"] == "2026-12-13"
        assert brief["total_candidates"] == 0
        assert brief["included_count"] == 0
        assert brief["truncated_count"] == 0
        assert brief["used_chars"] == 0
        assert brief["pending_reviews"] == 0
        assert brief["sections"] == {
            "guardrails": [],
            "decisions_and_skills": [],
            "recent_context": [],
        }
        md = render_markdown(brief)
        assert "compound-memory brief" in md
        assert "_shared" in md


def test_section_partitioning_no_duplicates_and_priority_order() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")

        # Guardrails: decision with avoid, insight with lesson
        avoid_global = store.write(
            "never disable tls verification in prod",
            type="decision",
            source="agent-a",
            lesson_role="avoid",
            confidence=0.9,
        )["id"]
        avoid_proj = store.write(
            "never bypass flock on sqlite writes",
            type="decision",
            source="agent-a",
            project="proj-alpha",
            lesson_role="avoid",
            confidence=0.7,
        )["id"]
        lesson_proj = store.write(
            "always run mypy no-incremental in ci",
            type="insight",
            source="agent-a",
            project="proj-alpha",
            lesson_role="lesson",
            confidence=0.95,
        )["id"]

        # Decisions and skills (not in guardrails)
        dec_proj = store.write(
            "use postgresql 16 for primary ledger",
            type="decision",
            source="agent-a",
            project="proj-alpha",
            key="primary-db",
            confidence=0.8,
        )["id"]
        skill_global = store.write(
            "release checklist for pypi packages",
            type="skill",
            source="agent-a",
            key="pypi-release",
            confidence=0.95,
        )["id"]

        # Recent context (fact / insight / episode without lesson_role)
        fact_proj = store.write(
            "staging region is singapore ap-southeast-1",
            type="fact",
            source="agent-a",
            project="proj-alpha",
            confidence=0.6,
        )["id"]
        fact_global = store.write(
            "default python runtime is 3.12",
            type="fact",
            source="agent-a",
            confidence=0.9,
        )["id"]

        brief = build_brief(store, project="proj-alpha", now=TODAY)

        guard_ids = [row["id"] for row in brief["sections"]["guardrails"]]
        ds_ids = [row["id"] for row in brief["sections"]["decisions_and_skills"]]
        ctx_ids = [row["id"] for row in brief["sections"]["recent_context"]]

        # Project-scoped memories rank ahead of global; avoid ahead of lesson
        assert guard_ids == [avoid_proj, lesson_proj, avoid_global]
        assert ds_ids == [dec_proj, skill_global]
        assert ctx_ids == [fact_proj, fact_global]

        # Zero duplication across sections
        all_ids = guard_ids + ds_ids + ctx_ids
        assert len(all_ids) == len(set(all_ids)) == 7
        assert brief["total_candidates"] == 7
        assert brief["included_count"] == 7
        assert brief["truncated_count"] == 0


def test_visibility_excludes_archived_expired_and_other_projects() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        global_id = store.write("global convention", type="fact", source="agent-a")["id"]
        proj_a_id = store.write("alpha fact", type="fact", source="agent-a", project="alpha")["id"]
        store.write("beta secret", type="fact", source="agent-a", project="beta")

        archived_id = store.write("old archived fact", type="fact", source="agent-a")["id"]
        archived_mem = store.find(archived_id)
        assert archived_mem is not None
        store._archive(archived_mem)

        store.write(
            "expired notice",
            type="fact",
            source="agent-a",
            valid_until="2026-12-10",
        )

        # project=None sees global only (ADR-0010)
        global_brief = build_brief(store, project=None, now=TODAY)
        global_ids = [r["id"] for r in global_brief["sections"]["recent_context"]]
        assert global_ids == [global_id]

        # project="alpha" sees alpha + global, never beta / archived / expired
        alpha_brief = build_brief(store, project="alpha", now=TODAY)
        alpha_ids = [r["id"] for r in alpha_brief["sections"]["recent_context"]]
        assert alpha_ids == [proj_a_id, global_id]


def test_budget_chars_and_max_per_section_limits() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        for i in range(5):
            store.write(
                f"guardrail number {i} " + ("x" * 260),
                type="decision",
                source="agent-a",
                lesson_role="avoid",
            )
        for i in range(5):
            store.write(
                f"regular fact number {i} with enough body text to consume budget",
                type="fact",
                source="agent-a",
            )

        # max_per_section caps guardrails at 2
        capped = build_brief(store, budget_chars=10000, max_per_section=2, now=TODAY)
        assert len(capped["sections"]["guardrails"]) == 2
        assert len(capped["sections"]["recent_context"]) == 2
        assert capped["included_count"] == 4
        assert capped["truncated_count"] == 6
        assert all(len(row["snippet"]) <= 240 for row in capped["sections"]["guardrails"])

        # Tight budget prioritizes guardrails over recent_context
        tight = build_brief(store, budget_chars=300, max_per_section=8, now=TODAY)
        assert tight["used_chars"] <= 300
        assert len(tight["sections"]["guardrails"]) >= 1
        assert tight["sections"]["recent_context"] == []
        assert tight["included_count"] + tight["truncated_count"] == tight["total_candidates"]


def test_private_ns_isolation_and_pending_reviews_count() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        store.write("private decision", type="decision", source="agent-a", ns="agent-a")
        # Create a conflict in _shared to verify pending_reviews
        store.write("port is 8080", type="fact", source="agent-a", key="svc-port")
        store.write("port is 9090", type="fact", source="agent-b", key="svc-port")

        with pytest.raises(PermissionError):
            build_brief(store, ns="agent-a", reader=None, now=TODAY)
        with pytest.raises(PermissionError):
            build_brief(store, ns="agent-a", reader="agent-b", now=TODAY)

        priv = build_brief(store, ns="agent-a", reader="agent-a", now=TODAY)
        assert priv["included_count"] == 1
        assert priv["pending_reviews"] == 0

        shared = build_brief(store, ns="_shared", now=TODAY)
        assert shared["pending_reviews"] == 1
        md = render_markdown(shared)
        assert "Pending review-queue entries: 1" in md


def test_validation_rejects_bad_parameters() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        with pytest.raises(ValueError):
            build_brief(store, budget_chars=0)
        with pytest.raises(ValueError):
            build_brief(store, budget_chars=True)
        with pytest.raises(ValueError):
            build_brief(store, max_per_section=0)
        with pytest.raises(ValueError):
            build_brief(store, max_per_section=False)
        with pytest.raises(ValueError):
            build_brief(store, project="BAD PROJECT!")
        with pytest.raises(ValueError):
            build_brief(store, ns="invalid-ns")


def test_cli_brief_json_markdown_out_and_env_project(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "memroot"
        store = _make_store(root, git=True)
        store.write(
            "avoid raw sql string interpolation",
            type="decision",
            source="agent-a",
            project="billing-api",
            lesson_role="avoid",
        )
        head_before = store._git("rev-parse", "HEAD").stdout.strip()

        monkeypatch.setenv("COMPOUND_MEMORY_PROJECT", "billing-api")
        code = cli_main(["--root", str(root), "brief", "--now", "2026-12-13"])
        assert code == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["project"] == "billing-api"
        assert payload["included_count"] == 1
        assert len(payload["sections"]["guardrails"]) == 1

        # Markdown output to file
        out_md = Path(tmp) / "brief.md"
        code = cli_main(
            [
                "--root",
                str(root),
                "brief",
                "--format",
                "markdown",
                "--now",
                "2026-12-13",
                "--out",
                str(out_md),
            ]
        )
        assert code == 0
        written_meta = json.loads(capsys.readouterr().out)
        assert written_meta["written"] == str(out_md)
        md_text = out_md.read_text(encoding="utf-8")
        assert "avoid raw sql string interpolation" in md_text
        assert "## Guardrails" in md_text

        # Read-only guarantee: zero git commits created
        head_after = store._git("rev-parse", "HEAD").stdout.strip()
        assert head_after == head_before

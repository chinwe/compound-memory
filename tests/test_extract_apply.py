"""Tests for explicit gated extract-apply and candidate loading."""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

import pytest

from compound_memory.cli import main as cli_main
from compound_memory.extraction import extract_apply, load_extract_candidates
from compound_memory.storage import MemoryStore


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


def _set_mtime_date(path: Path, day: dt.date, hour: int = 12) -> None:
    ts = dt.datetime(day.year, day.month, day.day, hour, 0, 0).timestamp()
    os.utime(path, (ts, ts))


class TestLoadExtractCandidates:
    def test_accepts_manifest_dict_and_bare_list(self, tmp_path: Path) -> None:
        manifest_path = tmp_path / "last-candidates.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "generated": "2026-10-01",
                    "source": "/tmp/s.jsonl",
                    "parser": "session-log",
                    "user_turns": 1,
                    "candidates": [{"quote": "We use uv", "suggested_type": "fact"}],
                }
            ),
            encoding="utf-8",
        )
        list_path = tmp_path / "bare.json"
        list_path.write_text(
            json.dumps([{"content": "We use uv", "type": "fact"}]),
            encoding="utf-8",
        )

        assert load_extract_candidates(manifest_path) == [
            {"quote": "We use uv", "suggested_type": "fact"}
        ]
        assert load_extract_candidates(list_path) == [
            {"content": "We use uv", "type": "fact"}
        ]

    def test_rejects_missing_invalid_or_wrong_shape(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="cannot read"):
            load_extract_candidates(tmp_path / "missing.json")

        bad_json = tmp_path / "bad.json"
        bad_json.write_text("{not json", encoding="utf-8")
        with pytest.raises(ValueError, match="JSON"):
            load_extract_candidates(bad_json)

        bad_dict = tmp_path / "bad_dict.json"
        bad_dict.write_text(json.dumps({"candidates": "not-a-list"}), encoding="utf-8")
        with pytest.raises(ValueError, match="candidates"):
            load_extract_candidates(bad_dict)

        bad_top = tmp_path / "bad_top.json"
        bad_top.write_text(json.dumps("hello"), encoding="utf-8")
        with pytest.raises(ValueError, match="manifest"):
            load_extract_candidates(bad_top)

        bad_item = tmp_path / "bad_item.json"
        bad_item.write_text(json.dumps(["not-a-dict"]), encoding="utf-8")
        with pytest.raises(ValueError, match="object"):
            load_extract_candidates(bad_item)


class TestExtractApply:
    def test_dry_run_writes_nothing_and_no_git_commits(self, store: MemoryStore) -> None:
        commits_before = len(store.git_log(limit=50))
        report = extract_apply(
            store,
            [
                {"quote": "We use uv for dependency management", "suggested_type": "fact"},
                {
                    "content": "Never use global mutable state",
                    "type": "decision",
                    "lesson_role": "avoid",
                    "key": "no-global-state",
                    "project": "web-api",
                },
            ],
            source="agent-claude",
            dry_run=True,
        )
        assert report["dry_run"] is True
        assert report["ns"] == "_shared"
        assert report["source"] == "agent-claude"
        assert len(report["planned"]) == 2
        assert report["applied"] == []
        assert report["skipped"] == []
        assert report["summary"] == "extract-apply ns=_shared dry-run: planned=2 skipped=0"
        assert store.stats()["total"] == 0
        assert len(store.git_log(limit=50)) == commits_before

    def test_apply_writes_metadata_and_records_key_conflict(self, store: MemoryStore) -> None:
        existing = store.write(
            content="Deploy on AWS ECS",
            type="decision",
            source="agent-claude",
            key="deploy-target",
            project="core-svc",
        )
        report = extract_apply(
            store,
            [
                {
                    "content": "Migrate container workloads to Nomad clusters",
                    "type": "decision",
                    "key": "deploy-target",
                    "lesson_role": "avoid",
                },
                {
                    "quote": "We use uv for Python packaging",
                    "suggested_type": "fact",
                    "key": "python-pkg",
                },
            ],
            source="agent-claude",
            project="core-svc",
        )
        assert report["dry_run"] is False
        assert len(report["planned"]) == 2
        assert len(report["applied"]) == 2
        assert report["skipped"] == []
        assert report["summary"] == "extract-apply ns=_shared: applied=2 skipped=0 conflicts=1"

        first = report["applied"][0]
        assert first["type"] == "decision"
        assert first["lesson_role"] == "avoid"
        assert first["key"] == "deploy-target"
        assert first["project"] == "core-svc"
        assert first["conflict"] is True

        second = report["applied"][1]
        assert second["type"] == "fact"
        assert second["key"] == "python-pkg"
        assert second["project"] == "core-svc"
        assert second["lesson_role"] is None
        assert second["conflict"] is False

        got = store.get(first["id"], project="core-svc")
        assert got["found"] is True
        assert got["lesson_role"] == "avoid"
        assert got["project"] == "core-svc"

        queue = store.review_queue()
        assert any(existing["id"] in row and first["id"] in row for row in queue)

    def test_dup_gating_skips_premarked_and_live_dups_unless_include_dups(
        self, store: MemoryStore
    ) -> None:
        existing = store.write(
            content="项目用 uv 管理，日常一律 uv run",
            type="fact",
            source="agent-claude",
            key="proj-uv",
        )
        candidates = [
            {
                "content": "Pre-marked duplicate item",
                "type": "fact",
                "dup_of": "20261001_premarked",
            },
            {
                "quote": "Manifest likely_dup_of item",
                "suggested_type": "fact",
                "likely_dup_of": "20261001_likely",
            },
            {
                "quote": "记住：项目用 uv 管理，日常一律 uv run",
                "suggested_type": "fact",
            },
            {
                "content": "Brand new unique fact about Redis",
                "type": "fact",
            },
        ]

        report = extract_apply(store, candidates, source="agent-claude")
        assert len(report["applied"]) == 1
        assert report["applied"][0]["content"] == "Brand new unique fact about Redis"
        assert len(report["skipped"]) == 3
        assert all(s["reason"] == "already-in-store" for s in report["skipped"])
        assert [s["dup_of"] for s in report["skipped"]] == [
            "20261001_premarked",
            "20261001_likely",
            existing["id"],
        ]
        assert report["summary"] == "extract-apply ns=_shared: applied=1 skipped=3 conflicts=0"

        override = extract_apply(
            store,
            [candidates[0], candidates[2]],
            source="agent-claude",
            include_dups=True,
        )
        assert len(override["applied"]) == 2
        assert override["skipped"] == []

    @pytest.mark.parametrize(
        "bad_item",
        [
            {"content": "   ", "type": "fact"},
            {"quote": "", "suggested_type": "fact"},
            {"content": "Valid text", "type": "bogus"},
            {"content": "Valid text", "type": "insight", "lesson_role": "wrong"},
            {"content": "Valid text", "type": "fact", "project": "Bad_Project!"},
            {"content": "Valid text", "type": "fact", "project": ""},
            {"content": "Valid text", "type": "fact", "key": "Bad_Key!"},
        ],
    )
    def test_fail_closed_validation_rejects_whole_batch_before_any_write(
        self, store: MemoryStore, bad_item: dict[str, object]
    ) -> None:
        commits_before = len(store.git_log(limit=50))
        batch = [
            {"content": "First valid item should not be written", "type": "fact"},
            bad_item,
        ]
        with pytest.raises(ValueError):
            extract_apply(store, batch, source="agent-claude")
        assert store.stats()["total"] == 0
        assert len(store.git_log(limit=50)) == commits_before

    def test_private_namespace_ownership_and_attestation(self, tmp_path: Path) -> None:
        store = MemoryStore(tmp_path / "attested", agent_id="agent-claude")
        items = [{"content": "Private note", "type": "fact"}]

        with pytest.raises(PermissionError):
            extract_apply(store, items, source="agent-claude", ns="agent-zcode", dry_run=True)

        with pytest.raises(PermissionError):
            extract_apply(store, items, source="agent-zcode", ns="_shared", dry_run=True)

        report = extract_apply(store, items, source="claude", ns="agent-claude")
        assert report["source"] == "agent-claude"
        assert len(report["applied"]) == 1
        assert store.get(report["applied"][0]["id"], reader="agent-claude")["found"] is True


def test_cli_extract_since_then_extract_apply_end_to_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "memroot"
    projects = tmp_path / "projects"
    proj = projects / "proj-a"
    proj.mkdir(parents=True)

    today = dt.date.today()
    old_log = proj / "old.jsonl"
    new_log = proj / "new.jsonl"
    old_log.write_text(
        _session_line("user", "<user_query>我用旧方案 old-stack</user_query>"),
        encoding="utf-8",
    )
    new_log.write_text(
        _session_line("user", "<user_query>We decided to use sqlite-vec for vector search</user_query>"),
        encoding="utf-8",
    )
    _set_mtime_date(old_log, today - dt.timedelta(days=30))
    _set_mtime_date(new_log, today)

    assert cli_main(["--root", str(root), "extract", str(projects), "--since", "7d"]) == 0
    extract_out = json.loads(capsys.readouterr().out)
    assert extract_out["sessions"] == 1
    assert extract_out["candidates"] == 1
    manifest_path = Path(extract_out["out"])
    assert manifest_path.exists()

    # Dry-run apply
    assert (
        cli_main(
            [
                "--root",
                str(root),
                "extract-apply",
                "--candidates",
                str(manifest_path),
                "--source",
                "agent-claude",
                "--project",
                "demo-proj",
                "--dry-run",
            ]
        )
        == 0
    )
    dry_cap = capsys.readouterr()
    dry_out = json.loads(dry_cap.out)
    assert dry_out["dry_run"] is True
    assert len(dry_out["planned"]) == 1
    assert dry_out["applied"] == []
    assert "extract-apply ns=_shared dry-run: planned=1 skipped=0" in dry_cap.err

    # Real apply
    assert (
        cli_main(
            [
                "--root",
                str(root),
                "extract-apply",
                "--candidates",
                str(manifest_path),
                "--source",
                "agent-claude",
                "--project",
                "demo-proj",
            ]
        )
        == 0
    )
    apply_cap = capsys.readouterr()
    apply_out = json.loads(apply_cap.out)
    assert apply_out["dry_run"] is False
    assert len(apply_out["applied"]) == 1
    assert apply_out["applied"][0]["type"] == "decision"
    assert apply_out["applied"][0]["project"] == "demo-proj"
    assert "extract-apply ns=_shared: applied=1 skipped=0 conflicts=0" in apply_cap.err

    # Re-applying the same manifest skips the live duplicate
    assert (
        cli_main(
            [
                "--root",
                str(root),
                "extract-apply",
                "--candidates",
                str(manifest_path),
                "--source",
                "agent-claude",
                "--project",
                "demo-proj",
            ]
        )
        == 0
    )
    reapply_out = json.loads(capsys.readouterr().out)
    assert reapply_out["applied"] == []
    assert len(reapply_out["skipped"]) == 1
    assert reapply_out["skipped"][0]["reason"] == "already-in-store"

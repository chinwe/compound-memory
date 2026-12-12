"""Direct unit tests for pure orchestration in compound_memory.ops."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

from compound_memory.ops import DoctorResult, MaintainResult, run_doctor, run_maintain
from compound_memory.storage.dream import LAST_PLAN_FILENAME
from compound_memory.storage.locking import WriteLockError


class _FakeRetrievalStore:
    def __init__(self, status: dict[str, Any] | None = None) -> None:
        self._status = status or {"mode": "lexical", "reason": "embedder-unavailable"}

    def retrieval_status(self) -> dict[str, Any]:
        return dict(self._status)


class _FakeMaintainStore:
    def __init__(
        self,
        root: Path,
        *,
        archived: list[str] | None = None,
        dream_error: Exception | None = None,
        decay_error: Exception | None = None,
        today_str: str = "2026-10-01",
    ) -> None:
        self.root = root
        self._archived = list(archived or [])
        self._dream_error = dream_error
        self._decay_error = decay_error
        self._today = today_str
        self.calls: list[str] = []

    def dream(
        self,
        *,
        window_days: int = 30,
        min_uses: int = 1,
        min_confidence: float = 0.5,
        ns: str = "_shared",
        reader: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append("dream")
        if self._dream_error is not None:
            raise self._dream_error
        return {
            "dry_run": True,
            "ns": ns,
            "window_days": window_days,
            "min_uses": min_uses,
            "min_confidence": min_confidence,
            "reader": reader,
            "summary": f"dream ns={ns}: 0 merge, 0 promote, 0 review",
        }

    def decay_sweep(self) -> list[str]:
        self.calls.append("decay_sweep")
        if self._decay_error is not None:
            raise self._decay_error
        return list(self._archived)

    def stats(self) -> dict[str, Any]:
        self.calls.append("stats")
        return {"total": 2, "archived": len(self._archived)}

    def today(self) -> str:
        return self._today


class TestRunDoctor:
    def test_healthy_store_and_probe_ordering(self, tmp_path: Path) -> None:
        root = tmp_path / "store"
        root.mkdir()
        order: list[str] = []

        def repo_probe(path: Path) -> dict[str, Any]:
            order.append("repo")
            assert path == root
            return {"ok": True, "repo": True, "dirty": False, "reason": None, "skipped": False}

        def lock_probe(path: Path) -> dict[str, Any]:
            order.append("lock")
            assert path == root
            return {"ok": True, "status": "acquired", "detail": None, "skipped": False}

        def open_store() -> _FakeRetrievalStore:
            order.append("open_store")
            return _FakeRetrievalStore({"mode": "hybrid", "reason": None})

        result = run_doctor(
            root=root,
            agent_id="agent-ops",
            open_store=open_store,
            repo_probe=repo_probe,
            lock_probe=lock_probe,
        )
        assert isinstance(result, DoctorResult)
        assert order == ["repo", "lock", "open_store"]
        assert result.ok is True
        assert result.problems == ()
        assert result.retrieval == {"mode": "hybrid", "reason": None}
        payload = result.to_dict()
        assert list(payload.keys()) == [
            "ok",
            "problems",
            "root",
            "attestation",
            "retrieval",
            "write_lock",
            "git",
        ]
        assert payload["ok"] is True
        assert payload["problems"] == []
        with pytest.raises(FrozenInstanceError):
            result.ok = False  # type: ignore[misc]

    def test_missing_root_skips_probes_and_store_open(self, tmp_path: Path) -> None:
        root = tmp_path / "missing"
        called = False

        def open_store() -> _FakeRetrievalStore:
            nonlocal called
            called = True
            return _FakeRetrievalStore()

        result = run_doctor(root=root, agent_id="agent-ops", open_store=open_store)
        assert called is False
        assert not root.exists()
        assert result.ok is False
        assert result.problems == ("root",)
        assert result.root["status"] == "missing"
        assert result.git["skipped"] is True
        assert result.write_lock["skipped"] is True
        assert result.retrieval == {"mode": None, "reason": "skipped: root-missing"}

    def test_non_directory_root_fails_without_opening_store(self, tmp_path: Path) -> None:
        root = tmp_path / "file-root"
        root.write_text("x", encoding="utf-8")
        called = False

        def open_store() -> _FakeRetrievalStore:
            nonlocal called
            called = True
            return _FakeRetrievalStore()

        result = run_doctor(root=root, agent_id="agent-ops", open_store=open_store)
        assert called is False
        assert result.ok is False
        assert result.problems == ("root",)
        assert result.root["status"] == "not-a-directory"
        assert result.retrieval["reason"] == "skipped: root-not-a-directory"

    def test_non_git_store_skips_open_store(self, tmp_path: Path) -> None:
        root = tmp_path / "nogit"
        root.mkdir()
        called = False

        def open_store() -> _FakeRetrievalStore:
            nonlocal called
            called = True
            return _FakeRetrievalStore()

        result = run_doctor(
            root=root,
            agent_id="agent-ops",
            open_store=open_store,
            repo_probe=lambda _p: {
                "ok": False,
                "repo": False,
                "dirty": None,
                "reason": "not-a-repository",
                "skipped": False,
            },
            lock_probe=lambda _p: {"ok": True, "status": "acquired", "detail": None, "skipped": False},
        )
        assert called is False
        assert result.ok is False
        assert result.problems == ("git",)
        assert result.retrieval == {"mode": None, "reason": "skipped: not-a-repository"}

    def test_locked_store_skips_open_store(self, tmp_path: Path) -> None:
        root = tmp_path / "locked"
        root.mkdir()
        called = False

        def open_store() -> _FakeRetrievalStore:
            nonlocal called
            called = True
            return _FakeRetrievalStore()

        result = run_doctor(
            root=root,
            agent_id="agent-ops",
            open_store=open_store,
            repo_probe=lambda _p: {"ok": True, "repo": True, "dirty": False, "reason": None, "skipped": False},
            lock_probe=lambda _p: {
                "ok": False,
                "status": "contended",
                "detail": "write lock not acquired",
                "skipped": False,
            },
        )
        assert called is False
        assert result.ok is False
        assert result.problems == ("write_lock",)
        assert result.retrieval == {"mode": None, "reason": "skipped: write-lock"}


class TestRunMaintain:
    def test_maintain_without_decay(self, tmp_path: Path) -> None:
        root = tmp_path / "store"
        root.mkdir()
        store = _FakeMaintainStore(root, archived=["m-stale"])
        logs: list[str] = []
        summaries: list[str] = []

        result = run_maintain(
            store=store,
            window_days=30,
            min_uses=1,
            min_confidence=0.5,
            ns="_shared",
            reader=None,
            with_decay=False,
            on_log=logs.append,
            on_dream_summary=summaries.append,
        )
        assert isinstance(result, MaintainResult)
        assert result.ok is True
        assert result.steps == ("dream", "health-snapshot")
        assert result.decay is False
        assert result.archived == ()
        assert result.plan_path == root / "distill" / LAST_PLAN_FILENAME
        assert result.plan_path.is_file()
        assert result.health is not None and result.health["date"] == "2026-10-01"
        assert store.calls == ["dream", "stats"]
        assert summaries == ["dream ns=_shared: 0 merge, 0 promote, 0 review"]
        assert "step=decay skipped" in logs
        assert logs[-1] == "done"

        payload = result.to_dict()
        assert payload["ok"] is True
        assert payload["steps"] == ["dream", "health-snapshot"]
        assert payload["decay"] is False
        assert "archived" not in payload
        assert json.loads(result.plan_path.read_text(encoding="utf-8"))["dry_run"] is True

    def test_maintain_with_decay(self, tmp_path: Path) -> None:
        root = tmp_path / "store"
        root.mkdir()
        store = _FakeMaintainStore(root, archived=["m-1", "m-2"])
        logs: list[str] = []

        result = run_maintain(
            store=store,
            window_days=14,
            min_uses=2,
            min_confidence=0.6,
            ns="_shared",
            reader=None,
            with_decay=True,
            on_log=logs.append,
        )
        assert result.ok is True
        assert result.steps == ("dream", "decay", "health-snapshot")
        assert result.decay is True
        assert result.archived == ("m-1", "m-2")
        assert store.calls == ["dream", "decay_sweep", "stats"]
        assert "step=decay ok archived=2" in logs
        payload = result.to_dict()
        assert payload["archived"] == ["m-1", "m-2"]

    def test_non_caller_step_failure_returns_failed_result(self, tmp_path: Path) -> None:
        root = tmp_path / "store"
        root.mkdir()
        store = _FakeMaintainStore(root)
        logs: list[str] = []

        def _boom(_root: Path, _stats: dict[str, Any], _today: str) -> dict[str, Any]:
            raise OSError("disk full")

        result = run_maintain(
            store=store,
            window_days=30,
            min_uses=1,
            min_confidence=0.5,
            ns="_shared",
            reader=None,
            with_decay=False,
            on_log=logs.append,
            snapshot_writer=_boom,
        )
        assert result.ok is False
        assert result.failed_step == "health-snapshot"
        assert result.error == "disk full"
        assert result.steps == ("dream",)
        assert result.plan_path == root / "distill" / LAST_PLAN_FILENAME
        assert result.plan_path.is_file()
        assert result.health is None
        assert any(m.startswith("FAILED step=health-snapshot:") for m in logs)
        assert "done" not in logs
        payload = result.to_dict()
        assert payload["ok"] is False
        assert payload["failed_step"] == "health-snapshot"
        assert payload["error"] == "disk full"

    def test_caller_and_lock_errors_propagate_and_halt(self, tmp_path: Path) -> None:
        root = tmp_path / "store"
        root.mkdir()
        logs: list[str] = []
        store = _FakeMaintainStore(root, decay_error=WriteLockError("busy"))

        with pytest.raises(WriteLockError, match="busy"):
            run_maintain(
                store=store,
                window_days=30,
                min_uses=1,
                min_confidence=0.5,
                ns="_shared",
                reader=None,
                with_decay=True,
                on_log=logs.append,
            )
        assert store.calls == ["dream", "decay_sweep"]
        assert any(m == "FAILED step=decay: busy" for m in logs)

        logs_dream: list[str] = []
        bad_store = _FakeMaintainStore(root, dream_error=ValueError("bad ns"))
        with pytest.raises(ValueError, match="bad ns"):
            run_maintain(
                store=bad_store,
                window_days=30,
                min_uses=1,
                min_confidence=0.5,
                ns="../x",
                reader=None,
                with_decay=True,
                on_log=logs_dream.append,
            )
        assert bad_store.calls == ["dream"]
        assert any(m == "FAILED step=dream: bad ns" for m in logs_dream)

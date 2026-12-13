"""Behavioral tests for storage entry gate invariants and revive single-save."""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path
from typing import Any

import pytest

from compound_memory.storage import MemoryStore


def _make_store(root: Path, *, agent_id: str | None = None) -> MemoryStore:
    return MemoryStore(root, git=False, agent_id=agent_id)


def test_revive_saves_archived_memory_once() -> None:
    """revive must not save the same file twice (_move_to_active already saves)."""
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        mem_id = store.write("to be revived", type="fact", source="agent-a")["id"]
        mem = store.find(mem_id)
        assert mem is not None
        store._archive(mem)

        save_calls = 0
        real_save = store._save

        def counting_save(m: Any) -> None:
            nonlocal save_calls
            save_calls += 1
            real_save(m)

        store._save = counting_save  # type: ignore[method-assign]
        res = store.revive(mem_id)
        assert res["found"] is True
        assert res["archived"] is False
        assert save_calls == 1


@pytest.mark.parametrize("verb", ["feedback", "link", "revive", "forget"])
def test_by_id_write_verbs_find_and_gate_inside_write_lock(verb: str) -> None:
    """Every by-id write verb must run find and ownership check inside _write_lock."""
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        a_id = store.write("alpha", type="fact", source="agent-a", ns="agent-a")["id"]
        b_id = store.write("beta", type="fact", source="agent-a", ns="agent-a")["id"]
        if verb == "revive":
            mem = store.find(a_id)
            assert mem is not None
            store._archive(mem)

        find_depths: list[int] = []
        owner_depths: list[int] = []
        real_find = store.find
        real_owner = store._check_ns_owner

        def spy_find(mid: str) -> Any:
            find_depths.append(store._write_lock_depth)
            return real_find(mid)

        def spy_owner(ns: str, identity: str | None, role: str = "reader") -> None:
            owner_depths.append(store._write_lock_depth)
            return real_owner(ns, identity, role)

        store.find = spy_find  # type: ignore[method-assign]
        store._check_ns_owner = spy_owner  # type: ignore[method-assign]

        if verb == "feedback":
            res = store.feedback(a_id, agent="agent-a")
        elif verb == "link":
            res = store.link(a_id, b_id, agent="agent-a")
        elif verb == "revive":
            res = store.revive(a_id, reader="agent-a")
        else:
            res = store.forget(a_id, agent="agent-a")

        assert res["found"] is True
        assert find_depths and all(d >= 1 for d in find_depths), f"{verb} find depths: {find_depths}"
        assert owner_depths and all(d >= 1 for d in owner_depths), f"{verb} owner depths: {owner_depths}"


def test_parallel_link_on_shared_target_no_lost_links() -> None:
    """Concurrent link calls targeting the same memory must not lose links."""
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        hub_id = store.write("hub memory", type="fact", source="agent-a")["id"]
        peers = [
            store.write(f"peer {i}", type="fact", source="agent-a")["id"]
            for i in range(8)
        ]
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def worker(batch: list[str]) -> None:
            try:
                barrier.wait()
                for pid in batch:
                    res = store.link(hub_id, pid, agent="agent-a")
                    assert res["found"] is True
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        t1 = threading.Thread(target=worker, args=(peers[:4],))
        t2 = threading.Thread(target=worker, args=(peers[4:],))
        t1.start()
        t2.start()
        t1.join(30)
        t2.join(30)
        assert not errors, f"concurrent link errors: {errors}"
        hub = store.get(hub_id, include_neighbors=False)
        assert set(hub["links"]) == set(peers)


def test_write_private_ns_error_uses_unified_owner_guidance() -> None:
    """Write-side private namespace rejection must match validation.check_ns_owner."""
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        with pytest.raises(PermissionError, match=r"is private to 'a'.*Pass source='agent-a'"):
            store.write("secret note", type="fact", source="agent-b", ns="agent-a")

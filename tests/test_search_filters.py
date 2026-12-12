"""Structured `types` and `lesson_role` search filtering tests (Direction 1 / Shape 1A)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from compound_memory import cli as cli_mod
from compound_memory.index import CACHE_VERSION, Index
from compound_memory.model import MEMORY_TYPES
from compound_memory.storage import MemoryStore
from compound_memory.storage.validation import check_lesson_role, check_search_types

from conftest import CLOCK_DATE, sandbox_safe_remove


def _run_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *argv: str
) -> tuple[int, Any]:
    monkeypatch.setattr(cli_mod, "auto_encoder", lambda: None)
    rc = cli_mod.main(list(argv))
    out = capsys.readouterr().out
    return rc, json.loads(out) if out.strip() else None


class TestFilterValidation:
    def test_check_search_types_none(self) -> None:
        assert check_search_types(None) is None

    def test_check_search_types_single_string(self) -> None:
        assert check_search_types("decision") == frozenset({"decision"})

    def test_check_search_types_collection(self) -> None:
        assert check_search_types(["decision", "insight", "decision"]) == frozenset({"decision", "insight"})

    @pytest.mark.parametrize("bad", ["", [], (), set(), ["bogus"], ["decision", "unknown"]])
    def test_check_search_types_rejects_invalid(self, bad: Any) -> None:
        with pytest.raises(ValueError) as exc:
            check_search_types(bad)
        for t in MEMORY_TYPES:
            assert t in str(exc.value)

    def test_search_rejects_invalid_filters_fail_closed(self, store: MemoryStore) -> None:
        store.write("alpha beta", type="decision", source="agent-a", lesson_role="avoid")
        for bad_types in ("", [], ["nope"]):
            with pytest.raises(ValueError):
                store.search("alpha", types=bad_types)
        for bad_role in ("", "pitfall"):
            with pytest.raises(ValueError):
                store.search("alpha", lesson_role=bad_role)
        # Even an empty query validates filters fail-closed
        with pytest.raises(ValueError):
            store.search("   ", types=[])
        with pytest.raises(ValueError):
            store.search("   ", lesson_role="invalid")


class TestLexicalSearchFilters:
    def _seed(self, store: MemoryStore) -> dict[str, dict[str, Any]]:
        return {
            "decision_avoid": store.write(
                "deploy pipeline rollback strategy",
                type="decision",
                source="agent-a",
                lesson_role="avoid",
            ),
            "decision_plain": store.write(
                "deploy pipeline canary strategy",
                type="decision",
                source="agent-a",
            ),
            "insight_lesson": store.write(
                "deploy pipeline timeout lesson",
                type="insight",
                source="agent-a",
                lesson_role="lesson",
            ),
            "skill_plain": store.write(
                "deploy pipeline checklist skill",
                type="skill",
                source="agent-a",
            ),
            "fact_plain": store.write(
                "deploy pipeline region fact",
                type="fact",
                source="agent-a",
            ),
        }

    def test_filter_by_single_type_str_and_list(self, store: MemoryStore) -> None:
        mems = self._seed(store)
        hits_str = store.search("deploy pipeline", types="skill", top_k=10)
        assert [h["id"] for h in hits_str] == [mems["skill_plain"]["id"]]

        hits_list = store.search("deploy pipeline", types=["decision"], top_k=10)
        assert {h["id"] for h in hits_list} == {
            mems["decision_avoid"]["id"],
            mems["decision_plain"]["id"],
        }

    def test_filter_by_multiple_types(self, store: MemoryStore) -> None:
        mems = self._seed(store)
        hits = store.search("deploy pipeline", types=["decision", "insight"], top_k=10)
        assert {h["id"] for h in hits} == {
            mems["decision_avoid"]["id"],
            mems["decision_plain"]["id"],
            mems["insight_lesson"]["id"],
        }

    def test_filter_by_lesson_role_excludes_unlabeled(self, store: MemoryStore) -> None:
        mems = self._seed(store)
        avoid_hits = store.search("deploy pipeline", lesson_role="avoid", top_k=10)
        assert [h["id"] for h in avoid_hits] == [mems["decision_avoid"]["id"]]

        lesson_hits = store.search("deploy pipeline", lesson_role="lesson", top_k=10)
        assert [h["id"] for h in lesson_hits] == [mems["insight_lesson"]["id"]]

    def test_combined_types_lesson_role_project_and_ns(self, store: MemoryStore) -> None:
        glob_avoid = store.write(
            "cache invalidation pitfall",
            type="decision",
            source="agent-a",
            lesson_role="avoid",
        )
        proj_avoid = store.write(
            "cache invalidation project pitfall",
            type="decision",
            source="agent-a",
            project="alpha",
            lesson_role="avoid",
        )
        other_proj = store.write(
            "cache invalidation beta pitfall",
            type="decision",
            source="agent-a",
            project="beta",
            lesson_role="avoid",
        )
        priv_avoid = store.write(
            "cache invalidation private pitfall",
            type="decision",
            source="agent-a",
            ns="agent-a",
            project="alpha",
            lesson_role="avoid",
        )
        store.write(
            "cache invalidation insight lesson",
            type="insight",
            source="agent-a",
            project="alpha",
            lesson_role="lesson",
        )

        hits = store.search(
            "cache invalidation",
            ns="_shared",
            project="alpha",
            types=["decision"],
            lesson_role="avoid",
            top_k=10,
        )
        assert {h["id"] for h in hits} == {glob_avoid["id"], proj_avoid["id"]}
        assert other_proj["id"] not in {h["id"] for h in hits}

        priv_hits = store.search(
            "cache invalidation",
            ns="agent-a",
            reader="agent-a",
            project="alpha",
            types=["decision"],
            lesson_role="avoid",
            top_k=10,
        )
        assert [h["id"] for h in priv_hits] == [priv_avoid["id"]]

    def test_one_hop_neighbors_not_filtered_by_type_or_lesson_role(self, store: MemoryStore) -> None:
        avoid_dec = store.write(
            "avoid force push on shared branch",
            type="decision",
            source="agent-a",
            lesson_role="avoid",
        )
        context_fact = store.write(
            "shared branch protection settings",
            type="fact",
            source="agent-a",
        )
        store.link(avoid_dec["id"], context_fact["id"])

        hits = store.search(
            "force push shared branch",
            types=["decision"],
            lesson_role="avoid",
            include_neighbors=True,
        )
        assert [h["id"] for h in hits] == [avoid_dec["id"]]
        assert [n["id"] for n in hits[0]["neighbors"]] == [context_fact["id"]]
        assert hits[0]["neighbors"][0]["type"] == "fact"

    def test_cache_fast_path_matches_parse_fallback(
        self, store: MemoryStore, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._seed(store)
        fast = store.search(
            "deploy pipeline",
            types=["decision", "insight"],
            lesson_role="avoid",
            top_k=10,
        )
        monkeypatch.setattr(Index, "doc_entries", lambda self, rels: {})
        slow = store.search(
            "deploy pipeline",
            types=["decision", "insight"],
            lesson_role="avoid",
            top_k=10,
        )
        assert fast == slow

    def test_legacy_v3_tokens_json_rebuilds_to_v4_and_filters_lesson_role(
        self, store: MemoryStore
    ) -> None:
        avoid = store.write(
            "migration token cache avoid",
            type="decision",
            source="agent-a",
            lesson_role="avoid",
        )
        plain = store.write(
            "migration token cache plain",
            type="decision",
            source="agent-a",
        )
        tokens_path = store.root / "index" / "tokens.json"
        data = json.loads(tokens_path.read_text(encoding="utf-8"))
        # Simulate a legacy v3 cache: version=3 and no lesson_role keys in docs entries
        data["v"] = 3
        for entry in data["docs"].values():
            entry.pop("lesson_role", None)
        tokens_path.write_text(json.dumps(data), encoding="utf-8")

        reopened = MemoryStore(store.root, clock=lambda: CLOCK_DATE, remover=sandbox_safe_remove)
        hits = reopened.search("migration token cache", lesson_role="avoid", top_k=10)
        assert [h["id"] for h in hits] == [avoid["id"]]
        assert plain["id"] not in {h["id"] for h in hits}

        rebuilt = json.loads(tokens_path.read_text(encoding="utf-8"))
        assert rebuilt["v"] == CACHE_VERSION == 4
        assert all("lesson_role" in entry for entry in rebuilt["docs"].values())

    def test_missing_lesson_role_in_cache_entry_falls_back_to_parse(self, store: MemoryStore) -> None:
        """Corrupted v4 entry missing lesson_role raises KeyError in _mem_from_entry and falls back to parse."""
        avoid = store.write(
            "corrupted cache entry probe",
            type="decision",
            source="agent-a",
            lesson_role="avoid",
        )
        tokens_path = store.root / "index" / "tokens.json"
        data = json.loads(tokens_path.read_text(encoding="utf-8"))
        for entry in data["docs"].values():
            entry.pop("lesson_role", None)
        tokens_path.write_text(json.dumps(data), encoding="utf-8")

        reopened = MemoryStore(store.root, clock=lambda: CLOCK_DATE, remover=sandbox_safe_remove)
        hits = reopened.search("corrupted cache entry probe", lesson_role="avoid", top_k=10)
        assert [h["id"] for h in hits] == [avoid["id"]]


class TestVectorRecallFilters:
    def test_vector_recall_filters_by_types_and_lesson_role(self, vec_store: MemoryStore) -> None:
        dec_avoid = vec_store.write(
            "nginx upstream timeout avoid rule",
            type="decision",
            source="agent-a",
            lesson_role="avoid",
        )
        ins_lesson = vec_store.write(
            "nginx upstream timeout lesson learned",
            type="insight",
            source="agent-a",
            lesson_role="lesson",
        )
        fact_plain = vec_store.write(
            "nginx upstream timeout default fact",
            type="fact",
            source="agent-a",
        )
        assert vec_store.retrieval_status()["mode"] == "vector"

        hits_single = vec_store.search("nginx upstream timeout", types="decision", top_k=10)
        assert [h["id"] for h in hits_single] == [dec_avoid["id"]]

        hits_multi = vec_store.search("nginx upstream timeout", types=["decision", "insight"], top_k=10)
        assert {h["id"] for h in hits_multi} == {dec_avoid["id"], ins_lesson["id"]}

        hits_avoid = vec_store.search("nginx upstream timeout", lesson_role="avoid", top_k=10)
        assert [h["id"] for h in hits_avoid] == [dec_avoid["id"]]
        assert fact_plain["id"] not in {h["id"] for h in hits_avoid}

        hits_lesson = vec_store.search("nginx upstream timeout", lesson_role="lesson", top_k=10)
        assert [h["id"] for h in hits_lesson] == [ins_lesson["id"]]

    def test_vector_only_recall_filters_without_lexical_overlap(self, tmp_path: Path) -> None:
        """Vector-only recall (zero lexical overlap) still enforces types and lesson_role."""
        def const_embedder(texts: list[str]) -> list[list[float]]:
            return [[1.0] + [0.0] * 511 for _ in texts]

        store = MemoryStore(
            tmp_path / "memroot",
            clock=lambda: CLOCK_DATE,
            remover=sandbox_safe_remove,
            embedder=const_embedder,
        )
        dec_avoid = store.write(
            "alpha beta gamma",
            type="decision",
            source="agent-a",
            lesson_role="avoid",
        )
        store.write(
            "delta epsilon zeta",
            type="fact",
            source="agent-a",
        )
        # Query has zero lexical overlap with stored memories; recall is purely via vector_recall
        hits = store.search("completely unrelated query", types=["decision"], lesson_role="avoid", top_k=10)
        assert [h["id"] for h in hits] == [dec_avoid["id"]]


class TestCliSearchFilters:
    def test_cli_search_repeatable_type_and_lesson_role(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        root = tmp_path / "memroot"
        store = MemoryStore(root, clock=lambda: CLOCK_DATE, remover=sandbox_safe_remove)
        dec_avoid = store.write(
            "cli filter target decision",
            type="decision",
            source="agent-a",
            lesson_role="avoid",
        )
        ins_avoid = store.write(
            "cli filter target insight",
            type="insight",
            source="agent-a",
            lesson_role="avoid",
        )
        store.write(
            "cli filter target fact",
            type="fact",
            source="agent-a",
            lesson_role="avoid",
        )
        store.write(
            "cli filter target plain decision",
            type="decision",
            source="agent-a",
        )

        rc, hits = _run_cli(
            monkeypatch,
            capsys,
            "--root",
            str(root),
            "search",
            "cli filter target",
            "--type",
            "decision",
            "--type",
            "insight",
            "--lesson-role",
            "avoid",
        )
        assert rc == 0
        assert {h["id"] for h in hits} == {dec_avoid["id"], ins_avoid["id"]}

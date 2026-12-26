"""Tests for sparse search decision signals, prefix-link neighbor resolution, and content truncation."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path

import mcp
import pytest

from compound_memory import server
from compound_memory.storage import MemoryStore


@asynccontextmanager
async def _mcp_session(memroot: Path):
    server.configure(root=memroot, git=False)
    async with mcp.Client(server.mcp) as client:
        yield client


def _call_json(result) -> dict:
    return json.loads(result.content[0].text)


class TestSparseHitSignals:
    def test_ordinary_hit_omits_optional_signal_fields(self, store: MemoryStore) -> None:
        store.write("plain search signal baseline", type="fact", source="agent-a")
        (hit,) = store.search("search signal baseline")
        assert "key" not in hit
        assert "lesson_role" not in hit
        assert "disputed" not in hit
        assert "truncated" not in hit

    def test_surfaces_key_lesson_role_and_disputed_when_present(self, store: MemoryStore) -> None:
        mem = store.write(
            "avoid raw shell interpolation in hooks",
            type="decision",
            source="agent-a",
            key="hook-json-escape",
            lesson_role="avoid",
        )
        (hit,) = store.search("hook json escape")
        assert hit["key"] == "hook-json-escape"
        assert hit["lesson_role"] == "avoid"
        assert "disputed" not in hit

        # Pending contradiction marks both search hit and get() as disputed=True.
        store.feedback(mem["id"], "agent-b", outcome="contradiction")
        (disputed_hit,) = store.search("hook json escape")
        assert disputed_hit["disputed"] is True
        assert store.get(mem["id"], include_neighbors=False)["disputed"] is True

        # Resolving the contradiction clears the disputed flag.
        store.review_resolve(ids=[mem["id"]], uphold=True, reader="agent-a")
        (resolved_hit,) = store.search("hook json escape")
        assert "disputed" not in resolved_hit
        assert "disputed" not in store.get(mem["id"], include_neighbors=False)


class TestPrefixLinkResolution:
    def test_active_neighbors_resolves_prefixed_id_links_and_deduplicates(self, store: MemoryStore) -> None:
        avoid = store.write(
            "do not use fixed tmp filename",
            type="decision",
            source="agent-a",
            lesson_role="avoid",
        )
        fix = store.write(
            "use mkstemp unique filename",
            type="insight",
            source="agent-a",
            lesson_role="lesson",
        )
        anchor = store.write(
            "atomic write temp file anchor",
            type="fact",
            source="agent-a",
            links=[f"avoid:{avoid['id']}", f"fixes:{fix['id']}", avoid["id"]],
        )
        (hit,) = store.search("atomic write temp file anchor", include_neighbors=True)
        neighbor_ids = [n["id"] for n in hit["neighbors"]]
        assert neighbor_ids == [avoid["id"], fix["id"]]
        assert store.get(anchor["id"])["neighbors"][0]["id"] == avoid["id"]

    def test_prefixed_private_link_is_filtered_and_sanitized_cross_ns(self, store: MemoryStore) -> None:
        priv = store.write(
            "private avoid note",
            type="decision",
            source="agent-owner",
            ns="agent-owner",
            lesson_role="avoid",
        )
        pub = store.write(
            "public anchor note",
            type="fact",
            source="agent-owner",
            ns="_shared",
            links=[f"avoid:{priv['id']}"],
        )
        (hit,) = store.search("public anchor note", reader="agent-other")
        assert hit["neighbors"] == []
        got = store.get(pub["id"], reader="agent-other")
        assert got["links"] == []
        assert got["neighbors"] == []


class TestContentTruncation:
    def test_store_search_truncates_only_when_exceeding_budget(self, store: MemoryStore) -> None:
        long_text = "alpha beta gamma " + ("x" * 200)
        store.write(long_text, type="episode", source="agent-a")
        (full_hit,) = store.search("alpha beta gamma")
        assert full_hit["content"] == long_text
        assert "truncated" not in full_hit

        (short_hit,) = store.search("alpha beta gamma", max_content_chars=40)
        assert short_hit["truncated"] is True
        assert short_hit["content_chars"] == len(long_text)
        assert short_hit["content"].endswith("...")
        assert len(short_hit["content"]) <= 43

    @pytest.mark.parametrize("bad", [0, -5, True, False])
    def test_invalid_max_content_chars_rejected(self, store: MemoryStore, bad: object) -> None:
        with pytest.raises(ValueError, match="max_content_chars"):
            store.search("alpha", max_content_chars=bad)  # type: ignore[arg-type]

    @pytest.mark.anyio
    async def test_mcp_memory_search_truncates_large_payload_by_default(self, tmp_path: Path) -> None:
        async with _mcp_session(tmp_path / "mem") as client:
            long_text = "huge episode marker " + ("z" * 4500)
            await client.call_tool(
                "memory_write",
                {"content": long_text, "type": "episode", "source": "agent-a"},
            )
            out = _call_json(
                await client.call_tool("memory_search", {"query": "huge episode marker"})
            )
            (hit,) = out["hits"]
            assert hit["truncated"] is True
            assert hit["content_chars"] == len(long_text)
            assert len(hit["content"]) <= 4003

            full = _call_json(
                await client.call_tool(
                    "memory_search",
                    {"query": "huge episode marker", "max_content_chars": 5000},
                )
            )
            assert full["hits"][0]["content"] == long_text
            assert "truncated" not in full["hits"][0]

"""Behavioral tests for Issue #141 single-scan distill population and signals."""

from __future__ import annotations

import datetime as dt
import tempfile
from pathlib import Path
from typing import Any

from compound_memory.storage import MemoryStore
from compound_memory.storage.dream import (
    REASON_ACTIVE_SKILL,
    REASON_POSSIBLE_DUP,
    REASON_PROMOTION_OPT_IN,
)

TODAY = dt.date(2026, 12, 13)


def _make_store(root: Path) -> MemoryStore:
    return MemoryStore(root, git=False, clock=lambda: TODAY)


def _count_ns_scans(store: MemoryStore, ns: str) -> list[Path]:
    target = store.ns_root / ns
    hits: list[Path] = []
    real_scan = store._scan_parsed

    def spy_scan(base: Path) -> Any:
        if base == target:
            hits.append(base)
        return real_scan(base)

    store._scan_parsed = spy_scan  # type: ignore[method-assign]
    return hits


def test_distill_plan_scans_ns_once() -> None:
    """distill_plan must derive candidates and key_duplicates from one ns scan."""
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        m1 = store.write("retry backoff policy", type="fact", source="agent-a", key="retry-policy")["id"]
        m2 = store.write("retry backoff cap", type="fact", source="agent-a", key="retry-policy")["id"]
        store.feedback(m1, agent="agent-a")
        store.feedback(m2, agent="agent-a")

        hits = _count_ns_scans(store, "_shared")
        plan = store.distill_plan(ns="_shared")

        assert len(plan["candidates"]) == 2
        assert len(plan["key_duplicates"]) == 1
        assert len(hits) == 1


def test_dream_apply_dry_run_scans_ns_once() -> None:
    """dream_apply dry-run must consume structured signals from one ns scan."""
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        m1 = store.write("cache ttl thirty seconds", type="fact", source="agent-a", key="cache-ttl")["id"]
        m2 = store.write("cache ttl sixty seconds", type="fact", source="agent-a", key="cache-ttl")["id"]
        store.feedback(m1, agent="agent-a")
        store.feedback(m2, agent="agent-a")

        hits = _count_ns_scans(store, "_shared")
        out = store.dream_apply(
            actions=[
                {
                    "content": "cache ttl is 60 seconds",
                    "type": "fact",
                    "source_ids": [m1, m2],
                    "key": "cache-ttl",
                }
            ],
            source="agent-a",
            ns="_shared",
            dry_run=True,
        )

        assert len(out["planned"]) == 1
        assert out["applied"] == []
        assert out["stats_before"] == out["stats_after"]
        assert len(hits) == 1


def test_dream_proposals_and_key_duplicates_share_population() -> None:
    """dream_proposals and key_duplicates must admit the exact same population."""
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        shared_text = "postgres connection pool timeout tuning rule"

        # Three valid active memories with evidence >= 3 total
        v1 = store.write(f"{shared_text} v1", type="fact", source="agent-a", key="pg-pool")["id"]
        v2 = store.write(f"{shared_text} v2", type="fact", source="agent-a", key="pg-pool")["id"]
        v3 = store.write(f"{shared_text} v3", type="fact", source="agent-a", key="pg-pool")["id"]
        for mid in (v1, v2, v3):
            store.feedback(mid, agent="agent-a")

        # Bad valid_until stays in distill population (ADR-0013 / scoring.is_expired)
        bad_until_mem, _ = store._write_new(
            f"{shared_text} v4",
            type="fact",
            source="agent-a",
            ns="_shared",
            key="pg-pool",
            links=None,
            created="2026-12-10",
            confidence=0.6,
            origin=None,
            valid_until="not-a-date",
        )

        # Excluded: archived, expired valid_until, bad created date
        archived_id = store.write(f"{shared_text} archived", type="fact", source="agent-a", key="pg-pool")["id"]
        archived_mem = store.find(archived_id)
        assert archived_mem is not None
        store._archive(archived_mem)

        store._write_new(
            f"{shared_text} expired",
            type="fact",
            source="agent-a",
            ns="_shared",
            key="pg-pool",
            links=None,
            created="2026-12-01",
            confidence=0.6,
            origin=None,
            valid_until="2026-12-05",
        )
        store._write_new(
            f"{shared_text} bad-created",
            type="fact",
            source="agent-a",
            ns="_shared",
            key="pg-pool",
            links=None,
            created="bad-date",
            confidence=0.6,
            origin=None,
        )

        plan = store.distill_plan(ns="_shared")
        proposals = store.dream_proposals(ns="_shared")

        expected_ids = {v1, v2, v3, bad_until_mem.id}
        assert len(plan["key_duplicates"]) == 1
        assert set(plan["key_duplicates"][0]["source_ids"]) == expected_ids
        assert len(proposals) == 1
        assert set(proposals[0]["source_ids"]) == expected_ids


def test_dream_apply_signals_and_active_skill_double_check() -> None:
    """Structured signals preserve classification and ADR-0013 double active-skill check."""
    with tempfile.TemporaryDirectory() as tmp:
        store = _make_store(Path(tmp) / "memroot")
        # Existing active skill for key "deploy-check"
        store.write("run preflight checks", type="skill", source="agent-a", key="deploy-check")

        # Promotable episode with same key "deploy-check" (uses >= 5)
        ep_blocked = store.write("deploy preflight steps", type="episode", source="agent-a", key="deploy-check")["id"]
        for _ in range(5):
            store.feedback(ep_blocked, agent="agent-a")

        # Promotable episode without existing active skill
        ep_free = store.write("incident triage steps", type="episode", source="agent-a", key="triage-flow")["id"]
        for _ in range(5):
            store.feedback(ep_free, agent="agent-a")

        # Possible-dup pair (similar text, no shared key)
        d1 = store.write("redis cluster slot migration retry guide", type="fact", source="agent-a")["id"]
        d2 = store.write("redis cluster slot migration retry checklist", type="fact", source="agent-a")["id"]
        store.feedback(d1, agent="agent-a")
        store.feedback(d2, agent="agent-a")

        plan = store.distill_plan(ns="_shared")
        by_id = {c["id"]: c for c in plan["candidates"]}
        assert by_id[ep_blocked]["suggested_action"] == "review"
        assert by_id[ep_free]["suggested_action"] == "promote"

        out = store.dream_apply(
            actions=[
                {
                    "content": "blocked skill promotion",
                    "type": "skill",
                    "source_ids": [ep_blocked],
                    "key": "deploy-check",
                    "promote": True,
                },
                {
                    "content": "unopted promotion",
                    "type": "skill",
                    "source_ids": [ep_free],
                    "key": "triage-flow",
                    "promote": False,
                },
                {
                    "content": "merged weak dup",
                    "type": "fact",
                    "source_ids": [d1, d2],
                },
            ],
            source="agent-a",
            ns="_shared",
            dry_run=True,
        )

        reasons = {tuple(row["source_ids"]): row["reason"] for row in out["skipped"]}
        assert reasons[(ep_blocked,)] == REASON_ACTIVE_SKILL
        assert reasons[(ep_free,)] == REASON_PROMOTION_OPT_IN
        assert reasons[(d1, d2)] == REASON_POSSIBLE_DUP

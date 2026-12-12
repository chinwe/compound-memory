"""Tests for scripts/eval_retrieval.py and retrieval benchmark schema."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SUITE_PATH = REPO_ROOT / "docs" / "eval" / "benchmarks" / "retrieval-suite.yaml"


def _load_eval_script() -> ModuleType:
    path = REPO_ROOT / "scripts" / "eval_retrieval.py"
    spec = importlib.util.spec_from_file_location("_script_eval_retrieval", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _minimal_valid_suite() -> dict[str, Any]:
    return {
        "now": "2026-10-20",
        "memories": [
            {
                "key": "mem-fact",
                "type": "fact",
                "content": "Service timeout budget is 10 seconds for webhook calls.",
                "created": "2026-10-10",
                "confidence": 0.8,
            },
            {
                "key": "mem-decision",
                "type": "decision",
                "lesson_role": "avoid",
                "content": "Avoid raw SQL string interpolation in query builders.",
                "created": "2026-10-12",
                "confidence": 0.85,
            },
            {
                "key": "mem-insight",
                "type": "insight",
                "lesson_role": "lesson",
                "content": "Retry jitter prevents thundering herd on cache expiry.",
                "created": "2026-10-14",
                "confidence": 0.75,
            },
            {
                "key": "mem-skill",
                "type": "skill",
                "project": "alpha-service",
                "content": "Run schema migration dry-run before applying production DDL.",
                "created": "2026-10-15",
                "confidence": 0.8,
            },
            {
                "key": "mem-episode",
                "type": "episode",
                "content": "Incident log: redis connection pool exhausted during load test.",
                "created": "2026-10-16",
                "confidence": 0.6,
            },
        ],
        "queries": [
            {
                "id": "q-exact",
                "category": "exact-key",
                "query": "mem-fact timeout",
                "expected_keys": ["mem-fact"],
            },
            {
                "id": "q-bilingual",
                "category": "bilingual-lexical",
                "query": "webhook 超时预算",
                "expected_keys": ["mem-fact"],
            },
            {
                "id": "q-filter",
                "category": "type-and-lesson-filter",
                "query": "SQL interpolation",
                "types": ["decision"],
                "lesson_role": "avoid",
                "expected_keys": ["mem-decision"],
            },
            {
                "id": "q-project",
                "category": "project-scope",
                "query": "schema migration DDL",
                "project": "alpha-service",
                "expected_keys": ["mem-skill"],
            },
            {
                "id": "q-matthew",
                "category": "matthew-recency-conf",
                "query": "redis connection pool",
                "expected_keys": ["mem-episode"],
            },
            {
                "id": "q-negative",
                "category": "negative-no-hit",
                "query": "quantum submarine recipe",
                "expected_keys": [],
            },
        ],
    }


class TestBenchmarkSchema:
    def test_real_benchmark_loads_and_covers_required_dimensions(self) -> None:
        eval_mod = _load_eval_script()
        suite = eval_mod.load_suite(SUITE_PATH)

        assert suite["now"] == "2026-10-20"
        memories = suite["memories"]
        queries = suite["queries"]
        assert len(memories) >= 35
        assert len(queries) >= 24

        mem_keys = [m["key"] for m in memories]
        assert len(mem_keys) == len(set(mem_keys))

        query_ids = [q["id"] for q in queries]
        assert len(query_ids) == len(set(query_ids))

        present_types = {m["type"] for m in memories}
        assert present_types == {"episode", "fact", "insight", "skill", "decision"}

        present_roles = {m.get("lesson_role") for m in memories if m.get("lesson_role")}
        assert present_roles == {"lesson", "avoid"}

        present_categories = {q["category"] for q in queries}
        assert present_categories == {
            "exact-key",
            "bilingual-lexical",
            "type-and-lesson-filter",
            "project-scope",
            "matthew-recency-conf",
            "negative-no-hit",
        }

    def test_validate_suite_rejects_duplicate_query_id(self) -> None:
        eval_mod = _load_eval_script()
        suite = _minimal_valid_suite()
        suite["queries"].append(dict(suite["queries"][0]))
        with pytest.raises(ValueError, match="duplicate query id"):
            eval_mod.validate_suite(suite)

    def test_validate_suite_rejects_missing_category(self) -> None:
        eval_mod = _load_eval_script()
        suite = _minimal_valid_suite()
        suite["queries"] = [q for q in suite["queries"] if q["category"] != "project-scope"]
        with pytest.raises(ValueError, match="missing required categories"):
            eval_mod.validate_suite(suite)

    def test_validate_suite_rejects_missing_memory_type(self) -> None:
        eval_mod = _load_eval_script()
        suite = _minimal_valid_suite()
        suite["memories"] = [m for m in suite["memories"] if m["type"] != "skill"]
        with pytest.raises(ValueError, match="missing required memory types"):
            eval_mod.validate_suite(suite)


class TestMetricsAndBaseline:
    def test_compute_metrics_and_category_breakdown(self) -> None:
        eval_mod = _load_eval_script()
        results = [
            {
                "id": "p1",
                "category": "exact-key",
                "expected_keys": ["k1"],
                "forbidden_keys": [],
                "returned_keys": ["k1", "k2"],
                "top_k": 5,
            },
            {
                "id": "p2",
                "category": "bilingual-lexical",
                "expected_keys": ["k2", "k3"],
                "forbidden_keys": ["bad"],
                "returned_keys": ["x", "k2", "y", "k3"],
                "top_k": 5,
            },
            {
                "id": "p3",
                "category": "bilingual-lexical",
                "expected_keys": ["k9"],
                "forbidden_keys": ["bad"],
                "returned_keys": ["bad", "x"],
                "top_k": 5,
            },
            {
                "id": "n1",
                "category": "negative-no-hit",
                "expected_keys": [],
                "forbidden_keys": [],
                "returned_keys": [],
                "top_k": 5,
            },
            {
                "id": "n2",
                "category": "negative-no-hit",
                "expected_keys": [],
                "forbidden_keys": [],
                "returned_keys": ["noise"],
                "top_k": 5,
            },
        ]

        summary, by_category = eval_mod.compute_metrics(results)

        # p1: hit@1=1, r@3=1, r@5=1, mrr=1.0
        # p2: hit@1=0, r@3=0.5, r@5=1.0, mrr=0.5
        # p3: hit@1=0, r@3=0, r@5=0, mrr=0.0, forbidden=1
        assert summary["positive_queries"] == 3
        assert summary["negative_queries"] == 2
        assert summary["hit@1"] == pytest.approx(1 / 3, abs=1e-4)
        assert summary["recall@3"] == pytest.approx(1.5 / 3, abs=1e-4)
        assert summary["recall@5"] == pytest.approx(2.0 / 3, abs=1e-4)
        assert summary["mrr@5"] == pytest.approx(1.5 / 3, abs=1e-4)
        assert summary["negative_pass_rate"] == pytest.approx(0.5, abs=1e-4)
        assert summary["negative_fp_rate"] == pytest.approx(0.5, abs=1e-4)
        assert summary["forbidden_violations"] == 1

        assert by_category["exact-key"]["hit@1"] == pytest.approx(1.0, abs=1e-4)
        assert by_category["bilingual-lexical"]["recall@3"] == pytest.approx(0.25, abs=1e-4)
        assert by_category["bilingual-lexical"]["recall@5"] == pytest.approx(0.5, abs=1e-4)
        assert by_category["negative-no-hit"]["negative_pass_rate"] == pytest.approx(0.5, abs=1e-4)
        assert by_category["negative-no-hit"]["negative_fp_rate"] == pytest.approx(0.5, abs=1e-4)

    def test_compare_baseline_pass_and_regression_cases(self) -> None:
        eval_mod = _load_eval_script()
        base = {
            "summary": {
                "hit@1": 0.85,
                "recall@3": 0.90,
                "recall@5": 0.95,
                "mrr@5": 0.88,
                "negative_pass_rate": 1.0,
                "negative_fp_rate": 0.0,
                "forbidden_violations": 0,
            }
        }

        within_tol = {
            "summary": {
                "hit@1": 0.84,
                "recall@3": 0.885,
                "recall@5": 0.935,
                "mrr@5": 0.865,
                "negative_pass_rate": 1.0,
                "negative_fp_rate": 0.0,
                "forbidden_violations": 0,
            }
        }
        ok_res = eval_mod.compare_baseline(within_tol, base, max_mrr_drop=0.02, max_recall_drop=0.02)
        assert ok_res["ok"] is True
        assert ok_res["reasons"] == []

        mrr_drop = {
            "summary": dict(base["summary"], **{"mrr@5": 0.84}),
        }
        res_mrr = eval_mod.compare_baseline(mrr_drop, base, max_mrr_drop=0.02, max_recall_drop=0.02)
        assert res_mrr["ok"] is False
        assert any("mrr@5" in r for r in res_mrr["reasons"])

        recall_drop = {
            "summary": dict(base["summary"], **{"recall@5": 0.90}),
        }
        res_rec = eval_mod.compare_baseline(recall_drop, base, max_mrr_drop=0.02, max_recall_drop=0.02)
        assert res_rec["ok"] is False
        assert any("recall@5" in r for r in res_rec["reasons"])

        fp_rise = {
            "summary": dict(base["summary"], negative_pass_rate=0.75, negative_fp_rate=0.25),
        }
        res_fp = eval_mod.compare_baseline(fp_rise, base, max_mrr_drop=0.02, max_recall_drop=0.02)
        assert res_fp["ok"] is False
        assert any("negative_fp_rate" in r for r in res_fp["reasons"])


class TestSweepAndVectorFallback:
    def test_sweep_restores_scoring_globals(self) -> None:
        eval_mod = _load_eval_script()
        from compound_memory import scoring

        orig_weights = (scoring.W_SIM, scoring.W_CONF, scoring.W_RECENCY, scoring.W_TYPE)
        orig_bm25 = scoring.bm25_scores_from_stats
        orig_noise_min_sim = scoring.LEXICAL_NOISE_MIN_SIM

        sweep_rows = eval_mod.run_sweep(_minimal_valid_suite())
        assert len(sweep_rows) >= 6
        assert any(r["name"] == "no_noise_floor" for r in sweep_rows)
        assert (scoring.W_SIM, scoring.W_CONF, scoring.W_RECENCY, scoring.W_TYPE) == orig_weights
        assert scoring.bm25_scores_from_stats is orig_bm25
        assert scoring.LEXICAL_NOISE_MIN_SIM == orig_noise_min_sim

        with pytest.raises(RuntimeError, match="boom"):
            with eval_mod.override_scoring(
                w_sim=1.0,
                w_conf=0.0,
                w_recency=0.0,
                w_type=0.0,
                k1=1.2,
                b=0.5,
                lexical_noise_min_sim=0.0,
            ):
                assert scoring.W_SIM == 1.0
                assert scoring.LEXICAL_NOISE_MIN_SIM == 0.0
                raise RuntimeError("boom")

        assert (scoring.W_SIM, scoring.W_CONF, scoring.W_RECENCY, scoring.W_TYPE) == orig_weights
        assert scoring.bm25_scores_from_stats is orig_bm25
        assert scoring.LEXICAL_NOISE_MIN_SIM == orig_noise_min_sim

    def test_vector_flag_skips_gracefully_without_model_cache(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        eval_mod = _load_eval_script()
        from compound_memory import embedding

        monkeypatch.setattr(embedding, "auto_encoder", lambda: None)

        with tempfile.TemporaryDirectory(prefix="cm-eval-test-") as tmp:
            suite_file = Path(tmp) / "suite.yaml"
            import yaml

            suite_file.write_text(
                yaml.safe_dump(_minimal_valid_suite(), allow_unicode=True),
                encoding="utf-8",
            )
            out_file = Path(tmp) / "out.json"
            code = eval_mod.main(
                ["--suite", str(suite_file), "--vector", "--json", "--out", str(out_file)]
            )
            assert code == 0
            payload = json.loads(capsys.readouterr().out)
            assert payload["vector_skipped"] is True
            assert payload["retrieval_mode"] == "lexical"
            saved = json.loads(out_file.read_text(encoding="utf-8"))
            assert saved["vector_skipped"] is True

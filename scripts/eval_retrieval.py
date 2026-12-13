#!/usr/bin/env python3
"""Deterministic retrieval quality evaluation and regression gate (Shape A)."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from compound_memory import embedding, scoring  # noqa: E402
from compound_memory.model import LESSON_ROLES, MEMORY_TYPES  # noqa: E402
from compound_memory.storage import MemoryStore  # noqa: E402

DEFAULT_SUITE = REPO_ROOT / "docs" / "eval" / "benchmarks" / "retrieval-suite.yaml"

REQUIRED_CATEGORIES = (
    "exact-key",
    "bilingual-lexical",
    "type-and-lesson-filter",
    "project-scope",
    "matthew-recency-conf",
    "negative-no-hit",
)

SWEEP_PROFILES: tuple[dict[str, Any], ...] = (
    {
        "name": "default",
        "w_sim": 0.70,
        "w_conf": 0.15,
        "w_recency": 0.10,
        "w_type": 0.05,
        "k1": 1.5,
        "b": 0.75,
    },
    {
        "name": "bm25_k1_1.2_b_0.5",
        "w_sim": 0.70,
        "w_conf": 0.15,
        "w_recency": 0.10,
        "w_type": 0.05,
        "k1": 1.2,
        "b": 0.5,
    },
    {
        "name": "bm25_k1_1.8_b_0.85",
        "w_sim": 0.70,
        "w_conf": 0.15,
        "w_recency": 0.10,
        "w_type": 0.05,
        "k1": 1.8,
        "b": 0.85,
    },
    {
        "name": "pure_sim",
        "w_sim": 1.0,
        "w_conf": 0.0,
        "w_recency": 0.0,
        "w_type": 0.0,
        "k1": 1.5,
        "b": 0.75,
    },
    {
        "name": "high_prior",
        "w_sim": 0.55,
        "w_conf": 0.25,
        "w_recency": 0.15,
        "w_type": 0.05,
        "k1": 1.5,
        "b": 0.75,
    },
    {
        "name": "no_noise_floor",
        "w_sim": 0.70,
        "w_conf": 0.15,
        "w_recency": 0.10,
        "w_type": 0.05,
        "k1": 1.5,
        "b": 0.75,
        "lexical_noise_min_sim": 0.0,
    },
)


def _check_iso_date(value: Any, field: str) -> dt.date:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be an ISO date string, got: {value!r}")
    try:
        return dt.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO date (YYYY-MM-DD), got: {value!r}") from exc


def validate_suite(suite: dict[str, Any]) -> None:
    if not isinstance(suite, dict):
        raise ValueError("suite must be a YAML mapping")
    _check_iso_date(suite.get("now"), "now")

    memories = suite.get("memories")
    queries = suite.get("queries")
    if not isinstance(memories, list) or not memories:
        raise ValueError("memories must be a non-empty list")
    if not isinstance(queries, list) or not queries:
        raise ValueError("queries must be a non-empty list")

    seen_keys: set[str] = set()
    seen_types: set[str] = set()
    for idx, mem in enumerate(memories):
        if not isinstance(mem, dict):
            raise ValueError(f"memory[{idx}] must be a mapping")
        key = mem.get("key")
        if not isinstance(key, str) or not key:
            raise ValueError(f"memory[{idx}] missing non-empty key")
        if key in seen_keys:
            raise ValueError(f"duplicate memory key: {key!r}")
        seen_keys.add(key)

        mtype = mem.get("type")
        if mtype not in MEMORY_TYPES:
            raise ValueError(f"memory {key!r} has invalid type: {mtype!r}")
        seen_types.add(mtype)

        content = mem.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"memory {key!r} missing non-empty content")

        role = mem.get("lesson_role")
        if role is not None and role not in LESSON_ROLES:
            raise ValueError(f"memory {key!r} has invalid lesson_role: {role!r}")

        for date_field in ("created", "last_used", "valid_until"):
            if mem.get(date_field) is not None:
                _check_iso_date(mem[date_field], f"memory {key!r}.{date_field}")

    missing_types = set(MEMORY_TYPES) - seen_types
    if missing_types:
        raise ValueError(f"missing required memory types: {sorted(missing_types)}")

    seen_qids: set[str] = set()
    seen_cats: set[str] = set()
    for idx, q in enumerate(queries):
        if not isinstance(q, dict):
            raise ValueError(f"query[{idx}] must be a mapping")
        qid = q.get("id")
        if not isinstance(qid, str) or not qid:
            raise ValueError(f"query[{idx}] missing non-empty id")
        if qid in seen_qids:
            raise ValueError(f"duplicate query id: {qid!r}")
        seen_qids.add(qid)

        cat = q.get("category")
        if not isinstance(cat, str) or not cat:
            raise ValueError(f"query {qid!r} missing category")
        seen_cats.add(cat)

        qtext = q.get("query")
        if not isinstance(qtext, str) or not qtext.strip():
            raise ValueError(f"query {qid!r} missing non-empty query text")

        expected = q.get("expected_keys")
        if not isinstance(expected, list) or not all(isinstance(k, str) for k in expected):
            raise ValueError(f"query {qid!r} expected_keys must be a list of strings")

        forbidden = q.get("forbidden_keys", [])
        if not isinstance(forbidden, list) or not all(isinstance(k, str) for k in forbidden):
            raise ValueError(f"query {qid!r} forbidden_keys must be a list of strings")

        top_k = q.get("top_k", 5)
        if not isinstance(top_k, int) or top_k < 1:
            raise ValueError(f"query {qid!r} top_k must be >= 1")

    missing_cats = set(REQUIRED_CATEGORIES) - seen_cats
    if missing_cats:
        raise ValueError(f"missing required categories: {sorted(missing_cats)}")


def load_suite(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    validate_suite(data)
    return data


def _round4(value: float) -> float:
    return round(value, 4)


def _score_bucket(items: list[dict[str, Any]]) -> dict[str, Any]:
    pos = [r for r in items if r["expected_keys"]]
    neg = [r for r in items if not r["expected_keys"]]

    hit1_sum = 0.0
    rec3_sum = 0.0
    rec5_sum = 0.0
    mrr5_sum = 0.0
    for r in pos:
        expected = set(r["expected_keys"])
        returned = r["returned_keys"]
        if returned and returned[0] in expected:
            hit1_sum += 1.0
        rec3_sum += len(set(returned[:3]) & expected) / len(expected)
        rec5_sum += len(set(returned[:5]) & expected) / len(expected)
        rr = 0.0
        for rank_idx, key in enumerate(returned[:5], 1):
            if key in expected:
                rr = 1.0 / rank_idx
                break
        mrr5_sum += rr

    neg_pass = sum(1 for r in neg if len(r["returned_keys"]) == 0)
    forbidden_violations = sum(
        1
        for r in items
        if r.get("forbidden_keys") and (set(r["returned_keys"]) & set(r["forbidden_keys"]))
    )

    n_pos = len(pos)
    n_neg = len(neg)
    out: dict[str, Any] = {
        "total_queries": len(items),
        "positive_queries": n_pos,
        "negative_queries": n_neg,
        "hit@1": _round4(hit1_sum / n_pos) if n_pos else 0.0,
        "recall@3": _round4(rec3_sum / n_pos) if n_pos else 0.0,
        "recall@5": _round4(rec5_sum / n_pos) if n_pos else 0.0,
        "mrr@5": _round4(mrr5_sum / n_pos) if n_pos else 0.0,
        "negative_pass_rate": _round4(neg_pass / n_neg) if n_neg else 1.0,
        "negative_fp_rate": _round4((n_neg - neg_pass) / n_neg) if n_neg else 0.0,
        "forbidden_violations": forbidden_violations,
    }
    return out


def compute_metrics(
    query_results: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    summary = _score_bucket(query_results)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for r in query_results:
        grouped.setdefault(r["category"], []).append(r)
    by_category = {cat: _score_bucket(rows) for cat, rows in sorted(grouped.items())}
    return summary, by_category


def compare_baseline(
    current: dict[str, Any],
    baseline: dict[str, Any],
    *,
    max_mrr_drop: float = 0.02,
    max_recall_drop: float = 0.02,
    max_fp_increase: float = 0.0,
) -> dict[str, Any]:
    cur = current.get("summary", current)
    base = baseline.get("summary", baseline)
    eps = 1e-9

    mrr_delta = _round4(cur["mrr@5"] - base["mrr@5"])
    rec3_delta = _round4(cur["recall@3"] - base["recall@3"])
    rec5_delta = _round4(cur["recall@5"] - base["recall@5"])
    fp_delta = _round4(cur["negative_fp_rate"] - base["negative_fp_rate"])
    forb_delta = int(cur.get("forbidden_violations", 0)) - int(base.get("forbidden_violations", 0))

    reasons: list[str] = []
    if base["mrr@5"] - cur["mrr@5"] > max_mrr_drop + eps:
        reasons.append(
            f"mrr@5 dropped from {base['mrr@5']:.4f} to {cur['mrr@5']:.4f} (max drop {max_mrr_drop:.4f})"
        )
    if base["recall@3"] - cur["recall@3"] > max_recall_drop + eps:
        reasons.append(
            f"recall@3 dropped from {base['recall@3']:.4f} to {cur['recall@3']:.4f} (max drop {max_recall_drop:.4f})"
        )
    if base["recall@5"] - cur["recall@5"] > max_recall_drop + eps:
        reasons.append(
            f"recall@5 dropped from {base['recall@5']:.4f} to {cur['recall@5']:.4f} (max drop {max_recall_drop:.4f})"
        )
    if cur["negative_fp_rate"] - base["negative_fp_rate"] > max_fp_increase + eps:
        reasons.append(
            f"negative_fp_rate rose from {base['negative_fp_rate']:.4f} to {cur['negative_fp_rate']:.4f}"
        )
    if forb_delta > 0:
        reasons.append(
            f"forbidden_violations rose from {base.get('forbidden_violations', 0)} to {cur.get('forbidden_violations', 0)}"
        )

    return {
        "ok": len(reasons) == 0,
        "reasons": reasons,
        "deltas": {
            "mrr@5": mrr_delta,
            "recall@3": rec3_delta,
            "recall@5": rec5_delta,
            "negative_fp_rate": fp_delta,
            "forbidden_violations": forb_delta,
        },
    }


@contextmanager
def override_scoring(
    *,
    w_sim: float | None = None,
    w_conf: float | None = None,
    w_recency: float | None = None,
    w_type: float | None = None,
    k1: float | None = None,
    b: float | None = None,
    lexical_noise_min_sim: float | None = None,
) -> Iterator[None]:
    """Temporarily override scoring module constants and BM25 defaults without side effects."""
    orig_w_sim = scoring.W_SIM
    orig_w_conf = scoring.W_CONF
    orig_w_recency = scoring.W_RECENCY
    orig_w_type = scoring.W_TYPE
    orig_bm25 = scoring.bm25_scores_from_stats
    orig_noise_min_sim = scoring.LEXICAL_NOISE_MIN_SIM

    try:
        if w_sim is not None:
            scoring.W_SIM = w_sim
        if w_conf is not None:
            scoring.W_CONF = w_conf
        if w_recency is not None:
            scoring.W_RECENCY = w_recency
        if w_type is not None:
            scoring.W_TYPE = w_type
        if lexical_noise_min_sim is not None:
            scoring.LEXICAL_NOISE_MIN_SIM = lexical_noise_min_sim
        if k1 is not None or b is not None:
            # scoring.rank calls bm25_scores_from_stats without k1/b, so bind overrides here.
            eff_k1 = 1.5 if k1 is None else k1
            eff_b = 0.75 if b is None else b

            def _patched_bm25(
                query_tokens: list[str],
                docs: list[scoring.DocStats],
                k1: float = eff_k1,
                b: float = eff_b,
            ) -> list[float]:
                return orig_bm25(query_tokens, docs, k1=k1, b=b)

            scoring.bm25_scores_from_stats = _patched_bm25
        yield
    finally:
        scoring.W_SIM = orig_w_sim
        scoring.W_CONF = orig_w_conf
        scoring.W_RECENCY = orig_w_recency
        scoring.W_TYPE = orig_w_type
        scoring.bm25_scores_from_stats = orig_bm25
        scoring.LEXICAL_NOISE_MIN_SIM = orig_noise_min_sim


def _seed_store(store: MemoryStore, memories: list[dict[str, Any]]) -> dict[str, str]:
    id_to_key: dict[str, str] = {}
    for item in memories:
        res = store.write(
            content=item["content"],
            type=item["type"],
            source=item.get("source", "agent-eval"),
            ns=item.get("ns", "_shared"),
            key=item["key"],
            created=item.get("created"),
            confidence=item.get("confidence"),
            valid_from=item.get("valid_from"),
            valid_until=item.get("valid_until"),
            project=item.get("project"),
            lesson_role=item.get("lesson_role"),
        )
        mem_id = res["id"]
        id_to_key[mem_id] = item["key"]

        needs_update = ("last_used" in item) or ("uses" in item)
        if needs_update or item.get("archived"):
            mem = store.find(mem_id)
            assert mem is not None
            if "last_used" in item:
                mem.last_used = item["last_used"]
            if "uses" in item:
                mem.uses = int(item["uses"])
            if needs_update:
                store._save(mem)
            if item.get("archived"):
                store._archive(mem)

    store.rebuild_index()
    return id_to_key


def _portable_suite_label(path: Path | None) -> str:
    if path is None:
        return "in-memory"
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return path.name


def evaluate_suite(
    suite: dict[str, Any],
    *,
    use_vector: bool = False,
    suite_label: str = "in-memory",
) -> dict[str, Any]:
    validate_suite(suite)
    now_date = dt.date.fromisoformat(suite["now"])

    embedder = None
    vector_skipped = False
    if use_vector:
        embedder = embedding.auto_encoder()
        if embedder is None:
            vector_skipped = True

    with tempfile.TemporaryDirectory(prefix="cm-eval-") as tmp:
        store = MemoryStore(
            Path(tmp) / "store",
            git=False,
            clock=lambda: now_date,
            embedder=embedder,
        )
        id_to_key = _seed_store(store, suite["memories"])

        query_results: list[dict[str, Any]] = []
        for q in suite["queries"]:
            top_k = q.get("top_k", 5)
            hits = store.search(
                query=q["query"],
                ns=q.get("ns"),
                top_k=top_k,
                include_neighbors=False,
                reader=q.get("reader"),
                project=q.get("project"),
                types=q.get("types"),
                lesson_role=q.get("lesson_role"),
            )
            returned_keys = [id_to_key[h["id"]] for h in hits if h["id"] in id_to_key]
            expected = list(q["expected_keys"])
            forbidden = list(q.get("forbidden_keys", []))
            rank_of_first: int | None = None
            if expected:
                exp_set = set(expected)
                for idx, key in enumerate(returned_keys[:5], 1):
                    if key in exp_set:
                        rank_of_first = idx
                        break
            passed = (
                (len(returned_keys) == 0)
                if not expected
                else (rank_of_first is not None and not (set(returned_keys) & set(forbidden)))
            )
            query_results.append(
                {
                    "id": q["id"],
                    "category": q["category"],
                    "query": q["query"],
                    "top_k": top_k,
                    "expected_keys": expected,
                    "forbidden_keys": forbidden,
                    "returned_keys": returned_keys,
                    "first_hit_rank": rank_of_first,
                    "passed": passed,
                }
            )

    summary, by_category = compute_metrics(query_results)
    return {
        "suite": suite_label,
        "now": suite["now"],
        "memory_count": len(suite["memories"]),
        "retrieval_mode": "hybrid" if embedder is not None else "lexical",
        "vector_requested": use_vector,
        "vector_skipped": vector_skipped,
        "summary": summary,
        "by_category": by_category,
        "queries": query_results,
    }


def run_sweep(
    suite: dict[str, Any],
    *,
    use_vector: bool = False,
    suite_label: str = "in-memory",
    profiles: tuple[dict[str, Any], ...] = SWEEP_PROFILES,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for prof in profiles:
        with override_scoring(
            w_sim=prof["w_sim"],
            w_conf=prof["w_conf"],
            w_recency=prof["w_recency"],
            w_type=prof["w_type"],
            k1=prof["k1"],
            b=prof["b"],
            lexical_noise_min_sim=prof.get("lexical_noise_min_sim"),
        ):
            report = evaluate_suite(suite, use_vector=use_vector, suite_label=suite_label)
        rows.append(
            {
                "name": prof["name"],
                "params": {k: v for k, v in prof.items() if k != "name"},
                "summary": report["summary"],
                "by_category": report["by_category"],
            }
        )
    return rows


def _format_summary_text(report: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        f"suite={report['suite']} now={report['now']} mode={report['retrieval_mode']}"
        + (" (vector_skipped=true)" if report["vector_skipped"] else ""),
        f"overall: hit@1={s['hit@1']:.4f} recall@3={s['recall@3']:.4f} "
        f"recall@5={s['recall@5']:.4f} mrr@5={s['mrr@5']:.4f} "
        f"neg_pass={s['negative_pass_rate']:.4f} neg_fp={s['negative_fp_rate']:.4f} "
        f"forbidden={s['forbidden_violations']}",
    ]
    for cat, m in report["by_category"].items():
        if m["positive_queries"] > 0 and m["negative_queries"] == 0:
            lines.append(
                f"  {cat:<24} n={m['total_queries']:<2} "
                f"hit@1={m['hit@1']:.4f} r@3={m['recall@3']:.4f} "
                f"r@5={m['recall@5']:.4f} mrr@5={m['mrr@5']:.4f} forb={m['forbidden_violations']}"
            )
        else:
            lines.append(
                f"  {cat:<24} n={m['total_queries']:<2} "
                f"hit@1={m['hit@1']:.4f} mrr@5={m['mrr@5']:.4f} "
                f"neg_pass={m['negative_pass_rate']:.4f} neg_fp={m['negative_fp_rate']:.4f} "
                f"forb={m['forbidden_violations']}"
            )
    return "\n".join(lines)


def _format_sweep_text(rows: list[dict[str, Any]]) -> str:
    lines = ["sweep comparison:"]
    lines.append(f"  {'profile':<20} {'hit@1':>7} {'r@3':>7} {'r@5':>7} {'mrr@5':>7} {'neg_fp':>7} {'forb':>5}")
    for row in rows:
        s = row["summary"]
        lines.append(
            f"  {row['name']:<20} {s['hit@1']:7.4f} {s['recall@3']:7.4f} "
            f"{s['recall@5']:7.4f} {s['mrr@5']:7.4f} {s['negative_fp_rate']:7.4f} "
            f"{s['forbidden_violations']:5d}"
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eval_retrieval.py",
        description="Deterministic retrieval quality benchmark and regression gate.",
    )
    parser.add_argument(
        "--suite",
        default=str(DEFAULT_SUITE),
        help="path to benchmark YAML (default: docs/eval/benchmarks/retrieval-suite.yaml)",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="print JSON report to stdout",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="write JSON report to file",
    )
    parser.add_argument(
        "--baseline",
        default=None,
        help="compare current run against baseline JSON and fail on regression",
    )
    parser.add_argument(
        "--max-mrr-drop",
        type=float,
        default=0.02,
        help="maximum allowed mrr@5 drop against baseline (default: 0.02)",
    )
    parser.add_argument(
        "--max-recall-drop",
        type=float,
        default=0.02,
        help="maximum allowed recall@3/recall@5 drop against baseline (default: 0.02)",
    )
    parser.add_argument(
        "--sweep",
        action="store_true",
        help="run read-only parameter ablation sweep",
    )
    parser.add_argument(
        "--vector",
        action="store_true",
        help="enable local vector model if cached; skip gracefully if absent",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="suppress normal output; print only failures",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    suite_path = Path(args.suite)
    suite = load_suite(suite_path)
    label = _portable_suite_label(suite_path)

    report = evaluate_suite(suite, use_vector=args.vector, suite_label=label)

    if args.sweep:
        report["sweep"] = run_sweep(suite, use_vector=args.vector, suite_label=label)

    exit_code = 0
    if args.baseline:
        baseline_data = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        comparison = compare_baseline(
            report,
            baseline_data,
            max_mrr_drop=args.max_mrr_drop,
            max_recall_drop=args.max_recall_drop,
        )
        report["baseline_comparison"] = comparison
        if not comparison["ok"]:
            exit_code = 1

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif exit_code != 0:
        for reason in report["baseline_comparison"]["reasons"]:
            print(f"eval_retrieval regression: {reason}", file=sys.stderr)
    elif not args.quiet:
        print(_format_summary_text(report))
        if args.sweep:
            print()
            print(_format_sweep_text(report["sweep"]))
        if args.baseline:
            print("baseline_check=OK")

    return exit_code


if __name__ == "__main__":
    sys.exit(main())

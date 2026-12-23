#!/usr/bin/env python3
"""Re-check batch reentrant write-lock, distill_apply race, and dual-index consistency.

One command, from the repo root:

    uv run python verification/batch-index-consistency/check.py

Exit 0 only when all of the following hold:

1. The skill and the TLA header name the same sync commit.
2. Correspondence: distill_apply calls find/write/_archive inside one
   `with store.batch()` block with ns/project gates before write; WriteLocker.batch
   holds write_lock and defers/flushes both Index and VectorIndex.
3. Runtime:
   (a) distill_apply holds write_lock across find (depth >= 1), re-enters
       write_lock inside write (depth >= 2), archives at depth >= 1, and
       atomically rejects missing/foreign-ns/multi-project inputs with zero writes.
   (b) Every multi-step batch sequence ({write -> obsolete}, {write -> forget},
       {obsolete -> revive}, {revive -> forget}, {write -> success}) ends with
       BOTH Index and VectorIndex matching disk truth (ActiveIndexedArchivedAbsent),
       and leaves lock_depth == 0, batch_depth == 0, and both caches un-deferred.
4. TLC on BatchIndexConsistency.cfg passes NoLostDistillSourceUpdate,
   ActiveIndexedArchivedAbsent, NoStuckLockOrBatch, and TypeOK.
5. TLC on BatchIndexConsistencyBrokenLock.cfg violates NoLostDistillSourceUpdate
   and BatchIndexConsistencyBrokenFlush.cfg violates ActiveIndexedArchivedAbsent.

Pass ``--no-tlc`` to skip Java/TLC and run sync_commit, AST, and runtime checks.
"""

from __future__ import annotations

import ast
import datetime as dt
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
SPEC_DIR = Path(__file__).resolve().parent
SRC = REPO / "src"
DISTILL = SRC / "compound_memory" / "storage" / "distill.py"
LOCKING = SRC / "compound_memory" / "storage" / "locking.py"
INDEX = SRC / "compound_memory" / "index.py"
VECTOR_INDEX = SRC / "compound_memory" / "vector_index.py"
SKILL = REPO / ".cursor" / "skills" / "verify-batch-index-consistency" / "SKILL.md"
SPEC = SPEC_DIR / "BatchIndexConsistency.tla"

TLC_VERSION = "1.7.4"  # TLC2 Version 2.19 of 08 August 2024
TLC_URL = "https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar"
TLC_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"

COVERED = (
    "src/compound_memory/storage/distill.py",
    "src/compound_memory/storage/locking.py",
    "src/compound_memory/storage/indexing.py",
    "src/compound_memory/index.py",
    "src/compound_memory/vector_index.py",
)

SHA_RE = re.compile(r"sync_commit:\s*([0-9a-f]{40})")


class CheckError(Exception):
    """The check failed. The message carries the classification label and detail."""


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _function(tree: ast.AST, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise CheckError(f"CORRESPONDENCE FAIL: {name} is gone from the file the model names")


def _call_name(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _is_with_call(node: ast.With, attr: str) -> bool:
    if len(node.items) != 1:
        return False
    ctx = node.items[0].context_expr
    return _call_name(ctx) == attr


def _calls_in(nodes: list[ast.stmt] | ast.AST) -> set[str]:
    roots = [nodes] if isinstance(nodes, ast.AST) else list(nodes)
    names: set[str] = set()
    for root in roots:
        for node in ast.walk(root):
            called = _call_name(node)
            if called is not None:
                names.add(called)
    return names


def check_sync_commit() -> str:
    skill = SKILL.read_text(encoding="utf-8")
    spec = SPEC.read_text(encoding="utf-8")
    skill_shas = SHA_RE.findall(skill)
    spec_shas = SHA_RE.findall(spec)
    if skill_shas != spec_shas or len(skill_shas) != 1:
        raise CheckError(
            "CORRESPONDENCE FAIL: sync_commit in the skill and in "
            "BatchIndexConsistency.tla must be the same single SHA. "
            f"skill={skill_shas} spec={spec_shas}."
        )
    sha = skill_shas[0]
    diff = subprocess.run(
        ["git", "diff", "--name-only", sha, "--", *COVERED],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    work = subprocess.run(
        ["git", "diff", "--name-only", "--", *COVERED],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    changed = sorted({*diff.stdout.split(), *work.stdout.split()})
    if diff.returncode != 0:
        print(f"note: git diff against sync_commit {sha} failed; still checking the working tree")
    elif changed:
        print(
            "note: covered files differ from sync_commit "
            f"{sha}: {', '.join(changed)}. "
            "The check below runs on the working tree."
        )
    else:
        print(f"sync_commit {sha} still matches the covered files")
    return sha


def check_correspondence() -> None:
    """AST correspondence for distill_apply, WriteLocker.batch/_end_batch, Index, VectorIndex."""
    distill_fn = _function(_parse(DISTILL), "distill_apply")
    batch_withs = [n for n in ast.walk(distill_fn) if isinstance(n, ast.With) and _is_with_call(n, "batch")]
    if len(batch_withs) != 1:
        raise CheckError(
            f"CORRESPONDENCE FAIL: distill.distill_apply must have one `with store.batch()` block (found {len(batch_withs)})."
        )
    body = batch_withs[0]
    inside_ids = {id(n) for stmt in body.body for n in ast.walk(stmt)}
    outside_ops = [
        _call_name(n)
        for n in ast.walk(distill_fn)
        if id(n) not in inside_ids and _call_name(n) in ("find", "write", "_archive")
    ]
    if outside_ops:
        raise CheckError(
            "PROPERTY FAIL: distill.distill_apply calls "
            + ", ".join(sorted(set(outside_ops)))
            + " outside `with store.batch()`. Calling find before batch() loses concurrent "
            "feedback updates when _archive writes the stale snapshot back."
        )
    inside_calls = _calls_in(body.body)
    missing = [c for c in ("find", "write", "_archive") if c not in inside_calls]
    if missing:
        raise CheckError(
            f"CORRESPONDENCE FAIL: distill.distill_apply's batch body no longer calls {missing}."
        )

    lock_tree = _parse(LOCKING)
    batch_fn = _function(lock_tree, "batch")
    end_batch_fn = _function(lock_tree, "_end_batch")
    if "write_lock" not in _calls_in(batch_fn) or "defer" not in _calls_in(batch_fn):
        raise CheckError(
            "CORRESPONDENCE FAIL: locking.WriteLocker.batch no longer acquires write_lock and defers indexes."
        )
    if "flush_pending" not in _calls_in(end_batch_fn):
        raise CheckError(
            "CORRESPONDENCE FAIL: locking.WriteLocker._end_batch no longer calls flush_pending."
        )
    _function(_parse(INDEX), "flush_pending")
    _function(_parse(VECTOR_INDEX), "flush_pending")
    print(
        "correspondence: distill_apply wraps find/write/_archive in one batch(); "
        "WriteLocker.batch defers and flushes both Index and VectorIndex"
    )


class _MemVecEngine:
    """In-memory VecEngine double implementing the full VecEngine protocol."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[str, str, list[float]]] = {}

    def open(self) -> bool:
        return True

    def close(self) -> None:
        pass

    def entries(self) -> dict[str, tuple[str, str]]:
        return {mid: (h, rel) for mid, (rel, h, _vec) in self.rows.items()}

    def upsert(
        self, mem_id: str, rel_path: str, ns: str, content_hash: str, vec: list[float]
    ) -> None:
        self.rows[mem_id] = (rel_path, content_hash, list(vec))

    def remove(self, mem_id: str) -> None:
        self.rows.pop(mem_id, None)

    def update_rel(self, mem_id: str, rel_path: str) -> None:
        if mem_id in self.rows:
            _old_rel, h, vec = self.rows[mem_id]
            self.rows[mem_id] = (rel_path, h, vec)

    def rebuild(self, rows: list[tuple[str, str, str, str, list[float]]]) -> None:
        self.rows = {mid: (rel, h, list(vec)) for mid, rel, _ns, h, vec in rows}

    def commit(self) -> None:
        pass

    def knn(self, query_vec: list[float], k: int) -> list[tuple[str, str, float]]:
        return []

    def count(self) -> int:
        return len(self.rows)


def _check_distill_lock_and_atomicity(root: Path) -> None:
    """Verify distill_apply lock reentry (depth 1 -> 2 -> 1) and atomic precondition guards."""
    from compound_memory.storage import MemoryStore

    store = MemoryStore(root / "distill", git=False, clock=lambda: dt.date(2026, 10, 5))
    s1 = store.write("source one", type="episode", source="agent-a", project="proj-a")
    s2 = store.write("source two", type="episode", source="agent-a", project="proj-a")
    s_other_proj = store.write("other proj", type="episode", source="agent-a", project="proj-b")
    s_priv = store.write("private mem", type="episode", source="agent-a", ns="agent-a")

    # Atomic rejections must write zero products and leave batch/lock clean.
    before_ids = {m.id for m, _ in store._scan_parsed(store.ns_root)}
    miss = store.distill_apply("prod", type="fact", source="agent-a", source_ids=[s1["id"], "20261005_missing"])
    if miss.get("found") is not False:
        raise CheckError(f"PROPERTY FAIL: distill_apply did not reject missing source: {miss}")
    for bad_ids, label in (
        ([s1["id"], s_other_proj["id"]], "multi-project"),
        ([s1["id"], s_priv["id"]], "foreign-ns"),
    ):
        try:
            store.distill_apply("prod", type="fact", source="agent-a", source_ids=bad_ids)
        except ValueError:
            pass
        else:
            raise CheckError(f"PROPERTY FAIL: distill_apply failed to reject {label} sources")
    after_reject_ids = {m.id for m, _ in store._scan_parsed(store.ns_root)}
    if after_reject_ids != before_ids:
        raise CheckError("PROPERTY FAIL: rejected distill_apply left newly written files behind.")

    # Spy lock depth across find, reentrant write_new, and _archive.
    depths: dict[str, list[int]] = {"find": [], "write_new": [], "archive": []}
    real_find = store.find
    real_write_new = store._write_new
    real_archive = store._archive
    armed = {"on": False}

    def spy_find(mem_id: str) -> Any:
        if armed["on"]:
            depths["find"].append(store._write_lock_depth)
        return real_find(mem_id)

    def spy_write_new(*args: Any, **kwargs: Any) -> Any:
        if armed["on"]:
            depths["write_new"].append(store._write_lock_depth)
        return real_write_new(*args, **kwargs)

    def spy_archive(mem: Any) -> None:
        if armed["on"]:
            depths["archive"].append(store._write_lock_depth)
        real_archive(mem)

    store.find = spy_find  # type: ignore[method-assign]
    store._write_new = spy_write_new  # type: ignore[method-assign]
    store._archive = spy_archive  # type: ignore[method-assign]
    armed["on"] = True
    res = store.distill_apply("distilled fact", type="fact", source="agent-a", source_ids=[s1["id"], s2["id"]])
    armed["on"] = False

    if not res.get("found") or res.get("project") != "proj-a":
        raise CheckError(f"PROPERTY FAIL: distill_apply product lost project containment: {res}")
    if any(d < 1 for d in depths["find"]) or not depths["find"]:
        raise CheckError(f"PROPERTY FAIL: distill_apply called find unlocked: depths={depths['find']}")
    if any(d < 2 for d in depths["write_new"]) or not depths["write_new"]:
        raise CheckError(
            f"PROPERTY FAIL: distill_apply write did not re-enter write_lock at depth >= 2: depths={depths['write_new']}"
        )
    if any(d < 1 for d in depths["archive"]) or not depths["archive"]:
        raise CheckError(f"PROPERTY FAIL: distill_apply archived unlocked: depths={depths['archive']}")
    if store._write_lock_depth != 0 or store._locking.batch_depth != 0:
        raise CheckError(
            "PROPERTY FAIL: lock or batch state stuck after distill_apply "
            f"(lock_depth={store._write_lock_depth}, batch_depth={store._locking.batch_depth})."
        )
    print(
        f"runtime (distill): find depths={depths['find']}, reentrant write_new depths={depths['write_new']}, "
        f"archive depths={depths['archive']}; atomic rejections and project containment passed"
    )


def _check_batch_dual_index(root: Path) -> None:
    """Verify ActiveIndexedArchivedAbsent for both Index and VectorIndex after batch() sequences."""
    from compound_memory.storage import MemoryStore

    failures: list[str] = []

    def make_store(name: str) -> tuple[Any, _MemVecEngine]:
        st = MemoryStore(
            root / name,
            git=False,
            clock=lambda: dt.date(2026, 10, 5),
            embedder=lambda texts: [[1.0, 0.0] for _ in texts],
        )
        eng = _MemVecEngine()
        st.vector_index._engine = eng
        return st, eng

    def check_state(label: str, st: Any, eng: _MemVecEngine, mem_id: str) -> None:
        mem = st.find(mem_id)
        expected_active = mem is not None and not mem.archived
        lex_ids = {doc["id"] for doc in st.index._load()["docs"].values()}
        lex_present = mem_id in lex_ids
        vec_present = mem_id in eng.rows
        if lex_present != expected_active or vec_present != expected_active:
            disk = "absent" if mem is None else ("archived" if mem.archived else "active")
            failures.append(
                f"{label}: disk={disk} (expected indexed={expected_active}) "
                f"but lexical_indexed={lex_present}, vector_indexed={vec_present}"
            )
        if (
            st._write_lock_depth != 0
            or st._locking.batch_depth != 0
            or st.index._deferred
            or st.vector_index._pending is not None
        ):
            failures.append(
                f"{label}: stuck batch/lock state after batch exit "
                f"(lock_depth={st._write_lock_depth}, batch_depth={st._locking.batch_depth}, "
                f"lex_deferred={st.index._deferred}, vec_pending={st.vector_index._pending is not None})"
            )

    # Sequence 1: batch(write -> feedback(success)) => active, both indexed
    st, eng = make_store("seq_write_success")
    with st.batch():
        r = st.write("alpha memory", type="fact", source="agent-a", key="s1")
        st.feedback(r["id"], "agent-a", outcome="success")
    check_state("batch(write -> feedback(success))", st, eng, r["id"])

    # Sequence 2: batch(write -> feedback(obsolete)) => archived, BOTH must be absent
    st, eng = make_store("seq_write_obsolete")
    with st.batch():
        r = st.write("beta memory", type="fact", source="agent-a", key="s2")
        st.feedback(r["id"], "agent-a", outcome="obsolete")
    check_state("batch(write -> feedback(obsolete))", st, eng, r["id"])

    # Sequence 3: batch(write -> forget) => absent on disk, BOTH must be absent
    st, eng = make_store("seq_write_forget")
    with st.batch():
        r = st.write("gamma memory", type="fact", source="agent-a", key="s3")
        st.forget(r["id"], "agent-a")
    check_state("batch(write -> forget)", st, eng, r["id"])

    # Sequence 4: pre-existing active -> batch(obsolete -> revive) => active, both indexed
    st, eng = make_store("seq_obsolete_revive")
    r = st.write("delta memory", type="fact", source="agent-a", key="s4")
    with st.batch():
        st.feedback(r["id"], "agent-a", outcome="obsolete")
        st.revive(r["id"], reader="agent-a")
    check_state("batch(obsolete -> revive)", st, eng, r["id"])

    # Sequence 5: pre-existing archived -> batch(revive -> forget) => absent, BOTH must be absent
    st, eng = make_store("seq_revive_forget")
    r = st.write("epsilon memory", type="fact", source="agent-a", key="s5")
    st.feedback(r["id"], "agent-a", outcome="obsolete")
    with st.batch():
        st.revive(r["id"], reader="agent-a")
        st.forget(r["id"], "agent-a")
    check_state("batch(revive -> forget)", st, eng, r["id"])

    if failures:
        raise CheckError(
            "PROPERTY FAIL: ActiveIndexedArchivedAbsent violated after batch() exit "
            "(vector_index.py VectorIndex.flush_pending collects earlier non-archived entries "
            "into `changed`, runs remove() on later archived entries, and then upserts `changed` "
            "after the loop, resurrecting archived/forgotten memories in the vector index):\n  - "
            + "\n  - ".join(failures)
        )
    print(
        "runtime (batch dual-index): all 5 batch lifecycle sequences matched disk truth in both Index and VectorIndex"
    )


def check_runtime() -> None:
    sys.path.insert(0, str(SRC))
    root = Path(tempfile.mkdtemp(prefix="fv-batch-index-"))
    try:
        _check_distill_lock_and_atomicity(root)
        _check_batch_dual_index(root)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _jar() -> Path:
    for candidate in (
        SPEC_DIR / ".cache" / f"tla2tools-{TLC_VERSION}.jar",
        REPO / "verification" / "feedback-write-lock" / ".cache" / f"tla2tools-{TLC_VERSION}.jar",
    ):
        if candidate.is_file() and hashlib.sha256(candidate.read_bytes()).hexdigest() == TLC_SHA256:
            return candidate
    cache = SPEC_DIR / ".cache"
    cache.mkdir(exist_ok=True)
    jar = cache / f"tla2tools-{TLC_VERSION}.jar"
    print(f"downloading TLC {TLC_VERSION} from {TLC_URL}")
    try:
        urllib.request.urlretrieve(TLC_URL, jar)  # noqa: S310 — pinned release URL
    except OSError as exc:
        raise CheckError(f"TOOL FAIL: could not download TLC {TLC_VERSION}: {exc}") from exc
    digest = hashlib.sha256(jar.read_bytes()).hexdigest()
    if digest != TLC_SHA256:
        jar.unlink(missing_ok=True)
        raise CheckError(f"TOOL FAIL: TLC jar sha256 {digest} != pinned {TLC_SHA256}.")
    return jar


def _run_tlc(config: str) -> tuple[int, str]:
    java = shutil.which("java")
    if java is None:
        raise CheckError(
            "TOOL FAIL: java is not on PATH. TLC 2.19 (tlaplus 1.7.4) needs a Java 11+ runtime."
        )
    jar = _jar()
    meta = Path(tempfile.mkdtemp(prefix="tlc-batch-index-"))
    cmd = [
        java,
        "-XX:+UseParallelGC",
        "-Xmx512m",
        "-jar",
        str(jar),
        "-workers",
        "1",
        "-metadir",
        str(meta),
        "-config",
        config,
        "BatchIndexConsistency.tla",
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=SPEC_DIR,
            check=False,
            capture_output=True,
            text=True,
        )
    finally:
        shutil.rmtree(meta, ignore_errors=True)
    return proc.returncode, proc.stdout + proc.stderr


def check_tlc() -> None:
    code, out = _run_tlc("BatchIndexConsistency.cfg")
    distinct = re.search(r"(\d+) distinct states found", out)
    depth = re.search(r"depth of the complete state graph search is (\d+)", out)
    if code != 0 or "No error has been found" not in out:
        raise CheckError(
            "MODEL FAIL: TLC on BatchIndexConsistency.cfg did not pass. Read the trace with /statechart.\n"
            + out
        )
    n_states = int(distinct.group(1)) if distinct else 0
    n_depth = int(depth.group(1)) if depth else 0
    if n_states < 50 or n_depth < 20:
        raise CheckError(
            f"MODEL FAIL: passing run too small (distinct states={n_states}, depth={n_depth}).\n" + out
        )
    print(f"tlc correct: no error, {n_states} distinct states, depth {n_depth}")

    for cfg, expected_inv in (
        ("BatchIndexConsistencyBrokenLock.cfg", "NoLostDistillSourceUpdate"),
        ("BatchIndexConsistencyBrokenFlush.cfg", "ActiveIndexedArchivedAbsent"),
    ):
        bad_code, bad_out = _run_tlc(cfg)
        if "Invariant TypeOK is violated" in bad_out:
            raise CheckError(f"MODEL FAIL: {cfg} violated TypeOK before {expected_inv}.\n" + bad_out)
        if bad_code == 0 or f"Invariant {expected_inv} is violated" not in bad_out:
            raise CheckError(
                f"BROKEN-MODEL FAIL: {cfg} did not violate {expected_inv}.\n" + bad_out
            )
        print(f"tlc broken ({cfg}): {expected_inv} violated, as required")


def _print_broken_flush_trace() -> None:
    try:
        bad_code, bad_out = _run_tlc("BatchIndexConsistencyBrokenFlush.cfg")
    except CheckError as exc:
        print(str(exc), file=sys.stderr)
        return
    if bad_code != 0 and "Invariant ActiveIndexedArchivedAbsent is violated" in bad_out:
        print("--- broken flush trace (read it with /statechart) ---", file=sys.stderr)
        print(bad_out.rstrip(), file=sys.stderr)
        print("--- end trace ---", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    skip_tlc = "--no-tlc" in args
    unknown = [a for a in args if a != "--no-tlc"]
    if unknown:
        print(f"usage: check.py [--no-tlc] (unexpected args: {unknown})", file=sys.stderr)
        return 2
    try:
        check_sync_commit()
        check_correspondence()
        if not skip_tlc:
            check_tlc()
        check_runtime()
    except CheckError as exc:
        print(str(exc), file=sys.stderr)
        if not skip_tlc and "ActiveIndexedArchivedAbsent" in str(exc):
            _print_broken_flush_trace()
        return 1
    if skip_tlc:
        print("PASS: batch lock, distill atomicity, and dual-index consistency hold (TLC skipped via --no-tlc).")
    else:
        print("PASS: NoLostDistillSourceUpdate, ActiveIndexedArchivedAbsent, and NoStuckLockOrBatch hold.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

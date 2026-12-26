---
name: verify-batch-index-consistency
description: >
  Re-check the batch write-channel promises: distill_apply's reentrant
  write_lock around source find/write/_archive cannot lose a concurrent
  feedback update, and exiting batch() leaves BOTH Index and VectorIndex
  matching disk state (active => indexed, archived/forgotten => absent). Use
  when touching storage/locking.py, storage/distill.py, storage/indexing.py,
  index.py, vector_index.py, or verification/batch-index-consistency.
---

# Verify batch reentrant lock, distill atomicity, and dual-index consistency

Two promises hold on `MemoryStore.batch()`:

1. `distill_apply` runs inside `store.batch()` (re-entering `write_lock` from depth 1 to depth 2 during `store.write`) so a concurrent `feedback` on one of its source memories cannot lose its `uses` update when `_archive` saves the source.
2. When `batch()` exits and flushes deferred caches (`Index.flush_pending` and `VectorIndex.flush_pending`), every memory's presence in **both** indexes matches disk truth: active memories are indexed, and archived or forgotten memories are absent.

The harm is silent index/archive corruption: a forgotten or archived memory stays searchable via vector KNN (ghost recall after `forget` or `obsolete` inside a batch), or a concurrent feedback update is overwritten during distillation.

## When a change touches this

Re-run the check if the diff touches any of these:

- `src/compound_memory/storage/locking.py` — `WriteLocker.write_lock`, `WriteLocker.batch`, `WriteLocker._end_batch`
- `src/compound_memory/storage/distill.py` — `distill_apply`
- `src/compound_memory/storage/indexing.py` — `sync_indexes`
- `src/compound_memory/index.py` — `Index.defer`, `Index.sync`, `Index.flush_pending`
- `src/compound_memory/vector_index.py` — `VectorIndex.defer`, `VectorIndex.sync`, `VectorIndex.flush_pending`
- `verification/batch-index-consistency/` — the TLA+ model, configs, or `check.py`
- this skill

## Re-run

From the repo root, with Java 11+ on `PATH` (pins TLC 2.19, tlaplus 1.7.4):

```bash
uv run python verification/batch-index-consistency/check.py
```

Exit 0 is a pass. Pass `--no-tlc` to run sync_commit, AST correspondence, and real `MemoryStore` runtime checks without Java/TLC (used by `scripts/verify.py --mode checks`).

Read every TLC result with pstack `/statechart`. On a violation it shows the shortest path in plain words; on a pass it draws how the batch and feedback workers interleave. Refer to `/statechart` by name only.

## What a failure means

- **PROPERTY FAIL** — the working tree broke `NoLostDistillSourceUpdate`, `ActiveIndexedArchivedAbsent`, or `NoStuckLockOrBatch`. Read the failing sequence in the output (and the paired TLC trace via `/statechart`). Do not weaken the invariant to get a pass.
- **CORRESPONDENCE FAIL** — `distill_apply`, `WriteLocker.batch`, `_end_batch`, or `flush_pending` changed shape or moved. Retarget the AST checks and TLA actions only if the promise still holds.
- **MODEL FAIL** — TLC failed on `BatchIndexConsistency.cfg` or explored too few states.
- **BROKEN-MODEL FAIL** — `BatchIndexConsistencyBrokenLock.cfg` did not violate `NoLostDistillSourceUpdate`, or `BatchIndexConsistencyBrokenFlush.cfg` did not violate `ActiveIndexedArchivedAbsent`.
- **TOOL FAIL** — Java missing, sha256 mismatch, or download failure.

## Status against sync_commit

At `6561ae6033257cc7f2474184c1dc549a2ad2a591`, `VectorIndex.flush_pending` (`src/compound_memory/vector_index.py`) failed `ActiveIndexedArchivedAbsent` in both directions:

- **Ghost recall (`write -> feedback(obsolete)`, `write -> forget`, `revive -> forget`)**: FIFO iteration put an earlier `archived=False` snapshot into `changed`, called `self._engine.remove(mem.id)` on a later `archived=True` entry, and then upserted `changed` back after the loop.
- **Silent drop (`obsolete -> revive`)**: `known` was snapshotted before the loop; iteration 1 removed `mem.id` without deleting it from `known`, so iteration 2 skipped re-inserting the revived active memory.

The fix landed in `2a30fa1` (#149), collapsing `pending` to the final entry per `mem.id` (last-write-wins) before calling `remove` / `upsert`, and `check.py` exits 0. In `4b7f9f1` (#151), `WriteLocker._end_batch` was also hardened to consume `batch_ops` up front and wrap `index.flush_pending()`, `vector_index.flush_pending()`, and `do_commit(...)` in nested `try/finally` blocks.

## When the change is intentional

1. Keep `NoLostDistillSourceUpdate`, `ActiveIndexedArchivedAbsent`, and `NoStuckLockOrBatch` intact.
2. Update TLA+ action comments and `check.py` AST hooks if functions were renamed or moved.
3. Re-run `uv run python verification/batch-index-consistency/check.py` and confirm exit 0 (passing config passes, both broken configs violate their named invariants, runtime checks pass).
4. Advance `sync_commit` in both this skill and `BatchIndexConsistency.tla` together.

## Coverage

sync_commit: bdf1f54a53900e07ab7291b56fa3907fe157d889

| Model action | Code |
| --- | --- |
| `BatchBegin` / `DistillFindOutside` | `distill.py` `with store.batch()` vs `find` before `batch()` |
| `AcquireMutex` / `CheckDepth` / `TakeFlock` / `EnterLock` | `locking.py` `WriteLocker.write_lock` |
| `BatchDefer` | `locking.py` `batch()` `batch_depth += 1`, `index.defer()`, `vector_index.defer()` |
| `DistillFindInside` | `distill.py` `sources = [store.find(mid) ...]` inside `batch()` |
| `BatchReenterWrite` / `BatchReexitWrite` | `distill.py` `store.write(...)` re-entering `write_lock` (`depth 1 -> 2 -> 1`) |
| `BatchRetire` | `distill.py` `store._archive(src)` or `lifecycle.py` `feedback("obsolete")` / `forget` inside `batch()` |
| `BatchFlush` | `locking.py` `_end_batch` → `index.flush_pending()`, `vector_index.flush_pending()` |
| `FbBegin` / `FbFind` / `FbSaveAndSync` | `lifecycle.py` concurrent write-locked `feedback` |

## Bounds

- **TLA+ model**: two workers (`batch`, `fb`), two items (`src`, `tmp`), lock reentry up to depth 2, two initial modes (`distill_race` and `write_retire_batch`), 80 distinct states (depth 24).
- **Runtime check**: real `MemoryStore` exercising `distill_apply` lock reentry + atomic missing/foreign-ns/multi-project rejections, plus 5 multi-step `batch()` lifecycle sequences checking both `Index` and `VectorIndex` against disk truth.
- **Not covered**: mid-flush `OSError` / exception interleavings in TLA+ (`_end_batch` itself consumes `batch_ops` up front and wraps `index.flush_pending()`, `vector_index.flush_pending()`, and `do_commit(...)` in nested `try/finally` since `4b7f9f1`, covered by `tests/test_batch.py::TestBatchDefersAllVerbs::test_index_flush_failure_still_flushes_vector_and_resets_batch`); `os.open` lock-file creation failure fallback.

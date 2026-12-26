------------------------------ MODULE BatchIndexConsistency ------------------------------
\* sync_commit: bdf1f54a53900e07ab7291b56fa3907fe157d889
\*
\* Two core batch/indexing promises in compound-memory:
\*   1. NoLostDistillSourceUpdate: distill_apply inside batch() (reentrant
\*      write_lock depth 0 -> 1 -> 2 -> 1 -> 0) racing with feedback on a
\*      shared source memory never loses the uses increment.
\*   2. ActiveIndexedArchivedAbsent: after batch() exits and flushes both
\*      Index and VectorIndex, every memory's presence in BOTH indexes matches
\*      its final disk state (active => indexed, archived/forgotten => absent).
\*
\* Code each action stands for:
\*   BatchStart / DistillFindOutside
\*       distill.py:646 `with store.batch()` (locking.py:271-299) vs placing
\*       `store.find(mid)` before `with store.batch()` (FindOutsideBatch = TRUE).
\*   AcquireMutex / CheckDepth / TakeFlock / EnterLock
\*       locking.py:225-250 WriteLocker.write_lock (reentry when depth[w] > 0).
\*   BatchDefer
\*       locking.py:289-293 batch_depth += 1, index.defer(), vector_index.defer().
\*   DistillFindInside
\*       distill.py:650 sources = [store.find(mid) ...] inside batch().
\*   BatchWriteReentrant
\*       distill.py:668 / writing.py:91 store.write(...) inside batch(),
\*       re-entering write_lock (depth 1 -> 2 -> 1), writing mem + syncing
\*       lexIndex in memory + appending (mem, "active") to vecPending.
\*   BatchArchiveOrRetire
\*       distill.py:684 store._archive(src) or lifecycle.py feedback("obsolete")
\*       / forget inside batch(): writes archived snapshot (srcUses := snap),
\*       removes from lexIndex, appends (mem, "archived") to vecPending.
\*   BatchFlushAndExit
\*       locking.py:301-322 _end_batch: batch_depth -= 1, consumes batch_ops
\*       up front, runs index.flush_pending(), vector_index.flush_pending(),
\*       and do_commit(...) in nested try/finally (4b7f9f1), then write_lock
\*       exit (depth 1 -> 0, unlock flock, release mutex).
\*       FlushFirstWinsBug = TRUE models vector_index.py:134-150 as written
\*       before 2a30fa1 (fixed in #149): FIFO loop collects first non-archived
\*       snapshot into `changed`, removes on later archived entry, then upserts
\*       `changed` AFTER the loop, resurrecting archived/forgotten memories in vecIndex.
\*   Fb* actions
\*       lifecycle.py:168-218 concurrent write-locked feedback(src, "success").

EXTENDS Integers, Sequences

CONSTANTS FindOutsideBatch, FlushFirstWinsBug

VARIABLES
  mode,           \* "distill_race" or "write_retire_batch"
  pc,             \* [Workers -> state]
  mutex,          \* "free" or worker
  flock,          \* "free" or worker
  depth,          \* [Workers -> 0..2] (reentry reaches 2 on batch worker)
  batchDepth,     \* 0..1
  indexDeferred,  \* BOOLEAN
  vecDeferred,    \* BOOLEAN
  diskState,      \* [Items -> {"absent", "active", "archived"}]
  srcUses,        \* 0..1
  snap,           \* [Workers -> -1..1]
  lexIndexed,     \* [Items -> BOOLEAN]
  vecIndexed,     \* [Items -> BOOLEAN]
  vecPending,     \* Sequence of [item |-> Items, state |-> {"active", "archived"}]
  phase           \* terminal stutter toggle

Workers == {"batch", "fb"}
Items == {"src", "tmp"}

vars == <<
  mode, pc, mutex, flock, depth, batchDepth, indexDeferred, vecDeferred,
  diskState, srcUses, snap, lexIndexed, vecIndexed, vecPending, phase
>>

\* Last entry in vecPending for item i, or "none" if absent.
LastPendingState(pending, item) ==
  LET idxs == {k \in 1..Len(pending) : pending[k].item = item}
  IN IF idxs = {} THEN "none"
     ELSE pending[CHOOSE m \in idxs : \A j \in idxs : m >= j].state

\* Exact mirror of vector_index.py:134-150 (FIFO loop + post-loop upsert):
\* If any earlier entry for item had state = "active", `changed` captures it
\* and the post-loop upsert overwrites any subsequent remove() for that item.
HasActiveInPending(pending, item) ==
  \E k \in 1..Len(pending) : pending[k].item = item /\ pending[k].state = "active"

FlushVecItem(curIndexed, pending, item) ==
  LET last == LastPendingState(pending, item)
  IN IF last = "none" THEN curIndexed
     ELSE IF FlushFirstWinsBug /\ HasActiveInPending(pending, item) THEN TRUE
     ELSE (last = "active")

Init ==
  /\ mode \in {"distill_race", "write_retire_batch"}
  /\ pc = [w \in Workers |-> IF w = "fb" /\ mode = "write_retire_batch" THEN "done" ELSE "go"]
  /\ mutex = "free"
  /\ flock = "free"
  /\ depth = [w \in Workers |-> 0]
  /\ batchDepth = 0
  /\ indexDeferred = FALSE
  /\ vecDeferred = FALSE
  /\ diskState = [i \in Items |-> IF i = "src" THEN "active" ELSE "absent"]
  /\ srcUses = 0
  /\ snap = [w \in Workers |-> -1]
  /\ lexIndexed = [i \in Items |-> IF i = "src" THEN TRUE ELSE FALSE]
  /\ vecIndexed = [i \in Items |-> IF i = "src" THEN TRUE ELSE FALSE]
  /\ vecPending = << >>
  /\ phase = FALSE

\* ---------- Batch worker ----------

BatchBegin ==
  /\ pc["batch"] = "go"
  /\ ~(mode = "distill_race" /\ FindOutsideBatch)
  /\ pc' = [pc EXCEPT !["batch"] = "acq"]
  /\ UNCHANGED <<mode, mutex, flock, depth, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, snap, lexIndexed, vecIndexed, vecPending, phase>>

DistillFindOutside ==
  /\ mode = "distill_race"
  /\ FindOutsideBatch
  /\ pc["batch"] = "go"
  /\ snap' = [snap EXCEPT !["batch"] = srcUses]
  /\ pc' = [pc EXCEPT !["batch"] = "acq"]
  /\ UNCHANGED <<mode, mutex, flock, depth, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, lexIndexed, vecIndexed, vecPending, phase>>

AcquireMutex(w) ==
  /\ pc[w] = "acq"
  /\ mutex = "free"
  /\ mutex' = w
  /\ pc' = [pc EXCEPT ![w] = "depth"]
  /\ UNCHANGED <<mode, flock, depth, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, snap, lexIndexed, vecIndexed, vecPending, phase>>

CheckDepth(w) ==
  /\ pc[w] = "depth"
  /\ IF depth[w] > 0
     THEN pc' = [pc EXCEPT ![w] = "enter"]
     ELSE pc' = [pc EXCEPT ![w] = "flock"]
  /\ UNCHANGED <<mode, mutex, flock, depth, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, snap, lexIndexed, vecIndexed, vecPending, phase>>

TakeFlock(w) ==
  /\ pc[w] = "flock"
  /\ flock = "free"
  /\ flock' = w
  /\ pc' = [pc EXCEPT ![w] = "enter"]
  /\ UNCHANGED <<mode, mutex, depth, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, snap, lexIndexed, vecIndexed, vecPending, phase>>

EnterLock(w) ==
  /\ pc[w] = "enter"
  /\ depth' = [depth EXCEPT ![w] = @ + 1]
  /\ pc' = [pc EXCEPT ![w] =
       IF w = "batch" THEN "defer"
       ELSE "fb_find"]
  /\ UNCHANGED <<mode, mutex, flock, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, snap, lexIndexed, vecIndexed, vecPending, phase>>

BatchDefer ==
  /\ pc["batch"] = "defer"
  /\ batchDepth = 0
  /\ batchDepth' = 1
  /\ indexDeferred' = TRUE
  /\ vecDeferred' = TRUE
  /\ pc' = [pc EXCEPT !["batch"] =
       IF mode = "distill_race" /\ ~FindOutsideBatch THEN "distill_find"
       ELSE "reenter_write"]
  /\ UNCHANGED <<mode, mutex, flock, depth, diskState, srcUses, snap,
                 lexIndexed, vecIndexed, vecPending, phase>>

DistillFindInside ==
  /\ pc["batch"] = "distill_find"
  /\ snap' = [snap EXCEPT !["batch"] = srcUses]
  /\ pc' = [pc EXCEPT !["batch"] = "reenter_write"]
  /\ UNCHANGED <<mode, mutex, flock, depth, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, lexIndexed, vecIndexed, vecPending, phase>>

\* Re-enter write_lock inside batch() for store.write(...) (depth 1 -> 2, skips flock).
BatchReenterWrite ==
  /\ pc["batch"] = "reenter_write"
  /\ mutex = "batch"
  /\ depth["batch"] = 1
  /\ depth' = [depth EXCEPT !["batch"] = 2]
  /\ diskState' = [diskState EXCEPT !["tmp"] = "active"]
  /\ lexIndexed' = [lexIndexed EXCEPT !["tmp"] = TRUE]
  /\ vecPending' = Append(vecPending, [item |-> "tmp", state |-> "active"])
  /\ pc' = [pc EXCEPT !["batch"] = "reexit_write"]
  /\ UNCHANGED <<mode, mutex, flock, batchDepth, indexDeferred, vecDeferred,
                 srcUses, snap, vecIndexed, phase>>

BatchReexitWrite ==
  /\ pc["batch"] = "reexit_write"
  /\ depth["batch"] = 2
  /\ depth' = [depth EXCEPT !["batch"] = 1]
  /\ pc' = [pc EXCEPT !["batch"] = "retire"]
  /\ UNCHANGED <<mode, mutex, flock, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, snap, lexIndexed, vecIndexed, vecPending, phase>>

\* Either archive src (distill_race) or obsolete/forget tmp (write_retire_batch).
BatchRetire ==
  /\ pc["batch"] = "retire"
  /\ IF mode = "distill_race"
     THEN
       /\ diskState' = [diskState EXCEPT !["src"] = "archived"]
       /\ srcUses' = snap["batch"]
       /\ lexIndexed' = [lexIndexed EXCEPT !["src"] = FALSE]
       /\ vecPending' = Append(vecPending, [item |-> "src", state |-> "archived"])
     ELSE
       /\ diskState' = [diskState EXCEPT !["tmp"] = "archived"]
       /\ UNCHANGED srcUses
       /\ lexIndexed' = [lexIndexed EXCEPT !["tmp"] = FALSE]
       /\ vecPending' = Append(vecPending, [item |-> "tmp", state |-> "archived"])
  /\ pc' = [pc EXCEPT !["batch"] = "flush"]
  /\ UNCHANGED <<mode, mutex, flock, depth, batchDepth, indexDeferred, vecDeferred,
                 snap, vecIndexed, phase>>

BatchFlush ==
  /\ pc["batch"] = "flush"
  /\ batchDepth = 1
  /\ batchDepth' = 0
  /\ indexDeferred' = FALSE
  /\ vecDeferred' = FALSE
  /\ vecIndexed' = [i \in Items |-> FlushVecItem(vecIndexed[i], vecPending, i)]
  /\ vecPending' = << >>
  /\ pc' = [pc EXCEPT !["batch"] = "exit"]
  /\ UNCHANGED <<mode, mutex, flock, depth, diskState, srcUses, snap, lexIndexed, phase>>

\* ---------- Concurrent feedback worker (distill_race) ----------

FbBegin ==
  /\ mode = "distill_race"
  /\ pc["fb"] = "go"
  /\ pc' = [pc EXCEPT !["fb"] = "acq"]
  /\ UNCHANGED <<mode, mutex, flock, depth, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, snap, lexIndexed, vecIndexed, vecPending, phase>>

FbFind ==
  /\ pc["fb"] = "fb_find"
  /\ snap' = [snap EXCEPT !["fb"] = srcUses]
  /\ pc' = [pc EXCEPT !["fb"] = "fb_save"]
  /\ UNCHANGED <<mode, mutex, flock, depth, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, lexIndexed, vecIndexed, vecPending, phase>>

FbSaveAndSync ==
  /\ pc["fb"] = "fb_save"
  /\ srcUses' = snap["fb"] + 1
  /\ diskState' = [diskState EXCEPT !["src"] = "active"]
  /\ lexIndexed' = [lexIndexed EXCEPT !["src"] = TRUE]
  /\ vecIndexed' = [vecIndexed EXCEPT !["src"] = TRUE]
  /\ pc' = [pc EXCEPT !["fb"] = "exit"]
  /\ UNCHANGED <<mode, mutex, flock, depth, batchDepth, indexDeferred, vecDeferred,
                 snap, vecPending, phase>>

\* ---------- Shared lock release ----------

ExitLock(w) ==
  /\ pc[w] = "exit"
  /\ depth[w] = 1
  /\ depth' = [depth EXCEPT ![w] = 0]
  /\ IF flock = w THEN flock' = "free" ELSE UNCHANGED flock
  /\ pc' = [pc EXCEPT ![w] = "rel"]
  /\ UNCHANGED <<mode, mutex, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, snap, lexIndexed, vecIndexed, vecPending, phase>>

ReleaseMutex(w) ==
  /\ pc[w] = "rel"
  /\ mutex = w
  /\ mutex' = "free"
  /\ pc' = [pc EXCEPT ![w] = "done"]
  /\ UNCHANGED <<mode, flock, depth, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, snap, lexIndexed, vecIndexed, vecPending, phase>>

Stop ==
  /\ \A w \in Workers : pc[w] = "done"
  /\ phase' = ~phase
  /\ UNCHANGED <<mode, pc, mutex, flock, depth, batchDepth, indexDeferred, vecDeferred,
                 diskState, srcUses, snap, lexIndexed, vecIndexed, vecPending>>

Next ==
  \/ BatchBegin
  \/ DistillFindOutside
  \/ FbBegin
  \/ \E w \in Workers :
       \/ AcquireMutex(w)
       \/ CheckDepth(w)
       \/ TakeFlock(w)
       \/ EnterLock(w)
       \/ ExitLock(w)
       \/ ReleaseMutex(w)
  \/ BatchDefer
  \/ DistillFindInside
  \/ BatchReenterWrite
  \/ BatchReexitWrite
  \/ BatchRetire
  \/ BatchFlush
  \/ FbFind
  \/ FbSaveAndSync
  \/ Stop

Spec == Init /\ [][Next]_vars

\* --- Invariants ---

NoLostDistillSourceUpdate ==
  (mode = "distill_race" /\ pc["batch"] = "done" /\ pc["fb"] = "done") => (srcUses = 1)

ActiveIndexedArchivedAbsent ==
  (pc["batch"] = "done" /\ pc["fb"] = "done") =>
    \A i \in Items :
      /\ lexIndexed[i] = (diskState[i] = "active")
      /\ vecIndexed[i] = (diskState[i] = "active")

NoStuckLockOrBatch ==
  (pc["batch"] = "done" /\ pc["fb"] = "done") =>
    /\ mutex = "free"
    /\ flock = "free"
    /\ \A w \in Workers : depth[w] = 0
    /\ batchDepth = 0
    /\ ~indexDeferred
    /\ ~vecDeferred
    /\ Len(vecPending) = 0

TypeOK ==
  /\ mode \in {"distill_race", "write_retire_batch"}
  /\ pc \in [Workers -> {
       "go", "acq", "depth", "flock", "enter", "defer", "distill_find",
       "reenter_write", "reexit_write", "retire", "flush",
       "fb_find", "fb_save", "exit", "rel", "done"
     }]
  /\ mutex \in (Workers \cup {"free"})
  /\ flock \in (Workers \cup {"free"})
  /\ \A w \in Workers : depth[w] \in 0..2 /\ snap[w] \in -1..1
  /\ batchDepth \in 0..1
  /\ indexDeferred \in BOOLEAN
  /\ vecDeferred \in BOOLEAN
  /\ \A i \in Items : diskState[i] \in {"absent", "active", "archived"}
  /\ srcUses \in 0..1
  /\ \A i \in Items : lexIndexed[i] \in BOOLEAN /\ vecIndexed[i] \in BOOLEAN
  /\ Len(vecPending) \in 0..2
  /\ phase \in BOOLEAN

=============================================================================

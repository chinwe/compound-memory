---
name: verify-confidence-evidence
description: >
  Re-check the proved compounding-engine promises (ADR-0007 evidence-based
  confidence + contradiction freeze/uphold, ADR-0012 gross same-host cap and
  attested identity normalization). Use when a change touches
  lifecycle.feedback, fold_success, fold_failure, review.review_resolve,
  validation.resolve_identity, review_queue.pending_contradictions, or
  verification/confidence-evidence, and before moving sync_commit.
---

# Verify compounding confidence, host cap, and contradiction freeze

One host must not inflate a memory's confidence past `0.8` from `0.5` by repeating `success` (even after `failure` penalties or by alternating `agent-x` / `x` under an attested `COMPOUND_MEMORY_AGENT_ID`), and no `feedback` call may move `confidence` or spend `host_bumps` while an unresolved `contradiction` row sits in `review-queue.md`.

The harm is silent ranking corruption: a noisy single host pushes unverified memories above cross-host verified knowledge, or ongoing feedback overwrites confidence during an active dispute. Unit tests check individual outcomes; this check exhaustively explores every multi-step sequence of outcomes, freezes, upholds, and revives in TLA+ and replays bounded sequences directly on `MemoryStore`.

## When a change touches this

Re-run the check if the diff touches any of these:

- `src/compound_memory/storage/lifecycle.py` — `CONF_*` constants, `feedback`, `fold_success`, `fold_failure`, `_record_event`, `_bump_failure_count`, `revive`
- `src/compound_memory/storage/review.py` — `review_resolve` (`uphold=True` and archive branches)
- `src/compound_memory/storage/validation.py` — `resolve_identity`
- `src/compound_memory/review_queue.py` — `append_contradiction`, `pending_contradictions`, `resolve`
- `verification/confidence-evidence/` — the TLA+ model, configs, or `check.py`
- this skill

## Re-run

From the repo root, with Java 11+ on `PATH` (pins TLC 2.19, tlaplus 1.7.4):

```bash
uv run python verification/confidence-evidence/check.py
```

Exit 0 is a pass. Anything else is a fail. The checker imports `src/` from the working tree and reuses `tla2tools-1.7.4.jar` from `verification/confidence-evidence/.cache/` or `verification/feedback-write-lock/.cache/` (verifying sha256). Pass `--no-tlc` to run AST correspondence and real `MemoryStore` differential checks without Java/TLC.

Read every TLC result with pstack `/statechart`. On a violation it shows the shortest path in plain words; on a pass it draws how the state machine moves. Refer to `/statechart` by name only.

## What a failure means

- **PROPERTY FAIL** — the working tree broke one of the ADR-0007 / ADR-0012 promises (dropped `if not frozen:`, refunded `host_bumps` on failure, broke the `0.8` single-host ceiling, let an attested process mint a second host key, or drifted from the exact confidence arithmetic). That is a real bug. Do not weaken the invariants or the broken configs.
- **CORRESPONDENCE FAIL** — a modeled constant or function moved or was renamed (`CONF_*`, `feedback`, `fold_success`, `fold_failure`, `review_resolve`, `resolve_identity`, `pending_contradictions`). Read the diff and update the AST hooks and TLA comments only if the semantics still hold.
- **MODEL FAIL** — correspondence and real runtime checks passed, but TLC on `ConfidenceEvidence.cfg` failed or explored too few states. Inspect the trace with `/statechart` before touching product code.
- **BROKEN-MODEL FAIL** — `ConfidenceEvidenceBrokenQuota.cfg` did not violate `SingleHostGrossCap`, or `ConfidenceEvidenceBrokenFreeze.cfg` did not violate `FreezeHoldsConfidence`. A check that cannot fail proves nothing.
- **TOOL FAIL** — Java missing, sha256 mismatch, or download failure.

## When the change is intentional

1. Update the TLA+ actions and line references in `ConfidenceEvidence.tla` so each action matches one write-locked store operation.
2. Keep all six invariants (`ConfidenceBounded`, `SingleHostGrossCap`, `SingleHostCeiling`, `FreezeHoldsConfidence`, `ObsoleteAlwaysArchived`, `CrossHostBonusBounded`) intact unless an ADR explicitly changes the contract.
3. Update `check.py` AST checks and `_step_model` if an intentional contract change altered the transition table.
4. Re-run `uv run python verification/confidence-evidence/check.py`. Confirm the passing config passes and both broken configs fail on their named invariants.
5. Only then advance `sync_commit` to the new commit SHA in both this skill and `ConfidenceEvidence.tla`.

## Coverage

sync_commit: 6561ae6033257cc7f2474184c1dc549a2ad2a591

| Model action | Code |
| --- | --- |
| `FeedbackSuccess(h)` | `lifecycle.py` `feedback(..., outcome="success")`, `fold_success`, `host_bumps` cap, `validation.py` `resolve_identity` |
| `FeedbackFailure(h)` | `lifecycle.py` `feedback(..., outcome="failure")`, `fold_failure` / frozen `_bump_failure_count` |
| `FeedbackContradiction(h)` | `lifecycle.py` `feedback(..., outcome="contradiction")`, `review_queue.py` `append_contradiction` |
| `FeedbackObsolete(h)` | `lifecycle.py` `feedback(..., outcome="obsolete")`, `store._archive` / `store._save` |
| `FeedbackUnknown(h)` | `lifecycle.py` `feedback(..., outcome="unknown")` |
| `ResolveUphold` | `review.py` `review_resolve(ids=[id], uphold=True)` → `fold_failure` |
| `ResolveArchive` | `review.py` `review_resolve(ids=[id], uphold=False)` → `_archive` |
| `Revive` | `lifecycle.py` `revive(mem_id)` |

## Bounds

- **TLA+ model**: one memory starting at `confidence = 0.5`, two distinct hosts (`author`, `peer`), exact integer thousandths (`50..1000`), bounded to `MaxSteps = 5` (2,486 distinct states, depth 7).
- **Runtime differential check**: all feasible pairwise action sequences (length 1..2) plus 6 targeted 3..5 step multi-transition chains executed directly on `MemoryStore`, plus a 5-step gross-quota non-refund probe and an attested `agent_id="agent-a"` alias-switching (`"a"` / `"agent-a"`) and forgery (`"agent-b"`) probe.
- **Not covered**: cross-boundary migration where a legacy unattested memory has `source="a"` and a later attested process runs with `agent_id="agent-a"` (`agent != mem.source` compares raw strings); concurrent write-lock interleavings (covered by `verify-feedback-write-lock`).

To watch the check fail on purpose: temporarily change `if not frozen:` in `src/compound_memory/storage/lifecycle.py` to `if True:` (or refund `host_bumps` inside `fold_failure`), re-run `check.py`, expect `PROPERTY FAIL`, then revert. Do not commit the scratch edit.

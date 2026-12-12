# Agent-Ready Refactoring Plan (`compound-memory`)

## Goal

Refactor `compound-memory` without changing any user-facing behavior (5 MCP tools, 28 CLI subcommands, Markdown+Git storage format, scoring weights, and all `tests/contracts/` assertions remain frozen) so that autonomous coding agents can develop, verify in tight loops, and release safely with machine-checkable gates.

## Definition of Done (Falsifiable Predicate)

- All existing unit and contract tests (`tests/contracts/` untouched) pass: `955+ passed, 0 failed`.
- `scripts/equivalence_smoke.py` passes against an isolated temp store before and after every PR (real CLI + real 5-tool MCP server).
- `mypy --no-incremental src/compound_memory` passes with `0 issues` and **100% strict module coverage** (all modules under strict flags).
- `scripts/verify.py` (`--mode fast`, `--mode full`, `--mode loop`) is the single canonical gate shared by local agent loops and `.github/workflows/ci.yml`.
- `.cursor/skills/verify-compound-memory/SKILL.md` is proved end-to-end by executing its own launch, doctor, drive, evidence, and cleanup steps.
- `scripts/release.py check` and `scripts/release.py bump --dry-run` verify all 10 release manifests atomically without manual file editing.

## Execution Playbook

- Execution mode: `playbooks/autopilot-stack.md` (build and verify each PR in an isolated worktree; operator reviews and approves merges, or switches to `autopilot-full` explicitly).
- Audit trail: append one row per PR and gate run to `verification/runs/refactor-trail.tsv` (`show-me-your-work`).

## PR Order & Dependency Graph

```text
main (dc63abd)
 └── PR-1: Canonical verify gate, loop runner, equivalence harness, CI wiring
      ├── PR-2: verify-compound-memory verification skill + 5 feature maps (independent after PR-1)
      ├── PR-3: Split 1,006-LOC cli.py into cli/ package + strict mypy (independent after PR-1)
      ├── PR-4: 100% strict mypy on remaining 11 core modules (independent after PR-1)
      └── PR-5: Automated release.py (check/bump), release.yml gate, AGENTS.md sync (after PR-2, PR-3, PR-4)
```

- **Review-gated before merge**: All 5 PRs (default `autopilot-stack.md`; PR-5 touches `.github/workflows/release.yml` and always requires operator review).

---

## PR-1: Canonical Verify Gate, Loop Runner & Equivalence Harness

- [ ] **Depends on**: `main` (`dc63abd`)
- [ ] **Files**:
  - `scripts/verify.py` (new)
  - `scripts/equivalence_smoke.py` (new)
  - `tests/test_verify_scripts.py` (new)
  - `.github/workflows/ci.yml` (delegate lint/type/plugin checks to `scripts/verify.py`)
- [ ] **One change**:
  - Introduce `scripts/verify.py` supporting `--mode fast` (inner TDD loop), `--mode full` (full PR gate), and `--mode loop --max-iters N --cmd ...` (bounded verification loop emitting JSON verdict `VERIFIED | NOT_VERIFIED | INCONCLUSIVE` and appending a TSV row to `verification/runs/`).
  - Introduce `scripts/equivalence_smoke.py` driving real CLI and 5-tool MCP server flows on an isolated temp store to pin end-to-end behavior before structural refactors begin.
- [ ] **Visible result**: Local agents and CI invoke the exact same gate command; every run produces a structured verdict and evidence record.
- [ ] **Verification**:
  - [ ] Unit: `.venv/bin/pytest tests/test_verify_scripts.py -q` and full `tests/ -q` pass.
  - [ ] Live: `.venv/bin/python scripts/verify.py --mode full` exits 0 with `verdict: VERIFIED`, including real CLI + MCP equivalence smoke on a fresh temp store.
  - [ ] Perf: Record baseline wall time of `--mode fast` (<15s target) and `--mode full` on trunk; fail if `--mode fast` exceeds 30s.

---

## PR-2: Project Verification Skill (`verify-compound-memory`)

- [ ] **Depends on**: `PR-1`
- [ ] **Files**:
  - `.cursor/skills/verify-compound-memory/SKILL.md` (new)
  - `.cursor/skills/verify-compound-memory/features/README.md` (new)
  - `.cursor/skills/verify-compound-memory/features/memory-loop.md` (new)
  - `.cursor/skills/verify-compound-memory/features/search-and-filters.md` (new)
  - `.cursor/skills/verify-compound-memory/features/extract-and-apply.md` (new)
  - `.cursor/skills/verify-compound-memory/features/conflict-and-dream.md` (new)
  - `.cursor/skills/verify-compound-memory/features/skill-export-and-ops.md` (new)
- [ ] **One change**:
  - Author a cold-start verification skill covering isolated Launch, Doctor, Drive (CLI + MCP), Evidence capture, and Cleanup, plus 5 user-journey feature maps.
- [ ] **Visible result**: Any cold-start agent can drive and verify real `compound-memory` features without touching `~/.agents/memory`.
- [ ] **Verification**:
  - [ ] Unit: `scripts/validate_plugins.py` and `scripts/verify.py --mode fast` pass.
  - [ ] Live: Execute `verify-compound-memory/SKILL.md` end-to-end on at least 2 mapped features, capture evidence artifact, run cleanup, and verify evidence survives cleanup with zero leftover temp stores.
  - [ ] Perf: Single feature journey completes in <10s locally; fail if >30s.

---

## PR-3: Split `cli.py` (1,006 LOC) into `cli/` Package + Strict Mypy

- [ ] **Depends on**: `PR-1`
- [ ] **Files**:
  - `src/compound_memory/cli/__init__.py` (new, re-exports `main`, `build_parser`, and any test-imported symbols)
  - `src/compound_memory/cli/_common.py` (new)
  - `src/compound_memory/cli/parser.py` (new)
  - `src/compound_memory/cli/handlers_core.py` (new)
  - `src/compound_memory/cli/handlers_ops.py` (new)
  - `src/compound_memory/cli.py` (deleted in same wave)
  - `pyproject.toml` (add `compound_memory.cli.*` to strict mypy overrides)
- [ ] **One change**:
  - Pure behavior-preserving split of the 1,006-LOC CLI monolith into focused modules under strict mypy; zero changes to flags, output JSON, exit codes, or `tests/contracts/test_cli_surface.py`.
- [ ] **Visible result**: No file in `cli/` exceeds ~300 LOC; agents editing a CLI verb load <1/3 of prior context.
- [ ] **Verification**:
  - [ ] Unit: Full `pytest tests/ -q` (`tests/contracts/test_cli_surface.py` unchanged) and `mypy --no-incremental src/compound_memory` pass.
  - [ ] Live: `scripts/verify.py --mode full` and `scripts/wheel_smoke.sh` confirm `compound-memory` console script entry point works from a clean built wheel.
  - [ ] Perf: `compound-memory --help` and `equivalence_smoke.py` runtime within +/-10% of PR-1 baseline.

---

## PR-4: 100% Strict Mypy Across Remaining Core Modules

- [ ] **Depends on**: `PR-1`
- [ ] **Files**:
  - `pyproject.toml` (expand strict overrides to remaining 11 modules: `storage.facade`, `storage.dream`, `storage.distill`, `index`, `vector_index`, `vector_engine`, `review_queue`, `health`, `embedding`, `liveness`, `storage`, `compound_memory`)
  - Type annotations only in those modules (zero runtime behavior changes)
- [ ] **One change**:
  - Eliminate the remaining untyped blind spots so every module in `src/compound_memory/` gives agents instant compile-time type feedback.
- [ ] **Visible result**: 32/32 source modules checked under strict mypy flags with 0 errors.
- [ ] **Verification**:
  - [ ] Unit: `mypy --no-incremental src/compound_memory` (0 issues) and full `pytest tests/ -q` pass.
  - [ ] Live: `scripts/verify.py --mode full` passes with identical equivalence smoke output.
  - [ ] Perf: `mypy --no-incremental src/compound_memory` completes within +25% of PR-1 baseline.

---

## PR-5: Automated Release Lever (`scripts/release.py`), `release.yml` Gate & `AGENTS.md` Sync

- [ ] **Depends on**: `PR-1`, `PR-2`, `PR-3`, `PR-4`
- [ ] **Files**:
  - `scripts/release.py` (new: `check` and `bump [--dry-run]`)
  - `tests/test_release_script.py` (new)
  - `.github/workflows/release.yml` (run `scripts/release.py check` pre-publish + create GitHub Release from `CHANGELOG.md`)
  - `AGENTS.md` (point agents directly to `scripts/verify.py`, `verify-compound-memory`, and `scripts/release.py`)
- [ ] **One change**:
  - Replace manual 10-file release editing with a single idempotent `scripts/release.py` lever (`check` + `bump --dry-run`/apply) and align `release.yml` + `AGENTS.md`.
- [ ] **Visible result**: Releasing `0.5.14+` becomes a single verified command plus PR + tag push, with pre-publish manifest consistency enforced in CI.
- [ ] **Verification**:
  - [ ] Unit: `pytest tests/test_release_script.py -q` and full `tests/ -q` pass.
  - [ ] Live: Run `scripts/release.py check --version 0.5.13` (pass) and `scripts/release.py bump --version 0.5.14 --dry-run` (lists exact 10 files with zero disk mutation).
  - [ ] Perf: `scripts/release.py check` completes in <5s (excluding full pytest).

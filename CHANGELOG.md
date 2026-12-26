# Changelog

## Unreleased

## 0.5.18 - 2026-12-26

- Adds two TLA+ formal verification suites and project-local verify skills (`verification/confidence-evidence/` + `verify-confidence-evidence`, `verification/batch-index-consistency/` + `verify-batch-index-consistency`), and fixes the bidirectional `VectorIndex.flush_pending` bug caught by the new model by collapsing `pending` entries to the final state per `mem.id` (last-write-wins) before calling `remove` / `_entry_up_to_date` (#149). Advances `sync_commit` across all 3 formal suites (#150).
- Hardens `WriteLocker._end_batch` with upfront `batch_ops` consumption and nested `try/finally` around `index.flush_pending()`, `vector_index.flush_pending()`, and `do_commit()`, and wires `check_confidence_evidence` and `check_batch_index` (`--no-tlc`) into `scripts/verify.py` (#151).
- Updates `integrations/{claude,workbuddy,zcode}/hooks/session-start.sh` to inject an optional compact read-only `compound-memory brief --ns _shared [--project <slug>] --budget-chars 1500 --format markdown` on SessionStart when the local binary and store exist, with `COMPOUND_MEMORY_BRIEF=0|false|off|no` opt-out, 3s timeout, empty-store suppression, and safe JSON escaping (#152).
- Surfaces sparse decision signals (`key`, `lesson_role`, `disputed: true` when a contradiction is pending) on `search` hits (and `disputed: true` on `get`) without altering ordinary hit shapes, resolves `avoid:`/`fixes:`/`contradicts:` id prefix links in `active_neighbors` (and sanitizes them across namespaces in `get`), adds `max_content_chars` truncation (MCP `memory_search` default `4000`, setting `truncated: true` and `content_chars`), and syncs `skills/compound-memory/SKILL.md` and `docs/agent-integration.md` (fixing stale Chinese-only `extract` wording) (#153).
- WorkBuddy/CodeBuddy and ZCode marketplace plugins bumped to 0.1.10 for compound-memory 0.5.18 alignment. Outside the PyPI sdist and wheel.
- Claude Code marketplace plugin bumped to 0.1.11 so marketplace clients refresh against compound-memory 0.5.18. The bundled skill stays the thin wrapper, and deep rules stay at the canonical skill URL. Outside the PyPI sdist and wheel.

## 0.5.17 - 2026-12-22

- Hardens optional vector and embedding degradation paths: `vector_engine.SQLITE_VEC_OK` now requires `sqlite3.Connection.enable_load_extension`, `SqliteVecEngine.open()` and `rebuild()` catch `AttributeError` without leaking connection handles so Python builds lacking loadable SQLite extensions cleanly degrade to `lexical / engine-unavailable`; `embedding.py` parses `COMPOUND_MEMORY_EMBEDDING_MODEL` and `COMPOUND_MEMORY_EMBEDDING_DIM` defensively with warning + default fallback; `storage/review.py::may_clear` backfills resolved private namespaces onto contradiction rows so denial errors name the real namespace; updates `verification/feedback-write-lock/check.py` for `storage/gate.py::open_for_write` and wires `--no-tlc` correspondence + runtime checks into `scripts/verify.py`; unifies DeepSeek Harness agent id to `agent-dsh` across docs and canonical `SKILL.md` and documents CLI `report` / `brief` (#146).
- Adds a scoped, reentrant, read-only `ScanSnapshot` context manager (`liveness.py`, `MemoryStore.scan_snapshot()`, `open_scan_snapshot`) shared across `dream`, `dream --propose`, `maintain`, and `stats`, reducing offline maintenance physical scans from 7–9 down to 2 (`ns_root` and `archive_root`, ~60–69% latency reduction on 1,000-memory stores) while invalidating on every write boundary (`_write_lock`, `batch`, `_save`, `_archive`, `_move_to_active`) and before `decay_sweep` in `maintain --with-decay` (#147).
- WorkBuddy/CodeBuddy and ZCode marketplace plugins bumped to 0.1.9 for compound-memory 0.5.17 alignment. Outside the PyPI sdist and wheel.
- Claude Code marketplace plugin bumped to 0.1.10 so marketplace clients refresh against compound-memory 0.5.17. The bundled skill stays the thin wrapper, and deep rules stay at the canonical skill URL. Outside the PyPI sdist and wheel.

## 0.5.16 - 2026-12-13

- Consolidates storage entry gating and locked by-id record loading into `src/compound_memory/storage/gate.py` (`gate_ns`, `load_for_read`, `open_for_write`, `open_pair_for_write`) with narrow `ReadByIdDeps` and `LockedWriteDeps` protocols in `storage/_deps.py`, migrating all 16 call sites across storage, report, skill export, and extraction, unifying write-side private-namespace rejection in `storage/writing.py`, removing a duplicate `_save` in `lifecycle.revive`, and recording an addendum in `docs/adr/0003-storage-package-boundaries.md` (#142).
- Adds `scan_distill` (`DistillScanDeps`, `DistillSignals`, `DistillScan`) in `src/compound_memory/storage/distill.py` so one `key_duplicate_population` scan yields both the distill report and structured signal groups (`merge_groups`, `key_groups`, `promotion_ids`, `possible_dup_edges`, `blocking_skill_keys`), routing `distill_plan`, `dream_proposals`, and `dream_apply` through the shared scan while deleting four report-dict reverse-parsing helpers and the redundant third population scan (#143).
- Adds read-only deterministic session-start briefing module `src/compound_memory/brief.py` (`build_brief`, `render_markdown`) and CLI-only `brief` subcommand (`--ns`, `--reader`, `--project`, `--budget-chars`, `--max-per-section`, `--format json|markdown`, `--now`, `--out`) partitioning project-scoped retrievable memories into `guardrails`, `decisions_and_skills`, and `recent_context` with budget truncation and pending review counts. Keeps exactly 5 MCP tools (#144).
- WorkBuddy/CodeBuddy and ZCode marketplace plugins bumped to 0.1.8 for compound-memory 0.5.16 alignment. Outside the PyPI sdist and wheel.
- Claude Code marketplace plugin bumped to 0.1.9 so marketplace clients refresh against compound-memory 0.5.16. The bundled skill stays the thin wrapper, and deep rules stay at the canonical skill URL. Outside the PyPI sdist and wheel.

## 0.5.15 - 2026-12-13

- Adds a built-in, zero-LLM deterministic bilingual retrieval benchmark (`docs/eval/benchmarks/retrieval-suite.yaml`, 42 sanitized memories and 28 queries across 6 categories), `scripts/eval_retrieval.py` (`--baseline`, `--sweep`, optional `--vector`), baseline snapshot (`docs/eval/results/retrieval-baseline.json`), and wires `eval_retrieval` into `scripts/verify.py` (#134).
- Adds a conservative single-channel lexical noise floor in `scoring.py` (`_is_lexical_noise`: for queries with `>= 4` tokens, drops lexical hits matching `<= 1` distinct query token with `similarity < 0.20`), cutting `negative_fp_rate` from `0.4000` to `0.0000` on the bilingual retrieval suite with zero recall or MRR regression (#135).
- Updates `integrations/{claude,workbuddy,zcode}/hooks/session-start.sh` to auto-detect and inject the normalized workspace `project` slug (`COMPOUND_MEMORY_PROJECT` env or `git rev-parse --show-toplevel` basename), syncs canonical `skills/compound-memory/SKILL.md` and plugin wrapper skills with recent CLI/search features, and adds cross-platform hook tests in `tests/test_host_hooks.py` (#136).
- Adds a write-time secret guard (`SECRET_RULES`, `detect_secret_kind`, `check_no_secrets` in `storage/validation.py`, invoked in `storage/writing.py`) blocking 7 high-confidence credential patterns before disk write and git commit without echoing raw secret values, while preserving normal technical notes and placeholder URIs (#137).
- Adds read-only cross-host knowledge report module `src/compound_memory/report.py` and CLI-only `report` subcommand (`--ns`, `--reader`, `--format json|markdown|html`, `--top`, `--out`), rendering overview, per-host contribution matrix, top memories, and negative/review hotspots with zero-JS escaped HTML and private namespace ownership checks. Keeps exactly 5 MCP tools (#138).
- WorkBuddy/CodeBuddy and ZCode marketplace plugins bumped to 0.1.7 for compound-memory 0.5.15 alignment. Outside the PyPI sdist and wheel.
- Claude Code marketplace plugin bumped to 0.1.8 so marketplace clients refresh against compound-memory 0.5.15. The bundled skill stays the thin wrapper, and deep rules stay at the canonical skill URL. Outside the PyPI sdist and wheel.

## 0.5.14 - 2026-12-12

- `search` and MCP `memory_search` add optional structured filters `types` (`episode` / `fact` / `insight` / `skill` / `decision`) and `lesson_role` (`lesson` / `avoid`), applied identically across lexical (BM25) and vector (KNN) candidate channels while preserving one-hop neighbors unfiltered. Lexical index cache schema bumps from v3 to v4 to store `lesson_role` (v3 caches auto-rebuild; missing keys fall back to `store.parse`). CLI `search` gains repeatable `--type` and `--lesson-role`. Keeps exactly 5 MCP tools (#130).
- `extract` adds `--since <YYYY-MM-DD|Nd>` incremental time-window filtering and newest-mtime-first session ordering (recording older files in `skipped` with `reason: "before-since"`). Adds explicit gated CLI command `extract-apply` (`--candidates`, `--source`, `--ns`, `--project`, `--dry-run`, `--include-dups`) symmetric with `dream-apply`, preserving fail-closed validation, attestation/ownership checks, duplicate gating, key-conflict review queue, and git audit history. No new MCP tool (#131).
- `extraction.py` replaces flat Chinese tuples with an ordered bilingual `PATTERN_RULES` table supporting `fact`, `insight`, `decision`, and `lesson_role="avoid"` semantics, and enables strict `mypy` on `compound_memory.extraction` (#128).
- Extracts minimal internal protocol mixins (`IdentityResolveDeps`, `IdentityGateDeps`, `ScanDeps`) in `storage/_deps.py` to deduplicate 8 storage verb `Deps` protocols while preserving ADR-0002 and ADR-0003 invariants (#129).
- Splits `cli.py` into a modular `src/compound_memory/cli/` package, expands strict `mypy` coverage to 100% of `src/compound_memory/` (`37/37` modules), adds canonical `scripts/verify.py` (`checks` / `fast` / `full` / `loop`), `scripts/equivalence_smoke.py`, `.cursor/skills/verify-compound-memory/`, and `scripts/release.py` (`check` / `bump` / `notes`), and hardens `ci.yml` and `release.yml` (#132).
- WorkBuddy/CodeBuddy and ZCode marketplace plugins bumped to 0.1.6 for compound-memory 0.5.14 alignment. Outside the PyPI sdist and wheel.
- Claude Code marketplace plugin bumped to 0.1.7 so marketplace clients refresh against compound-memory 0.5.14. The bundled skill stays the thin wrapper, and deep rules stay at the canonical skill URL. Outside the PyPI sdist and wheel.

## 0.5.13 - 2026-12-12

- `skill-export` replaces `if target == ...` branching with an `ExportTargetSpec` registry (`TARGET_REGISTRY` / `SUPPORTED_TARGETS`), adding `claude-project` (`<workspace>/.claude/skills/<key>/SKILL.md`) and `claude-user` (`~/.claude/skills/<key>/SKILL.md`) alongside `cursor-project`, `cursor-user`, and `dir`. Allowed host parent directories in `_refusal` are derived from `TARGET_REGISTRY`, keeping canonical `skills/compound-memory/SKILL.md` blocked while allowing `.claude/skills/compound-memory/SKILL.md`. Adds read-only `inspect_export_drift` and CLI `skill-export-status` classifying `<target_root>/*/SKILL.md` as `in_sync`, `outdated`, `stale_source`, or `foreign` without writing or deleting host files. Enables strict `mypy` for `compound_memory.skill_export`. No new MCP tool (#125).
- Extracts `run_doctor` and `run_maintain` orchestration from `cli.py` into `src/compound_memory/ops.py` with frozen `DoctorResult` and `MaintainResult` dataclasses while preserving CLI stdout JSON, stderr diagnostics, exit codes, and `MemoryStore` public signatures. Enables per-module strict `mypy` for `ops`, `model`, `scoring`, `storage.locking`, and `storage.files` (#126).
- Scopes the `onnxruntime==1.19.2` pin in the `vec` extra to macOS x64 and relaxes other platforms to `>=1.19.2` so Linux, Windows, and Apple Silicon resolve current wheels without dependency conflicts (#124).
- Bumps `onnxruntime` dev dependency to `1.31.1` (#122).
- WorkBuddy/CodeBuddy and ZCode marketplace plugins bumped to 0.1.5 for compound-memory 0.5.13 alignment. Outside the PyPI sdist and wheel.
- Claude Code marketplace plugin bumped to 0.1.6 so marketplace clients refresh against compound-memory 0.5.13. The bundled skill stays the thin wrapper, and deep rules stay at the canonical skill URL. Outside the PyPI sdist and wheel.

## 0.5.12 - 2026-10-29

- `distill-plan` and `dream` attach `target_type: skill` only on rows whose `suggested_action` is `promote` (an episode with `uses >= 5` inside the existing activity window). If an active skill in the same namespace already uses that episode's key, the row becomes `review` and omits `target_type`. `dream-apply` skips a `promotion_candidate` action with `type=skill` when that submitted key already names an active skill, and does not call `distill-apply`. `dream --propose` still writes merge packs only and does not fill in skill step text. `TYPE_SPEC.skill` weight is now `0.9` (same band as fact) and `key_conflicts` is true; `ttl_days` stays unset and `tau_days` stays 365. No new MCP tool and no `maintain --propose` (ADR-0013, `docs/adr/0013-maintain-extract-skill.md`) (#117).
- Docs: ADR-0013 records extracting an in-store `type=skill` during maintenance. The server only annotates an existing `promotion_candidate` (`PROMOTION_USES_THRESHOLD = 5`, inside the distill activity window). `content`, `key`, and `type=skill` stay on `dream-apply` / `distill-apply`. `maintain` stays dream (no `--propose`) → optional decay → health-snapshot (`docs/adr/0013-maintain-extract-skill.md`) (#116 / #117).
- Docs: host guides now say to give `skill` a stable `key`, along with fact / insight / decision (`docs/agent-integration.md`, `docs/agent-integration.en.md`, `skills/compound-memory/SKILL.md`). The spec conflict section now says `check_key` runs for any write that carries a key; skill is already on the `key_conflicts` channel (ADR-0013). Docs only (#118).
- `skill-export-apply` writes host `SKILL.md` with LF newlines. The shared text writer follows the platform newline mode, so on Windows `\n` was stored as `\r\n`. The file bytes then disagreed with the rendered sha256, and the next apply did not see the provenance line (`---` no longer ended in LF), so it skipped the file as foreign instead of leaving it unchanged (#120).
- CLI `skill-export` lists in-store `type=skill` memories that can be written out as a host `SKILL.md` (read-only JSON object: `ns`, `candidates`, `skipped`). A fresh skill with `uses=0` and `confidence=0.5` is eligible. Defaults are `--min-uses 0` and `--min-confidence 0.5` on this command only; they do not follow `distill-plan` or `PROMOTION_USES_THRESHOLD`. Omit `--project` and only unscoped skills are listed; pass `--project` and only that slug is listed (no global union, no `COMPOUND_MEMORY_PROJECT` fallback). Private namespaces still require `--reader`. CLI `skill-export-apply` writes a host file only for ids or keys named in `--items`, using the stored `content` and the caller-supplied `description` (single line, at most 1024 characters; Cursor's skill docs publish no tighter cap, and the Agent Skills spec also caps description at 1024). Targets are `cursor-project` (existing absolute `--workspace` → `<workspace>/.cursor/skills/<key>/SKILL.md`), `cursor-user` (`~/.cursor/skills`, not `skills-cursor`), or `dir` (absolute `--out`). `--dry-run` classifies without creating directories. Files without this export's provenance line are left in place unless `--replace`. Paths inside the memory root, under an `integrations` component, or the canonical `skills/compound-memory/SKILL.md` (unless the component before `skills` is `.cursor`) are refused before any write. Not wired into `maintain`, `dream`, or the timer scripts. No new MCP tool (ADR-0014, `docs/adr/0014-export-host-skill.md`) (#120).
- Docs: ADR-0014 scopes phase 2 export of an in-store `type=skill` memory to a host `SKILL.md`. v1 targets are Cursor project `.cursor/skills/<key>/SKILL.md`, Cursor user `~/.cursor/skills/<key>/SKILL.md` (not `skills-cursor`), or an explicit directory. The body is the existing `content` under a fixed frontmatter; the caller supplies `description`. New CLI verbs `skill-export` (read-only) and `skill-export-apply` (explicit, `--dry-run`, never from `maintain` or timers). Does not extend dream-apply, does not write `skills/compound-memory/SKILL.md` or marketplace plugin skills, and does not add an MCP tool (`docs/adr/0014-export-host-skill.md`) (#119).
- TLA+ model of `find`, the uses increment, and `_save` inside `WriteLocker.write_lock`, with a checker bound to the working tree and a project skill to re-run the proof. The find-outside configuration must keep failing. No runtime behavior change (#115).
- WorkBuddy/CodeBuddy and ZCode marketplace plugins bumped to 0.1.4 for compound-memory 0.5.12 alignment. Outside the PyPI sdist and wheel.
- Claude Code marketplace plugin bumped to 0.1.5 so marketplace clients refresh against compound-memory 0.5.12. The bundled skill stays the thin wrapper, and deep rules stay at the canonical skill URL. Outside the PyPI sdist and wheel.

## 0.5.11 - 2026-10-25

- New memory ids are `YYYYMMDD_` plus the full uuid4 hex (32 characters). Allocation runs under the write lock and retries when that id already names a file in the active or archive tree, so a collision never overwrites and cannot alias `find` or the vector index. Existing `YYYYMMDD_` + 6 hex files still read (#109 / #113).
- Writes reject a `confidence` that is a bool, a non-finite float, or outside `[0, 1]` with `ValueError` before creating a file. `0.0`, `1.0`, and ordinary floats still store. CLI `distill-apply` and internal writes share this check. A leading minus is not a new flag: `--confidence -inf` is parsed as a number (same as `--confidence=-inf`) and then rejected. MCP `memory_write` does not gain a confidence parameter (#110 / #113).
- The same-host success-cap decision is ADR-0012 (`docs/adr/0012-same-host-success-cap.md`). ADR-0011 is only the dream `--propose` pack. Spec, README, and the feedback contract text now name `host_bumps` and the 0.3 same-host cap (#111 / #113).
- Same `MemoryStore` write lock no longer treats another thread's reentry depth as its own. A process-local mutex is taken first, and lock/batch depth is thread-local, so concurrent feedback on one store cannot drop `uses` (#107 / #108).
- Extraction drops password/account phrases from fact candidates and redacts password/token/key-shaped text before writing `extract/last-candidates.json`. Sentence splits use each punctuation mark, so one turn can yield multiple candidates (#107 / #108). Search and read paths are unchanged.
- WorkBuddy/CodeBuddy and ZCode marketplace plugins bumped to 0.1.3 for compound-memory 0.5.11 alignment. Outside the PyPI sdist and wheel.
- Claude Code marketplace plugin bumped to 0.1.4 so marketplace clients refresh against compound-memory 0.5.11. The bundled skill stays the thin wrapper, and deep rules stay at the canonical skill URL. Outside the PyPI sdist and wheel.

## 0.5.10 - 2026-10-22

- CLI `maintain` is one daily pass: read-only `dream` (writes `<root>/distill/last-plan.json`, no `--propose`), then optional `decay`, then `health-snapshot`. Decay stays off unless `--with-decay` or `RUN_DECAY=1` (`DECAY=1` alias). A failing step exits non-zero and names that step. `scripts/daily-maintain.sh` is a thin optional wrapper that only resolves uv/PATH and execs this command. `scripts/distill-prepare.sh` stays dream-only. `--propose`, `dream-apply`, and `distill-apply` stay out of maintain and out of timers (ADR-0001 / #72 / #97). No new MCP tool (#102).

## 0.5.9 - 2026-10-18

- CLI `dream --propose` writes `<root>/distill/dream-proposals.json` in the existing `dream-apply` JSON-list shape (`content`, `type`, `source_ids`, `key`). Plain `dream` stays read-only with the same stdout and no proposals file. The gate is ADR-0011: same type and key, at least 3 memories, pairwise content token coverage at least 0.5, evidence total at least 3, and no pending contradiction. When nothing qualifies, the report still prints and the file is `[]`. Schedulers keep calling `dream` without `--propose`. No new MCP tool (#98 / #97).
- Same-host success confidence bumps are capped at +0.3 for a given host via the evidence `host_bumps` quota (ADR-0012 same-host success cap; the file was briefly numbered 0011 alongside dream `--propose`). The ADR is recorded and the Confidence glossary entry is synced (#99).
- CLI `health-snapshot` appends today's `stats` payload to `<root>/health/health.jsonl`. CLI `health-trend` summarizes the window (last row per day, plus a first-vs-last delta). Both are CLI-only. No new MCP tool (#100).
- Docs: `docs/eval/` is a checklist for reproducible A/B notes. "Can run" is `doctor` exit 0, one call to each of the five MCP tools, and host install smoke pointers (Claude, WorkBuddy, DeepSeek Harness). "Is effective" is a fixed 8-prompt set plus a result template. `uses`, `cross_validated`, and `recent_feedback_7d` are documented as health, not proof; `failure` and `contradiction` have to be recorded. `scripts/eval_stats_snapshot.py` saves CLI `stats` JSON. No new MCP tool, no in-process LLM, and no claim that effectiveness is already measured.
- `scripts/validate_plugins.py` (CI, ubuntu × 3.13): mechanical checks for the marketplace/plugin files that no test covered — catalog ↔ manifest name/version agreement (the #92 drift), source directories, component paths inside the plugin root, hook command placeholder plus referenced script existence and executable bit, and no repo-root `.mcp.json`.
- Host plugin integration guide `docs/agents/host-plugin-integration.md`: which catalog file each host's loader reads (ZCode checks `.claude-plugin/marketplace.json` before a root-level one) and the sync checklist for adding a host plugin.
- ZCode marketplace plugin under `integrations/zcode` (`COMPOUND_MEMORY_AGENT_ID=agent-zcode`). ZCode reads the repository-root `.claude-plugin/marketplace.json` as its marketplace catalog, so the `compound-memory-zcode` entry is added there. Not shipped in the PyPI sdist or wheel.
- WorkBuddy / CodeBuddy marketplace plugin under `integrations/workbuddy` (`COMPOUND_MEMORY_AGENT_ID=agent-workbuddy`). Not shipped in the PyPI sdist or wheel.
- Claude Code marketplace plugin under `integrations/claude` (not shipped in the PyPI sdist or wheel).
- Claude Code plugin SessionStart hook (`startup`) injects a short hard-rule reminder. Still outside the PyPI sdist and wheel.
- Host plugin package versions bumped (Claude 0.1.2, WorkBuddy 0.1.1, ZCode 0.1.1). They remain outside the PyPI sdist and wheel.

## 0.5.8 - 2026-10-16

- CLI `stats` and `doctor` exit 1 when `COMPOUND_MEMORY_AGENT_ID` is unset or blank (the diagnosis is still printed). `doctor` reports attestation, retrieval mode, write lock, and git. MCP tools are unchanged and do not fail a session for a missing agent id (#84).
- Docs: the English host guide lists `doctor`'s full exit-1 surface (unset or blank agent id, missing or non-directory root, write lock that cannot be acquired, git missing / not a repository / `status` failed). Lexical-only retrieval and a dirty worktree are reported and do not fail. A doctor `write_lock` failure is the probe; lock-file creation failure on the write path still warns and may write unlocked (#88).
- mypy checks `storage.validation`, `storage.paths`, and `server` with per-module strict flags. The rest of the package stays non-strict (#83).
- English slim host guide: `docs/agent-integration.en.md` (uvx install, required `COMPOUND_MEMORY_AGENT_ID`, the five MCP tools, search → feedback → write). `docs/agent-integration.md` remains the full Chinese guide (#83).

## 0.5.7 - 2026-10-15

- Lesson and avoid semantics: `lesson_role` (`lesson` or `avoid`) on an existing type, and link prefixes `avoid:`, `fixes:`, and `contradicts:`. `distill-plan` and `dream` report `negative_salience` and `contradiction_pairs`. `dream-apply` is not widened, and there is no new MCP tool or in-process LLM (#78 / #79).

## 0.5.6 - 2026-10-15

- `distill-plan` and `dream` annotate `suggested_action` as `merge`, `promote`, or `review`. Same-key groups are auto-listed as merge clusters (`source_ids`); cross-key weak duplicates stay `review` and `dream-apply` does not admit them. No new MCP tool, no in-process LLM, and timers still call only `dream` (#75 / #76).

## 0.5.5 - 2026-10-13

- CLI `dream-apply` applies caller-supplied products (`content`, `type`, `source_ids`) through existing `distill_apply` when the signal is `merge_with`, `key_duplicates`, or an explicitly opted-in `promotion_candidate`. `possible_dup_of` stays report-only. `dream` stays read-only, and timers still call only `dream` (#72).

## 0.5.4 - 2026-10-12

- CLI `dream` prints a read-only offline consolidation report (`distill_plan`, decay signals, and stats). It does not auto-write, call an LLM, or add an MCP tool (#70 / #69).

## 0.5.3 - 2026-10-12

- Retrieval visibility is unified behind `is_retrievable`, so search and the CLI apply the same archived, expiry, namespace, and project filter (#67).

## 0.5.2 - 2026-10-11

- Docs: spec write-lock text matches POSIX `flock` vs Windows `msvcrt` (`WriteLockError` on timeout; unlocked fallback only when the lock file cannot be created). Conflict handling points at `review-resolve` instead of hand-moving files. Feedback docs state that every outcome advances `uses` / `last_used`. `stats.cross_validated` is memories with at least two `validated_by` agents.
- Host docs recommend `uvx --from compound-memory compound-memory-server` for MCP clients. `uv run --directory <repo>` is only the local-checkout path.

## 0.5.1 - 2026-10-11

- Host docs treat `COMPOUND_MEMORY_AGENT_ID` as required. `stats.attestation` and the MCP server startup log say when it is unset, because self-reported identity can be forged (#57).
- Windows CI matches Linux (Python 3.11, 3.12, and 3.13) and runs the wheel smoke test. A write-lock timeout or lock-syscall failure refuses the write instead of continuing unlocked. Creating the lock file can still fall open with a warning (#58).
- Docs: architecture tree includes `decision` and `index/vectors.db`; the compounding table matches feedback outcomes; Cursor has a setup snippet; Claude Code status is ✅ in both places; LongMemEval ingest describes `store.batch()` (#59).
- `stats.retrieval` and MCP `memory_search` report `vector` or `lexical` (with a reason). `memory_write` rejects content over 262144 characters and does not create a file (#60).
- `COMPOUND_MEMORY_ROOT` expands a leading `~` or `$HOME` (#61).

## 0.5.0

- First release with Windows support: file locking uses `msvcrt` on Windows and `flock` on POSIX; atomic writes skip `fchmod` where it does not exist. Classifiers declare Windows. CI gained `windows-latest` (Python 3.13 in that release; the 3.11/3.12 Windows jobs are unreleased follow-up) (#55).
- `__version__` follows the packaged release (it had been stuck at 0.2.0). CLI `--version` matches the tag.
- MCP Registry `server.json` version tracks the PyPI release.

History before published GitHub Releases lives in this changelog and in git tags. Release notes from `v0.5.7` onward are on the [GitHub Releases](https://github.com/chinwe/compound-memory/releases) page.

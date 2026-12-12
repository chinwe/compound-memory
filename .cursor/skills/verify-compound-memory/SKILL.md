---
name: verify-compound-memory
description: >
  Live end-to-end verification playbook for compound-memory across its 28-verb
  CLI and 5-tool MCP server (memory_write, memory_search, memory_get,
  memory_link, memory_feedback). Run after changing storage, indexing,
  extraction, review, dream, skill export, CLI, or MCP behavior, and before
  cutting a PR or release.
---

# Verify compound-memory

Cold-start verification runbook for `compound-memory`. Every check drives the real CLI and the real 5-tool MCP server against an isolated temporary store so `~/.agents/memory` is never touched.

## Launch

Always create a fresh temporary store and set an explicit process identity before running any command. Unset `COMPOUND_MEMORY_PROJECT` so ambient shell state does not leak into project-scoping checks.

```bash
export STORE="$(mktemp -d /tmp/cm-verify-XXXXXX)"
export COMPOUND_MEMORY_AGENT_ID="verify-agent"
unset COMPOUND_MEMORY_PROJECT

uv run compound-memory --root "$STORE" init
```

Expected output from `init`: exit 0 with JSON containing `"ok": true` and `"root": "$STORE"`.

### In-memory MCP client (5-tool surface)

Drive the real MCP server in-process against `$STORE` using `mcp.Client(cm_server.mcp)` and `cm_server.configure(...)`. Restore `cm_server._store` in a `finally` block.

```bash
uv run python - <<'PY'
import json, os
from pathlib import Path
import anyio, mcp
from compound_memory import server as cm_server

store_root = Path(os.environ["STORE"]) / "mcp-store"

async def run():
    prev = cm_server._store
    try:
        cm_server.configure(store_root, git=True, agent_id="verify-agent")
        async with mcp.Client(cm_server.mcp) as client:
            tools = sorted(t.name for t in (await client.list_tools()).tools)
            print(json.dumps({"tools": tools}))
    finally:
        cm_server._store = prev

anyio.run(run)
PY
```

Expected tool list: `["memory_feedback", "memory_get", "memory_link", "memory_search", "memory_write"]`.

### Parallel isolation

Multiple verification runs are safe side-by-side when each run allocates its own `--root` via `mktemp -d` and does not write to `~/.agents/memory` or shared repo paths. Never reuse a `$STORE` across concurrent runs.

## Doctor

Run the read-only readiness checks immediately after `init`:

```bash
uv run compound-memory --root "$STORE" doctor
uv run compound-memory --root "$STORE" stats
```

Readiness criteria:
- `doctor` exits 0 and emits JSON with `"ok": true` (confirms `COMPOUND_MEMORY_AGENT_ID` is set, `$STORE` exists, write lock acquires cleanly, and git repo is usable).
- `stats` exits 0 and emits JSON with `"attestation": {"attested": true, ...}`.
- Both commands are read-only and must not increase the git commit count in `$STORE`.

## Drive

### Canonical repo gates

Use the single canonical gate shared by local agent loops and CI:

```bash
# Static checks + plugin validation + real CLI/MCP equivalence smoke
uv run python scripts/verify.py --mode checks --json

# Inner TDD gate (checks + tests/contracts/)
uv run python scripts/verify.py --mode fast --json

# Full PR gate (full pytest suite + all checks)
uv run python scripts/verify.py --mode full --json

# Bounded loop with JSON verdict (VERIFIED | NOT_VERIFIED | INCONCLUSIVE)
uv run python scripts/verify.py --mode loop --target fast --max-iters 3 --trail verification/runs/verify-trail.tsv

# Direct CLI + 5-tool MCP equivalence smoke on an isolated temp store
uv run python scripts/equivalence_smoke.py
```

### Direct CLI and MCP commands

Drive individual user journeys directly against `$STORE`:

```bash
# Write, link, search, feedback, explain, stats
uv run compound-memory --root "$STORE" write "Gateway uses Envoy in ap-southeast-1" fact verify-agent --key gateway-proxy
uv run compound-memory --root "$STORE" search "Envoy" --type fact
uv run compound-memory --root "$STORE" feedback <mem-id> verify-agent --outcome success
uv run compound-memory --root "$STORE" explain <mem-id>
uv run compound-memory --root "$STORE" stats
```

For full step-by-step commands and assertions per user journey, follow the mapped files under `features/`.

## Evidence

Capture concrete, machine-checkable proof for every verification run:

- **Command exit codes and JSON stdout**: Record the exit code and key JSON fields (memory IDs, `ok`, `attestation.attested`, `conflict`, `applied`/`skipped`, `status`) from every step.
- **Git audit count in `$STORE`**: Check `git -C "$STORE" rev-list --count HEAD` before and after read-only or `--dry-run` commands to confirm zero disk/commit mutation, and after mutating commands to confirm the expected commit landed.
- **TSV run trail**: Pass `--trail verification/runs/<run>.tsv` to `scripts/verify.py` to append `timestamp`, `mode`, `verdict`, `elapsed_s`, `git_sha`, and `failed_steps`.

Proof standards:
- Drive the real user path (CLI subprocess or `mcp.Client(cm_server.mcp)`), not mocked internals.
- Assert both the action output and the resulting on-disk or queryable state.
- For every `--dry-run` verb (`extract-apply --dry-run`, `dream-apply --dry-run`, `skill-export-apply --dry-run`), verify `git -C "$STORE" rev-list --count HEAD` and target directory contents remain unchanged.

## Cleanup

Remove only the temporary store directories created by the run:

```bash
rm -rf "$STORE"
test ! -e "$STORE"
```

Evidence files written under `verification/runs/` survive cleanup. Before committing to git, remove any untracked temporary evidence files or keep only intentionally tracked audit trails so `git status` is clean.

## Feature Map

- [Feature Index](features/README.md)
- [Memory Loop](features/memory-loop.md): `write` -> `link` -> `search` -> `feedback` -> `explain` -> `stats` across CLI and MCP
- [Search and Filters](features/search-and-filters.md): `--type`, `--lesson-role`, fail-closed `--project` isolation, unfiltered one-hop neighbors, and v4 lexical cache rebuild
- [Extract and Apply](features/extract-and-apply.md): `extract --since 7d` with `before-since` attribution -> `extract-apply --dry-run` -> `extract-apply` -> duplicate re-run skip
- [Conflict and Dream](features/conflict-and-dream.md): same-key conflict -> `review-queue` -> `review-resolve` plus `dream --propose` -> `dream-apply --dry-run`
- [Skill Export and Ops](features/skill-export-and-ops.md): `skill-export` -> `skill-export-apply --target dir` -> `skill-export-status` drift detection plus `doctor` and `maintain`

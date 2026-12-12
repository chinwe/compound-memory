# Feature: Conflict and Dream

Verifies same-key conflict detection, `review-queue` inspection, `review-resolve` archival, offline `dream --propose` proposal generation, and zero-mutation `dream-apply --dry-run`.

## Preconditions

`$STORE` is initialized via `Launch` and passes `Doctor` (`COMPOUND_MEMORY_AGENT_ID=verify-agent`, `COMPOUND_MEMORY_PROJECT` unset).

## Steps

### 1. Trigger a same-key conflict and inspect `review-queue`

```bash
FACT_A="$(uv run compound-memory --root "$STORE" write \
  "Primary database runs PostgreSQL 15 in ap-southeast-1" fact verify-agent --key primary-db \
  | uv run python -c 'import json,sys; print(json.load(sys.stdin)["id"])')"

uv run compound-memory --root "$STORE" write \
  "Primary database runs PostgreSQL 16 in ap-southeast-1" fact verify-agent --key primary-db

uv run compound-memory --root "$STORE" review-queue
```

Expected:
- Second `write` returns `"conflict": true`.
- `review-queue` returns a non-empty JSON list referencing key `primary-db` and both memory IDs.

### 2. Resolve the conflict via `review-resolve`

```bash
uv run compound-memory --root "$STORE" review-resolve "$FACT_A"
uv run compound-memory --root "$STORE" review-queue
```

Expected:
- `review-resolve` exits 0, archives `$FACT_A`, and keeps the newer version active.
- Subsequent `review-queue` returns `[]`.

### 3. Run offline `dream --propose`

```bash
uv run compound-memory --root "$STORE" write \
  "Run smoke tests before cutting a release tag" insight verify-agent
uv run compound-memory --root "$STORE" write \
  "Run smoke tests before cutting a release tag in CI" insight verify-agent

uv run compound-memory --root "$STORE" dream --propose
test -f "$STORE/distill/dream-proposals.json"
```

Expected:
- `dream --propose` exits 0, prints JSON with `"distill"`, `"decay_signals"`, `"stats_before"`, and `"stats_after"` (`stats_before == stats_after`), and writes `$STORE/distill/dream-proposals.json` (a JSON list; empty list if no cluster crosses the gate).

### 4. Run `dream-apply --dry-run` and verify zero mutation

```bash
COMMITS_BEFORE="$(git -C "$STORE" rev-list --count HEAD)"
uv run compound-memory --root "$STORE" dream-apply \
  --proposals "$STORE/distill/dream-proposals.json" \
  --source verify-agent \
  --dry-run
COMMITS_AFTER="$(git -C "$STORE" rev-list --count HEAD)"
test "$COMMITS_BEFORE" = "$COMMITS_AFTER"
```

Expected:
- `dream-apply --dry-run` exits 0 and reports planned/skipped items without writing any memory files.
- Git commit count in `$STORE` is unchanged.

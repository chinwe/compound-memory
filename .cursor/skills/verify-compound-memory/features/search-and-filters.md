# Feature: Search and Filters

Verifies structured search filtering (`--type`, `--lesson-role`), fail-closed `--project` isolation, unfiltered one-hop neighbor attachment, and v4 lexical cache rebuild (`index/tokens.json`).

## Preconditions

`$STORE` is initialized via `Launch` and passes `Doctor` (`COMPOUND_MEMORY_AGENT_ID=verify-agent`, `COMPOUND_MEMORY_PROJECT` unset).

## Steps

### 1. Seed global and project-scoped memories

```bash
GLOBAL_FACT="$(uv run compound-memory --root "$STORE" write \
  "Shared cache key format uses colon separators" fact verify-agent \
  | uv run python -c 'import json,sys; print(json.load(sys.stdin)["id"])')"

AVOID_DECISION="$(uv run compound-memory --root "$STORE" write \
  "Avoid writing unversioned cache key payloads" decision verify-agent --lesson-role avoid \
  | uv run python -c 'import json,sys; print(json.load(sys.stdin)["id"])')"

LESSON_INSIGHT="$(uv run compound-memory --root "$STORE" write \
  "Cache key migrations need a fallback reader" insight verify-agent --lesson-role lesson \
  | uv run python -c 'import json,sys; print(json.load(sys.stdin)["id"])')"

PROJ_FACT="$(uv run compound-memory --root "$STORE" write \
  "Payments service cache key TTL is 300s" fact verify-agent --project payments-api \
  | uv run python -c 'import json,sys; print(json.load(sys.stdin)["id"])')"

uv run compound-memory --root "$STORE" link "$AVOID_DECISION" "$GLOBAL_FACT"
```

### 2. Verify `--type` and `--lesson-role` filters plus unfiltered one-hop neighbors

```bash
uv run compound-memory --root "$STORE" search "cache key" --type decision --lesson-role avoid
uv run compound-memory --root "$STORE" search "cache key" --lesson-role lesson
```

Expected:
- First search returns only `$AVOID_DECISION`. Its `"neighbors"` list still includes `$GLOBAL_FACT` (`type=fact`, no `lesson_role`), confirming one-hop neighbors are not filtered out by hit filters.
- Second search returns only `$LESSON_INSIGHT` (excludes unlabeled memories and `avoid` memories).

### 3. Verify fail-closed `--project` isolation

```bash
uv run compound-memory --root "$STORE" search "cache key"
uv run compound-memory --root "$STORE" search "cache key" --project payments-api
uv run compound-memory --root "$STORE" search "cache key" --project other-service
```

Expected:
- Omitting `--project` returns global memories only (`$PROJ_FACT` is absent).
- Passing `--project payments-api` returns global memories plus `$PROJ_FACT`.
- Passing `--project other-service` hides `$PROJ_FACT`.

### 4. Verify v4 lexical cache schema and rebuild

```bash
uv run python - <<'PY'
import json, os
from pathlib import Path
cache_path = Path(os.environ["STORE"]) / "index" / "tokens.json"
data = json.loads(cache_path.read_text(encoding="utf-8"))
assert data["v"] == 4, f"expected cache v4, got {data.get('v')}"
# Simulate stale v3 cache file
data["v"] = 3
cache_path.write_text(json.dumps(data), encoding="utf-8")
PY

uv run compound-memory --root "$STORE" rebuild-index
uv run python - <<'PY'
import json, os
from pathlib import Path
cache_path = Path(os.environ["STORE"]) / "index" / "tokens.json"
data = json.loads(cache_path.read_text(encoding="utf-8"))
assert data["v"] == 4, f"expected rebuilt cache v4, got {data.get('v')}"
assert len(data["docs"]) >= 4
print(json.dumps({"cache_v": data["v"], "docs": len(data["docs"])}))
PY

uv run compound-memory --root "$STORE" search "cache key" --type decision --lesson-role avoid
```

Expected:
- `rebuild-index` exits 0, upgrades `index/tokens.json` back to `"v": 4`, and indexes all 4 memories.
- Filtered search returns `$AVOID_DECISION` after rebuild.

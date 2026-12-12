# Feature: Skill Export and Ops

Verifies the host skill export lifecycle (`skill-export` -> `skill-export-apply --target dir` -> `skill-export-status` drift detection) and operator maintenance verbs (`doctor`, `maintain`).

## Preconditions

`$STORE` is initialized via `Launch` and passes `Doctor` (`COMPOUND_MEMORY_AGENT_ID=verify-agent`, `COMPOUND_MEMORY_PROJECT` unset).

## Steps

### 1. Write an exportable skill and list candidates via `skill-export`

```bash
uv run compound-memory --root "$STORE" write \
  "Run pre-deploy Envoy proxy health verification before shifting traffic" \
  skill verify-agent --key envoy-rollout-check

uv run compound-memory --root "$STORE" skill-export
```

Expected:
- `skill-export` exits 0 with JSON object `{"ns": "_shared", "candidates": [...], "skipped": [...]}`.
- `candidates` contains an entry with `"key": "envoy-rollout-check"`.

### 2. Dry-run and apply `skill-export-apply --target dir`

```bash
EXPORT_DIR="$STORE/exported-skills"
mkdir -p "$EXPORT_DIR"
ITEMS_FILE="$STORE/export-items.json"
cat > "$ITEMS_FILE" <<'JSON'
[
  {
    "key": "envoy-rollout-check",
    "description": "Verify Envoy proxy health before shifting production traffic."
  }
]
JSON

uv run compound-memory --root "$STORE" skill-export-apply \
  --items "$ITEMS_FILE" \
  --target dir \
  --out "$EXPORT_DIR" \
  --dry-run
test ! -e "$EXPORT_DIR/envoy-rollout-check/SKILL.md"

uv run compound-memory --root "$STORE" skill-export-apply \
  --items "$ITEMS_FILE" \
  --target dir \
  --out "$EXPORT_DIR"
test -f "$EXPORT_DIR/envoy-rollout-check/SKILL.md"
```

Expected:
- `--dry-run` exits 0, classifies the item as `create` with a `sha256`, and writes nothing to `$EXPORT_DIR`.
- Apply exits 0 and writes `$EXPORT_DIR/envoy-rollout-check/SKILL.md` with frontmatter and provenance comment.

### 3. Verify `skill-export-status` in-sync and drift detection

```bash
uv run compound-memory --root "$STORE" skill-export-status \
  --target dir --out "$EXPORT_DIR"

printf '\nManual local edit\n' >> "$EXPORT_DIR/envoy-rollout-check/SKILL.md"

uv run compound-memory --root "$STORE" skill-export-status \
  --target dir --out "$EXPORT_DIR"
```

Expected:
- First `skill-export-status` exits 0 and classifies `envoy-rollout-check` as `"in_sync"`.
- After mutating the exported file, second `skill-export-status` classifies it as `"outdated"`.

### 4. Verify `doctor` and `maintain`

```bash
uv run compound-memory --root "$STORE" doctor
uv run compound-memory --root "$STORE" maintain
test -f "$STORE/distill/last-plan.json"
test -f "$STORE/health/health.jsonl"
```

Expected:
- `doctor` exits 0 with `"ok": true`.
- `maintain` exits 0 (default order: read-only `dream` -> `health-snapshot`, decay off), writing `$STORE/distill/last-plan.json` and appending a snapshot row to `$STORE/health/health.jsonl`.

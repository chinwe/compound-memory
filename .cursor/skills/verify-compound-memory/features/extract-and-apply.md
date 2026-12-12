# Feature: Extract and Apply

Verifies incremental session transcript scanning (`extract --since 7d` with `before-since` skip attribution), zero-mutation `extract-apply --dry-run`, gated `extract-apply`, and duplicate re-run skipping (`already-in-store`).

## Preconditions

`$STORE` is initialized via `Launch` and passes `Doctor` (`COMPOUND_MEMORY_AGENT_ID=verify-agent`, `COMPOUND_MEMORY_PROJECT` unset).

## Steps

### 1. Create old (30d) and recent (0d) fixture transcripts

```bash
uv run python - <<'PY'
import datetime as dt, json, os
from pathlib import Path

sessions_dir = Path(os.environ["STORE"]) / "fixture-sessions" / "proj-verify"
sessions_dir.mkdir(parents=True, exist_ok=True)

def line(text: str) -> str:
    return json.dumps({
        "type": "message",
        "role": "user",
        "content": [{"type": "input_text", "text": text}],
    }, ensure_ascii=False)

old_file = sessions_dir / "old-session.jsonl"
recent_file = sessions_dir / "recent-session.jsonl"
old_file.write_text(line("<user_query>We decided to use legacy monolith queue</user_query>"), encoding="utf-8")
recent_file.write_text(line("<user_query>We decided to use sqlite-vec for local search</user_query>"), encoding="utf-8")

old_ts = (dt.datetime.now() - dt.timedelta(days=30)).timestamp()
os.utime(old_file, (old_ts, old_ts))
PY
```

### 2. Run incremental `extract --since 7d`

```bash
uv run compound-memory --root "$STORE" extract "$STORE/fixture-sessions" --since 7d
```

Expected:
- Exit 0 with `"sessions": 1` and `"candidates" >= 1`.
- `"skipped"` contains `proj-verify/old-session.jsonl` with `"reason": "before-since"`.
- Manifest file `<STORE>/extract/last-candidates.json` exists.

### 3. Run `extract-apply --dry-run` and confirm zero mutation

```bash
COMMITS_BEFORE="$(git -C "$STORE" rev-list --count HEAD)"
uv run compound-memory --root "$STORE" extract-apply \
  --candidates "$STORE/extract/last-candidates.json" \
  --source verify-agent \
  --dry-run
COMMITS_AFTER_DRY="$(git -C "$STORE" rev-list --count HEAD)"
test "$COMMITS_BEFORE" = "$COMMITS_AFTER_DRY"
```

Expected:
- Exit 0 with `"dry_run": true`, `"planned"` non-empty, and `"applied": []`.
- Git commit count in `$STORE` is unchanged.

### 4. Run `extract-apply` and confirm commit + write

```bash
uv run compound-memory --root "$STORE" extract-apply \
  --candidates "$STORE/extract/last-candidates.json" \
  --source verify-agent
COMMITS_AFTER_APPLY="$(git -C "$STORE" rev-list --count HEAD)"
test "$COMMITS_AFTER_APPLY" -gt "$COMMITS_BEFORE"
```

Expected:
- Exit 0 with `"dry_run": false` and `"applied"` containing at least 1 written memory ID.
- Git commit count in `$STORE` increased.

### 5. Re-run `extract-apply` and confirm duplicate skip

```bash
COMMITS_BEFORE_RERUN="$(git -C "$STORE" rev-list --count HEAD)"
uv run compound-memory --root "$STORE" extract-apply \
  --candidates "$STORE/extract/last-candidates.json" \
  --source verify-agent
COMMITS_AFTER_RERUN="$(git -C "$STORE" rev-list --count HEAD)"
test "$COMMITS_BEFORE_RERUN" = "$COMMITS_AFTER_RERUN"
```

Expected:
- Exit 0 with `"applied": []` and `"skipped"` containing `"reason": "already-in-store"`.
- Git commit count in `$STORE` is unchanged.

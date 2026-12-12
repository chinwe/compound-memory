# Feature: Memory Loop (CLI + MCP)

Verifies the core compounding loop end-to-end on both the CLI and the 5-tool MCP server: `write` -> `link` -> `search` -> `feedback` -> `explain` -> `stats`.

## Preconditions

`$STORE` is initialized via `Launch` and passes `Doctor` (`COMPOUND_MEMORY_AGENT_ID=verify-agent`, `COMPOUND_MEMORY_PROJECT` unset).

## CLI Steps

```bash
FACT_ID="$(uv run compound-memory --root "$STORE" write \
  "Gateway uses Envoy proxy in ap-southeast-1" fact verify-agent --key gateway-proxy \
  | uv run python -c 'import json,sys; d=json.load(sys.stdin); assert d["id"] and d["key"]=="gateway-proxy"; print(d["id"])')"

DECISION_ID="$(uv run compound-memory --root "$STORE" write \
  "Avoid bypassing Envoy proxy health checks during rollout" decision verify-agent --lesson-role avoid \
  | uv run python -c 'import json,sys; d=json.load(sys.stdin); assert d["id"] and d["lesson_role"]=="avoid"; print(d["id"])')"

uv run compound-memory --root "$STORE" link "$DECISION_ID" "$FACT_ID"
uv run compound-memory --root "$STORE" search "Envoy proxy" --type decision --lesson-role avoid
uv run compound-memory --root "$STORE" feedback "$DECISION_ID" verify-agent --outcome success
uv run compound-memory --root "$STORE" explain "$DECISION_ID"
uv run compound-memory --root "$STORE" stats
git -C "$STORE" rev-list --count HEAD
```

### Expected CLI State

- `write` returns valid IDs, preserves `--key` and `--lesson-role`, and commits each write to `$STORE`.
- `link` returns `"found": true` with `$FACT_ID` in `"links"`.
- `search` returns 1 hit matching `$DECISION_ID` with `$FACT_ID` embedded in `"neighbors"`.
- `feedback` returns `"found": true` and `"uses": 1` (or higher).
- `explain` returns `"found": true` and `"evidence": {"success_count": 1, ...}` without adding a git commit.
- `stats` exits 0 with `"attestation": {"attested": true, ...}` and `"total" >= 2`.

## MCP Steps

```bash
uv run python - <<'PY'
import json, os
from pathlib import Path
import anyio, mcp
from compound_memory import server as cm_server

store_root = Path(os.environ["STORE"]) / "mcp-loop"

def payload(res):
    assert not getattr(res, "is_error", False), res.content[0].text
    return json.loads(res.content[0].text)

async def run():
    prev = cm_server._store
    try:
        cm_server.configure(store_root, git=True, agent_id="verify-agent")
        async with mcp.Client(cm_server.mcp) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            assert tools == {"memory_write", "memory_search", "memory_get", "memory_link", "memory_feedback"}

            dec = payload(await client.call_tool("memory_write", {
                "content": "Avoid mutating global cache without a write lock",
                "type": "decision",
                "source": "verify-agent",
                "lesson_role": "avoid",
            }))
            fact = payload(await client.call_tool("memory_write", {
                "content": "Global cache uses flock on POSIX and msvcrt on Windows",
                "type": "fact",
                "source": "verify-agent",
            }))
            linked = payload(await client.call_tool("memory_link", {"id_a": dec["id"], "id_b": fact["id"]}))
            assert linked["found"] is True and fact["id"] in linked["links"]

            found = payload(await client.call_tool("memory_search", {
                "query": "global cache",
                "types": ["decision"],
                "lesson_role": "avoid",
            }))
            assert found["count"] == 1 and found["hits"][0]["id"] == dec["id"]
            assert fact["id"] in [n["id"] for n in found["hits"][0]["neighbors"]]

            got = payload(await client.call_tool("memory_get", {"mem_id": dec["id"]}))
            assert got["found"] is True and fact["id"] in [n["id"] for n in got["neighbors"]]

            fb = payload(await client.call_tool("memory_feedback", {
                "mem_id": dec["id"],
                "agent": "verify-agent",
                "outcome": "success",
            }))
            assert fb["found"] is True and fb["uses"] >= 1
            print(json.dumps({"ok": True, "decision_id": dec["id"], "fact_id": fact["id"], "uses": fb["uses"]}))
    finally:
        cm_server._store = prev

anyio.run(run)
PY
```

### Expected MCP State

- Tool surface matches the exact 5-tool set.
- `memory_write`, `memory_link`, `memory_search`, `memory_get`, and `memory_feedback` all succeed and reflect linked neighbors and updated `uses`.

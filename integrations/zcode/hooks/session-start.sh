#!/bin/sh
# SessionStart: inject hard rules and optional workspace project slug (no store read, no LLM).
set -eu

normalize_slug() {
    printf '%s' "$1" \
        | tr '\r\n' '--' \
        | LC_ALL=C tr '[:upper:]' '[:lower:]' \
        | LC_ALL=C sed 's/[^a-z0-9]/-/g; s/--*/-/g; s/^-//; s/-$//'
}

raw_project="${COMPOUND_MEMORY_PROJECT:-}"
if [ -z "$raw_project" ]; then
    top_dir="$(git rev-parse --show-toplevel 2>/dev/null || true)"
    if [ -n "$top_dir" ]; then
        raw_project="$(basename "$top_dir")"
    fi
fi

slug=""
if [ -n "$raw_project" ]; then
    slug="$(normalize_slug "$raw_project")"
fi

base_ctx='compound-memory: COMPOUND_MEMORY_AGENT_ID defaults to agent-zcode in the plugin manifest (overridable); source and agent use that same id. memory_search comes before non-trivial work; memory_feedback after an adopted hit is what compounds the store. Work inside a repo fits project-scoped memories. Five MCP tools; this plugin does not reimplement them.'

if [ -n "$slug" ]; then
    ctx="${base_ctx} Workspace project slug: ${slug} (pass project=\\\"${slug}\\\" to memory_search and memory_write for repo-scoped memories)."
else
    ctx="${base_ctx}"
fi

printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"%s"}}\n' "$ctx"

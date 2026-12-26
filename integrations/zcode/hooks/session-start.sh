#!/bin/sh
# SessionStart: inject hard rules, optional workspace project slug, and optional read-only brief (no LLM, no write).
set -eu

normalize_slug() {
    printf '%s' "$1" \
        | tr '\r\n' '--' \
        | LC_ALL=C tr '[:upper:]' '[:lower:]' \
        | LC_ALL=C sed 's/[^a-z0-9]/-/g; s/--*/-/g; s/^-//; s/-$//'
}

emit_json() {
    if command -v python3 >/dev/null 2>&1; then
        printf '%s' "$1" | python3 -c 'import json,sys; print(json.dumps({"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":sys.stdin.read()}}, ensure_ascii=False))'
    else
        printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"%s"}}\n' "$2"
    fi
}

load_brief() {
    brief_flag="$(printf '%s' "${COMPOUND_MEMORY_BRIEF:-1}" | LC_ALL=C tr '[:upper:]' '[:lower:]')"
    case "$brief_flag" in
        0|false|off|no) return 0 ;;
    esac
    command -v compound-memory >/dev/null 2>&1 || return 0
    command -v python3 >/dev/null 2>&1 || return 0
    store_root="${COMPOUND_MEMORY_ROOT:-${HOME:-}/.agents/memory}"
    [ -n "$store_root" ] && [ -d "${store_root}/namespaces" ] || return 0
    budget="${COMPOUND_MEMORY_BRIEF_BUDGET:-1500}"
    case "$budget" in
        ''|*[!0-9]*|0) budget=1500 ;;
    esac
    run_prefix=""
    if command -v timeout >/dev/null 2>&1; then
        run_prefix="timeout 3"
    fi
    if [ -n "$1" ]; then
        out="$($run_prefix env COMPOUND_MEMORY_ROOT="$store_root" compound-memory brief --ns _shared --project "$1" --budget-chars "$budget" --format markdown 2>/dev/null || true)"
    else
        out="$($run_prefix env COMPOUND_MEMORY_ROOT="$store_root" COMPOUND_MEMORY_PROJECT="" compound-memory brief --ns _shared --budget-chars "$budget" --format markdown 2>/dev/null || true)"
    fi
    case "$out" in
        ''|*"_No active memories matched this scope._"*) return 0 ;;
    esac
    printf '%s' "$out"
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
    fallback_ctx="${base_ctx} Workspace project slug: ${slug} (pass project=\\\"${slug}\\\" to memory_search and memory_write for repo-scoped memories)."
    plain_ctx="${base_ctx} Workspace project slug: ${slug} (pass project=\"${slug}\" to memory_search and memory_write for repo-scoped memories)."
else
    fallback_ctx="${base_ctx}"
    plain_ctx="${base_ctx}"
fi

brief_text="$(load_brief "$slug")"
if [ -n "$brief_text" ] && command -v python3 >/dev/null 2>&1; then
    full_ctx="$(printf '%s\n\n%s' "$plain_ctx" "$brief_text")"
    emit_json "$full_ctx" "$fallback_ctx"
else
    printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"%s"}}\n' "$fallback_ctx"
fi

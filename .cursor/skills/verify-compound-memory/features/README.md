# Feature Verification Map

Index of the 5 user-journey verification maps for `compound-memory`. Each map runs against an isolated temporary `--root "$STORE"` prepared by the Launch and Doctor steps in `../SKILL.md`.

## Journey Index

| Feature | File | Surfaces | Core Verbs Covered |
| --- | --- | --- | --- |
| Memory Loop | [memory-loop.md](memory-loop.md) | CLI + MCP | `write`, `link`, `search`, `get`, `feedback`, `explain`, `stats` |
| Search and Filters | [search-and-filters.md](search-and-filters.md) | CLI + MCP | `write`, `link`, `search` (`--type`, `--lesson-role`, `--project`), `rebuild-index` |
| Extract and Apply | [extract-and-apply.md](extract-and-apply.md) | CLI | `extract --since`, `extract-apply --dry-run`, `extract-apply` |
| Conflict and Dream | [conflict-and-dream.md](conflict-and-dream.md) | CLI | `write` (key conflict), `review-queue`, `review-resolve`, `dream --propose`, `dream-apply --dry-run` |
| Skill Export and Ops | [skill-export-and-ops.md](skill-export-and-ops.md) | CLI | `skill-export`, `skill-export-apply --target dir`, `skill-export-status`, `doctor`, `maintain` |

## Running a Feature Map

1. Run Launch and Doctor from `../SKILL.md` to create `$STORE`, set `COMPOUND_MEMORY_AGENT_ID=verify-agent`, and unset `COMPOUND_MEMORY_PROJECT`.
2. Execute the commands in the target feature file and check every listed assertion.
3. Record exit codes, key JSON outputs, and git commit count delta in your run notes or `verification/runs/`.
4. Run Cleanup (`rm -rf "$STORE"`) and verify the temp directory no longer exists.

## Keeping This Map Current

Update the matching feature file in the same PR whenever you:
- Add, rename, or remove a CLI subcommand, flag, or MCP tool parameter.
- Change JSON response keys, skip reasons, or exit-code semantics.
- Change storage layout, lexical cache schema version, or git commit behavior.
- Add a new user-facing workflow that warrants its own feature file and row in the table above.

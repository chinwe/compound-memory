"""CLI argument parser assembly."""

from __future__ import annotations

import argparse

from .. import __version__
from ..brief import DEFAULT_BUDGET_CHARS, DEFAULT_MAX_PER_SECTION
from ..extraction import supported_hosts_summary_en
from ..model import LESSON_ROLES
from ..skill_export import (
    DEFAULT_MIN_CONFIDENCE,
    DEFAULT_MIN_USES,
    MAX_DESCRIPTION_CHARS,
    SUPPORTED_TARGETS,
)
from ..storage import DISTILL_DUP_SIM_THRESHOLD, MEMORY_TYPES, PROMOTION_USES_THRESHOLD
from ..storage.distill import SUGGESTED_ACTIONS
from .handlers_core import (
    cmd_decay,
    cmd_explain,
    cmd_feedback,
    cmd_forget,
    cmd_get,
    cmd_init,
    cmd_link,
    cmd_revive,
    cmd_search,
    cmd_write,
)
from .handlers_ops import (
    cmd_brief,
    cmd_distill_apply,
    cmd_distill_plan,
    cmd_doctor,
    cmd_dream,
    cmd_dream_apply,
    cmd_extract,
    cmd_extract_apply,
    cmd_git_log,
    cmd_health_snapshot,
    cmd_health_trend,
    cmd_maintain,
    cmd_rebuild_index,
    cmd_report,
    cmd_review_queue,
    cmd_review_resolve,
    cmd_skill_export,
    cmd_skill_export_apply,
    cmd_skill_export_status,
    cmd_stats,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="compound-memory", description="local multi-agent shared memory")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--root", default=None, help="store root (default: $COMPOUND_MEMORY_ROOT or ~/.agents/memory)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("write")
    p.add_argument("content")
    p.add_argument("type", choices=MEMORY_TYPES)
    p.add_argument("source")
    p.add_argument("--ns", default="_shared")
    p.add_argument("--key", default=None)
    p.add_argument("--valid-from", default=None, help="ISO date: fact valid from (annotation)")
    p.add_argument(
        "--valid-until",
        default=None,
        help="ISO date: fact expires after this day (excluded from search, still readable via get)",
    )
    p.add_argument(
        "--project",
        default=None,
        help="project scope slug for workspace-specific memories "
        "(omitted = global; falls back to $COMPOUND_MEMORY_PROJECT)",
    )
    p.add_argument(
        "--lesson-role",
        default=None,
        choices=["lesson", "avoid"],
        help="optional lesson semantics: lesson (usually insight) or avoid "
        "(decision + this field). Omit for an ordinary memory. "
        "Do not encode the role in the key.",
    )
    p.set_defaults(func=cmd_write)

    p = sub.add_parser("search")
    p.add_argument("query")
    p.add_argument(
        "--ns",
        default=None,
        help="scope: '_shared', 'agent-<name>', or omit for _shared + your own private ns",
    )
    p.add_argument("--top-k", type=int, default=5)
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.add_argument(
        "--no-neighbors",
        dest="include_neighbors",
        action="store_false",
        help="omit embedded one-hop neighbors from hits",
    )
    p.add_argument(
        "--project",
        default=None,
        help="project scope: see global memories plus this project's "
        "(omitted = global only, fail-closed; falls back to $COMPOUND_MEMORY_PROJECT)",
    )
    p.add_argument(
        "--explain",
        action="store_true",
        help="attach per-hit ranking components (ranks, RRF score, prior terms, channel) "
        "and an evidence summary line to each hit (debugging carrier)",
    )
    p.add_argument(
        "--type",
        dest="types",
        action="append",
        choices=MEMORY_TYPES,
        default=None,
        help="filter hits by memory type (repeatable; one-hop neighbors are not filtered)",
    )
    p.add_argument(
        "--lesson-role",
        choices=LESSON_ROLES,
        default=None,
        help="filter hits by lesson_role (lesson or avoid; excludes unlabeled memories)",
    )
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("get")
    p.add_argument("id")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.add_argument(
        "--project",
        default=None,
        help="project scope for neighbor filtering (get itself is always readable; "
        "falls back to $COMPOUND_MEMORY_PROJECT)",
    )
    p.set_defaults(func=cmd_get)

    p = sub.add_parser(
        "explain",
        help="confidence/evidence composition of one memory (by-id evidence view)",
        description="By-id evidence view (ADR-0008 presentation boundary): the memory's evidence block "
        "counts (success/failure/contradiction, last_verified, recent outcome details), cross-host "
        "validation list (validated_by), derivation marker (origin=distillation products start from an "
        "explicit zero evidence block and never fold evidence back into their sources), and the current "
        "confidence. Read-only: no commit. Private agent-* namespaces are owner-only (--reader, same "
        'rule as get). Unknown ids return {"found": false}.',
    )
    p.add_argument("id")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.set_defaults(func=cmd_explain)

    p = sub.add_parser("link")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--agent", default=None, help="caller identity, required for private agent-* namespaces")
    p.set_defaults(func=cmd_link)

    p = sub.add_parser("feedback")
    p.add_argument("id")
    p.add_argument("agent")
    p.add_argument(
        "--outcome",
        default="success",
        help="feedback outcome: success (default) | failure | contradiction | obsolete | unknown",
    )
    p.set_defaults(func=cmd_feedback)

    p = sub.add_parser("decay")
    p.add_argument("--now", default=None, help="ISO date override (testing)")
    p.set_defaults(func=cmd_decay)

    p = sub.add_parser("revive")
    p.add_argument("id")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.set_defaults(func=cmd_revive)

    p = sub.add_parser(
        "forget",
        help="terminally remove a memory (ADR-0009): file physically removed, one audit commit; content survives only in git history",
        description="Terminal forget (ADR-0009): the memory file is physically removed "
        "(active or archive area) and exactly one forget commit keeps the audit trail — content "
        "survives only in git history, recovery is out-of-band git surgery (checkout/revert), there "
        "is no in-system revive. Idempotent: an unknown or already-forgotten id returns "
        '{"found": false}. Private agent-* namespaces are owner-only (--agent, same rule as '
        "feedback). forget solves 'the active library no longer carries it', not 'history no longer "
        "contains it' — history cleanup stays a destructive out-of-band operation. The optional "
        "--reason is a motive phrase, never memory content (single line, capped at 80 chars).",
    )
    p.add_argument("id")
    p.add_argument("--agent", required=True, help="caller identity (agent role; private ns is owner-only)")
    p.add_argument("--reason", default=None, help="optional motive phrase (single line, max 80 chars)")
    p.set_defaults(func=cmd_forget)

    p = sub.add_parser(
        "distill-plan",
        help="scan distillation candidates and print a signal-annotated list",
        description="Scan distillation candidates (deterministic half of distillation). Signals per candidate: "
        f"merge_with (same ns/type/key, strong), possible_dup_of (BM25 normalized_similarity >= {DISTILL_DUP_SIM_THRESHOLD}, weak), "
        f"promotion_candidate (episode uses >= {PROMOTION_USES_THRESHOLD}). "
        f"suggested_action is one of {', '.join(SUGGESTED_ACTIONS)}, or null when none of those signals fire. "
        "suggested_actions lists clusters: same-key groups are merge and carry source_ids "
        "(auto-listed, including below the activity gate); promotion_candidate is promote; "
        "possible_dup_of, including cross-key weak similarity, is review. "
        "Cross-key multi-source consolidation uses the same merge label and a source_ids cluster — "
        "there is no synthesize action and no supersedes frontmatter. "
        "Only a promote row carries target_type skill. If an active skill in the same ns already "
        "uses that episode's key, the row is review and omits target_type. merge and review rows "
        "omit target_type. This command does not write skill step text. "
        "negative_salience and contradiction_pairs are report-only (failure_count, low confidence, "
        "contradiction signals, lesson_role avoid, same-key content conflicts, and contradicts: links). "
        "They do not add a suggested_action and do not widen dream-apply. "
        "Judgment (merge/summarize) stays with the calling agent.",
    )
    p.add_argument("--window", type=int, default=30, help="recency window in days (last_used first, created fallback)")
    p.add_argument("--min-uses", type=int, default=1, help="activity gate: uses >= this")
    p.add_argument("--min-confidence", type=float, default=0.5, help="activity gate: confidence >= this")
    p.add_argument("--ns", default="_shared")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.set_defaults(func=cmd_distill_plan)

    p = sub.add_parser(
        "dream",
        help="read-only offline consolidation report (optional --propose writes a proposals file)",
        description="Offline consolidation prep for one namespace (ADR-0001: deterministic prep, "
        "judgment stays with the calling agent; no in-process LLM). Read-only dry-run. "
        "The distill section is the distill-plan result (merge_with / possible_dup_of / "
        "promotion_candidate / key_duplicates / suggested_action / negative_salience / "
        "contradiction_pairs). suggested_action is merge, promote, or review. "
        "negative_salience and contradiction_pairs are report-only and do not widen dream-apply. "
        "decay_signals counts valid_until already passed "
        "(expired_count), the archive area (archived_count), and low-activity memories that match "
        "the decay archive predicate (low_activity_count) — counts only, nothing is archived. "
        "stats_before and stats_after are two stats() snapshots and are equal on this path. "
        "Does not archive, distill-apply, forget, or write feedback. Not an MCP tool. "
        "The explicit gated write command is dream-apply; this command has no apply switch. "
        "Optional --propose (ADR-0011, default off) writes "
        "<root>/distill/dream-proposals.json: a JSON list shaped for dream-apply "
        "(content, type, source_ids, key). The system proposes; a human runs dream-apply. "
        "No qualifying cluster writes an empty list. Stdout stays the read-only report. "
        "JSON on stdout; a one-line summary on stderr. With --propose, stderr adds a line "
        "naming the proposals file.",
    )
    p.add_argument("--window", type=int, default=30, help="recency window in days, passed through to distill-plan")
    p.add_argument("--min-uses", type=int, default=1, help="activity gate passed through to distill-plan")
    p.add_argument("--min-confidence", type=float, default=0.5, help="activity gate passed through to distill-plan")
    p.add_argument("--ns", default="_shared")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.add_argument(
        "--propose",
        action="store_true",
        help="write <root>/distill/dream-proposals.json (dream-apply JSON list; "
        "empty list when nothing qualifies). Does not apply. Default off.",
    )
    p.set_defaults(func=cmd_dream)

    p = sub.add_parser(
        "dream-apply",
        help="explicitly apply gated dream signals via distill-apply (caller supplies the product)",
        description="Explicit half-automatic apply for one namespace (ADR-0001 / #72). Separate from "
        "read-only dream: timers and distill-prepare must not call this. No in-process LLM. Not an MCP tool. "
        "Proposals are a JSON list. Each object must include content, type, and source_ids (optional key, "
        "confidence, and promote). Nothing is written until that body is present — there is no silent "
        "keep-new/archive-old. Admitted signals: merge_with and key_duplicates, plus promotion_candidate "
        "only when that object sets promote true. A promotion_candidate whose type is skill is "
        "skipped, and distill-apply is not called, when an active skill in that ns already uses "
        "the submitted key. possible_dup_of is report-only and never admitted. "
        "Empty content rejects the whole list. This command does not invent skill step text. "
        "Expired and low-activity rows are not admitted. Admitted rows are executed one by one through "
        "distill-apply (origin stays distillation). Skipped rows are listed with a reason. "
        "--dry-run prints the plan and writes nothing. Does not forget, and there is no --include-forget "
        "and no git-revert helper (use git-log). Private agent-* namespaces need --reader, and --source "
        "must be the owner. JSON on stdout; a one-line count summary on stderr.",
    )
    p.add_argument("--proposals", required=True, help="JSON list of products (content, type, source_ids)")
    p.add_argument("--source", required=True, help="writer identity passed through to distill-apply")
    p.add_argument("--dry-run", action="store_true", help="print planned actions and write nothing")
    p.add_argument("--window", type=int, default=30, help="recency window in days, passed through to distill-plan")
    p.add_argument("--min-uses", type=int, default=1, help="activity gate passed through to distill-plan")
    p.add_argument("--min-confidence", type=float, default=0.5, help="activity gate passed through to distill-plan")
    p.add_argument("--ns", default="_shared")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.set_defaults(func=cmd_dream_apply)

    p = sub.add_parser("distill-apply")
    p.add_argument("content")
    p.add_argument("type", choices=MEMORY_TYPES)
    p.add_argument("source")
    p.add_argument("--sources", required=True, help="comma-separated source memory ids")
    p.add_argument("--ns", default="_shared")
    p.add_argument("--key", default=None)
    p.add_argument("--confidence", type=float, default=None)
    p.set_defaults(func=cmd_distill_apply)

    p = sub.add_parser(
        "stats",
        help="health counters; exit 1 when COMPOUND_MEMORY_AGENT_ID is unset or blank",
        description="Health counters (histograms, liveness, distillation yield) plus retrieval and "
        "attestation. JSON on stdout; attestation and lexical-only notes on stderr. "
        "Exit 0 when COMPOUND_MEMORY_AGENT_ID is set to a non-blank id. "
        "Exit 1 when it is unset or blank — sharing _shared without a process identity is unsafe. "
        "The JSON is still printed. Lexical retrieval is a note, not a failure. "
        "Caller errors stay exit 2. MCP tools are not failed by a missing agent id; use doctor "
        "for root, write-lock, and git checks.",
    )
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser(
        "doctor",
        help="one-page health diagnosis; exit 1 on hard failures (unset AGENT_ID, missing root, broken lock, unusable git)",
        description="One-page health diagnosis for install and multi-host checks. "
        "JSON on stdout; warnings on stderr. "
        "Exit 0 when no hard problem is present. "
        "Exit 1 when COMPOUND_MEMORY_AGENT_ID is unset or blank, the store root is missing "
        "or not a directory, the write lock cannot be acquired, or the memory root is not a "
        "usable git repository (git missing, no .git, or git status failed). "
        "A lexical retrieval mode and a dirty worktree are reported and do not by themselves "
        "fail the check. "
        "Does not create a missing root and does not git-init a directory that is not already "
        "a repository. Git status is read before store startup, so a dirty tree is visible "
        "before orphan recovery. "
        "Caller errors stay exit 2. MCP tool calls keep running when the agent id is unset; "
        "this command is the operator health check, not a mid-session gate. "
        "stats uses the same attestation rule and also exits 1 when the agent id is unset.",
    )
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("rebuild-index")
    p.set_defaults(func=cmd_rebuild_index)

    p = sub.add_parser("review-queue")
    p.set_defaults(func=cmd_review_queue)

    p = sub.add_parser(
        "review-resolve",
        help="mark review-queue conflicts as resolved and archive the dropped side",
        description="Clear review-queue entries after the caller has judged the conflict "
        "(old/new trade-off stays with the calling agent or human). Pass the dropped memory "
        "ids: matching rows are cleared and the passed id (the discarded side) is archived "
        "automatically, the surviving side stays active. --all clears the queue without "
        "archiving (rows carry no verdict). For contradiction rows, --uphold flips the "
        "verdict: the disputed memory is kept, its confidence unfreezes and the dispute "
        "folds as a failure (-0.2). Without --uphold, contradiction rows resolve as "
        "confirm-wrong (the passed id is archived). Unknown ids are rejected atomically; "
        "the cleanup is auto-committed.",
    )
    p.add_argument("ids", nargs="*", metavar="ID")
    p.add_argument("--all", action="store_true", help="clear the whole queue")
    p.add_argument(
        "--uphold",
        action="store_true",
        help="uphold the disputed memories instead of archiving (contradiction rows only): "
        "unfreeze confidence and fold the dispute as failure -0.2",
    )
    p.add_argument(
        "--reader",
        default=None,
        help="caller identity, required to resolve rows from private agent-* namespaces",
    )
    p.set_defaults(func=cmd_review_resolve)

    p = sub.add_parser("git-log")
    p.add_argument("--limit", type=int, default=5, help="number of commits to fetch before filtering")
    p.add_argument(
        "--grep",
        action="append",
        default=None,
        metavar="PATTERN",
        help="keep only commits whose message matches PATTERN (regex, repeatable, any-match OR)",
    )
    p.add_argument(
        "--exclude",
        action="append",
        default=None,
        metavar="PATTERN",
        help="drop commits whose message matches PATTERN (regex, repeatable; applied after --grep)",
    )
    p.set_defaults(func=cmd_git_log)

    p = sub.add_parser(
        "extract",
        help="scan a session transcript for memory candidates (deterministic pass, no LLM)",
        description="Deterministic candidate extraction from a session transcript. Transcript shapes are "
        "auto-detected by content (not filename): "
        + supported_hosts_summary_en()
        + ". Pass a directory to batch-scan every supported session file under it "
        "(<project>/<session>.jsonl layouts and <project>/<session>/session.jsonl.zstd; subagents/ skipped — "
        "their role:user is the team-lead agent's task brief, not the human's own statement). "
        "ZCode rollout/model-io snapshots and WorkBuddy traces/ are deliberately unsupported — they keep only "
        "the most recent / first turns, so accepting them would look like a scan while silently dropping most "
        "of the history. "
        "Pattern matching only (statement -> fact, pitfall -> insight); the manifest lands in "
        "<root>/extract/last-candidates.json. Writing stays with the agent: confirm each candidate "
        "via memory_write (same-key conflicts still enter the review queue).",
    )
    p.add_argument(
        "transcript",
        help="path to a session log jsonl (WorkBuddy / Claude Code), the ZCode session database (.sqlite), "
        "a DeepSeek Harness session file (.jsonl.zstd), or a directory of session logs",
    )
    p.add_argument(
        "--since",
        default=None,
        help="only scan session files modified on or after YYYY-MM-DD or Nd (e.g. 7d)",
    )
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser(
        "extract-apply",
        help="explicitly write reviewed extraction candidates via store.write (no LLM, CLI-only)",
        description="Explicit gated write path for extraction candidates, symmetric with dream-apply. "
        "Accepts either an extract manifest JSON ({'candidates': [...]}) or a bare JSON list. "
        "Validates every candidate fail-closed before any write occurs. Skips duplicates already in "
        "store unless --include-dups is set. --dry-run prints the plan and writes nothing. "
        "Not an MCP tool. JSON on stdout; a one-line count summary on stderr.",
    )
    p.add_argument("--candidates", required=True, help="JSON manifest (last-candidates.json) or candidate list")
    p.add_argument("--source", required=True, help="writer agent id")
    p.add_argument("--ns", default="_shared")
    p.add_argument(
        "--project",
        default=None,
        help="default project scope slug (omitted = global; falls back to $COMPOUND_MEMORY_PROJECT)",
    )
    p.add_argument("--dry-run", action="store_true", help="print planned writes and write nothing")
    p.add_argument("--include-dups", action="store_true", help="also write candidates flagged as already in store")
    p.set_defaults(func=cmd_extract_apply)

    p = sub.add_parser(
        "health-snapshot",
        help="append today's stats snapshot to health/health.jsonl (ops/timer verb)",
        description="Append one timestamped line to <root>/health/health.jsonl: the line is the "
        "ISO date plus the stats() payload verbatim — stats stays the single source of metrics, "
        "nothing is recomputed here. Explicit ops action for a human or a launchd/cron timer. "
        "Single-writer assumption: the append does not take the write lock — run one timer or "
        "one manual call at a time. Multiple calls on the same day append multiple lines; daily "
        "dedup belongs to health-trend (last row per day wins). health/ is a runtime artifact "
        "directory (gitignored like index/ and extract/): health history is not part of the git "
        "audit trail. Not an MCP tool. --now pins both the store clock and the appended date "
        "(testing).",
    )
    p.add_argument("--now", default=None, help="ISO date override (testing)")
    p.set_defaults(func=cmd_health_snapshot)

    p = sub.add_parser(
        "health-trend",
        help="summarize the last N days of health snapshots (per-day last row + first/last delta)",
        description="Read <root>/health/health.jsonl and summarize the window: one row per day "
        "(the LAST line of that day — same-day repeats are deduped here, not on write) with "
        "total, archive rate (archived/total), avg confidence, review-queue length, "
        "distillation yield (distilled_recent_7d), cross-host coverage (cross_validated/total), "
        "and recent_feedback_7d, plus a first-vs-last delta over the window. Rates and deltas "
        "are computed at read time — no derived values are stored. Malformed lines are skipped "
        "and counted (skipped_lines). A missing file or no data in the window prints an "
        "explicit empty state on stdout and stderr and exits 0. Read-only: opens no store, "
        "takes no lock, writes nothing. Not an MCP tool. --days defaults to 7. --now pins the "
        "window anchor date (testing).",
    )
    p.add_argument("--days", type=int, default=7, help="window in days ending today (inclusive)")
    p.add_argument("--now", default=None, help="ISO date override (testing)")
    p.set_defaults(func=cmd_health_trend)

    p = sub.add_parser(
        "maintain",
        help="daily ops: read-only dream, optional decay, then health-snapshot",
        description="One operator pass for a launchd/cron job. Order is fixed: "
        "read-only dream (writes <root>/distill/last-plan.json; same report as "
        "`dream`, never --propose) → decay only when --with-decay or RUN_DECAY=1 "
        "(DECAY=1 is an alias) → health-snapshot, so the snapshot sees post-decay "
        "stats when decay ran. Default is dream + health-snapshot; decay stays off. "
        "Does not call dream-apply or distill-apply. A failing step exits non-zero "
        "and names that step; later steps do not run. "
        "scripts/distill-prepare.sh remains the dream-only prep path. "
        "scripts/daily-maintain.sh is a thin uv/PATH wrapper around this command. "
        "Not an MCP tool. --propose and apply stay out of timers (ADR-0001 / #72 / #97).",
    )
    p.add_argument("--with-decay", action="store_true", help="run decay before health-snapshot (default off)")
    p.add_argument("--now", default=None, help="ISO date override for the store clock (testing)")
    p.add_argument("--window", type=int, default=30, help="recency window in days, passed through to dream")
    p.add_argument("--min-uses", type=int, default=1, help="activity gate passed through to dream")
    p.add_argument("--min-confidence", type=float, default=0.5, help="activity gate passed through to dream")
    p.add_argument("--ns", default="_shared")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.set_defaults(func=cmd_maintain)

    p = sub.add_parser(
        "skill-export",
        help="list in-store type=skill memories that can be exported to a host SKILL.md (read-only)",
        description="Read-only candidate list for one namespace (ADR-0014). Stdout is a JSON object "
        "with ns, candidates, and skipped — not a bare array. A memory is a candidate only when it is "
        "an active type=skill in this --ns, the recency date parses, valid_until is absent or an ISO "
        "date that has not passed, content is non-empty, key matches the key pattern, project matches "
        "exactly, uses and confidence meet this command's own defaults, the id is not in a pending "
        "contradiction, and that key is unique among memories that passed those checks. "
        f"Defaults are --min-uses {DEFAULT_MIN_USES} and --min-confidence {DEFAULT_MIN_CONFIDENCE}; "
        "they are not the distill-plan gates and do not read PROMOTION_USES_THRESHOLD. "
        "Omit --project and only skills with an empty project are listed. Pass --project and only "
        "that slug is listed (global skills are not unioned in). This is not memory_search. "
        "Private agent-* namespaces require --reader (owner check, same identity resolution as get). "
        "_shared does not. Does not create host directories, does not write distill/, and does not "
        "generate a description. Not an MCP tool. Not called by maintain or timers.",
    )
    p.add_argument("--ns", default="_shared")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.add_argument(
        "--project",
        default=None,
        help="exact project slug. Omit to list only skills with an empty project; "
        "pass a slug to list only that project (no global union). "
        "Does not fall back to COMPOUND_MEMORY_PROJECT.",
    )
    p.add_argument(
        "--min-uses",
        type=int,
        default=DEFAULT_MIN_USES,
        help=f"export gate: uses >= this (default {DEFAULT_MIN_USES}; not the distill-plan default)",
    )
    p.add_argument(
        "--min-confidence",
        type=float,
        default=DEFAULT_MIN_CONFIDENCE,
        help=f"export gate: confidence >= this (default {DEFAULT_MIN_CONFIDENCE})",
    )
    p.set_defaults(func=cmd_skill_export)

    p = sub.add_parser(
        "skill-export-apply",
        help="write host SKILL.md files for caller-named skill memories",
        description="Write host SKILL.md files only for entries named in --items (ADR-0014). "
        "There is no default that writes every candidate. --target is required "
        f"({', '.join(SUPPORTED_TARGETS)}); omitting it is a caller error (exit 2) and writes "
        "nothing. cursor-project and claude-project require an existing absolute --workspace and write "
        "<workspace>/.cursor/skills/<key>/SKILL.md or <workspace>/.claude/skills/<key>/SKILL.md "
        "(the workspace itself is not created). cursor-user writes ~/.cursor/skills/<key>/SKILL.md, "
        "not ~/.cursor/skills-cursor; claude-user writes ~/.claude/skills/<key>/SKILL.md. "
        "dir requires an absolute --out. Relative --workspace or --out is rejected. "
        "Each items element is an object with exactly one of id or key, plus a single-line "
        f"description (required, stripped, at most {MAX_DESCRIPTION_CHARS} characters — Cursor's "
        "skill docs publish no tighter cap; the Agent Skills spec caps description at 1024). "
        "content and any other extra key reject the whole list before any write. Two entries that "
        "resolve to the same path reject the whole list before any write. "
        "The file body is the stored memory content under a fixed name/description frontmatter and "
        "one provenance comment. No LLM and no description generated from content. "
        "Each entry is re-read and re-checked against the candidate predicate before write; "
        "a memory that no longer qualifies is skipped with reason not_candidate. "
        "An existing file without this provenance line, or with a different id, is left untouched "
        "unless --replace. --replace does not bypass path refusals (memory root, an integrations "
        "path component, canonical skills/compound-memory/SKILL.md outside a registered host skills "
        "directory, or a resolved path outside the target root). "
        "--dry-run classifies create/update/unchanged/skip and prints sha256 for files that would "
        "be written, but does not create directories or files. "
        "Does not commit the memory store or the workspace. Not an MCP tool. "
        "maintain, dream, and timers do not call this.",
    )
    p.add_argument("--items", required=True, help="JSON list of {id|key, description} objects")
    p.add_argument("--target", required=True, choices=list(SUPPORTED_TARGETS))
    p.add_argument("--workspace", default=None, help="existing absolute workspace for project-scoped targets")
    p.add_argument("--out", default=None, help="absolute directory for target=dir")
    p.add_argument("--ns", default="_shared")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.add_argument(
        "--project",
        default=None,
        help="exact project slug, same axis as skill-export. Does not fall back to COMPOUND_MEMORY_PROJECT.",
    )
    p.add_argument("--min-uses", type=int, default=DEFAULT_MIN_USES, help="export gate passed through")
    p.add_argument(
        "--min-confidence",
        type=float,
        default=DEFAULT_MIN_CONFIDENCE,
        help="export gate passed through",
    )
    p.add_argument(
        "--replace",
        action="store_true",
        help="overwrite a host file that has no matching provenance id (does not bypass path refusals)",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="classify paths and print sha256 without creating directories or files",
    )
    p.set_defaults(func=cmd_skill_export_apply)

    p = sub.add_parser(
        "skill-export-status",
        help="inspect host SKILL.md files for drift against in-store skills (read-only)",
        description="Read-only drift inspection for host SKILL.md files (ADR-0014). "
        "Classifies each <target_root>/*/SKILL.md as in_sync, outdated, stale_source, or foreign "
        "without creating, modifying, or deleting any file. Files with provenance belonging to a "
        "different --ns are skipped. Private agent-* namespaces require --reader. Not an MCP tool.",
    )
    p.add_argument("--target", required=True, choices=list(SUPPORTED_TARGETS))
    p.add_argument("--workspace", default=None, help="existing absolute workspace for project-scoped targets")
    p.add_argument("--out", default=None, help="absolute directory for target=dir")
    p.add_argument("--ns", default="_shared")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.add_argument(
        "--project",
        default=None,
        help="exact project slug, same axis as skill-export. Does not fall back to COMPOUND_MEMORY_PROJECT.",
    )
    p.add_argument("--min-uses", type=int, default=DEFAULT_MIN_USES, help="export gate passed through")
    p.add_argument(
        "--min-confidence",
        type=float,
        default=DEFAULT_MIN_CONFIDENCE,
        help="export gate passed through",
    )
    p.set_defaults(func=cmd_skill_export_status)

    p = sub.add_parser(
        "report",
        help="read-only cross-host contribution and knowledge health report",
        description="Generate a read-only cross-host contribution and knowledge health report "
        "for one namespace in json, markdown, or static html format. "
        "Private agent-* namespaces require --reader. Not an MCP tool.",
    )
    p.add_argument("--ns", default="_shared")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.add_argument("--format", choices=["json", "markdown", "html"], default="json")
    p.add_argument("--top", type=int, default=10, help="max entries per top or hotspot list (default 10)")
    p.add_argument("--out", default=None, help="optional output file path (UTF-8)")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser(
        "brief",
        help="read-only deterministic session-start memory brief",
        description="Assemble a compact, character-budgeted startup brief for one namespace and optional project "
        "in json or markdown format. Private agent-* namespaces require --reader. Not an MCP tool.",
    )
    p.add_argument("--ns", default="_shared")
    p.add_argument("--reader", default=None, help="caller identity, required for private agent-* namespaces")
    p.add_argument(
        "--project",
        default=None,
        help="project slug scope (falls back to COMPOUND_MEMORY_PROJECT; omitted = global only)",
    )
    p.add_argument(
        "--budget-chars",
        type=int,
        default=DEFAULT_BUDGET_CHARS,
        help=f"maximum rendered item character budget (default {DEFAULT_BUDGET_CHARS})",
    )
    p.add_argument(
        "--max-per-section",
        type=int,
        default=DEFAULT_MAX_PER_SECTION,
        help=f"maximum items per section (default {DEFAULT_MAX_PER_SECTION})",
    )
    p.add_argument("--format", choices=["json", "markdown"], default="json")
    p.add_argument("--now", default=None, help="override current date (YYYY-MM-DD)")
    p.add_argument("--out", default=None, help="optional output file path (UTF-8)")
    p.set_defaults(func=cmd_brief)
    return parser

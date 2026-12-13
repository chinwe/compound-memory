"""Deterministic, read-only session-start brief builder and Markdown renderer.

Assembles a compact, character-budgeted startup brief for one namespace and
optional project scope with zero LLM calls, zero writes, and zero new MCP tools.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

from .model import Memory
from .review_queue import _parse_row
from .scoring import recency_age
from .storage import MemoryStore
from .storage.gate import gate_ns
from .storage.validation import check_project
from .storage.visibility import is_retrievable

DEFAULT_BUDGET_CHARS = 3000
DEFAULT_MAX_PER_SECTION = 8
MAX_SNIPPET_CHARS = 240

_SECTION_ORDER = ("guardrails", "decisions_and_skills", "recent_context")
_SECTION_TITLES = {
    "guardrails": "Guardrails",
    "decisions_and_skills": "Decisions & Skills",
    "recent_context": "Recent Context",
}
_GUARDRAIL_ROLES = frozenset({"avoid", "lesson"})
_DECISION_SKILL_TYPES = frozenset({"decision", "skill"})


def _snippet(content: str, limit: int = MAX_SNIPPET_CHARS) -> str:
    collapsed = " ".join(content.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3].rstrip() + "..."


def _item_row(mem: Memory) -> dict[str, Any]:
    return {
        "id": mem.id,
        "type": mem.type,
        "key": mem.key,
        "project": mem.project,
        "lesson_role": mem.lesson_role,
        "confidence": mem.confidence,
        "uses": mem.uses,
        "last_used": mem.last_used,
        "created": mem.created,
        "source": mem.source,
        "validated_by": list(mem.validated_by),
        "snippet": _snippet(mem.content),
    }


def _format_item_line(row: dict[str, Any]) -> str:
    tags = [str(row["type"])]
    if row["lesson_role"]:
        tags.append(str(row["lesson_role"]))
    if row["key"]:
        tags.append(f"key={row['key']}")
    if row["project"]:
        tags.append(f"project={row['project']}")
    tags.append(f"conf={row['confidence']:.2f}")
    prefix = "[" + " | ".join(tags) + "]"
    return f"- {prefix} {row['snippet']}"


def _sort_key(
    mem: Memory,
    *,
    project: str | None,
    now: dt.date,
) -> tuple[int, int, float, int, int, str]:
    project_rank = 0 if (project is not None and mem.project == project) else 1
    role_rank = 0 if mem.lesson_role == "avoid" else (1 if mem.lesson_role == "lesson" else 2)
    age = recency_age(mem, now)
    age_rank = age if age is not None else 10**9
    return (project_rank, role_rank, -mem.confidence, -mem.uses, age_rank, mem.id)


def _pending_reviews_for_ns(store: MemoryStore, ns: str, ns_mem_ids: set[str]) -> int:
    count = 0
    for line in store.review_queue():
        parsed = _parse_row("- " + line)
        if parsed is None:
            continue
        row_ns = parsed["ns"]
        if row_ns:
            if row_ns == ns:
                count += 1
        elif parsed["old"] in ns_mem_ids:
            count += 1
    return count


def _scan_active_ns(store: MemoryStore, ns: str) -> list[Memory]:
    base: Path = store.ns_root / ns
    if not base.exists():
        return []
    return [mem for mem, _path in store._scan_parsed(base)]


def build_brief(
    store: MemoryStore,
    *,
    ns: str = "_shared",
    reader: str | None = None,
    project: str | None = None,
    budget_chars: int = DEFAULT_BUDGET_CHARS,
    max_per_section: int = DEFAULT_MAX_PER_SECTION,
    now: dt.date | None = None,
) -> dict[str, Any]:
    """Build a deterministic, character-budgeted startup brief for one namespace."""
    if isinstance(budget_chars, bool) or budget_chars < 1:
        raise ValueError(f"budget_chars must be >= 1, got: {budget_chars!r}")
    if isinstance(max_per_section, bool) or max_per_section < 1:
        raise ValueError(f"max_per_section must be >= 1, got: {max_per_section!r}")

    gate_ns(store, ns, reader)
    check_project(project)

    today = now if now is not None else store._clock()
    active_mems = _scan_active_ns(store, ns)
    all_ns_ids = {mem.id for mem in active_mems}
    archive_base = store.archive_root / ns
    if archive_base.exists():
        for mem, _path in store._scan_parsed(archive_base):
            all_ns_ids.add(mem.id)

    visible = [
        mem
        for mem in active_mems
        if is_retrievable(mem, nss={ns}, now=today, project=project, include_archived=False)
    ]

    buckets: dict[str, list[Memory]] = {name: [] for name in _SECTION_ORDER}
    for mem in visible:
        if mem.lesson_role in _GUARDRAIL_ROLES:
            buckets["guardrails"].append(mem)
        elif mem.type in _DECISION_SKILL_TYPES:
            buckets["decisions_and_skills"].append(mem)
        else:
            buckets["recent_context"].append(mem)

    selected: dict[str, list[dict[str, Any]]] = {name: [] for name in _SECTION_ORDER}
    used_chars = 0
    included_count = 0

    for name in _SECTION_ORDER:
        ranked = sorted(buckets[name], key=lambda m: _sort_key(m, project=project, now=today))
        for mem in ranked[:max_per_section]:
            row = _item_row(mem)
            cost = len(_format_item_line(row))
            if used_chars + cost > budget_chars:
                continue
            selected[name].append(row)
            used_chars += cost
            included_count += 1

    total_candidates = len(visible)
    return {
        "ns": ns,
        "project": project,
        "generated_at": today.isoformat(),
        "budget_chars": budget_chars,
        "used_chars": used_chars,
        "total_candidates": total_candidates,
        "included_count": included_count,
        "truncated_count": total_candidates - included_count,
        "pending_reviews": _pending_reviews_for_ns(store, ns, all_ns_ids),
        "sections": selected,
    }


def render_markdown(brief: dict[str, Any]) -> str:
    """Render a brief dict into compact Markdown suitable for session startup context."""
    scope = f"ns={brief['ns']}"
    if brief["project"]:
        scope += f" project={brief['project']}"
    lines = [
        f"# compound-memory brief ({scope}, {brief['generated_at']})",
        "",
    ]

    any_section = False
    for name in _SECTION_ORDER:
        rows = brief["sections"][name]
        if not rows:
            continue
        any_section = True
        lines.append(f"## {_SECTION_TITLES[name]}")
        for row in rows:
            lines.append(_format_item_line(row))
        lines.append("")

    if not any_section:
        lines.append("_No active memories matched this scope._")
        lines.append("")

    footer_parts = [
        f"Included {brief['included_count']}/{brief['total_candidates']} memories "
        f"({brief['used_chars']}/{brief['budget_chars']} chars)"
    ]
    if brief["pending_reviews"] > 0:
        footer_parts.append(f"Pending review-queue entries: {brief['pending_reviews']}")
    lines.append(" | ".join(footer_parts))
    return "\n".join(lines) + "\n"

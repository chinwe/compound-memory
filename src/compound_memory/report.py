"""Read-only cross-host contribution and knowledge health report."""

from __future__ import annotations

import datetime as dt
import html
from pathlib import Path
from typing import Any

from .model import (
    EVIDENCE_CONTRADICTION_COUNT,
    EVIDENCE_FAILURE_COUNT,
    LESSON_ROLES,
    Memory,
    evidence_view,
)
from .review_queue import _parse_row
from .scoring import is_expired
from .storage import MemoryStore

_SNIPPET_LIMIT = 120


def _snippet(content: str, limit: int = _SNIPPET_LIMIT) -> str:
    collapsed = " ".join(content.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3] + "..."


def _evidence_counts(mem: Memory) -> tuple[int, int]:
    ev = evidence_view(mem)
    failures = int(ev.get(EVIDENCE_FAILURE_COUNT, 0))
    contradictions = int(ev.get(EVIDENCE_CONTRADICTION_COUNT, 0))
    return failures, contradictions


def _memory_summary(mem: Memory) -> dict[str, Any]:
    failures, contradictions = _evidence_counts(mem)
    return {
        "id": mem.id,
        "type": mem.type,
        "source": mem.source,
        "key": mem.key,
        "project": mem.project,
        "uses": mem.uses,
        "confidence": mem.confidence,
        "links_count": len(mem.links),
        "validated_by": list(mem.validated_by),
        "lesson_role": mem.lesson_role,
        "valid_until": mem.valid_until,
        "failure_count": failures,
        "contradiction_count": contradictions,
        "snippet": _snippet(mem.content),
    }


def _scan_ns(store: MemoryStore, root: Path, ns: str) -> list[Memory]:
    base = root / ns
    if not base.exists():
        return []
    return [mem for mem, _path in store._scan_parsed(base)]


def _review_queue_for_ns(store: MemoryStore, ns: str, ns_mem_ids: set[str]) -> list[str]:
    matched: list[str] = []
    for line in store.review_queue():
        parsed = _parse_row("- " + line)
        if parsed is None:
            continue
        row_ns = parsed["ns"]
        if row_ns:
            if row_ns == ns:
                matched.append(line)
        elif parsed["old"] in ns_mem_ids:
            matched.append(line)
    return matched


def build_report(
    store: MemoryStore,
    *,
    ns: str = "_shared",
    reader: str | None = None,
    top_n: int = 10,
    now: dt.date | None = None,
) -> dict[str, Any]:
    """Build a read-only cross-host contribution and health report for one namespace."""
    if isinstance(top_n, bool) or top_n < 1:
        raise ValueError(f"top_n must be >= 1, got: {top_n!r}")

    store._check_ns(ns)
    resolved_reader = store._resolve_identity(reader, "reader")
    store._check_ns_owner(ns, resolved_reader)

    today = now if now is not None else store._clock()
    active_mems = _scan_ns(store, store.ns_root, ns)
    archived_mems = _scan_ns(store, store.archive_root, ns)
    all_mems = active_mems + archived_mems
    ns_mem_ids = {mem.id for mem in all_mems}

    by_type: dict[str, int] = {}
    by_project: dict[str, int] = {}
    lesson_roles: dict[str, int] = {role: 0 for role in LESSON_ROLES}
    conf_sum = 0.0
    cross_validated = 0
    total_uses = 0
    total_links = 0

    host_buckets: dict[str, dict[str, Any]] = {}

    def _host_row(name: str) -> dict[str, Any]:
        row = host_buckets.get(name)
        if row is None:
            row = {
                "host": name,
                "written": 0,
                "active_written": 0,
                "archived_written": 0,
                "validated": 0,
                "cross_host_validations": 0,
                "conf_sum": 0.0,
                "total_uses": 0,
                "failures": 0,
                "contradictions": 0,
            }
            host_buckets[name] = row
        return row

    active_id_set = {mem.id for mem in active_mems}

    for mem in all_mems:
        is_active = mem.id in active_id_set
        by_type[mem.type] = by_type.get(mem.type, 0) + 1
        proj_key = mem.project if mem.project is not None else "_global"
        by_project[proj_key] = by_project.get(proj_key, 0) + 1
        if mem.lesson_role in lesson_roles:
            lesson_roles[mem.lesson_role] += 1

        conf_sum += mem.confidence
        total_uses += mem.uses
        total_links += len(mem.links)

        validators = set(mem.validated_by)
        if len(validators) >= 2:
            cross_validated += 1

        failures, contradictions = _evidence_counts(mem)
        src_row = _host_row(mem.source)
        src_row["written"] += 1
        if is_active:
            src_row["active_written"] += 1
        else:
            src_row["archived_written"] += 1
        src_row["conf_sum"] += mem.confidence
        src_row["total_uses"] += mem.uses
        src_row["failures"] += failures
        src_row["contradictions"] += contradictions

        for validator in validators:
            val_row = _host_row(validator)
            val_row["validated"] += 1
            if validator != mem.source:
                val_row["cross_host_validations"] += 1

    hosts: list[dict[str, Any]] = []
    for row in host_buckets.values():
        written = int(row["written"])
        hosts.append(
            {
                "host": str(row["host"]),
                "written": written,
                "active_written": int(row["active_written"]),
                "archived_written": int(row["archived_written"]),
                "validated": int(row["validated"]),
                "cross_host_validations": int(row["cross_host_validations"]),
                "avg_confidence": round(float(row["conf_sum"]) / written, 3) if written else 0.0,
                "total_uses": int(row["total_uses"]),
                "failures": int(row["failures"]),
                "contradictions": int(row["contradictions"]),
            }
        )
    hosts.sort(key=lambda h: (-int(h["written"]), -int(h["validated"]), str(h["host"])))

    most_used_mems = sorted(
        (m for m in active_mems if m.uses > 0),
        key=lambda m: (-m.uses, -m.confidence, m.id),
    )[:top_n]
    most_linked_mems = sorted(
        (m for m in active_mems if len(m.links) > 0),
        key=lambda m: (-len(m.links), -m.uses, -m.confidence, m.id),
    )[:top_n]

    high_failure_pairs: list[tuple[int, int, Memory]] = []
    for mem in active_mems:
        failures, contradictions = _evidence_counts(mem)
        if failures > 0 or contradictions > 0:
            high_failure_pairs.append((failures, contradictions, mem))
    high_failure_pairs.sort(
        key=lambda item: (-(item[0] + item[1]), -item[0], item[2].confidence, item[2].id)
    )
    high_failure_mems = [item[2] for item in high_failure_pairs[:top_n]]

    avoid_mems = sorted(
        (m for m in active_mems if m.lesson_role == "avoid"),
        key=lambda m: (-m.uses, -m.confidence, m.id),
    )[:top_n]

    expired_all = sorted(
        (m for m in active_mems if is_expired(m, today)),
        key=lambda m: (m.valid_until or "", m.id),
    )
    expired_mems = expired_all[:top_n]

    review_all = _review_queue_for_ns(store, ns, ns_mem_ids)
    review_top = review_all[:top_n]

    total = len(all_mems)
    overview: dict[str, Any] = {
        "total": total,
        "active": len(active_mems),
        "archived": len(archived_mems),
        "avg_confidence": round(conf_sum / total, 3) if total else 0.0,
        "cross_validated": cross_validated,
        "by_type": dict(sorted(by_type.items())),
        "by_project": dict(sorted(by_project.items())),
        "lesson_roles": dict(sorted(lesson_roles.items())),
        "total_uses": total_uses,
        "total_links": total_links,
        "expired_active": len(expired_all),
        "review_queue_entries": len(review_all),
    }

    return {
        "ns": ns,
        "generated_at": today.isoformat(),
        "top_n": top_n,
        "overview": overview,
        "hosts": hosts,
        "top_memories": {
            "most_used": [_memory_summary(m) for m in most_used_mems],
            "most_linked": [_memory_summary(m) for m in most_linked_mems],
        },
        "hotspots": {
            "high_failure": [_memory_summary(m) for m in high_failure_mems],
            "avoid_lessons": [_memory_summary(m) for m in avoid_mems],
            "expired_active": [_memory_summary(m) for m in expired_mems],
            "review_queue": review_top,
        },
    }


def _md_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _md_memory_list(items: list[dict[str, Any]]) -> list[str]:
    if not items:
        return ["None."]
    lines = [
        "| ID | Type | Source | Uses | Links | Conf | Fail/Contr | Snippet |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for item in items:
        fc = f"{item['failure_count']}/{item['contradiction_count']}"
        lines.append(
            f"| `{_md_cell(item['id'])}` | {_md_cell(item['type'])} | {_md_cell(item['source'])} "
            f"| {item['uses']} | {item['links_count']} | {item['confidence']:.3f} "
            f"| {fc} | {_md_cell(item['snippet'])} |"
        )
    return lines


def render_markdown(report: dict[str, Any]) -> str:
    """Render a report dictionary as structured Markdown."""
    ov: dict[str, Any] = report["overview"]
    hosts: list[dict[str, Any]] = report["hosts"]
    top: dict[str, list[dict[str, Any]]] = report["top_memories"]
    hot: dict[str, Any] = report["hotspots"]

    lines: list[str] = [
        f"# Compound Memory Report ({report['ns']})",
        "",
        f"Generated: {report['generated_at']} | Top N: {report['top_n']}",
        "",
        "## Overview",
        "",
        f"- Total: {ov['total']} (Active: {ov['active']}, Archived: {ov['archived']})",
        f"- Avg Confidence: {ov['avg_confidence']:.3f}",
        f"- Cross-Validated: {ov['cross_validated']}",
        f"- Total Uses: {ov['total_uses']} | Total Links: {ov['total_links']}",
        f"- Expired Active: {ov['expired_active']} | Review Queue: {ov['review_queue_entries']}",
    ]
    if ov["by_type"]:
        type_str = ", ".join(f"{k}: {v}" for k, v in ov["by_type"].items())
        lines.append(f"- By Type: {type_str}")
    if ov["by_project"]:
        proj_str = ", ".join(f"{k}: {v}" for k, v in ov["by_project"].items())
        lines.append(f"- By Project: {proj_str}")
    role_str = ", ".join(f"{k}: {v}" for k, v in ov["lesson_roles"].items())
    lines.append(f"- Lesson Roles: {role_str}")

    lines.extend(["", "## Host Contributions", ""])
    if not hosts:
        lines.append("None.")
    else:
        lines.extend([
            "| Host | Written | Active | Archived | Validated | Cross-Host | Avg Conf | Uses | Failures | Contradictions |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for h in hosts:
            lines.append(
                f"| {_md_cell(h['host'])} | {h['written']} | {h['active_written']} "
                f"| {h['archived_written']} | {h['validated']} | {h['cross_host_validations']} "
                f"| {h['avg_confidence']:.3f} | {h['total_uses']} | {h['failures']} | {h['contradictions']} |"
            )

    lines.extend(["", "## Top Memories", "", "### Most Used", ""])
    lines.extend(_md_memory_list(top["most_used"]))
    lines.extend(["", "### Most Linked", ""])
    lines.extend(_md_memory_list(top["most_linked"]))

    lines.extend(["", "## Health Hotspots", "", "### High Failure", ""])
    lines.extend(_md_memory_list(hot["high_failure"]))
    lines.extend(["", "### Avoid Lessons", ""])
    lines.extend(_md_memory_list(hot["avoid_lessons"]))
    lines.extend(["", "### Expired Active", ""])
    lines.extend(_md_memory_list(hot["expired_active"]))
    lines.extend(["", "### Review Queue", ""])
    rq_lines: list[str] = hot["review_queue"]
    if not rq_lines:
        lines.append("None.")
    else:
        for entry in rq_lines:
            lines.append(f"- {entry}")

    return "\n".join(lines) + "\n"


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _html_memory_table(items: list[dict[str, Any]]) -> str:
    if not items:
        return "<p class=\"empty\">None.</p>"
    rows: list[str] = []
    for item in items:
        fc = f"{item['failure_count']}/{item['contradiction_count']}"
        rows.append(
            "<tr>"
            f"<td><code>{_esc(item['id'])}</code></td>"
            f"<td>{_esc(item['type'])}</td>"
            f"<td>{_esc(item['source'])}</td>"
            f"<td class=\"num\">{_esc(item['uses'])}</td>"
            f"<td class=\"num\">{_esc(item['links_count'])}</td>"
            f"<td class=\"num\">{_esc(format(float(item['confidence']), '.3f'))}</td>"
            f"<td class=\"num\">{_esc(fc)}</td>"
            f"<td>{_esc(item['snippet'])}</td>"
            "</tr>"
        )
    return (
        "<table>"
        "<thead><tr>"
        "<th>ID</th><th>Type</th><th>Source</th>"
        "<th class=\"num\">Uses</th><th class=\"num\">Links</th>"
        "<th class=\"num\">Conf</th><th class=\"num\">Fail/Contr</th>"
        "<th>Snippet</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows)}</tbody>"
        "</table>"
    )


def render_html(report: dict[str, Any]) -> str:
    """Render a report dictionary as self-contained static HTML without JavaScript."""
    ov: dict[str, Any] = report["overview"]
    hosts: list[dict[str, Any]] = report["hosts"]
    top: dict[str, list[dict[str, Any]]] = report["top_memories"]
    hot: dict[str, Any] = report["hotspots"]

    ns_esc = _esc(report["ns"])
    gen_esc = _esc(report["generated_at"])
    top_n_esc = _esc(report["top_n"])

    if hosts:
        host_rows = "".join(
            "<tr>"
            f"<td>{_esc(h['host'])}</td>"
            f"<td class=\"num\">{_esc(h['written'])}</td>"
            f"<td class=\"num\">{_esc(h['active_written'])}</td>"
            f"<td class=\"num\">{_esc(h['archived_written'])}</td>"
            f"<td class=\"num\">{_esc(h['validated'])}</td>"
            f"<td class=\"num\">{_esc(h['cross_host_validations'])}</td>"
            f"<td class=\"num\">{_esc(format(float(h['avg_confidence']), '.3f'))}</td>"
            f"<td class=\"num\">{_esc(h['total_uses'])}</td>"
            f"<td class=\"num\">{_esc(h['failures'])}</td>"
            f"<td class=\"num\">{_esc(h['contradictions'])}</td>"
            "</tr>"
            for h in hosts
        )
        host_html = (
            "<table>"
            "<thead><tr>"
            "<th>Host</th><th class=\"num\">Written</th><th class=\"num\">Active</th>"
            "<th class=\"num\">Archived</th><th class=\"num\">Validated</th>"
            "<th class=\"num\">Cross-Host</th><th class=\"num\">Avg Conf</th>"
            "<th class=\"num\">Uses</th><th class=\"num\">Failures</th>"
            "<th class=\"num\">Contradictions</th>"
            "</tr></thead>"
            f"<tbody>{host_rows}</tbody>"
            "</table>"
        )
    else:
        host_html = "<p class=\"empty\">None.</p>"

    rq_lines: list[str] = hot["review_queue"]
    if rq_lines:
        rq_html = "<ul>" + "".join(f"<li><code>{_esc(entry)}</code></li>" for entry in rq_lines) + "</ul>"
    else:
        rq_html = "<p class=\"empty\">None.</p>"

    type_badges = ", ".join(f"{_esc(k)}: {_esc(v)}" for k, v in ov["by_type"].items()) or "None"
    proj_badges = ", ".join(f"{_esc(k)}: {_esc(v)}" for k, v in ov["by_project"].items()) or "None"
    role_badges = ", ".join(f"{_esc(k)}: {_esc(v)}" for k, v in ov["lesson_roles"].items())

    return (
        "<!doctype html>\n"
        "<html lang=\"en\">\n"
        "<head>\n"
        "<meta charset=\"utf-8\">\n"
        f"<title>Compound Memory Report ({ns_esc})</title>\n"
        "<style>\n"
        "body{font-family:system-ui,-apple-system,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#1f2937;line-height:1.5;}\n"
        "h1,h2,h3{color:#111827;}\n"
        ".meta{color:#6b7280;margin-bottom:1.5rem;}\n"
        ".cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:0.75rem;margin:1rem 0;}\n"
        ".card{border:1px solid #e5e7eb;border-radius:8px;padding:0.75rem 1rem;background:#f9fafb;}\n"
        ".card .label{font-size:0.8rem;color:#6b7280;}\n"
        ".card .value{font-size:1.4rem;font-weight:600;}\n"
        "table{width:100%;border-collapse:collapse;margin:0.75rem 0 1.5rem;font-size:0.9rem;}\n"
        "th,td{border:1px solid #e5e7eb;padding:0.45rem 0.6rem;text-align:left;vertical-align:top;}\n"
        "th{background:#f3f4f6;font-weight:600;}\n"
        ".num{text-align:right;font-variant-numeric:tabular-nums;}\n"
        ".empty{color:#6b7280;font-style:italic;}\n"
        "code{background:#f3f4f6;padding:0.1rem 0.3rem;border-radius:4px;font-size:0.85rem;}\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        f"<h1>Compound Memory Report ({ns_esc})</h1>\n"
        f"<p class=\"meta\">Generated: {gen_esc} | Top N: {top_n_esc}</p>\n"
        "<h2>Overview</h2>\n"
        "<div class=\"cards\">\n"
        f"<div class=\"card\"><div class=\"label\">Total</div><div class=\"value\">{_esc(ov['total'])}</div></div>\n"
        f"<div class=\"card\"><div class=\"label\">Active</div><div class=\"value\">{_esc(ov['active'])}</div></div>\n"
        f"<div class=\"card\"><div class=\"label\">Archived</div><div class=\"value\">{_esc(ov['archived'])}</div></div>\n"
        f"<div class=\"card\"><div class=\"label\">Avg Confidence</div><div class=\"value\">{_esc(format(float(ov['avg_confidence']), '.3f'))}</div></div>\n"
        f"<div class=\"card\"><div class=\"label\">Cross-Validated</div><div class=\"value\">{_esc(ov['cross_validated'])}</div></div>\n"
        f"<div class=\"card\"><div class=\"label\">Expired Active</div><div class=\"value\">{_esc(ov['expired_active'])}</div></div>\n"
        f"<div class=\"card\"><div class=\"label\">Review Queue</div><div class=\"value\">{_esc(ov['review_queue_entries'])}</div></div>\n"
        "</div>\n"
        f"<p><strong>By Type:</strong> {type_badges}<br>\n"
        f"<strong>By Project:</strong> {proj_badges}<br>\n"
        f"<strong>Lesson Roles:</strong> {role_badges}</p>\n"
        "<h2>Host Contributions</h2>\n"
        f"{host_html}\n"
        "<h2>Top Memories</h2>\n"
        "<h3>Most Used</h3>\n"
        f"{_html_memory_table(top['most_used'])}\n"
        "<h3>Most Linked</h3>\n"
        f"{_html_memory_table(top['most_linked'])}\n"
        "<h2>Health Hotspots</h2>\n"
        "<h3>High Failure</h3>\n"
        f"{_html_memory_table(hot['high_failure'])}\n"
        "<h3>Avoid Lessons</h3>\n"
        f"{_html_memory_table(hot['avoid_lessons'])}\n"
        "<h3>Expired Active</h3>\n"
        f"{_html_memory_table(hot['expired_active'])}\n"
        "<h3>Review Queue</h3>\n"
        f"{rq_html}\n"
        "</body>\n"
        "</html>\n"
    )

"""MCP server：所有 Agent 的唯一读写边界。

恰好 5 个 tool：memory_write / memory_search / memory_get / memory_link / memory_feedback。
memory_feedback 是一等公民——复利闭环依赖它。

所有 tool 声明 structured_output=False（单份序列化）：mcp 2.x 会从 `dict[str, Any]`
注解推断 outputSchema，结构化载荷与文本回退同时下发双份，撑大宿主上下文；
关闭后只走 text 一份 JSON，形状不变。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Callable

from mcp.server.mcpserver import MCPServer

from .embedding import auto_encoder
from .model import TYPE_SPEC
from .storage import MEMORY_TYPES, MemoryStore, default_root
from .storage.validation import ATTESTATION_WARNING, MAX_CONTENT_CHARS, normalize_agent_id

logger = logging.getLogger(__name__)

mcp = MCPServer("compound-memory")

# docstring 类型面从类型表单点生成（#46）：类型枚举与「建议带 key 的类型」
# 都源自 TYPE_SPEC——加类型只改表，工具描述自动跟上，不再手工维护第二份列表。
# f-string 不是 Constant 节点、编译器不会把它赋给 __doc__，故经模块级模板 +
# description= 显式传入，函数 __doc__ 同源赋值供内省/测试。
_TYPES_HINT = "|".join(MEMORY_TYPES)
_KEY_TYPES_HINT = "/".join(t for t, s in TYPE_SPEC.items() if s.key_conflicts)
_WRITE_DESCRIPTION = (
    f"Write a memory. type: {_TYPES_HINT}; source: writing agent id; ns: '_shared' or 'agent-<name>'. "
    f"key: stable id for {_KEY_TYPES_HINT} (enables conflict review). "
    "Write only stable facts (preferences, conventions, environment constraints, pitfalls), "
    "not session-temporary details; volatile status notes (in-progress work, remaining todos) "
    "either carry valid_until or stay out — a stale status memory is worse than none; "
    "prefer reusing an existing key over a new entry. "
    "valid_from/valid_until: optional ISO dates (YYYY-MM-DD) marking the fact's validity window — "
    "once valid_until has passed, the memory is excluded from search results but still readable "
    "via memory_get. project: optional lowercase-slug scope tag (lowercase alphanumeric segments "
    "joined by dashes) for workspace-specific memories — tagged memories are hidden from searches "
    "that do not pass the same project, while untagged (global) memories stay visible everywhere; "
    "declare your workspace project per the host usage rules and pass it on every write/search in "
    "that workspace. lesson_role: optional 'lesson' or 'avoid' (omit for an ordinary memory) — "
    "write a lesson as insight (or a steady decision) and an avoid as decision plus this field; "
    "do not invent a memory type or encode the role in the key. "
    "links may start with avoid:, fixes:, or contradicts: plus a target id or key; other link strings "
    "stay free-form. content is capped at "
    f"{MAX_CONTENT_CHARS} characters — longer payloads are rejected and nothing is written. "
    "Returns the stored memory; `conflict: true` means a different version with "
    "the same key exists and a review entry was queued."
)

_store: MemoryStore | None = None


def configure(
    root: Path | str | None = None,
    git: bool = True,
    git_probe: Callable[[], bool] | None = None,
    embedder: Callable[[list[str]], list[list[float]]] | None = None,
    agent_id: str | None = None,
) -> MemoryStore:
    global _store
    _store = MemoryStore(
        Path(root) if root is not None else default_root(),
        git=git,
        git_probe=git_probe,
        embedder=embedder,
        agent_id=agent_id,
    )
    return _store


def _store_or_configure() -> MemoryStore:
    if _store is None:
        configure()
    assert _store is not None
    return _store


@mcp.tool(structured_output=False, description=_WRITE_DESCRIPTION)
def memory_write(
    content: str,
    type: str,
    source: str,
    ns: str = "_shared",
    key: str | None = None,
    links: list[str] | None = None,
    valid_from: str | None = None,
    valid_until: str | None = None,
    project: str | None = None,
    lesson_role: str | None = None,
) -> dict[str, Any]:
    return _store_or_configure().write(
        content=content,
        type=type,
        source=source,
        ns=ns,
        key=key,
        links=links,
        valid_from=valid_from,
        valid_until=valid_until,
        project=project,
        lesson_role=lesson_role,
    )


memory_write.__doc__ = _WRITE_DESCRIPTION


DEFAULT_SEARCH_CONTENT_CHARS = 4000


@mcp.tool(structured_output=False)
def memory_search(
    query: str,
    ns: str | None = None,
    top_k: int = 5,
    include_neighbors: bool = True,
    reader: str | None = None,
    project: str | None = None,
    explain: bool = False,
    types: list[str] | None = None,
    lesson_role: str | None = None,
    max_content_chars: int | None = DEFAULT_SEARCH_CONTENT_CHARS,
) -> dict[str, Any]:
    """Search memories. Fuses lexical (BM25) and, when the vec extra + model are installed, vector (BGE) recall via RRF; otherwise falls back to lexical only. The response always includes `retrieval` `{mode, reason}`: mode is `vector` or `lexical`, and reason is set when the vector channel is off or the last recall failed (embedder-unavailable, engine-unavailable, or degraded) so a lexical-only fallback is visible without a separate tool. Each hit's 'similarity' field carries the normalized RRF fusion score (fused/rrf_max) in dual-channel mode, or the normalized BM25 score in lexical-only (linear) mode; per-hit rank components and the evidence summary come via explain=true. Sparse decision fields (`key`, `lesson_role`, `disputed: true` when a contradiction is pending) are included only when present. Content is capped at `max_content_chars` (default 4000; sets `truncated: true` and `content_chars` — call memory_get for full text). Confidence/recency/type act only as a small tie-break. Default scope is _shared PLUS your own private 'agent-<name>' namespace (when your identity is known via attested process id or explicit reader) — private hits surface automatically, no extra query needed. Pass ns explicitly ('_shared' or 'agent-<name>') to search a single namespace. project: your workspace project slug — results span global memories plus that project's; omit it and ONLY global (untagged) memories are returned (fail-closed: project memories never leak into general sessions). types: optional non-empty list of memory types to restrict hits (episode/fact/insight/skill/decision). lesson_role: optional 'lesson' or 'avoid' filter (excludes unlabeled memories). Each hit embeds up to 3 trimmed one-hop neighbors (active only, project-filtered; resolves avoid:/fixes:/contradicts: id links; not filtered by types/lesson_role) unless include_neighbors=False. explain: optional debugging carrier — pass true to attach a per-hit 'explain' object (lexical/vector rank, RRF score, prior term breakdown, retrieval channel) plus an 'evidence' summary line (outcome counts, last_verified, origin); omitted by default so the default hit shape stays unchanged. reader: your own source agent id — REQUIRED when ns is 'agent-<name>' (private namespace, readable only by its owner host). Returns {'hits': [...], 'count', 'retrieval'} sorted by score. Compounding rule: after actually adopting a hit, call memory_feedback (agent = your source id) — skipped feedbacks leave the store static."""
    store = _store_or_configure()
    hits = store.search(
        query=query,
        ns=ns,
        top_k=top_k,
        include_neighbors=include_neighbors,
        reader=reader,
        project=project,
        explain=explain,
        types=types,
        lesson_role=lesson_role,
        max_content_chars=max_content_chars,
    )
    return {"hits": hits, "count": len(hits), "retrieval": store.retrieval_status()}


@mcp.tool(structured_output=False)
def memory_get(mem_id: str, include_neighbors: bool = True, reader: str | None = None, project: str | None = None) -> dict[str, Any]:
    """Fetch a memory by id; one-hop link neighbors are included by default. reader: your own source agent id — required when the memory lives in a private 'agent-<name>' namespace (readable only by its owner host). project: your workspace project slug — get-by-id itself is always readable regardless of project, but embedded neighbors are filtered to global ones plus your project's. After adopting it, call memory_feedback (agent = your source id)."""
    return _store_or_configure().get(mem_id, include_neighbors=include_neighbors, reader=reader, project=project)


@mcp.tool(structured_output=False)
def memory_link(id_a: str, id_b: str, agent: str | None = None) -> dict[str, Any]:
    """Create a bidirectional link between two memories (compounding source #2: association). Both memories must live in the same namespace; cross-namespace links are rejected. Memories in a private 'agent-<name>' namespace accept links only from the owner (agent = your own source agent id)."""
    return _store_or_configure().link(id_a, id_b, agent=agent)


@mcp.tool(structured_output=False)
def memory_feedback(mem_id: str, agent: str, outcome: str = "success") -> dict[str, Any]:
    """Report feedback on a memory with an outcome (closes the compounding loop — call after actually adopting a memory). Every outcome advances uses and last_used. outcome: 'success' (default, the memory worked), 'failure' (it misled you — confidence drops 0.2, floor 0.05), 'contradiction' (you dispute it — confidence frozen and a review entry is queued pending adjudication), 'obsolete' (it is superseded — archived immediately), 'unknown' (records the event only: confidence does not move). Anything else is rejected. Success raises confidence (+0.1; extra +0.15 when a different agent validates for the first time). agent must be your own source agent id. Memories in a private 'agent-<name>' namespace accept feedback only from the owner (agent = 'agent-<name>' or '<name>'). Archiving is reversed on feedback (except outcome=obsolete, which archives instead)."""
    return _store_or_configure().feedback(mem_id, agent, outcome)


def main() -> None:
    agent_id = normalize_agent_id(os.environ.get("COMPOUND_MEMORY_AGENT_ID"))
    if _store is None:
        # 生产入口自动挂向量路（vec extra + 模型就绪才生效，否则降级纯词面）。
        # 宿主必须经 COMPOUND_MEMORY_AGENT_ID 注入进程身份。未设置或空白仍能跑：
        # MCP 工具不因此中断。启动日志与 stats.attestation 标明身份可被伪造（#57）。
        # 同一事实在 CLI stats / doctor 是退出码 1（共享部署的健康检查硬失败）。
        configure(embedder=auto_encoder(), agent_id=agent_id)
    if not agent_id:
        logger.warning("%s", ATTESTATION_WARNING)
    retrieval = _store_or_configure().retrieval_status()
    if retrieval["mode"] == "lexical":
        logger.warning(
            "vector recall unavailable (%s); search is lexical-only",
            retrieval["reason"],
        )
    mcp.run()


if __name__ == "__main__":
    main()

"""MemoryStore 组合点（facade，ADR 0003 终态）：机制件装配 + 动词目录。

机制五件（paths/files/gitlayer/locking/validation，#36）与动词
（读路径 stats/review/distill/search/indexing #37、写路径 writing/
lifecycle #38、只读编排 dream #69、显式 dream_apply #72）已全部外移，facade 只承载四块：构造装配（布局/索引/
写锁/git/嵌入/身份注入）、get 与 link 两个薄动词的方法体（ADR 0003
裁决 2：留层保「动词目录」可读性）、机制件与写核心的薄委托
（_write_new/_write_result/_archive/_move_to_active 等 tests 播种与
review/distill 动词 Deps 的触达面，勿当冗余删）、其余动词的一行转发。
门禁执行时序不动（参数型动词在方法入口、按 id 动词在锁内 find 后，
定义单点在 validation.py）。包级公开导入面见 __init__.py。
"""

from __future__ import annotations

import datetime as dt
import subprocess
import uuid
from collections.abc import Collection
from contextlib import AbstractContextManager, contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Iterator, overload

from ..index import Index
from ..liveness import ScanSnapshot, ScanWindow
from ..model import Memory
from ..review_queue import ReviewQueue
from ..vector_index import VectorIndex
from . import distill, dream as dream_mod, files, gate, gitlayer, indexing, lifecycle, locking, paths, review, search as search_mod, stats as stats_mod, validation, writing
from .files import _unlink_file
from .gitlayer import _git_available
from .locking import _Batch

# 同 id 已存在时的重试上限（#109）。正常 uuid4 一次就过；注入序列或极端碰撞才继续。
_ID_ATTEMPTS = 8


class MemoryStore:
    def __init__(
        self,
        root: Path | str,
        git: bool = True,
        clock: Callable[[], dt.date] = dt.date.today,
        remover: Callable[[Path], None] | None = None,
        git_probe: Callable[[], bool] | None = None,
        embedder: Callable[[list[str]], list[list[float]]] | None = None,
        agent_id: str | None = None,
    ) -> None:
        self.root = Path(root)
        self.ns_root = paths.ns_root(self.root)
        self.archive_root = paths.archive_root(self.root)
        self.index = Index(self.root, scan_pairs=self._scan_pairs)
        self.vector_index = VectorIndex(self.root, scan_pairs=self._scan_pairs, embedder=embedder)
        self._embedder = embedder
        self._review_queue = ReviewQueue(self.root / "review-queue.md", clock=clock)
        self.git_enabled = git and (git_probe or _git_available)()
        # git 仓库发现的天花板（防逃逸）语义见 gitlayer.git_env
        self._git_env = gitlayer.git_env(self.root)
        self._clock = clock
        self._remover = remover or _unlink_file
        # 进程侧身份证明：agent_id 非空时（宿主经 COMPOUND_MEMORY_AGENT_ID 注入），
        # 所有调用方自报身份（source/reader/agent）必须与其一致，缺省 reader 自动补真值。
        # 只由 server/cli 入口显式传入，store 自身不读环境变量（测试与库调用保持确定性）。
        self.agent_id = agent_id
        self._locking = locking.WriteLocker(self.root)  # 写锁 + batch 协调状态单点
        # 读动词内的 scan 共享窗口（#41：词法/向量对账共享一遍 scan；search 开启，
        # 显式 rebuild 与写路径恒 fresh——见 indexing.scan_pairs）
        self._scan_window = ScanWindow()
        # 离线只读编排（dream / maintain / stats）的扫描快照；退出上下文或任意写操作即清空
        self._scan_snapshot = ScanSnapshot((self.ns_root, self.archive_root))
        self._ensure_layout()
        if self.git_enabled and not (self.root / ".git").exists():
            # init commit 仅限首次创建：__init__ 在每次 CLI/MCP 启动都会执行，
            # 无条件 add -A + commit 会把带外手编的文件吞进误导性的 "init" 提交
            gitlayer.init_commit(self._git)
        elif self.git_enabled:
            self._recover_orphan_changes()

    def today(self) -> str:
        """当前日期（ISO，注入 clock 的公开出口）：created 缺省、抽取清单等消费。"""
        return self._clock().isoformat()

    def _new_id(self) -> str:
        """分配未占用的记忆 id。须在写锁内调用（唯一调用点 write_new 已持锁）。

        形状是 ``YYYYMMDD_`` + 完整 uuid4 hex（32）。同日 6 hex 只有 24 bit，
        生日碰撞会覆盖已有文件，跨目录同名还会让 find 与向量索引（mem_id 主键）
        歧义（#109）。已占用则换下一个；尝试耗尽抛 ValueError，绝不覆盖。
        存量 ``YYYYMMDD_`` + 6 hex 不经这里生成，find 仍按文件名读取。
        """
        prefix = self._clock().strftime("%Y%m%d")
        for _ in range(_ID_ATTEMPTS):
            candidate = f"{prefix}_{uuid.uuid4().hex}"
            if not files.id_exists(candidate, self.root):
                return candidate
        raise ValueError(
            f"memory id collision: no unused id after {_ID_ATTEMPTS} attempts"
        )

    # ---------- 批式落库通道（协调体归机制件 locking） ----------

    @contextmanager
    def batch(self, message: str | None = None) -> Iterator[_Batch]:
        """批量落库的正门：逐条校验照走、commit 与索引落盘收拢批尾（灌库/蒸馏用）。

        - 每条 write 照常逐条校验并立即落盘（写穿），校验语义与单条 write 完全一致；
          变化只在提交粒度：批尾一次索引 flush（词法落盘一次、向量一次性批量编码）
          + 一次 git commit。逐条 write 的每条全量重写 tokens.json 是 O(n²) 的来源。
        - 失败语义「落地即已提交」：批内异常时已写入条目照常 flush + commit
          （消息注明 partial）后原样上抛——不存在静默半提交。
        - 批内可见性无承诺：同进程词面读经内存索引可能看到已写入条目，向量路与
          跨进程读要等批尾 flush——需要一致快照的调用方不要在批内检索。
        - 嵌套 batch 是调用方错误（ValueError）；feedback/link 等动词的 commit
          在批内同样延迟（_commit 单点拦截），各动词无需批式特化版本。
        """
        self._scan_snapshot.invalidate()
        try:
            with self._locking.batch(message, self.index, self.vector_index, self._commit) as handle:
                yield handle
        finally:
            self._scan_snapshot.invalidate()

    # ---------- 跨进程写锁（机制件 locking 的薄委托） ----------

    @contextmanager
    def _write_lock(self) -> Iterator[None]:
        self._scan_snapshot.invalidate()
        with self._locking.write_lock():
            try:
                yield
            finally:
                self._scan_snapshot.invalidate()

    @property
    def _write_lock_depth(self) -> int:
        # 测试缝保留：锁重入深度的可观测出口（git_durability 的 TOCTOU 探针读它）
        return self._locking.lock_depth

    # ---------- 布局 / git（机制件 paths/gitlayer 的薄委托） ----------

    def _ensure_layout(self) -> None:
        paths.ensure_layout(self.root)

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return gitlayer.run(self.root, self._git_env, args, check=check)

    def _git_retry(self, *args: str) -> subprocess.CompletedProcess[str]:
        return gitlayer.retry(self._git, *args)

    def _recover_orphan_changes(self) -> None:
        gitlayer.recover_orphan_changes(self._git, self._write_lock, self._commit)

    def _commit(self, message: str) -> None:
        gitlayer.commit(self._git, message, enabled=self.git_enabled, defer=self._locking.defer_commit)

    # ---------- 文件 IO（机制件 files/paths 的薄委托） ----------

    def _active_path(self, mem: Memory) -> Path:
        return paths.active_path(self.root, mem)

    def _archive_path(self, mem: Memory) -> Path:
        return paths.archive_path(self.root, mem)

    def _save(self, mem: Memory) -> None:
        self._scan_snapshot.invalidate()
        files.save(mem, self.root)

    @staticmethod
    def parse(path: Path) -> Memory:
        return files.parse(path)

    def _parse_for_scan(self, path: Path) -> Memory | None:
        return files.parse_for_scan(path)

    def scan_snapshot(self) -> ScanSnapshot:
        """只读离线扫描快照上下文（dream / maintain / stats 共用，嵌套可重入）。"""
        return self._scan_snapshot

    def _scan_parsed(self, base: Path) -> Iterator[tuple[Memory, Path]]:
        if self._locking.lock_depth > 0:
            return files.scan_parsed(base)
        return self._scan_snapshot.scan(base, files.scan_parsed)

    def find(self, mem_id: str) -> Memory | None:
        return files.find(mem_id, self.root)

    # ---------- 公开接口 ----------
    #
    # 接口错误约定（单一定义，adapter 各翻译一次）：
    # - 调用方错误（参数非法 / 越权写命名空间 / 自链接）⇒ 抛 ValueError / PermissionError；
    # - 写锁获取失败 ⇒ WriteLockError（拒绝无锁写入）；锁文件创建失败仍降级并 warning；
    # - 目标记忆不存在 ⇒ 正常返回 {"found": False}——所有按 id 的动词恒含 found 键。

    @staticmethod
    def _check_ns(ns: str) -> None:
        validation.check_ns(ns)

    @staticmethod
    def _check_ns_owner(ns: str, identity: str | None, role: str = "reader") -> None:
        validation.check_ns_owner(ns, identity, role)

    @overload
    def _resolve_identity(self, value: str, role: str) -> str: ...

    @overload
    def _resolve_identity(self, value: None, role: str) -> str | None: ...

    def _resolve_identity(self, value: str | None, role: str) -> str | None:
        return validation.resolve_identity(value, role, self.agent_id)

    def write(
        self,
        content: str,
        type: str,
        source: str,
        ns: str = "_shared",
        key: str | None = None,
        links: list[str] | None = None,
        created: str | None = None,
        confidence: float | None = None,
        origin: str | None = None,
        valid_from: str | None = None,
        valid_until: str | None = None,
        evidence: dict[str, Any] | None = None,
        project: str | None = None,
        lesson_role: str | None = None,
    ) -> dict[str, Any]:
        """写动词（WritingDeps 镜像它）。evidence 仅蒸馏落库传显式零块（ADR-0008），
        普通写保持 None（无证据块，惰性迁移面）。lesson_role 缺省即普通记忆（#78）。"""
        return writing.write(
            self, content, type, source, ns, key, links, created, confidence, origin,
            valid_from, valid_until, evidence, project, lesson_role,
        )

    def _write_new(
        self,
        content: str,
        type: str,
        source: str,
        ns: str,
        key: str | None,
        links: list[str] | None,
        created: str | None,
        confidence: float | None,
        origin: str | None,
        valid_from: str | None = None,
        valid_until: str | None = None,
        evidence: dict[str, Any] | None = None,
        project: str | None = None,
        lesson_role: str | None = None,
    ) -> tuple[Memory, Memory | None]:
        """落库核心（write/batch/distill_apply/tests 四方共用）。"""
        return writing.write_new(
            self, content, type, source, ns, key, links, created, confidence, origin,
            valid_from, valid_until, evidence, project, lesson_role,
        )

    @staticmethod
    def _write_result(mem: Memory, conflict_with: Memory | None) -> dict[str, Any]:
        return writing.write_result(mem, conflict_with)

    def get(
        self, mem_id: str, include_neighbors: bool = True, reader: str | None = None, project: str | None = None
    ) -> dict[str, Any]:
        """按 id 读恒可读（显式寻址不受限：valid_until 与 project 都不影响 get 本体）；
        邻居带出走单点 search_mod.active_neighbors（ADR-0010 过滤面边界）：过期邻居
        不展开正文（id 仍在 links），归档邻居保留（溯源面：蒸馏产物带出归档源，
        test_distill 钉）；project 适用性按读方滤除（与 ns 脱敏先例同型——否则旁路泄漏）。"""
        validation.check_project(project)  # 拼错的 slug 响亮报错，不静默当全局
        mem, _reader = gate.load_for_read(self, mem_id, reader)
        if mem is None:
            return {"found": False}
        result = asdict(mem)
        result["found"] = True
        if mem.id in self._review_queue.pending_contradictions():
            result["disputed"] = True
        # links 输出同 ns 脱敏：跨 ns 遗留链（含 avoid:/fixes:/contradicts: 前缀）
        # 不把对侧 id 暴露给本侧读者（与邻居召回同规则）
        same_ns_links: list[str] = []
        for l in mem.links:
            parsed_link = distill.parse_lesson_link(l)
            target_id = parsed_link[1] if parsed_link is not None else l
            t = self.find(target_id)
            if t is None or t.ns == mem.ns:
                same_ns_links.append(l)
        result["links"] = same_ns_links
        if include_neighbors and mem.links:
            # 邻居活性走 active_neighbors → is_retrievable。include_archived=True
            # 是 get 的显式寻址/溯源面语义（归档邻居带出，蒸馏溯源 test_distill 钉）
            neighbors = [
                asdict(n)
                for n in search_mod.active_neighbors(
                    self, mem.id, {mem.ns}, self._clock(), project, include_archived=True
                )
            ]
            result["neighbors"] = neighbors
        return result

    def feedback(self, mem_id: str, agent: str, outcome: str = "success") -> dict[str, Any]:
        """证据反馈（ADR-0007 折算表）：outcome 缺省 success——老调用方零破坏。"""
        return lifecycle.feedback(self, mem_id, agent, outcome)

    def link(self, id_a: str, id_b: str, agent: str | None = None) -> dict[str, Any]:
        """双向关联两条记忆（复利来源②）。跨 ns 禁止（ValueError）；同 ns 私有记忆
        仅属主可连（agent 参数，与 feedback 同规——D1/#34：link 是最后一个无身份
        写入口，按 id 动词在锁内 find 后过门）；_shared 无需身份。"""
        with gate.open_pair_for_write(self, id_a, id_b, agent, role="agent") as (
            mem_a,
            mem_b,
            missing,
            _agent,
        ):
            if missing:
                return {"found": False, "missing": missing}
            assert mem_a is not None and mem_b is not None
            if id_b not in mem_a.links:
                mem_a.links.append(id_b)
            if id_a not in mem_b.links:
                mem_b.links.append(id_a)
            self._save(mem_a)
            self._save(mem_b)
            self._commit(f"link {id_a} <-> {id_b}")
        return {"found": True, "a": id_a, "b": id_b, "links": mem_a.links}

    def search(
        self,
        query: str,
        ns: str | None = None,
        top_k: int = 5,
        include_neighbors: bool = True,
        reader: str | None = None,
        project: str | None = None,
        explain: bool = False,
        types: Collection[str] | str | None = None,
        lesson_role: str | None = None,
        max_content_chars: int | None = None,
    ) -> list[dict[str, Any]]:
        return search_mod.search(
            self,
            query,
            ns,
            top_k,
            include_neighbors,
            reader,
            project,
            explain,
            types,
            lesson_role,
            max_content_chars,
        )

    def explain(self, mem_id: str, reader: str | None = None) -> dict[str, Any]:
        """按 id 证据视图（ADR-0008 展示边界/#44）：证据计数 + 跨宿主验证明细 +
        派生标记 + 当前 conf。读路径零提交；门禁同 get（私有 ns 仅属主）。
        入口仅 store + CLI——MCP 恰好 5 tool 红线不动，get 不扩 explain 参数。"""
        return search_mod.explain(self, mem_id, reader)

    # ---------- 衰减 / 归档 / 复活（动词件 lifecycle.py） ----------

    def decay_sweep(self) -> list[str]:
        return lifecycle.decay_sweep(self)

    def revive(self, mem_id: str, reader: str | None = None) -> dict[str, Any]:
        return lifecycle.revive(self, mem_id, reader=reader)

    def forget(self, mem_id: str, agent: str, reason: str | None = None) -> dict[str, Any]:
        """终态遗忘（ADR-0009/#48，lifecycle 动词）：文件物理移出 + 单条 forget
        提交留痕，内容仅存 git 历史；不存在/已遗忘返回 {"found": False}（幂等）。
        入口仅 store + CLI——MCP 恰好 5 tool 红线不动。"""
        return lifecycle.forget(self, mem_id, agent, reason)

    def _archive(self, mem: Memory) -> None:
        """归档薄委托：review/distill 的 Deps 与 tests 播种触达面。"""
        self._scan_snapshot.invalidate()
        return lifecycle.archive(self, mem)

    def _move_to_active(self, mem: Memory) -> None:
        """复活搬移薄委托：feedback/revive 经属性查找回跳。"""
        self._scan_snapshot.invalidate()
        return lifecycle.move_to_active(self, mem)

    # ---------- 蒸馏（确定性段；判断/摘要交调用方 Agent，CONTEXT.md: Distillation） ----------

    def distill_plan(
        self,
        window_days: int = 30,
        min_uses: int = 1,
        min_confidence: float = 0.5,
        ns: str = "_shared",
        reader: str | None = None,
    ) -> dict[str, Any]:
        return distill.distill_plan(self, window_days, min_uses, min_confidence, ns, reader)

    def distill_apply(
        self,
        content: str,
        type: str,
        source: str,
        source_ids: list[str],
        ns: str = "_shared",
        key: str | None = None,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """蒸馏落库（batch/write 经属性查找）。"""
        return distill.distill_apply(self, content, type, source, source_ids, ns, key, confidence)

    def dream(
        self,
        window_days: int = 30,
        min_uses: int = 1,
        min_confidence: float = 0.5,
        ns: str = "_shared",
        reader: str | None = None,
    ) -> dict[str, Any]:
        """只读离线编排（#69，dream 动词）：distill_plan + 衰减计数 + stats 快照。

        入口仅 store + CLI——MCP 恰好 5 tool 红线不动。不归档、不 distill_apply、
        不 forget、不写 feedback。写盘入口是 dream_apply。
        """
        return dream_mod.dream(self, window_days, min_uses, min_confidence, ns, reader)

    def dream_proposals(
        self,
        ns: str = "_shared",
        reader: str | None = None,
    ) -> list[dict[str, Any]]:
        """候选合并包（#97）。只计算 dream-apply 动作列表，不写文件、不落库。

        CLI `dream --propose` 才把返回值写到 distill/dream-proposals.json。
        默认 dream() 不调用这里。
        """
        return dream_mod.dream_proposals(self, ns, reader)

    def dream_apply(
        self,
        actions: list[Any],
        source: str,
        window_days: int = 30,
        min_uses: int = 1,
        min_confidence: float = 0.5,
        ns: str = "_shared",
        reader: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """显式半自动落库（#72）。只转发 dream_apply；落库仍是 distill_apply。

        入口仅 store + CLI——MCP 恰好 5 tool 红线不动。dream 本身保持只读。
        """
        return dream_mod.dream_apply(
            self,
            actions,
            source,
            window_days,
            min_uses,
            min_confidence,
            ns,
            reader,
            dry_run,
        )

    # ---------- 索引（可重建缓存；机制在 index.Index 与 vector_index.VectorIndex） ----------

    def _active_rel(self, mem: Memory) -> str:
        return paths.active_rel(self.root, mem)

    def _sync_indexes(self, mem: Memory, rel_path: str) -> None:
        """索引收口薄委托：全部写路径经此收口（不变量的物理单点在 indexing.py）。"""
        indexing.sync_indexes(self, mem, rel_path)

    def _scan_pairs(self) -> list[tuple[Memory, str]]:
        """索引扫描薄委托：构造注入回调 + tests 触达面。"""
        return indexing.scan_pairs(self)

    def rebuild_index(self) -> dict[str, Any]:
        return indexing.rebuild_index(self)

    def lexical_candidates(
        self, q_tokens: list[str], nss: set[str], reader: str | None = None,
        project: str | None = None,
    ) -> list[Memory]:
        """公开词面候选正门（extraction 复述标注走它）。"""
        return search_mod.lexical_candidates(self, q_tokens, nss, reader=reader, project=project)

    # ---------- 冲突 / 统计 ----------

    def _find_by_key(self, ns: str, mtype: str, key: str, exclude_content: str) -> Memory | None:
        """key 冲突域查找薄委托：_write_new 在用。"""
        return review.find_by_key(self, ns, mtype, key, exclude_content)

    def review_queue(self) -> list[str]:
        return review.review_queue(self)

    def review_resolve(
        self,
        ids: list[str] | None = None,
        all: bool = False,
        reader: str | None = None,
        uphold: bool = False,
    ) -> dict[str, Any]:
        """冲突/争议裁决登记（uphold=维持：ADR-0007 contradiction 裁决二选之一）。"""
        return review.review_resolve(self, ids=ids, all=all, reader=reader, uphold=uphold)

    def retrieval_status(self) -> dict[str, Any]:
        """向量路是否在生效（#60）。stats 与 MCP memory_search 共用，不扫库。"""
        return self.vector_index.retrieval_status()

    def stats(self) -> dict[str, Any]:
        return stats_mod.stats(self)

    def git_log(self, limit: int = 5) -> list[str]:
        return gitlayer.log_lines(self._git, limit, self.git_enabled)

"""缓存活性共享探测与 scan 共享窗口：Index 与 VectorIndex「带外增删」协议
与「对账 scan」的单一定义点。

历史教训：两级目录 mtime 探测曾在两个缓存里各复制一份，词面侧副本循环
错位（type_dirs 在 ns 循环内赋值、循环外消费），非最后 ns 的带外新增永久
隐形，空 ns 目录还会 UnboundLocalError——活性协议因此收拢到这里。

不做「缓存未变即未 stale」的短路：手编已有文件只动目录 mtime 不动缓存，
短路会漏检；显式 rebuild 由调用方负责。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from types import TracebackType

from .model import Memory


def dirs_newer_than(ns_root: Path, stamp: int) -> bool:
    """ns/type 两级目录任一 mtime 晚于 stamp 即 True（带外新增/删除会更新父目录 mtime）。

    遍历按名字排序（确定性行为，测试可控）；OSError 逐目录降级 continue——
    单个目录 stat 失败不放大成探测整体失败（检索降级不报错）；ns_root 缺失
    或不可读 ⇒ False。
    """
    try:
        ns_dirs = sorted(d for d in ns_root.iterdir() if d.is_dir())
    except OSError:
        return False
    for ns_dir in ns_dirs:
        try:
            if ns_dir.stat().st_mtime_ns > stamp:
                return True
            type_dirs = [d for d in ns_dir.iterdir() if d.is_dir()]
        except OSError:
            continue
        for t_dir in type_dirs:
            try:
                if t_dir.stat().st_mtime_ns > stamp:
                    return True
            except OSError:
                continue
    return False


class ScanWindow:
    """一次公开读动词内的 scan_pairs 共享窗口（#41 共享 scan）。

    读路径的两份缓存（Index / VectorIndex）各自对账时都要 scan_pairs
    （全库 rglob + parse），同一动词内的第二遍是纯重复——万条库一遍 scan
    就是秒级。窗口由公开检索动词开启（open），窗口内的 scan 复用同一份
    结果；窗口外（显式 rebuild、写路径保活）恒走 fresh scan——手编内容后
    的 rebuild 补救不能吃缓存 scan（手编不改目录 mtime，缓存 scan 探测不到）。

    返回同一 list 对象：两份缓存对账只迭代不修改（谁要修改谁先 copy）。
    """

    def __init__(self) -> None:
        self._pairs: list[tuple[Memory, str]] | None = None

    def open(self) -> None:
        """开新窗口：上一窗口的 scan 结果不复用（跨读动词的磁盘变更不可见）。"""
        self._pairs = None

    def pairs(self, scan: Callable[[], list[tuple[Memory, str]]]) -> list[tuple[Memory, str]]:
        """窗口内取 scan 结果：首次调用执行 scan 并暂存，后续直接复用。"""
        if self._pairs is None:
            self._pairs = scan()
        return self._pairs


class ScanSnapshot:
    """只读离线命令的扫描快照上下文（dream / maintain / stats 共享扫描）。

    与 ScanWindow 同源：仅在显式只读上下文内生效、退出最外层上下文或遇到任意
    写操作立即清空缓存。首次扫描根（ns_root 或 archive_root）或其子目录时，
    按排序路径顺序物理扫描整棵根树并缓存 (Memory, Path) 列表；后续对同根或
    命名空间子目录的扫描直接按路径前缀过滤，不重复读盘与解析 YAML。
    """

    def __init__(self, roots: Sequence[Path] = ()) -> None:
        self._roots: tuple[Path, ...] = tuple(roots)
        self._depth: int = 0
        self._entries: dict[Path, list[tuple[Memory, Path]]] = {}

    @property
    def active(self) -> bool:
        return self._depth > 0

    def __enter__(self) -> ScanSnapshot:
        self._depth += 1
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self._depth = max(0, self._depth - 1)
        if self._depth == 0:
            self._entries.clear()

    def invalidate(self) -> None:
        """立即清空缓存条目（写动词或显式失效时调用，防止旧快照跨写泄漏）。"""
        self._entries.clear()

    def _match_root(self, base: Path) -> Path | None:
        for root in self._roots:
            if base == root or base.is_relative_to(root):
                return root
        return None

    def scan(
        self,
        base: Path,
        scanner: Callable[[Path], Iterator[tuple[Memory, Path]]],
    ) -> Iterator[tuple[Memory, Path]]:
        """上下文外直通 scanner；上下文内按根缓存并按路径前缀过滤，保持排序不变。"""
        if self._depth <= 0:
            return scanner(base)
        root = self._match_root(base)
        if root is None:
            return scanner(base)
        entries = self._entries.get(root)
        if entries is None:
            entries = list(scanner(root))
            self._entries[root] = entries
        if base == root:
            return iter(entries)
        return (pair for pair in entries if pair[1].is_relative_to(base))


def open_scan_snapshot(store: object) -> AbstractContextManager[object]:
    """若 store 提供 scan_snapshot() 则进入快照上下文，否则回退 nullcontext。

    保持 DreamDeps / StatsDeps / _MaintainStore 向后兼容，测试替身无需实现快照。
    """
    factory = getattr(store, "scan_snapshot", None)
    if callable(factory):
        ctx = factory()
        if isinstance(ctx, AbstractContextManager):
            return ctx
    return nullcontext()

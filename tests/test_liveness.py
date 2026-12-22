"""liveness 共享探测的单元测试：Index 与 VectorIndex 的带外增删协议单点。

测试编码"为什么重要"：活性协议曾因两个缓存各自复制而漂移出真 bug（词面侧
循环错位，非最后 ns 的带外新增永久隐形）。协议收拢一处后，判定语义只在这里
用 os.utime 确定性钉死——不依赖真实墙钟与文件系统遍历序，两个缓存的读路径
自愈共用这一份判定。
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Callable

from compound_memory.liveness import ScanSnapshot, ScanWindow, dirs_newer_than, open_scan_snapshot
from compound_memory.model import Memory

STAMP = 1_000_000_000_000  # 任意基准 stamp；新旧关系由 os.utime 注入，不依赖真实时钟
# 新旧差用 1µs：Windows FILETIME 以 100ns 为粒度，10ns 的差会被截断回同
# 一 tick（STAMP+10 截断后恰等于 STAMP，「严格晚于」判定失效）——差值取
# 100ns 整数倍即可跨平台稳定（#55 Windows CI 实证）。


def _touch(path: Path, mtime_ns: int) -> None:
    os.utime(path, ns=(mtime_ns, mtime_ns))


def _make_tree(ns_root: Path, layout: dict[str, list[str]]) -> None:
    """按 {ns: [type, ...]} 建 ns/type 两级目录树。"""
    for ns, types in layout.items():
        for t in types:
            (ns_root / ns / t).mkdir(parents=True, exist_ok=True)


def _all_older(ns_root: Path, layout: dict[str, list[str]]) -> None:
    """整棵树（含 ns_root）都拨到 stamp 之前。"""
    _touch(ns_root, STAMP - 1_000)
    for ns, types in layout.items():
        _touch(ns_root / ns, STAMP - 1_000)
        for t in types:
            _touch(ns_root / ns / t, STAMP - 1_000)


class TestDirsNewerThan:
    def test_type_dir_newer_in_first_namespace_returns_true(self, tmp_path: Path):
        """回归钉（漂移 bug 的最小复现）：只有排序靠前的 ns 的 type 目录晚于
        stamp ⇒ True。旧词面实现循环错位，只检查最后一个 ns 的 type 目录，
        这里会错判 False；探测按名字排序遍历，用例与遍历序解耦。"""
        ns_root = tmp_path / "namespaces"
        layout = {"ns_a": ["episode"], "ns_b": ["fact"]}
        _make_tree(ns_root, layout)
        _all_older(ns_root, layout)
        _touch(ns_root / "ns_a" / "episode", STAMP + 1_000)
        assert dirs_newer_than(ns_root, STAMP) is True

    def test_type_dir_newer_in_second_namespace_returns_true(self, tmp_path: Path):
        """对称形态：靠后的 ns 更新同样检出（防止修复退化为只查第一个）。"""
        ns_root = tmp_path / "namespaces"
        layout = {"ns_a": ["episode"], "ns_b": ["fact"]}
        _make_tree(ns_root, layout)
        _all_older(ns_root, layout)
        _touch(ns_root / "ns_b" / "fact", STAMP + 1_000)
        assert dirs_newer_than(ns_root, STAMP) is True

    def test_ns_dir_itself_newer_returns_true(self, tmp_path: Path):
        """新增整个 ns 目录（新宿主首次写入）只动 ns_root 与 ns 目录自身。"""
        ns_root = tmp_path / "namespaces"
        _make_tree(ns_root, {"ns_a": ["episode"]})
        _all_older(ns_root, {"ns_a": ["episode"]})
        _touch(ns_root / "ns_a", STAMP + 1_000)
        assert dirs_newer_than(ns_root, STAMP) is True

    def test_nothing_newer_returns_false(self, tmp_path: Path):
        ns_root = tmp_path / "namespaces"
        layout = {"ns_a": ["episode"], "ns_b": ["fact"]}
        _make_tree(ns_root, layout)
        _all_older(ns_root, layout)
        assert dirs_newer_than(ns_root, STAMP) is False

    def test_empty_ns_root_returns_false(self, tmp_path: Path):
        """回归钉：旧词面实现此处 type_dirs 未绑定直接 UnboundLocalError。"""
        ns_root = tmp_path / "namespaces"
        ns_root.mkdir()
        assert dirs_newer_than(ns_root, STAMP) is False

    def test_missing_ns_root_returns_false(self, tmp_path: Path):
        assert dirs_newer_than(tmp_path / "namespaces", STAMP) is False

    def test_ns_root_is_file_returns_false(self, tmp_path: Path):
        ns_root = tmp_path / "namespaces"
        ns_root.write_text("not a dir", encoding="utf-8")
        assert dirs_newer_than(ns_root, STAMP) is False


ScanFn = Callable[[], list[tuple[Memory, str]]]


def make_scan(calls: list[int]) -> ScanFn:
    """计数 scan：每次调用记一笔，返回固定单条 pairs。"""

    def scan() -> list[tuple[Memory, str]]:
        calls.append(1)
        return [(Memory(id="m", ns="_shared", type="fact", source="t", created="2026-01-01", content="x"), "r")]

    return scan


class TestScanWindow:
    """读动词内的 scan 共享窗口（#41）：词法/向量对账共享一遍 scan 的协议单点。

    钉三件事：窗口内第二次取不重扫（共享的本体）；open 开新窗口后不复用
    （跨读动词的磁盘变更不可见）；窗口外首取恒 fresh。计数器即「scan 发生
    过几次」的可观测面——对账共享的正确性基准是调用次数，不是结果内容。
    """

    def _window_with_counter(self) -> tuple[ScanWindow, list[int], ScanFn]:
        calls: list[int] = []
        win = ScanWindow()
        scan: ScanFn = make_scan(calls)
        return win, calls, scan

    def test_second_call_within_window_reuses_scan(self):
        win, calls, scan = self._window_with_counter()
        first = win.pairs(scan)
        assert win.pairs(scan) is first  # 同一对象：两份缓存对账共用一遍 scan
        assert sum(calls) == 1

    def test_open_resets_window(self):
        win, calls, scan = self._window_with_counter()
        win.pairs(scan)
        win.open()
        win.pairs(scan)
        assert sum(calls) == 2  # 新窗口不复用上一窗口的 scan

    def test_returns_same_list_object_not_a_copy(self):
        """消费方（两份缓存对账）只迭代不修改的前提：窗口交出的是同一份引用。"""
        win, _, scan = self._window_with_counter()
        assert win.pairs(scan) is win.pairs(scan)


class TestScanSnapshot:
    """只读离线扫描快照的协议单点测试：根缓存、子目录前缀过滤、嵌套与失效。"""

    def _mem(self, mem_id: str, ns: str) -> Memory:
        return Memory(id=mem_id, ns=ns, type="fact", source="t", created="2026-01-01", content="x")

    def test_inactive_snapshot_passes_through_without_caching(self, tmp_path: Path):
        ns_root = tmp_path / "namespaces"
        snap = ScanSnapshot((ns_root,))
        calls: list[Path] = []
        p1 = ns_root / "_shared" / "fact" / "m1.md"

        def scanner(base: Path) -> Iterator[tuple[Memory, Path]]:
            calls.append(base)
            yield self._mem("m1", "_shared"), p1

        assert list(snap.scan(ns_root, scanner)) == [(self._mem("m1", "_shared"), p1)]
        assert list(snap.scan(ns_root, scanner)) == [(self._mem("m1", "_shared"), p1)]
        assert calls == [ns_root, ns_root]

    def test_caches_root_filters_subdirs_and_avoids_prefix_collision(self, tmp_path: Path):
        ns_root = tmp_path / "namespaces"
        archive_root = tmp_path / "archive"
        snap = ScanSnapshot((ns_root, archive_root))
        entries = [
            (self._mem("m1", "ns_a"), ns_root / "ns_a" / "fact" / "m1.md"),
            (self._mem("m2", "ns_a"), ns_root / "ns_a" / "fact" / "m2.md"),
            (self._mem("m3", "ns_ab"), ns_root / "ns_ab" / "fact" / "m3.md"),
        ]
        calls: list[Path] = []

        def scanner(base: Path) -> Iterator[tuple[Memory, Path]]:
            calls.append(base)
            for mem, path in entries:
                if path.is_relative_to(base):
                    yield mem, path

        with snap:
            # First scan on a subdirectory still populates the root cache once
            sub_a = list(snap.scan(ns_root / "ns_a", scanner))
            full = list(snap.scan(ns_root, scanner))
            sub_ab = list(snap.scan(ns_root / "ns_ab", scanner))
            unknown = list(snap.scan(tmp_path / "other", scanner))

        assert [m.id for m, _ in sub_a] == ["m1", "m2"]
        assert [m.id for m, _ in full] == ["m1", "m2", "m3"]
        assert [m.id for m, _ in sub_ab] == ["m3"]
        assert unknown == []
        assert calls == [ns_root, tmp_path / "other"]

    def test_reentrant_context_clears_only_on_outermost_exit_and_invalidate(self, tmp_path: Path):
        ns_root = tmp_path / "namespaces"
        snap = ScanSnapshot((ns_root,))
        calls: list[Path] = []
        p1 = ns_root / "_shared" / "fact" / "m1.md"

        def scanner(base: Path) -> Iterator[tuple[Memory, Path]]:
            calls.append(base)
            yield self._mem("m1", "_shared"), p1

        with snap:
            assert snap.active
            list(snap.scan(ns_root, scanner))
            with snap:
                list(snap.scan(ns_root / "_shared", scanner))
            assert snap.active
            list(snap.scan(ns_root, scanner))
            assert len(calls) == 1
            snap.invalidate()
            list(snap.scan(ns_root, scanner))
            assert len(calls) == 2

        assert not snap.active
        with snap:
            list(snap.scan(ns_root, scanner))
        assert len(calls) == 3

    def test_open_scan_snapshot_supports_doubles_without_snapshot(self, tmp_path: Path):
        class _Double:
            pass

        with open_scan_snapshot(_Double()):
            pass

        ns_root = tmp_path / "namespaces"
        snap = ScanSnapshot((ns_root,))

        class _StoreLike:
            def scan_snapshot(self) -> ScanSnapshot:
                return snap

        with open_scan_snapshot(_StoreLike()):
            assert snap.active
        assert not snap.active

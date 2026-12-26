"""写锁与批式落库协调（机制件，#36 片 e）：跨进程互斥、重入、批式收尾。

单一定义点：写锁语义（跨进程互斥/重入/失败语义）与 batch 协调（嵌套拒绝、
批内 commit 延迟计数、批尾 flush+commit 收尾）都在本模块；状态归
WriteLocker 对象，facade 持有并委托。

平台语义（#55 / #58）：POSIX 走 flock（阻塞直至获得锁）。Windows 走 msvcrt
字节范围锁（1 字节 @ 偏移 0），LK_NBLCK 自管轮询，超过
LOCK_ACQUIRE_TIMEOUT_S 抛 OSError。两种「加锁系统调用失败」都 fail-closed：
WriteLockError，拒绝无锁写入。只有锁文件本身创建失败（文件系统不让放
.lock）才降级无锁并 warning——那是锁机制不可用，不是争锁超时。

同进程互斥（#107）：先拿进程内 RLock，再谈 flock。lock_depth / batch_depth /
batch_ops 是线程本地的——只加一把共享 RLock、深度仍放在实例上时，等待线程
会把别人的 lock_depth>0 当成自己的重入，跳过 flock。同线程的 batch 重入仍
走深度直通，避免对同一把锁再 open 一次（新 fd 的 flock 会自锁）。
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, Protocol

logger = logging.getLogger(__name__)

# Windows 没有无限阻塞的字节范围锁；轮询上界后拒绝写入，而不是无锁继续（#58）。
LOCK_ACQUIRE_TIMEOUT_S = 30.0
LOCK_POLL_S = 0.05


class WriteLockError(Exception):
    """已尝试加锁但未获得：调用方必须看到失败，不能无锁写入。"""


def _spin_until_locked(
    lock: Callable[[], None],
    *,
    sleep: Callable[[float], None],
    monotonic: Callable[[], float],
    timeout: float,
    poll: float,
) -> None:
    """反复调用 lock() 直到成功；每次 OSError 视为「仍被占用」。

    超过 timeout 再抛 OSError（调用方 fail-closed）。clock/sleep 可注入，
    超时路径不依赖真实等待。"""
    deadline = monotonic() + timeout
    while True:
        try:
            lock()
            return
        except OSError:
            if monotonic() >= deadline:
                raise OSError(f"timed out after {timeout:.0f}s waiting for the write lock")
            sleep(poll)


def _try_lock_exclusive(fd: int) -> None:
    """单次非阻塞独占尝试。失败抛 OSError（POSIX EAGAIN / Windows 锁占用）。

    doctor 用它，避免健康检查走上 write_lock 的阻塞或 30 秒轮询。
    """
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _lock_exclusive(fd: int) -> None:
    """fd 上的跨进程独占锁：POSIX 走 flock，Windows 走 msvcrt 字节范围锁（#55）。

    msvcrt.locking 锁「当前位置起的 n 字节」，故先 seek 到 0；锁定范围与解锁
    必须同 fd 同偏移同长度配对（见 _unlock_fd）。争锁超时抛 OSError，由
    write_lock 转成 WriteLockError（#58：不再降级无锁写入）。
    POSIX 写路径保持阻塞 flock；非阻塞尝试只给 probe_write_lock。
    """
    if sys.platform == "win32":
        _spin_until_locked(
            lambda: _try_lock_exclusive(fd),
            sleep=time.sleep,
            monotonic=time.monotonic,
            timeout=LOCK_ACQUIRE_TIMEOUT_S,
            poll=LOCK_POLL_S,
        )
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX)


def probe_write_lock(root: Path) -> dict[str, str | bool | None]:
    """非阻塞试加独占写锁并立即释放（doctor）。不写记忆，也不走 30 秒轮询。

    status: acquired（能锁）/ contended（别人持锁或加锁失败）/ unavailable
    （锁文件创建失败，与 write_lock 的降级同因）。skipped 恒 False——
    调用方在根目录缺失时自己填跳过，不要为了探锁去创建目录。
    """
    try:
        fd = os.open(root / ".lock", os.O_CREAT | os.O_RDWR, 0o644)
    except OSError as exc:
        return {
            "ok": False,
            "status": "unavailable",
            "detail": f"write lock unavailable: {exc}",
            "skipped": False,
        }
    try:
        _try_lock_exclusive(fd)
    except OSError as exc:
        return {
            "ok": False,
            "status": "contended",
            "detail": f"write lock not acquired ({exc})",
            "skipped": False,
        }
    else:
        _unlock_fd(fd)
        return {"ok": True, "status": "acquired", "detail": None, "skipped": False}
    finally:
        os.close(fd)


def _unlock_fd(fd: int) -> None:
    """与 _lock_exclusive 配对的解锁（同 fd、同偏移、同长度）。"""
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


class _Batch:
    """batch() 的句柄：允许批内覆写提交消息（distill_apply 的溯源消息在产物写入后才凑得齐 id）。"""

    def __init__(self, message: str | None = None) -> None:
        self.message = message


class _DeferTarget(Protocol):
    """batch 收尾要触达的两份缓存（词法/向量）的最小面。"""

    def defer(self) -> None: ...

    def flush_pending(self) -> None: ...


class _LockLocal(threading.local):
    """本线程的重入与批深。别的线程读到的是自己的 0，不能借此跳过 flock。"""

    def __init__(self) -> None:
        self.lock_depth = 0  # 写锁重入深度：batch 持锁期间批内动词直通
        self.batch_depth = 0  # batch() 嵌套深度（恒 0 或 1：嵌套 batch 是调用方错误）
        self.batch_ops = 0  # 本批延迟的提交计数（批尾消息与"零操作不提交"判据）


class WriteLocker:
    """写锁 + batch 协调状态单点（挂在 root 的 .lock 上跨进程互斥，机制见模块 docstring 平台语义）。

    深度状态在线程本地：lock_depth 写锁重入（batch 持锁期间批内动词直通）、
    batch_depth 嵌套深度（恒 0 或 1：嵌套 batch 是调用方错误）、
    batch_ops 本批延迟的提交计数（批尾消息与「零操作不提交」判据）。
    进入临界区前先拿进程内 RLock（#107），整段临界区持有它。
    """

    def __init__(self, root: Path) -> None:
        self._root = root
        self._local = _LockLocal()
        # 进程内互斥。深度不放在这把锁旁边的共享 int 上（#107）。
        self._mutex = threading.RLock()

    @property
    def lock_depth(self) -> int:
        # 测试缝：当前线程的重入深度（git_durability 的 TOCTOU 探针读它）
        return self._local.lock_depth

    @lock_depth.setter
    def lock_depth(self, value: int) -> None:
        self._local.lock_depth = value

    @property
    def batch_depth(self) -> int:
        return self._local.batch_depth

    @batch_depth.setter
    def batch_depth(self, value: int) -> None:
        self._local.batch_depth = value

    @property
    def batch_ops(self) -> int:
        return self._local.batch_ops

    @batch_ops.setter
    def batch_ops(self, value: int) -> None:
        self._local.batch_ops = value

    @contextmanager
    def write_lock(self) -> Iterator[None]:
        """写路径动词的跨进程互斥（#21）：覆盖「文件写出 + 缓存更新 + commit」临界区。

        多宿主并发写同一 root 时，git add -A 会扫进他人刚落盘的变更、commit 撞
        index.lock 报错（2026-10-02 实测）；flock 串行化写者后两者皆消。flock 关联
        open file description，同进程重复加锁会自锁——batch 持锁期间批内动词经
        本线程的 depth 重入直通。另一线程先堵在 RLock 上，看到的 depth 是自己的
        0，必须再走 flock（#107）。锁文件创建失败（机制不可用）降级无锁并
        warning；加锁本身失败或超时则 WriteLockError，拒绝无锁写入（#58）。
        读路径与检索不持锁（索引缓存自身并发安全，见 Index._save 的唯一临时名）。
        """
        # 整段临界区持有 RLock：释放后再去 flock，等待者会拿着 RLock 堵在
        # flock 上，持锁线程回来解锁时反过来堵在 RLock 上，互相死锁。
        self._mutex.acquire()
        try:
            if self._local.lock_depth > 0:
                self._local.lock_depth += 1
                try:
                    yield
                finally:
                    self._local.lock_depth -= 1
                return
            fd: int | None = None
            acquired = False
            try:
                fd = os.open(self._root / ".lock", os.O_CREAT | os.O_RDWR, 0o644)
            except OSError as exc:
                # 锁文件都放不下：没有可等待的锁，维持降级（宁降级勿让单机完全不可写）。
                logger.warning("write lock unavailable: %s; proceeding unlocked", exc)
            else:
                try:
                    _lock_exclusive(fd)
                    acquired = True
                except OSError as exc:
                    os.close(fd)
                    raise WriteLockError(
                        f"write lock not acquired ({exc}); refusing unlocked write"
                    ) from exc
            self._local.lock_depth += 1
            try:
                yield
            finally:
                self._local.lock_depth -= 1
                if acquired and fd is not None:
                    try:
                        _unlock_fd(fd)
                    finally:
                        os.close(fd)
        finally:
            self._mutex.release()

    def defer_commit(self) -> bool:
        # 批内延迟：commit 收拢到 batch() 退出时一次性执行（单点拦截，各动词无需批式特化）
        if self.batch_depth > 0:
            self.batch_ops += 1
            return True
        return False

    @contextmanager
    def batch(
        self,
        message: str | None,
        index: _DeferTarget,
        vector_index: _DeferTarget,
        do_commit: Callable[[str], None],
    ) -> Iterator[_Batch]:
        """批量落库的协调体（facade.batch 的实现，行为契约见其 docstring）。

        - 每条 write 照常逐条校验并立即落盘（写穿），变化只在提交粒度；
        - 失败语义「落地即已提交」：批内异常时已写入条目照常 flush + commit
          （消息注明 partial）后原样上抛——不存在静默半提交；
        - 嵌套 batch 是调用方错误（ValueError）。
        """
        # 批深是线程本地的：别的线程正在 batch 不是本线程的嵌套。
        if self.batch_depth > 0:
            raise ValueError("nested batch() is not supported")
        with self.write_lock():  # 全程持锁：批内写穿与批尾 flush+commit 同在临界区
            self.batch_depth += 1
            self.batch_ops = 0
            handle = _Batch(message)
            index.defer()
            vector_index.defer()
            try:
                yield handle
            except BaseException:
                self._end_batch(handle.message, partial=True, index=index, vector_index=vector_index, do_commit=do_commit)
                raise
            self._end_batch(handle.message, partial=False, index=index, vector_index=vector_index, do_commit=do_commit)

    def _end_batch(
        self,
        message: str | None,
        partial: bool,
        index: _DeferTarget,
        vector_index: _DeferTarget,
        do_commit: Callable[[str], None],
    ) -> None:
        # 先退出批态并消费计数：flush 与收尾 commit 不被延迟拦截，
        # 任一步异常也不得让 vector_index 卡在 defer 或把旧 batch_ops 漏进下一批。
        self.batch_depth -= 1
        ops = self.batch_ops
        self.batch_ops = 0
        try:
            index.flush_pending()
        finally:
            try:
                vector_index.flush_pending()
            finally:
                if ops:
                    suffix = " (partial)" if partial else ""
                    do_commit((message + suffix) if message else f"batch write {ops} entries{suffix}")

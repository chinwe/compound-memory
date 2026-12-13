"""Storage entry gate primitives composing validation predicates and write locking.

Single entry point for two storage invariants:
1. Every entry returning memory content/metadata checks namespace format,
   resolves process-attested identity, and enforces private namespace ownership.
2. Every by-id write verb holds _write_lock across find, ownership gate,
   mutation, save, index sync, and commit.

Predicate definitions remain single-source in validation.py; lock mechanics
remain in locking.py. review_resolve's row-level may_clear stays an explicit
exception in storage/review.py because --all filters inaccessible rows instead
of raising.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import overload

from ..model import Memory
from ._deps import IdentityGateDeps, LockedWriteDeps, ReadByIdDeps

__all__ = [
    "gate_ns",
    "load_for_read",
    "open_for_write",
    "open_pair_for_write",
]


@overload
def gate_ns(
    store: IdentityGateDeps,
    ns: str,
    identity: str,
    *,
    role: str = "reader",
    empty_error: str | None = None,
) -> str: ...


@overload
def gate_ns(
    store: IdentityGateDeps,
    ns: str,
    identity: str | None,
    *,
    role: str = "reader",
    empty_error: str | None = None,
) -> str | None: ...


def gate_ns(
    store: IdentityGateDeps,
    ns: str,
    identity: str | None,
    *,
    role: str = "reader",
    empty_error: str | None = None,
) -> str | None:
    """Validate namespace, resolve identity, and verify private-ns ownership."""
    store._check_ns(ns)
    resolved = store._resolve_identity(identity, role)
    if empty_error is not None and (not isinstance(resolved, str) or not resolved.strip()):
        raise ValueError(empty_error)
    store._check_ns_owner(ns, resolved, role=role)
    return resolved


@overload
def load_for_read(
    store: ReadByIdDeps,
    mem_id: str,
    identity: str,
    *,
    role: str = "reader",
) -> tuple[Memory | None, str]: ...


@overload
def load_for_read(
    store: ReadByIdDeps,
    mem_id: str,
    identity: str | None,
    *,
    role: str = "reader",
) -> tuple[Memory | None, str | None]: ...


def load_for_read(
    store: ReadByIdDeps,
    mem_id: str,
    identity: str | None,
    *,
    role: str = "reader",
) -> tuple[Memory | None, str | None]:
    """Resolve identity, look up a memory by id, and enforce ownership if found."""
    resolved = store._resolve_identity(identity, role)
    mem = store.find(mem_id)
    if mem is None:
        return None, resolved
    store._check_ns_owner(mem.ns, resolved, role=role)
    return mem, resolved


@contextmanager
def _open_for_write_cm(
    store: LockedWriteDeps,
    mem_id: str,
    identity: str | None,
    role: str,
) -> Iterator[tuple[Memory | None, str | None]]:
    resolved = store._resolve_identity(identity, role)
    with store._write_lock():
        mem = store.find(mem_id)
        if mem is None:
            yield None, resolved
            return
        store._check_ns_owner(mem.ns, resolved, role=role)
        yield mem, resolved


@overload
def open_for_write(
    store: LockedWriteDeps,
    mem_id: str,
    identity: str,
    *,
    role: str = "agent",
) -> AbstractContextManager[tuple[Memory | None, str]]: ...


@overload
def open_for_write(
    store: LockedWriteDeps,
    mem_id: str,
    identity: str | None,
    *,
    role: str = "agent",
) -> AbstractContextManager[tuple[Memory | None, str | None]]: ...


def open_for_write(
    store: LockedWriteDeps,
    mem_id: str,
    identity: str | None,
    *,
    role: str = "agent",
) -> AbstractContextManager[tuple[Memory | None, str | None]]:
    """Resolve identity, hold _write_lock, find by id, and verify ownership in lock."""
    return _open_for_write_cm(store, mem_id, identity, role)


@contextmanager
def open_pair_for_write(
    store: LockedWriteDeps,
    id_a: str,
    id_b: str,
    identity: str | None,
    *,
    role: str = "agent",
) -> Iterator[tuple[Memory | None, Memory | None, list[str], str | None]]:
    """Resolve identity, hold _write_lock, find both ids, enforce same-ns and ownership."""
    resolved = store._resolve_identity(identity, role)
    if id_a == id_b:
        raise ValueError("cannot link a memory to itself")
    with store._write_lock():
        mem_a, mem_b = store.find(id_a), store.find(id_b)
        missing = [mid for mid, m in ((id_a, mem_a), (id_b, mem_b)) if m is None]
        if missing:
            yield None, None, missing, resolved
            return
        assert mem_a is not None and mem_b is not None
        if mem_a.ns != mem_b.ns:
            raise ValueError(
                f"cannot link memories across namespaces: {mem_a.ns!r} vs {mem_b.ns!r}"
            )
        store._check_ns_owner(mem_a.ns, resolved, role=role)
        yield mem_a, mem_b, [], resolved

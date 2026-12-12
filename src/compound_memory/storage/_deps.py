"""Internal minimal capability Protocol mixins shared by storage verb Deps (ADR-0003).

These protocols intentionally stay narrow and atomic so verb modules compose only
the exact capabilities they already call, without widening into a facade protocol.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Protocol, overload

from ..model import Memory

__all__ = ["IdentityGateDeps", "IdentityResolveDeps", "ScanDeps"]


class IdentityResolveDeps(Protocol):
    @overload
    def _resolve_identity(self, value: str, role: str) -> str: ...
    @overload
    def _resolve_identity(self, value: None, role: str) -> str | None: ...
    def _resolve_identity(self, value: str | None, role: str) -> str | None: ...


class IdentityGateDeps(IdentityResolveDeps, Protocol):
    def _check_ns(self, ns: str) -> None: ...
    def _check_ns_owner(self, ns: str, identity: str | None, role: str = "reader") -> None: ...


class ScanDeps(Protocol):
    def _scan_parsed(self, base: Path) -> Iterator[tuple[Memory, Path]]: ...

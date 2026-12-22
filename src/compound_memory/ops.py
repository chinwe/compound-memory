"""Pure orchestration for CLI doctor and maintain workflows."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .health import append_snapshot
from .index import atomic_write_text
from .liveness import open_scan_snapshot
from .storage.dream import last_plan_path
from .storage.gitlayer import probe_repo
from .storage.locking import WriteLockError, probe_write_lock
from .storage.validation import attestation_status


class _RetrievalStore(Protocol):
    def retrieval_status(self) -> dict[str, Any]: ...


class _MaintainStore(Protocol):
    @property
    def root(self) -> Path: ...

    def dream(
        self,
        *,
        window_days: int = ...,
        min_uses: int = ...,
        min_confidence: float = ...,
        ns: str = ...,
        reader: str | None = ...,
    ) -> dict[str, Any]: ...

    def decay_sweep(self) -> list[str]: ...

    def stats(self) -> dict[str, Any]: ...

    def today(self) -> str: ...


@dataclass(frozen=True)
class DoctorResult:
    ok: bool
    problems: tuple[str, ...]
    root: dict[str, Any]
    attestation: dict[str, Any]
    retrieval: dict[str, Any]
    write_lock: dict[str, Any]
    git: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "problems": list(self.problems),
            "root": self.root,
            "attestation": self.attestation,
            "retrieval": self.retrieval,
            "write_lock": self.write_lock,
            "git": self.git,
        }


@dataclass(frozen=True)
class MaintainResult:
    ok: bool
    steps: tuple[str, ...]
    decay: bool
    plan_path: Path | None
    archived: tuple[str, ...]
    health: dict[str, Any] | None
    failed_step: str | None = None
    error: str | None = None
    dream_summary: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": self.ok,
            "steps": list(self.steps),
            "decay": self.decay,
            "plan": str(self.plan_path) if self.plan_path is not None else None,
            "health": self.health,
        }
        if self.decay:
            payload["archived"] = list(self.archived)
        if not self.ok:
            payload["failed_step"] = self.failed_step
            payload["error"] = self.error
        return payload


def _skip_git(reason: str) -> dict[str, Any]:
    return {"ok": True, "repo": None, "dirty": None, "reason": reason, "skipped": True}


def _skip_lock(detail: str) -> dict[str, Any]:
    return {"ok": True, "status": "skipped", "detail": detail, "skipped": True}


def run_doctor(
    *,
    root: Path,
    agent_id: str | None,
    open_store: Callable[[], _RetrievalStore],
    repo_probe: Callable[[Path], Mapping[str, Any]] = probe_repo,
    lock_probe: Callable[[Path], Mapping[str, Any]] = probe_write_lock,
    attestation_probe: Callable[[str | None], Mapping[str, Any]] = attestation_status,
) -> DoctorResult:
    attestation = dict(attestation_probe(agent_id))
    if not root.exists():
        root_info: dict[str, Any] = {"ok": False, "status": "missing", "path": str(root)}
        git_info: dict[str, Any] = _skip_git("skipped: root-missing")
        write_lock: dict[str, Any] = _skip_lock("root-missing")
        retrieval: dict[str, Any] = {"mode": None, "reason": "skipped: root-missing"}
    elif not root.is_dir():
        root_info = {"ok": False, "status": "not-a-directory", "path": str(root)}
        git_info = _skip_git("skipped: root-not-a-directory")
        write_lock = _skip_lock("root-not-a-directory")
        retrieval = {"mode": None, "reason": "skipped: root-not-a-directory"}
    else:
        root_info = {"ok": True, "status": "present", "path": str(root)}
        git_info = dict(repo_probe(root))
        write_lock = dict(lock_probe(root))
        if not git_info.get("repo"):
            retrieval = {"mode": None, "reason": "skipped: not-a-repository"}
        elif not write_lock.get("ok"):
            retrieval = {"mode": None, "reason": "skipped: write-lock"}
        else:
            retrieval = open_store().retrieval_status()

    problems: list[str] = []
    if not root_info["ok"]:
        problems.append("root")
    if not attestation.get("attested"):
        problems.append("attestation")
    if not write_lock.get("skipped") and not write_lock.get("ok"):
        problems.append("write_lock")
    if not git_info.get("skipped") and not git_info.get("ok"):
        problems.append("git")

    return DoctorResult(
        ok=not problems,
        problems=tuple(problems),
        root=root_info,
        attestation=attestation,
        retrieval=retrieval,
        write_lock=write_lock,
        git=git_info,
    )


def run_maintain(
    *,
    store: _MaintainStore,
    window_days: int,
    min_uses: int,
    min_confidence: float,
    ns: str,
    reader: str | None,
    with_decay: bool,
    on_log: Callable[[str], None] | None = None,
    on_dream_summary: Callable[[str], None] | None = None,
    snapshot_writer: Callable[[Path, dict[str, Any], str], dict[str, Any]] = append_snapshot,
) -> MaintainResult:
    def log(message: str) -> None:
        if on_log is not None:
            on_log(message)

    plan_path = last_plan_path(store.root)
    steps: list[str] = []
    archived: list[str] = []
    dream_summary: str | None = None

    def fail(step: str, exc: Exception) -> MaintainResult:
        log(f"FAILED step={step}: {exc}")
        if isinstance(exc, (ValueError, PermissionError, WriteLockError)):
            raise exc
        return MaintainResult(
            ok=False,
            steps=tuple(steps),
            decay=with_decay,
            plan_path=plan_path if "dream" in steps else None,
            archived=tuple(archived),
            health=None,
            failed_step=step,
            error=str(exc),
            dream_summary=dream_summary,
        )

    with ExitStack() as stack:
        stack.enter_context(open_scan_snapshot(store))

        log("step=dream")
        try:
            report = store.dream(
                window_days=window_days,
                min_uses=min_uses,
                min_confidence=min_confidence,
                ns=ns,
                reader=reader,
            )
            dream_summary = str(report["summary"])
            if on_dream_summary is not None:
                on_dream_summary(dream_summary)
            atomic_write_text(
                plan_path,
                json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n",
            )
        except Exception as exc:
            return fail("dream", exc)
        steps.append("dream")
        log(f"step=dream ok plan={plan_path}")

        if with_decay:
            stack.close()
            log("step=decay")
            try:
                archived = store.decay_sweep()
            except Exception as exc:
                return fail("decay", exc)
            steps.append("decay")
            log(f"step=decay ok archived={len(archived)}")
        else:
            log("step=decay skipped")

        log("step=health-snapshot")
        try:
            snap = snapshot_writer(store.root, store.stats(), store.today())
        except Exception as exc:
            return fail("health-snapshot", exc)
        steps.append("health-snapshot")
        log(f"step=health-snapshot ok path={snap['path']}")
        log("done")

    return MaintainResult(
        ok=True,
        steps=tuple(steps),
        decay=with_decay,
        plan_path=plan_path,
        archived=tuple(archived),
        health={"ok": True, "date": snap["date"], "path": snap["path"]},
        dream_summary=dream_summary,
    )

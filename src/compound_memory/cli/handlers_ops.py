"""Ops, maintenance, extraction, and skill-export CLI handlers."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

from ..brief import build_brief, render_markdown as render_brief_markdown
from ..extraction import extract, extract_apply, load_extract_candidates
from ..health import trend
from ..index import atomic_write_text
from ..liveness import open_scan_snapshot
from ..ops import run_doctor, run_maintain
from ..report import build_report, render_html, render_markdown
from ..skill_export import apply_export, inspect_export_drift, list_candidates
from ..storage import MemoryStore
from ..storage.dream import dream_proposals_path
from ..storage.gitlayer import probe_repo
from ..storage.locking import probe_write_lock
from ..storage.validation import attestation_status
from ._common import (
    _agent_id_from_env,
    _caller_project,
    _emit,
    _filter_log_lines,
    _load_proposals,
    _note_attestation,
    _note_retrieval,
    open_store,
)


def cmd_stats(args: argparse.Namespace) -> int:
    payload = open_store(args).stats()
    attestation = payload.get("attestation") or {}
    _note_attestation(attestation)
    _note_retrieval(payload.get("retrieval") or {})
    _emit(payload)
    if not attestation.get("attested"):
        return 1
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    result = run_doctor(
        root=Path(args.root),
        agent_id=_agent_id_from_env(),
        open_store=lambda: open_store(args),
        repo_probe=probe_repo,
        lock_probe=probe_write_lock,
        attestation_probe=attestation_status,
    )
    _note_attestation(result.attestation)
    _note_retrieval(result.retrieval)
    if not result.root["ok"]:
        print(f"store root {result.root['status']}: {result.root['path']}", file=sys.stderr)
    if result.git.get("dirty"):
        print("git worktree is dirty", file=sys.stderr)
    elif not result.git.get("skipped") and not result.git.get("ok"):
        print(f"git: {result.git.get('reason')}", file=sys.stderr)
    if not result.write_lock.get("skipped") and not result.write_lock.get("ok"):
        print(
            f"write lock: {result.write_lock.get('detail') or result.write_lock.get('status')}",
            file=sys.stderr,
        )
    if result.ok:
        print("doctor: ok", file=sys.stderr)
    else:
        print("doctor: fail (" + ", ".join(result.problems) + ")", file=sys.stderr)
    _emit(result.to_dict())
    return 0 if result.ok else 1


def cmd_rebuild_index(args: argparse.Namespace) -> None:
    _emit(open_store(args).rebuild_index())


def cmd_review_queue(args: argparse.Namespace) -> None:
    _emit(open_store(args).review_queue())


def cmd_review_resolve(args: argparse.Namespace) -> None:
    _emit(
        open_store(args).review_resolve(ids=args.ids, all=args.all, reader=args.reader, uphold=args.uphold)
    )


def cmd_distill_plan(args: argparse.Namespace) -> None:
    _emit(
        open_store(args).distill_plan(
            window_days=args.window,
            min_uses=args.min_uses,
            min_confidence=args.min_confidence,
            ns=args.ns,
            reader=args.reader,
        )
    )


def cmd_dream(args: argparse.Namespace) -> None:
    store = open_store(args)
    with open_scan_snapshot(store):
        report = store.dream(
            window_days=args.window,
            min_uses=args.min_uses,
            min_confidence=args.min_confidence,
            ns=args.ns,
            reader=args.reader,
        )
        print(report["summary"], file=sys.stderr)
        if args.propose:
            pack = store.dream_proposals(ns=args.ns, reader=args.reader)
            path = dream_proposals_path(store.root)
            atomic_write_text(path, json.dumps(pack, ensure_ascii=False, indent=2) + "\n")
            empty = " empty" if not pack else ""
            print(
                f"dream proposals ns={report['ns']}: count={len(pack)}{empty} path={path}",
                file=sys.stderr,
            )
    _emit(report)


def cmd_dream_apply(args: argparse.Namespace) -> None:
    report = open_store(args).dream_apply(
        actions=_load_proposals(Path(args.proposals)),
        source=args.source,
        window_days=args.window,
        min_uses=args.min_uses,
        min_confidence=args.min_confidence,
        ns=args.ns,
        reader=args.reader,
        dry_run=args.dry_run,
    )
    print(report["summary"], file=sys.stderr)
    _emit(report)


def cmd_distill_apply(args: argparse.Namespace) -> None:
    _emit(
        open_store(args).distill_apply(
            content=args.content,
            type=args.type,
            source=args.source,
            source_ids=[s.strip() for s in args.sources.split(",") if s.strip()],
            ns=args.ns,
            key=args.key,
            confidence=args.confidence,
        )
    )


def cmd_extract(args: argparse.Namespace) -> None:
    _emit(extract(Path(args.transcript), open_store(args), since=args.since))


def cmd_extract_apply(args: argparse.Namespace) -> None:
    report = extract_apply(
        open_store(args),
        load_extract_candidates(Path(args.candidates)),
        source=args.source,
        ns=args.ns,
        project=_caller_project(args),
        dry_run=args.dry_run,
        include_dups=args.include_dups,
    )
    print(report["summary"], file=sys.stderr)
    _emit(report)


def cmd_git_log(args: argparse.Namespace) -> None:
    lines = open_store(args).git_log(limit=args.limit)
    _emit(_filter_log_lines(lines, args.grep or [], args.exclude or []))


def cmd_health_snapshot(args: argparse.Namespace) -> None:
    import compound_memory.cli as _cli

    if args.now:
        store = _cli.MemoryStore(Path(args.root), clock=lambda: dt.date.fromisoformat(args.now))
    else:
        store = open_store(args)
    _emit(_cli.append_snapshot(Path(args.root), store.stats(), store.today()))


def _decay_enabled(args: argparse.Namespace) -> bool:
    if args.with_decay:
        return True
    return os.environ.get("RUN_DECAY") == "1" or os.environ.get("DECAY") == "1"


def _maintain_store(args: argparse.Namespace) -> MemoryStore:
    if args.now:
        import compound_memory.cli as _cli

        day = dt.date.fromisoformat(args.now)
        return _cli.MemoryStore(
            Path(args.root),
            embedder=_cli.auto_encoder(),
            agent_id=_agent_id_from_env(),
            clock=lambda: day,
        )
    return open_store(args)


def _maintain_log(message: str) -> None:
    stamp = dt.datetime.now().isoformat(timespec="seconds")
    print(f"[{stamp}] maintain: {message}", file=sys.stderr)


def cmd_maintain(args: argparse.Namespace) -> int:
    import compound_memory.cli as _cli

    result = run_maintain(
        store=_maintain_store(args),
        window_days=args.window,
        min_uses=args.min_uses,
        min_confidence=args.min_confidence,
        ns=args.ns,
        reader=args.reader,
        with_decay=_decay_enabled(args),
        on_log=_maintain_log,
        on_dream_summary=lambda summary: print(summary, file=sys.stderr),
        snapshot_writer=_cli.append_snapshot,
    )
    if not result.ok:
        return 1
    _emit(result.to_dict())
    return 0


def cmd_skill_export(args: argparse.Namespace) -> None:
    _emit(
        list_candidates(
            open_store(args),
            ns=args.ns,
            reader=args.reader,
            project=args.project,
            min_uses=args.min_uses,
            min_confidence=args.min_confidence,
        )
    )


def cmd_skill_export_apply(args: argparse.Namespace) -> int:
    report = apply_export(
        open_store(args),
        Path(args.items),
        target=args.target,
        workspace=args.workspace,
        out=args.out,
        ns=args.ns,
        reader=args.reader,
        project=args.project,
        min_uses=args.min_uses,
        min_confidence=args.min_confidence,
        replace=args.replace,
        dry_run=args.dry_run,
    )
    _emit(report)
    if report.get("failed"):
        return 1
    return 0


def cmd_skill_export_status(args: argparse.Namespace) -> int:
    report = inspect_export_drift(
        open_store(args),
        target=args.target,
        workspace=args.workspace,
        out=args.out,
        ns=args.ns,
        reader=args.reader,
        project=args.project,
        min_uses=args.min_uses,
        min_confidence=args.min_confidence,
    )
    _emit(report)
    return 0


def cmd_health_trend(args: argparse.Namespace) -> int:
    today = dt.date.fromisoformat(args.now) if args.now else dt.date.today()
    report = trend(Path(args.root), args.days, today)
    if report["status"] == "empty":
        print(f"health-trend: empty ({report['reason']})", file=sys.stderr)
    _emit(report)
    return 0
def cmd_report(args: argparse.Namespace) -> None:
    report = build_report(
        open_store(args),
        ns=args.ns,
        reader=args.reader,
        top_n=args.top,
    )
    fmt: str = args.format
    if fmt == "json":
        rendered = json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n"
    elif fmt == "markdown":
        rendered = render_markdown(report)
    elif fmt == "html":
        rendered = render_html(report)
    else:
        raise ValueError(f"unsupported report format: {fmt!r}")
    if args.out is not None:
        out_path = Path(args.out)
        atomic_write_text(out_path, rendered)
        _emit({"written": str(out_path), "format": fmt, "ns": args.ns})
        return
    if fmt == "json":
        _emit(report)
    else:
        sys.stdout.write(rendered)
def cmd_brief(args: argparse.Namespace) -> None:
    now: dt.date | None = None
    if args.now is not None:
        try:
            now = dt.date.fromisoformat(args.now)
        except ValueError as exc:
            raise ValueError(f"--now must be an ISO date (YYYY-MM-DD), got: {args.now!r}") from exc
    brief = build_brief(
        open_store(args),
        ns=args.ns,
        reader=args.reader,
        project=_caller_project(args),
        budget_chars=args.budget_chars,
        max_per_section=args.max_per_section,
        now=now,
    )
    fmt: str = args.format
    if fmt == "json":
        rendered = json.dumps(brief, ensure_ascii=False, indent=2, default=str) + "\n"
    elif fmt == "markdown":
        rendered = render_brief_markdown(brief)
    else:
        raise ValueError(f"unsupported brief format: {fmt!r}")
    if args.out is not None:
        out_path = Path(args.out)
        atomic_write_text(out_path, rendered)
        _emit({"written": str(out_path), "format": fmt, "ns": args.ns, "project": brief["project"]})
        return
    if fmt == "json":
        _emit(brief)
    else:
        sys.stdout.write(rendered)

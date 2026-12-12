"""Core memory verb CLI handlers."""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

from ._common import _caller_project, _emit, open_store


def cmd_init(args: argparse.Namespace) -> None:
    store = open_store(args)
    _emit({"ok": True, "root": str(store.root)})


def cmd_write(args: argparse.Namespace) -> None:
    _emit(
        open_store(args).write(
            content=args.content,
            type=args.type,
            source=args.source,
            ns=args.ns,
            key=args.key,
            valid_from=args.valid_from,
            valid_until=args.valid_until,
            project=_caller_project(args),
            lesson_role=args.lesson_role,
        )
    )


def cmd_search(args: argparse.Namespace) -> None:
    _emit(
        open_store(args).search(
            query=args.query,
            ns=args.ns,
            top_k=args.top_k,
            include_neighbors=args.include_neighbors,
            reader=args.reader,
            project=_caller_project(args),
            explain=args.explain,
            types=args.types,
            lesson_role=args.lesson_role,
        )
    )


def cmd_get(args: argparse.Namespace) -> None:
    _emit(open_store(args).get(args.id, reader=args.reader, project=_caller_project(args)))


def cmd_explain(args: argparse.Namespace) -> None:
    _emit(open_store(args).explain(args.id, reader=args.reader))


def cmd_link(args: argparse.Namespace) -> None:
    _emit(open_store(args).link(args.a, args.b, agent=args.agent))


def cmd_feedback(args: argparse.Namespace) -> None:
    _emit(open_store(args).feedback(args.id, args.agent, outcome=args.outcome))


def cmd_decay(args: argparse.Namespace) -> None:
    if args.now:
        import compound_memory.cli as _cli

        store = _cli.MemoryStore(Path(args.root), clock=lambda: dt.date.fromisoformat(args.now))
    else:
        store = open_store(args)
    _emit({"archived": store.decay_sweep()})


def cmd_revive(args: argparse.Namespace) -> None:
    _emit(open_store(args).revive(args.id, reader=args.reader))


def cmd_forget(args: argparse.Namespace) -> None:
    _emit(open_store(args).forget(args.id, args.agent, reason=args.reason))

"""Shared CLI helpers."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from ..storage import MemoryStore
from ..storage.validation import normalize_agent_id

_FLOAT_OPTIONS = frozenset({"--confidence", "--min-confidence"})


def _emit(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def _agent_id_from_env() -> str | None:
    return normalize_agent_id(os.environ.get("COMPOUND_MEMORY_AGENT_ID"))


def _open_store(args: argparse.Namespace) -> MemoryStore:
    import compound_memory.cli as _cli

    return _cli.MemoryStore(
        Path(args.root),
        embedder=_cli.auto_encoder(),
        agent_id=_agent_id_from_env(),
    )


def open_store(args: argparse.Namespace) -> MemoryStore:
    import compound_memory.cli as _cli

    return _cli._open_store(args)


def _note_attestation(attestation: dict[str, Any]) -> None:
    warning = attestation.get("warning")
    if warning:
        print(warning, file=sys.stderr)


def _note_retrieval(retrieval: dict[str, Any]) -> None:
    if retrieval.get("mode") == "lexical":
        print(f"retrieval is lexical-only ({retrieval.get('reason')})", file=sys.stderr)


def _caller_project(args: argparse.Namespace) -> str | None:
    project: object = args.project
    if isinstance(project, str) and project:
        return project
    return os.environ.get("COMPOUND_MEMORY_PROJECT") or None


def _load_proposals(path: Path) -> list[Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read dream-apply proposals: {path}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"dream-apply proposals must be JSON: {exc.msg}") from exc
    if not isinstance(data, list):
        raise ValueError("dream-apply proposals must be a JSON list")
    return data


def _filter_log_lines(lines: list[str], grep: list[str], exclude: list[str]) -> list[str]:
    try:
        grep_patterns = [re.compile(p) for p in grep]
        exclude_patterns = [re.compile(p) for p in exclude]
    except re.error as exc:
        raise ValueError(f"invalid regex pattern: {exc}") from exc

    def message_of(line: str) -> str:
        return line.split(" ", 1)[1] if " " in line else line

    kept: list[str] = []
    for line in lines:
        msg = message_of(line)
        if grep_patterns and not any(p.search(msg) for p in grep_patterns):
            continue
        if any(p.search(msg) for p in exclude_patterns):
            continue
        kept.append(line)
    return kept


def _is_float_token(token: str) -> bool:
    if token.startswith("--"):
        return False
    try:
        float(token)
    except ValueError:
        return False
    return True


def _bind_float_options(argv: list[str]) -> list[str]:
    bound: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        if (
            token in _FLOAT_OPTIONS
            and index + 1 < len(argv)
            and _is_float_token(argv[index + 1])
        ):
            bound.append(f"{token}={argv[index + 1]}")
            index += 2
            continue
        bound.append(token)
        index += 1
    return bound

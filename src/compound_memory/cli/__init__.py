"""CLI package: direct access to the memory store outside MCP."""

from __future__ import annotations

import json
import sys

from ..embedding import auto_encoder as auto_encoder
from ..health import append_snapshot as append_snapshot
from ..storage import MemoryStore as MemoryStore, default_root as default_root
from ..storage.locking import WriteLockError
from ._common import (
    _bind_float_options,
    _open_store as _open_store,
)
from .handlers_core import (
    cmd_decay as cmd_decay,
    cmd_explain as cmd_explain,
    cmd_feedback as cmd_feedback,
    cmd_forget as cmd_forget,
    cmd_get as cmd_get,
    cmd_init as cmd_init,
    cmd_link as cmd_link,
    cmd_revive as cmd_revive,
    cmd_search as cmd_search,
    cmd_write as cmd_write,
)
from .handlers_ops import (
    cmd_brief as cmd_brief,
    cmd_distill_apply as cmd_distill_apply,
    cmd_distill_plan as cmd_distill_plan,
    cmd_doctor as cmd_doctor,
    cmd_dream as cmd_dream,
    cmd_dream_apply as cmd_dream_apply,
    cmd_extract as cmd_extract,
    cmd_extract_apply as cmd_extract_apply,
    cmd_git_log as cmd_git_log,
    cmd_health_snapshot as cmd_health_snapshot,
    cmd_health_trend as cmd_health_trend,
    cmd_maintain as cmd_maintain,
    cmd_rebuild_index as cmd_rebuild_index,
    cmd_report as cmd_report,
    cmd_review_queue as cmd_review_queue,
    cmd_review_resolve as cmd_review_resolve,
    cmd_skill_export as cmd_skill_export,
    cmd_skill_export_apply as cmd_skill_export_apply,
    cmd_skill_export_status as cmd_skill_export_status,
    cmd_stats as cmd_stats,
)
from .parser import build_parser as build_parser


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    args = build_parser().parse_args(_bind_float_options(list(argv)))
    if args.root is None:
        args.root = default_root()
    try:
        code = args.func(args)
    except (ValueError, PermissionError, WriteLockError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    return 0 if code is None else int(code)

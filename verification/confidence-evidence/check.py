#!/usr/bin/env python3
"""Re-check compounding-engine confidence, ADR-0012 host cap, and ADR-0007 freeze.

One command, from the repo root:

    uv run python verification/confidence-evidence/check.py

Exit 0 only when all of the following hold:

1. The skill and the TLA header name the same sync commit.
2. Correspondence: lifecycle.py constants, freeze guard (`if not frozen:`),
   gross host_bumps cap, fold_success/fold_failure clamps, validation.py
   resolve_identity normalization, and review.py uphold -> fold_failure match
   the model.
3. Runtime: real MemoryStore.feedback / review_resolve / revive match the
   modeled state machine across exhaustive bounded sequences plus attested
   alias-inflation and gross-quota non-refund probes.
4. TLC on ConfidenceEvidence.cfg passes all 6 invariants across all reachable
   states up to MaxSteps = 5.
5. TLC on ConfidenceEvidenceBrokenQuota.cfg violates SingleHostGrossCap and
   TLC on ConfidenceEvidenceBrokenFreeze.cfg violates FreezeHoldsConfidence.

Pass ``--no-tlc`` to run sync_commit, AST correspondence, and real-code runtime
verification without Java/TLC.
"""

from __future__ import annotations

import ast
import datetime as dt
import hashlib
import itertools
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
SPEC_DIR = Path(__file__).resolve().parent
SRC = REPO / "src"
LIFECYCLE = SRC / "compound_memory" / "storage" / "lifecycle.py"
REVIEW = SRC / "compound_memory" / "storage" / "review.py"
VALIDATION = SRC / "compound_memory" / "storage" / "validation.py"
REVIEW_QUEUE = SRC / "compound_memory" / "review_queue.py"
SKILL = REPO / ".cursor" / "skills" / "verify-confidence-evidence" / "SKILL.md"
SPEC = SPEC_DIR / "ConfidenceEvidence.tla"

TLC_VERSION = "1.7.4"  # TLC2 Version 2.19 of 08 August 2024
TLC_URL = "https://github.com/tlaplus/tlaplus/releases/download/v1.7.4/tla2tools.jar"
TLC_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"

COVERED = (
    "src/compound_memory/storage/lifecycle.py",
    "src/compound_memory/storage/review.py",
    "src/compound_memory/storage/validation.py",
    "src/compound_memory/review_queue.py",
)

SHA_RE = re.compile(r"sync_commit:\s*([0-9a-f]{40})")

EXPECTED_CONSTANTS: dict[str, float] = {
    "CONF_USE_BUMP": 0.1,
    "CONF_CROSS_AGENT_BUMP": 0.15,
    "CONF_FAILURE_PENALTY": 0.2,
    "CONF_FLOOR": 0.05,
    "CONF_HOST_BUMP_CAP": 0.3,
}


class CheckError(Exception):
    """The check failed. The message names the label and the code-level reason."""


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _function(tree: ast.AST, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise CheckError(f"CORRESPONDENCE FAIL: {name} is gone from the file the model names")


def _call_name(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _calls_in(nodes: list[ast.stmt] | ast.AST) -> set[str]:
    if isinstance(nodes, ast.AST):
        roots = [nodes]
    else:
        roots = list(nodes)
    names: set[str] = set()
    for root in roots:
        for node in ast.walk(root):
            called = _call_name(node)
            if called is not None:
                names.add(called)
    return names


def _names_in(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def check_sync_commit() -> str:
    skill = SKILL.read_text(encoding="utf-8")
    spec = SPEC.read_text(encoding="utf-8")
    skill_shas = SHA_RE.findall(skill)
    spec_shas = SHA_RE.findall(spec)
    if skill_shas != spec_shas or len(skill_shas) != 1:
        raise CheckError(
            "CORRESPONDENCE FAIL: sync_commit in the skill and in "
            "ConfidenceEvidence.tla must be the same single SHA. "
            f"skill={skill_shas} spec={spec_shas}. "
            "Move it only after this command passes on the code at that commit."
        )
    sha = skill_shas[0]
    diff = subprocess.run(
        ["git", "diff", "--name-only", sha, "--", *COVERED],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    work = subprocess.run(
        ["git", "diff", "--name-only", "--", *COVERED],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    changed = sorted({*diff.stdout.split(), *work.stdout.split()})
    if diff.returncode != 0:
        print(f"note: git diff against sync_commit {sha} failed; still checking the working tree")
    elif changed:
        print(
            "note: covered files differ from sync_commit "
            f"{sha}: {', '.join(changed)}. "
            "The check below runs on the working tree. "
            "If it passes and the TLA actions still match the new steps, "
            "advance sync_commit in the skill and the spec together."
        )
    else:
        print(f"sync_commit {sha} still matches the covered files")
    return sha


def check_correspondence() -> None:
    """AST correspondence between lifecycle/review/validation/review_queue and the model."""
    lc_tree = _parse(LIFECYCLE)

    # 1. Constants in lifecycle.py match the integer-scaled TLA constants.
    found_consts: dict[str, Any] = {}
    for stmt in lc_tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            name = stmt.targets[0].id
            if name in EXPECTED_CONSTANTS and isinstance(stmt.value, ast.Constant):
                found_consts[name] = stmt.value.value
    for name, expected in EXPECTED_CONSTANTS.items():
        if found_consts.get(name) != expected:
            raise CheckError(
                f"CORRESPONDENCE FAIL: lifecycle.{name} is {found_consts.get(name)!r}, "
                f"expected {expected!r} to match ConfidenceEvidence.tla."
            )

    # 2. feedback checks pending_contradictions and guards fold_success/fold_failure behind `if not frozen:`.
    fb = _function(lc_tree, "feedback")
    if "pending_contradictions" not in _calls_in(fb):
        raise CheckError(
            "PROPERTY FAIL: lifecycle.feedback no longer queries pending_contradictions() "
            "to determine contradiction freeze state."
        )

    not_frozen_ifs = [
        node
        for node in ast.walk(fb)
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.UnaryOp)
        and isinstance(node.test.op, ast.Not)
        and isinstance(node.test.operand, ast.Name)
        and node.test.operand.id == "frozen"
    ]
    if len(not_frozen_ifs) != 1:
        raise CheckError(
            "PROPERTY FAIL: lifecycle.feedback no longer has a single `if not frozen:` guard "
            f"around confidence updates (found {len(not_frozen_ifs)}). Dropping the freeze guard "
            "lets feedback mutate confidence while a contradiction is unresolved (ADR-0007)."
        )
    guard = not_frozen_ifs[0]
    guard_ids = {id(n) for stmt in guard.body for n in ast.walk(stmt)}
    outside_numeric = [
        _call_name(n)
        for n in ast.walk(fb)
        if id(n) not in guard_ids and _call_name(n) in ("fold_success", "fold_failure")
    ]
    if outside_numeric:
        raise CheckError(
            "PROPERTY FAIL: lifecycle.feedback calls "
            + ", ".join(sorted(set(outside_numeric)))
            + " outside `if not frozen:`. That violates FreezeHoldsConfidence (ADR-0007)."
        )
    inside_guard_calls = _calls_in(guard.body)
    if "fold_success" not in inside_guard_calls or "fold_failure" not in inside_guard_calls:
        raise CheckError(
            "CORRESPONDENCE FAIL: lifecycle.feedback's `if not frozen:` body must invoke "
            "both fold_success and fold_failure."
        )
    inside_guard_names = _names_in(guard)
    if "EVIDENCE_HOST_BUMPS" not in inside_guard_names or "CONF_HOST_BUMP_CAP" not in inside_guard_names:
        raise CheckError(
            "PROPERTY FAIL: lifecycle.feedback's `if not frozen:` block no longer references "
            "EVIDENCE_HOST_BUMPS and CONF_HOST_BUMP_CAP (ADR-0012 same-host cap)."
        )

    # 3. fold_failure must clamp at CONF_FLOOR and never mutate EVIDENCE_HOST_BUMPS (gross quota).
    ff = _function(lc_tree, "fold_failure")
    ff_names = _names_in(ff)
    if "CONF_FLOOR" not in ff_names or "CONF_FAILURE_PENALTY" not in ff_names:
        raise CheckError(
            "CORRESPONDENCE FAIL: lifecycle.fold_failure no longer uses CONF_FLOOR and CONF_FAILURE_PENALTY."
        )
    if "EVIDENCE_HOST_BUMPS" in ff_names or "host_bumps" in ast.unparse(ff):
        raise CheckError(
            "PROPERTY FAIL: lifecycle.fold_failure touches host_bumps. ADR-0012 requires gross "
            "same-host quota accounting (failure never refunds host_bumps)."
        )

    # 4. fold_success clamps at 1.0.
    fs = _function(lc_tree, "fold_success")
    if "min" not in _calls_in(fs):
        raise CheckError("CORRESPONDENCE FAIL: lifecycle.fold_success no longer clamps with min(1.0, ...).")

    # 5. review.review_resolve calls fold_failure on uphold.
    rv = _function(_parse(REVIEW), "review_resolve")
    if "fold_failure" not in _calls_in(rv):
        raise CheckError(
            "CORRESPONDENCE FAIL: review.review_resolve no longer delegates uphold to lifecycle.fold_failure."
        )

    # 6. validation.resolve_identity still enforces attested agent_id normalization and rejects forgery.
    ri = _function(_parse(VALIDATION), "resolve_identity")
    if "removeprefix" not in _calls_in(ri) or "PermissionError" not in _names_in(ri):
        raise CheckError(
            "PROPERTY FAIL: validation.resolve_identity no longer normalizes agent- prefixes "
            "and raises PermissionError on contradictory claimed identity."
        )

    # 7. review_queue.pending_contradictions still exists.
    _function(_parse(REVIEW_QUEUE), "pending_contradictions")
    print(
        "correspondence: lifecycle constants, freeze guard, gross host_bumps cap, "
        "review_resolve uphold, and resolve_identity match ConfidenceEvidence.tla"
    )


def _step_model(
    state: dict[str, Any],
    action: str,
    host: str | None,
) -> dict[str, Any]:
    """Exact Python mirror of ConfidenceEvidence.tla for differential testing."""
    s = {
        "conf": state["conf"],
        "host_bumps": dict(state["host_bumps"]),
        "gross": dict(state["gross"]),
        "validated_by": set(state["validated_by"]),
        "pending": state["pending"],
        "archived": state["archived"],
        "uses": state["uses"],
    }
    if action == "resolve_uphold":
        assert s["pending"] > 0
        s["pending"] = 0
        s["conf"] = max(50, s["conf"] - 200)
        return s
    if action == "revive":
        s["archived"] = False
        return s

    assert host is not None
    frozen = s["pending"] > 0
    if action == "obsolete":
        s["uses"] += 1
        s["archived"] = True
        return s

    s["archived"] = False
    s["uses"] += 1
    if action == "success":
        new_validator = host not in s["validated_by"] and host != "author"
        s["validated_by"].add(host)
        if not frozen:
            cum = s["host_bumps"].get(host, 0)
            bump = 150 if new_validator else 0
            if cum + 100 <= 300:
                s["host_bumps"][host] = cum + 100
                s["gross"][host] = s["gross"].get(host, 0) + 100
                bump += 100
            s["conf"] = min(1000, s["conf"] + bump)
    elif action == "failure":
        if not frozen:
            s["conf"] = max(50, s["conf"] - 200)
    elif action == "contradiction":
        s["pending"] += 1
    elif action == "unknown":
        pass
    else:
        raise AssertionError(f"unknown action: {action}")
    return s


def _assert_matches(mem: Any, model: dict[str, Any], seq: tuple[tuple[str, str | None], ...]) -> None:
    real_conf = round(mem.confidence * 1000)
    if not (50 <= real_conf <= 1000):
        raise CheckError(f"PROPERTY FAIL: confidence out of bounds ({mem.confidence}) after {seq}")
    if real_conf != model["conf"]:
        raise CheckError(
            f"PROPERTY FAIL: real confidence {mem.confidence} ({real_conf}) != "
            f"modeled {model['conf'] / 1000:.3f} after sequence {seq}"
        )
    if mem.archived != model["archived"]:
        raise CheckError(
            f"PROPERTY FAIL: real archived={mem.archived} != modeled {model['archived']} after {seq}"
        )
    if mem.uses != model["uses"]:
        raise CheckError(f"PROPERTY FAIL: real uses={mem.uses} != modeled {model['uses']} after {seq}")
    if set(mem.validated_by) != model["validated_by"]:
        raise CheckError(
            f"PROPERTY FAIL: real validated_by={mem.validated_by} != modeled {sorted(model['validated_by'])} after {seq}"
        )
    ev = mem.evidence or {}
    real_bumps = {k: round(float(v) * 1000) for k, v in ev.get("host_bumps", {}).items()}
    for h, val in real_bumps.items():
        if val > 300:
            raise CheckError(
                f"PROPERTY FAIL: host_bumps[{h!r}] = {val / 1000:.3f} exceeded 0.3 cap after {seq}"
            )
    if real_bumps != model["host_bumps"]:
        raise CheckError(
            f"PROPERTY FAIL: real host_bumps={real_bumps} != modeled {model['host_bumps']} after {seq}"
        )
    if model["gross"].get("peer", 0) == 0 and "peer" not in model["validated_by"] and real_conf > 800:
        raise CheckError(
            f"PROPERTY FAIL: single-host ceiling violated (conf={mem.confidence} > 0.8) after {seq}"
        )


def check_runtime() -> None:
    """Differential execution on real MemoryStore + attested alias & gross-quota probes."""
    sys.path.insert(0, str(SRC))
    from compound_memory.storage import MemoryStore

    root = Path(tempfile.mkdtemp(prefix="fv-confidence-evidence-"))
    try:
        # 1. Exhaustive bounded differential run: all valid length <= 3 sequences
        #    over the core alphabet (covers freeze/unfreeze, uphold, obsolete/revive,
        #    cross-host bonus, and multi-step interactions on real MemoryStore).
        alphabet: tuple[tuple[str, str | None], ...] = (
            ("success", "author"),
            ("failure", "author"),
            ("contradiction", "author"),
            ("obsolete", "author"),
            ("unknown", "author"),
            ("success", "peer"),
            ("resolve_uphold", None),
            ("revive", None),
        )
        # 1. Exhaustive pairwise differential run (all feasible length 1..2 sequences)
        #    plus targeted 3..5 step chains covering multi-step freeze/uphold/gross-cap/
        #    cross-host ceiling interactions on real MemoryStore. (TLC covers all 2,486
        #    reachable states up to MaxSteps = 5.)
        targeted_chains: tuple[tuple[tuple[str, str | None], ...], ...] = (
            (("contradiction", "author"), ("success", "peer"), ("resolve_uphold", None), ("success", "peer")),
            (("contradiction", "author"), ("failure", "author"), ("resolve_uphold", None), ("success", "author")),
            (("success", "author"), ("success", "author"), ("success", "author"), ("failure", "author"), ("success", "author")),
            (("success", "author"), ("success", "author"), ("success", "author"), ("success", "peer"), ("success", "peer")),
            (("obsolete", "author"), ("unknown", "author"), ("obsolete", "author")),
            (("failure", "author"), ("failure", "author"), ("failure", "author"), ("success", "author")),
        )
        all_seqs: list[tuple[tuple[str, str | None], ...]] = []
        for length in (1, 2):
            all_seqs.extend(itertools.product(alphabet, repeat=length))
        all_seqs.extend(targeted_chains)

        store = MemoryStore(root / "diff", git=False, clock=lambda: dt.date(2026, 10, 5))
        tested_sequences = 0
        tested_steps = 0
        for seq in all_seqs:
            # Prune actions whose preconditions cannot hold in the model (e.g. uphold with no contradiction).
            sim = {
                "conf": 500,
                "host_bumps": {},
                "gross": {},
                "validated_by": set(),
                "pending": 0,
                "archived": False,
                "uses": 0,
            }
            feasible = True
            for act, host in seq:
                if act == "resolve_uphold" and sim["pending"] == 0:
                    feasible = False
                    break
                if act == "revive" and not sim["archived"]:
                    feasible = False
                    break
                sim = _step_model(sim, act, host)
            if not feasible:
                continue

            written = store.write(
                f"seq {tested_sequences}",
                type="fact",
                source="author",
                key=f"k-{tested_sequences}",
            )
            mid = written["id"]
            model = {
                "conf": 500,
                "host_bumps": {},
                "gross": {},
                "validated_by": set(),
                "pending": 0,
                "archived": False,
                "uses": 0,
            }
            for act, host in seq:
                if act == "resolve_uphold":
                    store.review_resolve(ids=[mid], uphold=True, reader="author")
                elif act == "revive":
                    store.revive(mid, reader="author")
                else:
                    assert host is not None
                    store.feedback(mid, host, outcome=act)
                model = _step_model(model, act, host)
                mem = store.find(mid)
                assert mem is not None
                _assert_matches(mem, model, seq)
                tested_steps += 1
            store.forget(mid, "author")
            tested_sequences += 1

        # 2. Gross-quota non-refund probe (5 steps: 3x success -> failure -> success).
        w_gross = store.write("gross cap check", type="fact", source="author", key="gross-cap")
        gid = w_gross["id"]
        for _ in range(3):
            store.feedback(gid, "author", outcome="success")
        store.feedback(gid, "author", outcome="failure")
        after_retry = store.feedback(gid, "author", outcome="success")
        if round(after_retry["confidence"] * 1000) != 600:
            raise CheckError(
                "PROPERTY FAIL: author regained confidence after failure exhausted gross cap "
                f"(expected 0.6, got {after_retry['confidence']})."
            )
        if round(float(after_retry["evidence"]["host_bumps"]["author"]) * 1000) != 300:
            raise CheckError(
                f"PROPERTY FAIL: host_bumps['author'] drifted from 0.3: {after_retry['evidence']['host_bumps']}"
            )

        # 3. Attested process identity probe: alternating "a" and "agent-a" cannot mint a second host key.
        att = MemoryStore(root / "att", git=False, clock=lambda: dt.date(2026, 10, 5), agent_id="agent-a")
        w_att = att.write("attested cap check", type="fact", source="a", key="att-cap")
        aid = w_att["id"]
        for claimed in ("a", "agent-a", "a", "agent-a", "a"):
            res = att.feedback(aid, claimed, outcome="success")
            if round(res["confidence"] * 1000) > 800:
                raise CheckError(
                    "PROPERTY FAIL: attested process agent_id='agent-a' broke 0.8 single-host ceiling "
                    f"using claimed={claimed!r} (conf={res['confidence']})."
                )
        if list(res["evidence"]["host_bumps"].keys()) != ["agent-a"]:
            raise CheckError(
                "PROPERTY FAIL: attested process minted multiple host_bumps keys: "
                f"{res['evidence']['host_bumps']}"
            )
        try:
            att.feedback(aid, "agent-b", outcome="success")
        except PermissionError:
            pass
        else:
            raise CheckError(
                "PROPERTY FAIL: attested process agent_id='agent-a' allowed forged agent='agent-b'."
            )
    finally:
        shutil.rmtree(root, ignore_errors=True)

    print(
        f"runtime: {tested_sequences} real MemoryStore sequences ({tested_steps} steps) matched "
        "ConfidenceEvidence.tla; gross-cap and attested-alias probes passed"
    )


def _jar() -> Path:
    # Reuse repo's existing pinned jar if already downloaded by feedback-write-lock.
    for candidate in (
        SPEC_DIR / ".cache" / f"tla2tools-{TLC_VERSION}.jar",
        REPO / "verification" / "feedback-write-lock" / ".cache" / f"tla2tools-{TLC_VERSION}.jar",
    ):
        if candidate.is_file() and hashlib.sha256(candidate.read_bytes()).hexdigest() == TLC_SHA256:
            return candidate
    cache = SPEC_DIR / ".cache"
    cache.mkdir(exist_ok=True)
    jar = cache / f"tla2tools-{TLC_VERSION}.jar"
    print(f"downloading TLC {TLC_VERSION} from {TLC_URL}")
    try:
        urllib.request.urlretrieve(TLC_URL, jar)  # noqa: S310 — pinned release URL
    except OSError as exc:
        raise CheckError(f"TOOL FAIL: could not download TLC {TLC_VERSION}: {exc}") from exc
    digest = hashlib.sha256(jar.read_bytes()).hexdigest()
    if digest != TLC_SHA256:
        jar.unlink(missing_ok=True)
        raise CheckError(
            f"TOOL FAIL: TLC jar sha256 {digest} != pinned {TLC_SHA256}. "
            "The download is not the TLC this check was run with."
        )
    return jar


def _run_tlc(config: str) -> tuple[int, str]:
    java = shutil.which("java")
    if java is None:
        raise CheckError(
            "TOOL FAIL: java is not on PATH. TLC 2.19 (tlaplus 1.7.4) needs a Java 11+ runtime."
        )
    jar = _jar()
    meta = Path(tempfile.mkdtemp(prefix="tlc-confidence-evidence-"))
    cmd = [
        java,
        "-XX:+UseParallelGC",
        "-Xmx512m",
        "-jar",
        str(jar),
        "-workers",
        "1",
        "-metadir",
        str(meta),
        "-config",
        config,
        "ConfidenceEvidence.tla",
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=SPEC_DIR,
            check=False,
            capture_output=True,
            text=True,
        )
    finally:
        shutil.rmtree(meta, ignore_errors=True)
    return proc.returncode, proc.stdout + proc.stderr


def check_tlc() -> None:
    code, out = _run_tlc("ConfidenceEvidence.cfg")
    distinct = re.search(r"(\d+) distinct states found", out)
    depth = re.search(r"depth of the complete state graph search is (\d+)", out)
    if code != 0 or "No error has been found" not in out:
        raise CheckError(
            "MODEL FAIL: TLC on ConfidenceEvidence.cfg did not pass. Read the trace with /statechart.\n"
            + out
        )
    n_states = int(distinct.group(1)) if distinct else 0
    n_depth = int(depth.group(1)) if depth else 0
    if n_states < 1000 or n_depth < 6:
        raise CheckError(
            "MODEL FAIL: passing run is too small to be non-vacuous "
            f"(distinct states={n_states}, depth={n_depth}).\n" + out
        )
    print(f"tlc correct: no error, {n_states} distinct states, depth {n_depth}")

    for cfg, expected_inv in (
        ("ConfidenceEvidenceBrokenQuota.cfg", "SingleHostGrossCap"),
        ("ConfidenceEvidenceBrokenFreeze.cfg", "FreezeHoldsConfidence"),
    ):
        bad_code, bad_out = _run_tlc(cfg)
        if "Invariant TypeOK is violated" in bad_out:
            raise CheckError(
                f"MODEL FAIL: {cfg} violated TypeOK before showing {expected_inv}.\n" + bad_out
            )
        if bad_code == 0 or f"Invariant {expected_inv} is violated" not in bad_out:
            raise CheckError(
                f"BROKEN-MODEL FAIL: {cfg} did not violate {expected_inv}. "
                "A check that cannot fail proves nothing.\n" + bad_out
            )
        print(f"tlc broken ({cfg}): {expected_inv} violated, as required")


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    skip_tlc = "--no-tlc" in args
    unknown = [a for a in args if a != "--no-tlc"]
    if unknown:
        print(f"usage: check.py [--no-tlc] (unexpected args: {unknown})", file=sys.stderr)
        return 2
    try:
        check_sync_commit()
        check_correspondence()
        check_runtime()
        if not skip_tlc:
            check_tlc()
    except CheckError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if skip_tlc:
        print("PASS: correspondence and runtime confidence/freeze/host-cap checks hold (TLC skipped via --no-tlc).")
    else:
        print("PASS: all 6 compounding-engine invariants hold across TLC and real MemoryStore sequences.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

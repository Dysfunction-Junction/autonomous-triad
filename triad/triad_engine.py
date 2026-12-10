#!/usr/bin/env python3
"""
Autonomous Multi-Agent Triad Engine (triad_engine.py).
Unified Executive Orchestrator & Advisory Bridge:
- Antigravity: Executive Engine, Massive 2M Context, Code Writer & Test Runner
- Advisory Council: Claude 3.7 Sonnet (Claude Pro) with zero-downtime failover to OpenAI Codex (gpt-6-astra via ChatGPT Plus)
- Hermes Agent: Android Phone Automation & Skill Specialist
- Ground Truth Gates: Local TypeScript (tsc) and Vitest/Jest test suites
- 100% Zero-Incremental-Cost Policy: Flat-rate subscriptions only ($0 extra per-token billing)
"""

# Tags: engine, cli, review, verification
# Links: triad/advisor_manager.py, triad/intent_engine.py, bin/triad
# Queries: "where is the command surface defined", "how does review dispatch to advisors", "what does the engine do with a gate result"

import importlib
import sys
import os
import re
import subprocess
import argparse
import json
import time
from pathlib import Path
from typing import Any, Tuple, Optional, Dict, Union

_DEFAULT_TEST_PATTERN = "test_*.py"
_HUSKY_DIRNAME = ".husky"
_HELP_TASK_PROFILE = "Task profile override for efficiency-based model routing"
_HELP_CONTEXT_FILE = "Path to context file"
_HELP_ADVISOR_ENGINE = "Advisor engine override (e.g. auto, claude, codex, ollama, mock)"
_HELP_COMPETITION = "Execute Claude Code & OpenAI Codex concurrently with structured synthesis"


# Ensure UTF-8 output on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

TRIAD_DIR = Path(__file__).resolve().parent
EMPTY_MCP = TRIAD_DIR / "empty-mcp.json"

_LAZY_EXPORT_MODULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("competition", ("query_competition_council",)),
    ("paths", (
        "CLAUDE_PATH",
        "CODEX_PATH",
        "AGY_PATH",
        "HERMES_PATH",
        "CODEX_AUTH",
        "PORT_HERMES_RELAY",
        "PORT_PIECES_OS",
        "PORT_TRIAD_SERVER",
        "local_llm_port",
        "PORT_EXOCORTEX_DAEMON",
        "PORT_PIECES_PROXY",
        "PORT_PIECES_FOR_ALL",
        "PORT_AGENT_MESH_MCP",
        "PORT_NEO4J_BOLT",
        "AGENT_MESH_DIR",
        "AGENT_MESH_SERVER",
    )),
    ("procutil", (
        "kill_process_tree",
        "is_port_open",
        "classify_advisor_response",
        "strip_diff_bloat",
        "is_doc_or_asset_file",
        "is_trivial_diff",
        "extract_diff_file_paths",
    )),
    ("circuit", (
        "snapshot_circuits",
        "is_circuit_open",
        "reset_circuit",
    )),
    ("advisor_manager", (
        "get_advisors",
        "advisor_is_ready",
    )),
    ("worktree", (
        "create_worktree",
        "remove_worktree",
        "isolated_worktree",
        "list_worktrees",
        "prune_worktrees",
        "get_repo_root",
        "clean_git_env",
        "provision_worktree_dependencies",
        "capture_directory_snapshot",
        "get_provisioned_manifest_entries",
        "is_reparse_or_link",
    )),
    ("cli.doctor", (
        "CODEX_MAX_REFRESH_AGE",
        "_decode_codex_auth",
        "collect_doctor_report",
        "_render_doctor_report",
        "cmd_doctor",
    )),
    ("cli.review", (
        "_handle_adversarial_session_result",
        "_triage_enabled",
        "_classify_diff_with_llama",
        "_resolve_triage_route",
        "cmd_review",
        "cmd_consult",
        "cmd_debug",
    )),
    ("cli.gate", (
        "cmd_gate",
        "_render_unittest_suite_runner",
        "_build_python_isolation_script",
        "_build_python_multi_pattern_script",
        "IGNORED_SOURCE_DEPENDENCY_DIR_NAMES",
        "SOURCE_DEPENDENCY_EXTENSIONS",
        "_check_no_uncommitted_source_dependencies",
        "_clean_worktree_retry_artifacts",
        "_verify_checkout_representation",
        "PROPOSED_FIX_PATCH_NAME",
        "write_proposed_fix_patch",
        "_handle_validation_failure",
        "_affects_typescript",
        "_affects_code",
        "CORE_MODULE_NAMES",
        "BUILD_MANIFEST_NAMES",
        "SKIP_IMPORT_INDEX_DIRS",
        "_FILE_IMPORT_CACHE",
        "_MAX_FILE_IMPORT_CACHE_ENTRIES",
        "_clear_import_index_caches",
        "_import_index",
        "_has_importers",
        "_resolve_targeted_test_pattern",
        "_resolve_gate_python",
        "_resolve_pytest_xdist_cmd",
        "_run_gate",
        "_run_gate_impl",
        "_gate_signoff_prompt",
    )),
    ("cli.hook", (
        "_verify_destination_unmodified",
        "_allocate_exclusive_backup",
        "cmd_hook",
    )),
    ("cli.mesh", (
        "_mesh_list_tools",
        "cmd_mesh",
    )),
    ("cli.profiles", (
        "cmd_profiles",
    )),
    ("cli.dispatch", (
        "cmd_dispatch",
    )),
    ("cli.efficiency", (
        "cmd_efficiency",
    )),
    ("cli.ledger", (
        "cmd_ledger",
    )),
    ("patching", (
        "apply_patch_text",
        "_modes_match",
        "acquire_repo_mutation_lock",
        "_is_symlink_or_reparse",
        "_validate_and_resolve_contained_path",
        "parse_diff_tree_records",
        "get_tree_entries",
        "_content_matches",
        "_restore_entry",
        "_rollback",
        "apply_verified_patch_to_workspace",
        "_exec_subprocess_tree_safe",
        "run_subprocess_tree_safe_bytes",
        "run_subprocess_tree_safe",
        "get_empty_tree_oid",
        "query_gate_fix",
        "snapshot_worktree_tree",
        "_stage_candidate_worktree_changes",
        "compute_working_tree_fingerprint",
        "fingerprints_match",
        "capture_parent_state",
        "capture_candidate_tree",
        "get_recovery_patch_path",
        "write_atomic_patch",
        "sanitize_worktree_env",
        "_notice_recovery_patch",
    )),
)

_LAZY_EXPORTS: Dict[str, Tuple[str, str]] = {
    name: (rel_mod, name)
    for rel_mod, names in _LAZY_EXPORT_MODULES
    for name in names
}


def _resolve_module(rel_mod: str):
    try:
        return importlib.import_module(f"triad.{rel_mod}")
    except ImportError:
        return importlib.import_module(rel_mod)


def _lazy(name: str):
    if name in globals():
        return globals()[name]
    return __getattr__(name)


def __getattr__(name: str):
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = spec
    val = getattr(_resolve_module(mod_name), attr_name)
    globals()[name] = val
    return val


try:
    from triad.advisor_manager import query_configured_advisor
    from triad.intent_engine import classify_intent, execute_intent
except ImportError:
    from advisor_manager import query_configured_advisor
    from intent_engine import classify_intent, execute_intent

try:
    from triad.notifier import notify_event
except Exception:
    try:
        from notifier import notify_event
    except Exception:
        def notify_event(*args, **kwargs):
            return False

# Node toolchain launchers: on Windows the npm-provided shims are .cmd files which
# CreateProcess will not execute without the extension.
NPX_CMD = "npx.cmd" if os.name == "nt" else "npx"
NPM_CMD = "npm.cmd" if os.name == "nt" else "npm"

def query_claude(prompt: str, context: str = None, diff: str = None, mode: str = "general", timeout: int = 120, track_circuit: bool = True) -> str:
    """Query Claude advisor via configured advisor manager."""
    return query_configured_advisor("claude", prompt, context=context, diff=diff, mode=mode, timeout=timeout, track_circuit=track_circuit)

def query_codex(prompt: str, context: str = None, diff: str = None, mode: str = "general", timeout: int = 120, track_circuit: bool = True) -> str:
    """Query OpenAI Codex advisor via configured advisor manager."""
    return query_configured_advisor("codex", prompt, context=context, diff=diff, mode=mode, timeout=timeout, track_circuit=track_circuit)

def query_advisory_council(prompt: str, context: str = None, diff: str = None, mode: str = "general", engine: str = "auto", timeout: int = 180, track_circuit: bool = True, *, task: Optional[str] = None) -> str:
    """
    Autonomous Advisory Council with zero-downtime failover and dynamic advisor routing:
    Delegates to configured advisors via advisor_manager.
    """
    target = "claude" if engine == "bare_single" else engine
    return query_configured_advisor(target, prompt, context=context, diff=diff, mode=mode, task=task, timeout=timeout, track_circuit=track_circuit)

def get_git_diff(cached: bool = False, head: bool = False, env: Optional[Dict[str, str]] = None, cwd: Optional[Path] = None, binary: bool = False) -> str:
    """
    Retrieve git diff from current repository, bypassing external diff drivers and textconv filters.

    ``cached`` -> staged changes vs HEAD; ``head`` -> the most recent commit (HEAD~1..HEAD),
    *not* the working tree against HEAD~1 - that would silently fold uncommitted edits into a
    "review the last commit" request.
    """
    # Only sanitize Git env when crossing into ephemeral worktrees or explicitly requested.
    # Preserve caller env (including alternate GIT_INDEX_FILE) for direct workspace operations.
    exec_env = dict(os.environ if env is None else env)
    target_cwd = cwd or Path.cwd()

    if binary:
        cmd = ["git", "diff", "--no-color", "--no-ext-diff", "--no-textconv", "--binary"]
    else:
        try:
            diff_ctx = max(0, int(exec_env.get("TRIAD_DIFF_CONTEXT", "1").strip() or "1"))
        except ValueError:
            diff_ctx = 1
        cmd = [
            "git",
            "diff",
            f"-U{diff_ctx}",
            "--ignore-cr-at-eol",
            "--no-color",
            "--find-renames",
            "--no-ext-diff",
            "--no-textconv",
        ]
    if cached:
        cmd.append("--cached")
    elif head:
        cmd.extend(["HEAD~1", "HEAD"])

    res = subprocess.run(
        cmd,
        cwd=str(target_cwd),
        env=exec_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace"
    )
    if res.returncode != 0:
        raise RuntimeError(f"git diff failed (exit code {res.returncode}): {res.stderr.strip() or res.stdout.strip()}")
    return res.stdout.strip()

# Lazy re-exports for cli.doctor, cli.review, patching, cli.gate, cli.hook, cli.mesh
# are resolved on demand via _LAZY_EXPORTS + __getattr__ above.


def _is_ci(env: Optional[Dict[str, str]] = None) -> bool:
    """Return True if running in a Continuous Integration environment (GitHub Actions, GitLab, etc.)."""
    exec_env = os.environ if env is None else env
    return str(exec_env.get("CI", "")).strip().lower() in ("1", "true", "yes")


def _normalize_single_target(raw: str) -> str:
    """Normalize a single target test pattern or file path into a test pattern (e.g. 'test_*.py')."""
    s = (raw or "").strip().replace("\\", "/")
    base = os.path.basename(s)
    if not base or base == _DEFAULT_TEST_PATTERN or s.endswith("/") or base in ("tests", "test"):
        return _DEFAULT_TEST_PATTERN
    if "*" in base:
        prefixed = base if base.startswith("test_") else f"test_{base}"
        return prefixed if prefixed.endswith(".py") else f"{prefixed}.py"
    stem = base[:-3] if base.endswith(".py") else base
    if not stem.startswith("test_"):
        stem = f"test_{stem}"
    return f"{stem}.py"


def _normalize_target(raw: str) -> str:
    """Normalize target test pattern(s) or file paths into test pattern(s) (e.g. 'test_*.py' or 'test_a.py,test_b.py')."""
    if not raw or not raw.strip():
        return _DEFAULT_TEST_PATTERN
    raw_str = raw.strip()
    if "," in raw_str:
        parts = [_normalize_single_target(p) for p in raw_str.split(",") if p.strip()]
        if any(p == _DEFAULT_TEST_PATTERN for p in parts) or not parts:
            return _DEFAULT_TEST_PATTERN
        return ",".join(sorted(set(parts)))
    return _normalize_single_target(raw_str)


def _check_apply_verified_safety(args, env: Optional[Dict[str, str]] = None) -> None:
    exec_env = os.environ if env is None else env
    if _is_ci(exec_env):
        return
    raw_target = getattr(args, "target", "") or exec_env.get("TRIAD_TEST_TARGET", "")
    norm_target = _normalize_target(raw_target)
    is_targeted_req = bool(
        (norm_target != _DEFAULT_TEST_PATTERN)
        or getattr(args, "targeted", False)
        or exec_env.get("TRIAD_TARGETED_TESTS") == "1"
    )
    if getattr(args, "apply_verified", False) and is_targeted_req:
        env_hint = " (via TRIAD_TARGETED_TESTS environment variable)" if exec_env.get("TRIAD_TARGETED_TESTS") == "1" else ""
        print(
            f"\n[Triad Gate Error] Cannot use --apply-verified with targeted test execution (--target / --targeted){env_hint}.\n"
            "A full test suite run is required before applying verified changes back to parent repository.",
            file=sys.stderr,
        )
        sys.exit(1)


def _resolve_worktree_review_and_anchor(
    repo_root: Union[str, Path],
    isolated_env: Dict[str, str],
    parent_state: dict,
    ref: str,
    is_explicit_ref: bool,
) -> Tuple[str, str]:
    """Compute (review_base, ref_to_use) for worktree creation and diffing."""
    empty_tree_oid = _lazy("get_empty_tree_oid")(Path(repo_root))
    if parent_state["is_unborn"]:
        ret, temp_commit, err = _lazy("run_subprocess_tree_safe")(
            ["git", "commit-tree", parent_state["candidate_tree"], "-m", "triad-temp-unborn-init"],
            cwd=repo_root, env=isolated_env,
        )
        if ret != 0 or not temp_commit.strip():
            print(f"\n❌ [Triad Worktree Error] Failed to create temporary root commit for unborn repo: {err}", file=sys.stderr)
            sys.exit(1)
        return empty_tree_oid, temp_commit.strip()
    if is_explicit_ref and not parent_state["has_changes"]:
        ret_base, base_rev_tree, _ = _lazy("run_subprocess_tree_safe")(["git", "rev-parse", f"{ref}~1^{{tree}}"], cwd=repo_root, env=isolated_env)
        review_base = base_rev_tree.strip() if ret_base == 0 and base_rev_tree.strip() else empty_tree_oid
        return review_base, ref
    return (parent_state.get("head_tree") or ref), ref


def _resolve_isolated_worktree_plan(
    args: Any,
    repo_root: Union[str, Path],
    base_env: Any,
    isolated_env: Dict[str, str],
    require_index: bool,
    enforce_clean_explicit_ref: bool,
) -> Tuple[dict, str, str, bool, str]:
    """Capture parent state and compute (parent_state, review_base, ref_to_use, transfer_local_changes, ref)."""
    ref = getattr(args, "ref", "HEAD") or "HEAD"
    if str(ref).startswith("-"):
        print(f"\n❌ [Triad Worktree Error] Invalid --ref {ref!r}: a ref must not start with '-'.", file=sys.stderr)
        sys.exit(1)
    try:
        parent_state = _lazy("capture_parent_state")(repo_root, env=base_env, require_index=require_index)
    except Exception as e:
        print(f"\n❌ [Triad Worktree Error] Failed to capture candidate parent state: {e}", file=sys.stderr)
        sys.exit(1)

    has_changes = parent_state["has_changes"]
    is_explicit_ref = False
    transfer_local_changes = True
    if enforce_clean_explicit_ref:
        is_explicit_ref = bool(getattr(args, "ref", None) and getattr(args, "ref") != "HEAD")
        if is_explicit_ref and has_changes:
            print(f"\n❌ [Triad Auto Error] Cannot run 'triad auto --ref {ref}' with uncommitted local changes in working directory or staged index.", file=sys.stderr)
            print("To fix: Commit or stash local changes, or omit '--ref' to operate on current working tree state.", file=sys.stderr)
            sys.exit(1)
        transfer_local_changes = has_changes or (not is_explicit_ref and not parent_state["is_unborn"])

    review_base, ref_to_use = _resolve_worktree_review_and_anchor(
        repo_root, isolated_env, parent_state, ref, is_explicit_ref,
    )
    return parent_state, review_base, ref_to_use, transfer_local_changes, ref


def _materialize_candidate_in_worktree(wt: Path, candidate_tree: str, isolated_env: Dict[str, str], transfer_local_changes: bool, is_unborn: bool) -> str:
    """Materialize candidate_tree into wt when needed and return base_tree."""
    if transfer_local_changes and not is_unborn:
        print(f"[Triad Worktree] Materializing candidate tree snapshot ({candidate_tree[:10]}) into isolated worktree...")
        ret, _, err = _lazy("run_subprocess_tree_safe")(["git", "read-tree", "-u", "--reset", candidate_tree], cwd=wt, env=isolated_env)
        if ret != 0:
            print(f"\n❌ [Triad Worktree Error] Failed to materialize candidate tree in isolated worktree: {err}", file=sys.stderr)
            sys.exit(1)
        ret, wt_tree, err = _lazy("run_subprocess_tree_safe")(["git", "write-tree"], cwd=wt, env=isolated_env)
        if ret != 0 or wt_tree.strip() != candidate_tree:
            print(f"\n❌ [Triad Worktree Error] Worktree tree mismatch (expected {candidate_tree}, got {wt_tree.strip()}): {err}", file=sys.stderr)
            sys.exit(1)
    ret, base_tree, err = _lazy("run_subprocess_tree_safe")(["git", "write-tree"], cwd=wt, env=isolated_env)
    if ret != 0 or not base_tree.strip():
        print(f"\n❌ [Triad Worktree Error] Failed to capture worktree base tree: {err}", file=sys.stderr)
        sys.exit(1)
    return base_tree.strip()


def _extract_worktree_recovery_patch(wt: Path, repo_root: Union[str, Path], isolated_env: Dict[str, str], base_tree: str, validated_tree: Optional[str]) -> Tuple[bytes, Path]:
    """Generate and persist recovery patch from worktree delta before teardown."""
    if not validated_tree:
        print("\n❌ [Triad Worktree Error] Self-healing succeeded but validated tree was not captured.", file=sys.stderr)
        sys.exit(1)
    diff_cmd = [
        "git", "diff", "--binary", "--full-index", "--no-color",
        "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/",
        base_tree, validated_tree, "--",
    ]
    ret, final_diff, err = _lazy("run_subprocess_tree_safe_bytes")(diff_cmd, cwd=wt, env=isolated_env)
    if ret != 0 or not final_diff.strip():
        err_msg = err.decode("utf-8", errors="replace") if isinstance(err, bytes) else str(err)
        print(f"\n❌ [Triad Worktree Error] Failed to extract verified patch delta from baseline: {err_msg}", file=sys.stderr)
        sys.exit(1)
    verified_patch = final_diff if final_diff.endswith(b"\n") else final_diff + b"\n"
    recovery_path = _lazy("get_recovery_patch_path")(Path(repo_root), unique=True)
    try:
        _lazy("write_atomic_patch")(recovery_path, verified_patch)
    except Exception as e:
        print(f"\n❌ [Triad Worktree Error] Failed to persist verified recovery patch before teardown: {e}", file=sys.stderr)
        sys.exit(1)
    return verified_patch, recovery_path


def _verify_parent_unchanged(
    repo_root: Union[str, Path],
    base_env: Any,
    require_index: bool,
    parent_state: dict,
    recovery_path: Optional[Path],
    error_label: str,
    phase_label: str,
) -> dict:
    """Re-verify parent HEAD, index, and working tree did not mutate during isolated execution."""
    initial_head_commit = parent_state.get("head_commit", "UNBORN")
    initial_index_tree = parent_state["index_tree"]
    initial_wt_tree = parent_state["wt_tree"]
    try:
        current_state = _lazy("capture_parent_state")(repo_root, env=base_env, require_index=require_index)
        if current_state.get("head_commit") != initial_head_commit:
            _lazy("_notice_recovery_patch")(recovery_path)
            print(f"\n❌ [{error_label}] Concurrent modification detected: parent git HEAD changed during {phase_label} (expected {initial_head_commit[:10]}, current {current_state.get('head_commit', '')[:10]}).", file=sys.stderr)
            sys.exit(1)
        if current_state["index_tree"] != initial_index_tree:
            _lazy("_notice_recovery_patch")(recovery_path)
            print(f"\n❌ [{error_label}] Concurrent modification detected: parent git index changed during {phase_label} (expected {initial_index_tree[:10]}, current {current_state['index_tree'][:10]}).", file=sys.stderr)
            sys.exit(1)
        if current_state["wt_tree"] != initial_wt_tree:
            _lazy("_notice_recovery_patch")(recovery_path)
            print(f"\n❌ [{error_label}] Concurrent modification detected: parent working tree modified during {phase_label}.", file=sys.stderr)
            sys.exit(1)
        return current_state
    except SystemExit:
        raise
    except Exception as e:
        _lazy("_notice_recovery_patch")(recovery_path)
        print(f"\n❌ [{error_label}] Failed concurrency re-verification of parent state: {e}", file=sys.stderr)
        sys.exit(1)


def _apply_verified_worktree_patch(
    repo_root: Union[str, Path],
    base_env: Any,
    initial_index_tree: str,
    current_wt_tree: str,
    base_tree: str,
    validated_tree: Optional[str],
    verified_patch_to_apply: Union[bytes, str],
    recovery_path: Optional[Path],
    apply_verified: bool,
    error_label: str,
    pause_commit_after_apply: bool,
    notify_async: bool,
) -> None:
    """Apply verified self-healing patch to parent workspace when --apply-verified is active."""
    if current_wt_tree != base_tree:
        _lazy("_notice_recovery_patch")(recovery_path)
        print(f"\n❌ [{error_label}] Workspace working tree baseline differs from verified worktree baseline (expected {base_tree[:10]}, current {current_wt_tree[:10]}).", file=sys.stderr)
        sys.exit(1)

    patch_bytes = verified_patch_to_apply if isinstance(verified_patch_to_apply, bytes) else verified_patch_to_apply.encode("utf-8")
    line_count = len(patch_bytes.splitlines())
    if not apply_verified:
        print("\n[Triad Closed Loop Note] A verified self-healing patch was produced in the worktree.")
        if recovery_path and recovery_path.exists():
            print(f"[Triad Notice] Preserved verified recovery patch at {recovery_path}")
        print("Run with '--apply-verified' to automatically merge passing self-healing fixes into your main workspace.")
        sys.exit(1)

    print(f"\n[Triad Closed Loop] Applying verified self-healing patch to main working tree ({line_count} lines)...")
    if not _lazy("apply_verified_patch_to_workspace")(patch_bytes, cwd=Path(repo_root), expected_baseline_tree=base_tree, expected_target_tree=validated_tree):
        print("! Error: Could not cleanly merge verified patch back to main working tree.")
        if recovery_path and recovery_path.exists():
            print(f"[Triad Notice] Preserved verified recovery patch at {recovery_path}")
        notify_event("Patch Merge Conflict", "Could not cleanly merge verified patch back to main working tree.", status="failed", timeout=1.5, async_dispatch=notify_async)
        sys.exit(1)

    try:
        post_apply_state = _lazy("capture_parent_state")(repo_root, env=base_env, require_index=False)
        if post_apply_state["index_tree"] != initial_index_tree:
            print("\n❌ [Triad Closed Loop Error] Git index unexpectedly modified during patch application.", file=sys.stderr)
            sys.exit(1)
    except SystemExit:
        raise
    except Exception as e:
        print(f"\n❌ [Triad Closed Loop Error] Failed to verify post-apply repository state: {e}", file=sys.stderr)
        sys.exit(1)

    print("✓ Successfully applied verified patch to working tree!")
    notify_event("Self-Healing Patch Applied", f"Merged {line_count} lines of verified fixes to main workspace.", status="success", timeout=1.5, async_dispatch=notify_async)
    print("\n[Triad Closed Loop Notice] A self-healing patch was applied to your working tree.")
    if pause_commit_after_apply:
        print("To ensure verified code is committed, the commit is paused. Please stage the changes (e.g. 'git add .') and commit again.")
        sys.exit(1)


def _run_in_isolated_worktree(
    args,
    env: Optional[Dict[str, str]],
    *,
    repo_root: Union[str, Path],
    prefix: str,
    require_index: bool,
    runner,
    error_label: str,
    phase_label: str,
    nm_phase_label: str,
    enforce_clean_explicit_ref: bool,
    pause_commit_after_apply: bool,
    notify_async: bool,
) -> None:
    """
    Shared orchestration for ``--worktree`` execution used by both ``triad gate`` and
    ``triad auto``. The lifecycle is:

      1. Snapshot the parent repository (HEAD, index tree, working-tree tree).
      2. Spawn an ephemeral worktree, materialize the candidate tree, provision deps.
      3. Run ``runner(isolated_args, isolated_env)`` inside it.
      4. If the run self-healed, extract a binary tree-to-tree patch and persist it to
         a recovery file under ``.git`` *before* the worktree is torn down.
      5. Re-verify the parent did not mutate concurrently (HEAD / index / working tree).
      6. Optionally (``--apply-verified``) apply the patch to the parent working tree.

    Every failure path exits non-zero (fail-closed). Parameters that differ between
    callers are the worktree ``prefix``, whether the candidate is the index
    (``require_index``, commit gating) or the working tree, the user-facing labels,
    whether an explicit ``--ref`` is rejected on a dirty parent, and whether a
    successfully applied patch pauses the commit (gate) or simply continues (auto).
    """
    base_env = env if env is not None else os.environ
    _check_apply_verified_safety(args, base_env)
    apply_verified = getattr(args, "apply_verified", False)
    isolated_env = _lazy("sanitize_worktree_env")(_lazy("clean_git_env")(base_env=env), repo_root)
    parent_state, review_base, ref_to_use, transfer_local_changes, _ = _resolve_isolated_worktree_plan(
        args, repo_root, base_env, isolated_env, require_index, enforce_clean_explicit_ref,
    )
    print(f"[Triad Worktree] Spawning isolated ephemeral git worktree from {repo_root} (ref: {ref_to_use[:10]})...")

    verified_patch_to_apply: Optional[bytes] = None
    recovery_path: Optional[Path] = None
    validated_tree: Optional[str] = None
    base_tree = ""

    with _lazy("isolated_worktree")(
        repo_root, branch_or_commit=ref_to_use, prefix=prefix, cd=True, env=isolated_env,
        init_submodules=getattr(args, "init_submodules", False),
        allow_file_protocol=getattr(args, "allow_file_protocol", False),
    ) as wt:
        print(f"[Triad Worktree] Active in: {wt}")
        isolated_env = _lazy("sanitize_worktree_env")(isolated_env, repo_root, wt)
        base_tree = _materialize_candidate_in_worktree(
            wt, parent_state["candidate_tree"], isolated_env, transfer_local_changes, parent_state["is_unborn"],
        )
        isolated_env["NODE_PRESERVE_SYMLINKS"] = "1"
        parent_nm = Path(repo_root) / "node_modules"
        parent_nm_snapshot = _lazy("capture_directory_snapshot")(parent_nm)
        prov = _lazy("provision_worktree_dependencies")(repo_root, wt)
        if prov:
            print(f"[Triad Worktree] Provisioned dependencies: {', '.join(prov)}")

        isolated_args = argparse.Namespace(**vars(args))
        for k, v in (
            ("worktree", False), ("_in_worktree", True),
            ("_originating_root", str(Path(repo_root).resolve())),
            ("_review_base", review_base), ("_self_healed_patches", []), ("_validated_tree", None),
        ):
            setattr(isolated_args, k, v)

        try:
            runner(isolated_args, isolated_env)
        finally:
            if hasattr(isolated_args, "_active_test_pattern"):
                setattr(args, "_active_test_pattern", getattr(isolated_args, "_active_test_pattern"))
            if parent_nm_snapshot is not None and _lazy("capture_directory_snapshot")(parent_nm) != parent_nm_snapshot:
                print(f"\n❌ [Triad Worktree Error] Parent node_modules was mutated or deleted during {nm_phase_label} in isolated worktree.", file=sys.stderr)
                sys.exit(1)

        if getattr(isolated_args, "_self_healed_patches", []):
            validated_tree = getattr(isolated_args, "_validated_tree", None)
            verified_patch_to_apply, recovery_path = _extract_worktree_recovery_patch(
                wt, repo_root, isolated_env, base_tree, validated_tree,
            )

    print("[Triad Worktree] Ephemeral worktree cleanly removed and unlinked.")
    current_state = _verify_parent_unchanged(
        repo_root, base_env, require_index, parent_state, recovery_path, error_label, phase_label,
    )
    if not verified_patch_to_apply:
        return
    _apply_verified_worktree_patch(
        repo_root, base_env, parent_state["index_tree"], current_state["wt_tree"],
        base_tree, validated_tree, verified_patch_to_apply, recovery_path,
        apply_verified, error_label, pause_commit_after_apply, notify_async,
    )


# cli.gate re-exports resolved lazily via _LAZY_EXPORTS.


def cmd_bench(args):
    """Run the Triad benchmark suite."""
    suite = getattr(args, "suite", "cases")
    if suite == "swebench":
        try:
            from bench.swebench_runner import run_swebench
        except ImportError:
            from triad.bench.swebench_runner import run_swebench

        run_swebench(
            engine=args.engine,
            limit=args.limit or 5,
            instance_id=args.case,
            mode="debug",
            judge_engine=getattr(args, "judge_engine", "claude"),
            workers=getattr(args, "workers", 2),
            verbose=args.verbose,
            docker_mode=getattr(args, "docker", "off"),
        )
        return

    try:
        from bench.run_bench import run_benchmark, DEFAULT_CASES_DIR
    except ImportError:
        from triad.bench.run_bench import run_benchmark, DEFAULT_CASES_DIR

    cases_dir = Path(args.cases_dir) if args.cases_dir else DEFAULT_CASES_DIR
    run_benchmark(
        cases_dir=cases_dir,
        engine=args.engine,
        limit=args.limit,
        case_id=args.case,
        judge_engine=getattr(args, "judge_engine", "claude"),
        verbose=args.verbose
    )

def _print_worktree_list() -> None:
    """Print registered git worktrees."""
    wts = _lazy("list_worktrees")()
    print(f"Active Git Worktrees ({len(wts)}):")
    for wt in wts:
        det = " (detached)" if wt.get("detached") else ""
        branch = f" [{wt.get('branch')}]" if wt.get("branch") else ""
        print(f"  - {wt['worktree']} {wt.get('head', '')[:8]}{branch}{det}")


def cmd_worktree(args):
    """Manage ephemeral git worktrees."""
    action = getattr(args, "wt_action", None)
    if action == "list" or not action:
        _print_worktree_list()
    elif action == "create":
        wt_path = _lazy("create_worktree")(".", branch_or_commit=args.ref, prefix=args.prefix)
        print(f"Created isolated worktree at: {wt_path}")
    elif action == "remove":
        removed = _lazy("remove_worktree")(args.path, force=args.force)
        print(f"{'Removed' if removed else 'Failed to remove'} worktree at: {args.path}")
    elif action == "prune":
        _lazy("prune_worktrees")(".")
        print("Pruned stale worktree metadata.")

def cmd_auto(args, env: Optional[Dict[str, str]] = None):
    """
    Auto-classify intent and autonomously route to the appropriate subsystem.
    Supports isolated worktree execution via --worktree (-w).
    """
    if getattr(args, "classify_only", False):
        _print_classification_only(args)
        return

    _check_apply_verified_safety(args, env)

    if getattr(args, "worktree", False):
        try:
            repo_root = _lazy("get_repo_root")(".", env=env)
        except Exception as e:
            print(f"[Triad Worktree Error] Not inside a git repository: {e}", file=sys.stderr)
            sys.exit(1)

        _run_in_isolated_worktree(
            args, env,
            repo_root=repo_root,
            prefix="triad-auto",
            require_index=False,
            runner=lambda a, e: _run_auto(a, env=e),
            error_label="Triad Worktree Error",
            phase_label="auto execution",
            nm_phase_label="auto-execution",
            enforce_clean_explicit_ref=True,
            pause_commit_after_apply=False,
            notify_async=False,
        )
        return

    _run_auto(args, env=env)


def _resolve_auto_inputs(args) -> Tuple[str, str, Optional[str]]:
    """Normalize the (prompt, diff, context) triple that ``triad auto`` classifies."""
    diff_file = getattr(args, "diff_file", None)
    stdin_is_diff = diff_file == "-"

    prompt = getattr(args, "prompt", "")
    if isinstance(prompt, list):
        prompt = " ".join(prompt).strip()
    # stdin can only be consumed once: when it carries the diff, never read it as the prompt.
    if not prompt and not stdin_is_diff and not sys.stdin.isatty():
        prompt = sys.stdin.read().strip()
    setattr(args, "prompt", prompt)

    diff_content = ""
    if diff_file:
        if stdin_is_diff:
            diff_content = sys.stdin.read()
        elif os.path.exists(diff_file):
            with open(diff_file, "r", encoding="utf-8", errors="replace") as f:
                diff_content = f.read()

    context = getattr(args, "context", None) or None
    context_file = getattr(args, "context_file", "")
    if context_file and os.path.exists(context_file):
        with open(context_file, "r", encoding="utf-8", errors="replace") as f:
            context = f.read()
    return prompt, diff_content, context


def _print_classification_only(args) -> None:
    """``triad auto --classify-only``: emit the intent decision as JSON without executing it."""
    prompt, diff_content, context = _resolve_auto_inputs(args)
    classification = classify_intent(prompt, context=context, diff=diff_content)
    if getattr(args, "competition", False):
        classification.suggested_engine = "competition"
    payload = {
        "intent": classification.intent,
        "confidence": classification.confidence,
        "reason": classification.reason,
        "suggested_mode": classification.suggested_mode,
        "suggested_engine": classification.suggested_engine,
        "high_stakes": classification.high_stakes,
        "metadata": classification.metadata,
    }
    print(json.dumps(payload, indent=2))


def _run_auto(args, env: Optional[Dict[str, str]] = None):
    prompt, diff_content, context = _resolve_auto_inputs(args)
    classification = classify_intent(prompt, context=context, diff=diff_content)

    # Force competition if user passed flag
    if getattr(args, "competition", False):
        classification.suggested_engine = "competition"

    execute_intent(classification, prompt, args, env=env)


def cmd_listen(args):
    """Start the Triad Ambient HTTP server daemon."""
    try:
        from triad.server import start_server
    except ImportError:
        from server import start_server

    port = getattr(args, "port", 8789)
    host = getattr(args, "host", "127.0.0.1")
    start_server(host=host, port=port)


TRIAD_HOOK_SIGNATURE = "# Triad Autonomous Pre-Commit Gate Hook"
TRIAD_USER_WRAPPER_START = "# --- Triad Execution Wrapper [START] ---"
TRIAD_USER_WRAPPER_END = "# --- Triad Execution Wrapper [END] ---"
TRIAD_USER_BODY_START = "# --- Triad User Hook Body [START] ---"
TRIAD_USER_BODY_END = "# --- Triad User Hook Body [END] ---"


def _render_triad_hook_block(backup_name: Optional[str] = None) -> str:
    owned_tag = f"# TRIAD_BACKUP_OWNED: {backup_name or 'none'}\n"
    return (
        f"# --- {TRIAD_HOOK_SIGNATURE} [START] ---\n"
        f"{owned_tag}"
        f"USER_EXIT=$?\n"
        f"if [ $USER_EXIT -ne 0 ]; then\n"
        f"    exit $USER_EXIT\n"
        f"fi\n"
        f'TRIAD_HOOK_DIR="$(cd "$(dirname "$0")" 2>/dev/null && pwd)"\n'
        f'if [ "${{TRIAD_GATE_ACTIVE:-}}" != "1" ]; then\n'
        f"    if command -v triad >/dev/null 2>&1; then\n"
        f"        triad gate --worktree --apply-verified || exit $?\n"
        f"    elif command -v triad.cmd >/dev/null 2>&1; then\n"
        f"        triad.cmd gate --worktree --apply-verified || exit $?\n"
        f'    elif command -v python3 >/dev/null 2>&1 && python3 -c "import triad" >/dev/null 2>&1; then\n'
        f"        python3 -m triad gate --worktree --apply-verified || exit $?\n"
        f'    elif command -v python >/dev/null 2>&1 && python -c "import triad" >/dev/null 2>&1; then\n'
        f"        python -m triad gate --worktree --apply-verified || exit $?\n"
        f"    else\n"
        f'        if [ "${{TRIAD_SKIP_MISSING:-0}}" = "1" ] || [ "${{TRIAD_OPTIONAL:-0}}" = "1" ]; then\n'
        f'            echo "⚠️ [Triad Hook Notice] Triad CLI not detected on this system. Skipping autonomous gate (TRIAD_SKIP_MISSING / TRIAD_OPTIONAL set)."\n'
        f"        else\n"
        f'            echo "❌ [Triad Hook Error] Triad CLI not found on PATH or via python module."\n'
        f'            echo "To fix: Ensure \'triad\' is on PATH, or run: python -m triad hook install"\n'
        f'            echo "To bypass intentionally for this commit, run: git commit --no-verify or set TRIAD_SKIP_MISSING=1"\n'
        f"            exit 1\n"
        f"        fi\n"
        f"    fi\n"
        f"fi\n"
        f"# --- {TRIAD_HOOK_SIGNATURE} [END] ---\n"
    )

TRIAD_HOOK_BLOCK = _render_triad_hook_block("none")


def _render_hook_template(backup_name: Optional[str] = "pre-commit.legacy", should_execute_backup: bool = True) -> str:
    hook_block = _render_triad_hook_block(backup_name)
    owned_val = backup_name or "none"
    owned_tag = f"# TRIAD_BACKUP_OWNED: {owned_val}\n"
    active_val = "1" if should_execute_backup else "0"
    active_tag = f"# TRIAD_BACKUP_ACTIVE: {active_val}\n"
    return f"""#!/bin/sh
{TRIAD_HOOK_SIGNATURE}
{owned_tag}{active_tag}# Automatically verifies type safety, test suites, and Advisory Council review in an isolated worktree.

HOOK_DIR=$(dirname "$0")

# 1. Execute explicitly owned legacy/third-party pre-commit hook first
BACKUP_ACTIVE="{active_val}"
OWNED_BACKUP="{backup_name or ''}"
if [ "$BACKUP_ACTIVE" = "1" ]; then
    if [ -z "$OWNED_BACKUP" ]; then
        if [ -f "$HOOK_DIR/pre-commit.legacy" ] || [ -L "$HOOK_DIR/pre-commit.legacy" ]; then
            OWNED_BACKUP="pre-commit.legacy"
        fi
    fi
    if [ -n "$OWNED_BACKUP" ] && [ "$OWNED_BACKUP" != "none" ]; then
        legacy_hook="$HOOK_DIR/$OWNED_BACKUP"
        if [ ! -e "$legacy_hook" ] && [ ! -L "$legacy_hook" ]; then
            _COMMON_DIR=$(git rev-parse --git-common-dir 2>/dev/null || git rev-parse --git-dir 2>/dev/null || echo "")
            if [ -n "$_COMMON_DIR" ] && ( [ -e "$_COMMON_DIR/hooks/$OWNED_BACKUP" ] || [ -L "$_COMMON_DIR/hooks/$OWNED_BACKUP" ] ); then
                legacy_hook="$_COMMON_DIR/hooks/$OWNED_BACKUP"
            fi
        fi
        if [ ! -e "$legacy_hook" ] && [ ! -L "$legacy_hook" ]; then
            echo "❌ [Triad Hook Error] Expected legacy pre-commit hook '$OWNED_BACKUP' is missing." >&2
            exit 1
        fi
        if [ -L "$legacy_hook" ] && [ ! -e "$legacy_hook" ]; then
            echo "❌ [Triad Hook Error] Legacy pre-commit hook '$OWNED_BACKUP' is a dangling symlink." >&2
            exit 1
        fi
        # A missing executable bit must not skip the legacy hook. Git may
        # store it as 0644, and this wrapper invokes the shebang interpreter
        # explicitly, which does not require +x on the script itself.
        if grep -q "Triad Autonomous Pre-Commit Gate Hook" "$legacy_hook" 2>/dev/null; then
            echo "❌ [Triad Hook Error] Circular legacy hook execution detected in '$OWNED_BACKUP'." >&2
            exit 1
        fi

        LEGACY_DIR=$(cd "$(dirname "$legacy_hook")" && pwd)
        legacy_hook="$LEGACY_DIR/$(basename "$legacy_hook")"
        TARGET_HOOK="$HOOK_DIR/pre-commit"
        export TARGET_HOOK
        TRIAD_ORIGINAL_HOOK="$HOOK_DIR/pre-commit"
        export TRIAD_ORIGINAL_HOOK

        if [ $# -gt 16 ]; then
            echo "❌ [Triad Hook Error] Pre-commit hook arguments exceed maximum supported count (16)." >&2
            exit 1
        fi

        _TRIAD_ORIG_COUNT=$#
        _idx=1
        for _a in "$@"; do
            case $_idx in
                1) _TRIAD_ARG_1="$_a" ;; 2) _TRIAD_ARG_2="$_a" ;; 3) _TRIAD_ARG_3="$_a" ;; 4) _TRIAD_ARG_4="$_a" ;;
                5) _TRIAD_ARG_5="$_a" ;; 6) _TRIAD_ARG_6="$_a" ;; 7) _TRIAD_ARG_7="$_a" ;; 8) _TRIAD_ARG_8="$_a" ;;
                9) _TRIAD_ARG_9="$_a" ;; 10) _TRIAD_ARG_10="$_a" ;; 11) _TRIAD_ARG_11="$_a" ;; 12) _TRIAD_ARG_12="$_a" ;;
                13) _TRIAD_ARG_13="$_a" ;; 14) _TRIAD_ARG_14="$_a" ;; 15) _TRIAD_ARG_15="$_a" ;; 16) _TRIAD_ARG_16="$_a" ;;
            esac
            _idx=$((_idx + 1))
        done

        _triad_exec_split_args() {{
            "$@"
            return $?
        }}

        FIRST_LINE=$(head -n 1 "$legacy_hook" 2>/dev/null || true)
        case "$FIRST_LINE" in
            "#!"*)
                RAW_INTERP=$(printf '%s\\n' "$FIRST_LINE" | sed -e 's/^#![[:blank:]]*//')
                ;;
            *)
                RAW_INTERP=""
                ;;
        esac

        _triad_parse_shebang_tokens() {{
            _raw=$(printf '%s\\n' "$1" | tr "\\\\\\\\" "/")
            _TOK_COUNT=0
            _rem="$_raw"
            _cur=""
            _has=0
            _in_sq=0
            _in_dq=0
            _esc=0

            _add_tok() {{
                if [ $_TOK_COUNT -ge 16 ]; then
                    echo "❌ [Triad Hook Error] Legacy shebang exceeds maximum supported token count (16)." >&2
                    exit 1
                fi
                _TOK_COUNT=$((_TOK_COUNT + 1))
                case $_TOK_COUNT in
                    1) _TOK_1="$1" ;; 2) _TOK_2="$1" ;; 3) _TOK_3="$1" ;; 4) _TOK_4="$1" ;;
                    5) _TOK_5="$1" ;; 6) _TOK_6="$1" ;; 7) _TOK_7="$1" ;; 8) _TOK_8="$1" ;;
                    9) _TOK_9="$1" ;; 10) _TOK_10="$1" ;; 11) _TOK_11="$1" ;; 12) _TOK_12="$1" ;;
                    13) _TOK_13="$1" ;; 14) _TOK_14="$1" ;; 15) _TOK_15="$1" ;; 16) _TOK_16="$1" ;;
                esac
            }}

            set -f
            while [ -n "$_rem" ]; do
                _c="${{_rem%"${{_rem#?}}"}}"
                _rem="${{_rem#?}}"
                if [ "$_esc" -eq 1 ]; then
                    _cur="${{_cur}}${{_c}}"
                    _has=1
                    _esc=0
                elif [ "$_in_sq" -eq 1 ]; then
                    if [ "$_c" = "'" ]; then
                        _in_sq=0
                    else
                        _cur="${{_cur}}${{_c}}"
                    fi
                elif [ "$_in_dq" -eq 1 ]; then
                    if [ "$_c" = '\\' ]; then
                        _esc=1
                    elif [ "$_c" = '"' ]; then
                        _in_dq=0
                    else
                        _cur="${{_cur}}${{_c}}"
                    fi
                else
                    if [ "$_c" = '\\' ]; then
                        _has=1
                        _esc=1
                    elif [ "$_c" = "'" ]; then
                        _has=1
                        _in_sq=1
                    elif [ "$_c" = '"' ]; then
                        _has=1
                        _in_dq=1
                    elif [ "$_c" = " " ] || [ "$_c" = "	" ]; then
                        if [ "$_has" -eq 1 ]; then
                            _add_tok "$_cur"
                            _cur=""
                            _has=0
                        fi
                    else
                        _cur="${{_cur}}${{_c}}"
                        _has=1
                    fi
                fi
            done
            if [ "$_has" -eq 1 ]; then
                _add_tok "$_cur"
            fi
            set +f
        }}

        _triad_get_token() {{
            case "$1" in
                1) _TOK_VAL="$_TOK_1" ;; 2) _TOK_VAL="$_TOK_2" ;; 3) _TOK_VAL="$_TOK_3" ;; 4) _TOK_VAL="$_TOK_4" ;;
                5) _TOK_VAL="$_TOK_5" ;; 6) _TOK_VAL="$_TOK_6" ;; 7) _TOK_VAL="$_TOK_7" ;; 8) _TOK_VAL="$_TOK_8" ;;
                9) _TOK_VAL="$_TOK_9" ;; 10) _TOK_VAL="$_TOK_10" ;; 11) _TOK_VAL="$_TOK_11" ;; 12) _TOK_VAL="$_TOK_12" ;;
                13) _TOK_VAL="$_TOK_13" ;; 14) _TOK_VAL="$_TOK_14" ;; 15) _TOK_VAL="$_TOK_15" ;; 16) _TOK_VAL="$_TOK_16" ;;
                *) _TOK_VAL="" ;;
            esac
        }}

        _triad_parse_shebang_tokens "$RAW_INTERP"

        _cur_idx=1
        _use_env=0
        _INTERP_BIN=""
        _ENV_OPT_COUNT=0
        _FLAG_COUNT=0

        _add_env_opt() {{
            if [ $_ENV_OPT_COUNT -ge 16 ]; then
                echo "❌ [Triad Hook Error] Legacy shebang exceeds maximum supported env options (16)." >&2
                exit 1
            fi
            _ENV_OPT_COUNT=$((_ENV_OPT_COUNT + 1))
            case $_ENV_OPT_COUNT in
                1) _ENV_OPT_1="$1" ;; 2) _ENV_OPT_2="$1" ;; 3) _ENV_OPT_3="$1" ;; 4) _ENV_OPT_4="$1" ;;
                5) _ENV_OPT_5="$1" ;; 6) _ENV_OPT_6="$1" ;; 7) _ENV_OPT_7="$1" ;; 8) _ENV_OPT_8="$1" ;;
                9) _ENV_OPT_9="$1" ;; 10) _ENV_OPT_10="$1" ;; 11) _ENV_OPT_11="$1" ;; 12) _ENV_OPT_12="$1" ;;
                13) _ENV_OPT_13="$1" ;; 14) _ENV_OPT_14="$1" ;; 15) _ENV_OPT_15="$1" ;; 16) _ENV_OPT_16="$1" ;;
            esac
        }}

        _add_flag() {{
            if [ $_FLAG_COUNT -ge 16 ]; then
                echo "❌ [Triad Hook Error] Legacy shebang exceeds maximum supported flags (16)." >&2
                exit 1
            fi
            _FLAG_COUNT=$((_FLAG_COUNT + 1))
            case $_FLAG_COUNT in
                1) _FLAG_1="$1" ;; 2) _FLAG_2="$1" ;; 3) _FLAG_3="$1" ;; 4) _FLAG_4="$1" ;;
                5) _FLAG_5="$1" ;; 6) _FLAG_6="$1" ;; 7) _FLAG_7="$1" ;; 8) _FLAG_8="$1" ;;
                9) _FLAG_9="$1" ;; 10) _FLAG_10="$1" ;; 11) _FLAG_11="$1" ;; 12) _FLAG_12="$1" ;;
                13) _FLAG_13="$1" ;; 14) _FLAG_14="$1" ;; 15) _FLAG_15="$1" ;; 16) _FLAG_16="$1" ;;
            esac
        }}

        if [ $_TOK_COUNT -gt 0 ]; then
            _triad_get_token 1
            _first_base=$(basename "$_TOK_VAL" 2>/dev/null || printf '%s\\n' "$_TOK_VAL")
            if [ "$_first_base" = "env" ]; then
                _use_env=1
                _cur_idx=2
                while [ $_cur_idx -le $_TOK_COUNT ]; do
                    _triad_get_token $_cur_idx
                    _cur_idx=$((_cur_idx + 1))
                    case "$_TOK_VAL" in
                        -S|--split-string)
                            ;;
                        -i|--ignore-environment)
                            _add_env_opt "-i"
                            ;;
                        -u)
                            _add_env_opt "-u"
                            if [ $_cur_idx -le $_TOK_COUNT ]; then
                                _triad_get_token $_cur_idx
                                _cur_idx=$((_cur_idx + 1))
                                _add_env_opt "$_TOK_VAL"
                            fi
                            ;;
                        *=*)
                            _add_env_opt "$_TOK_VAL"
                            ;;
                        -*)
                            ;;
                        *)
                            _INTERP_BIN="$_TOK_VAL"
                            break
                            ;;
                    esac
                done
            else
                _INTERP_BIN="$_TOK_VAL"
                _cur_idx=2
            fi
            while [ $_cur_idx -le $_TOK_COUNT ]; do
                _triad_get_token $_cur_idx
                _cur_idx=$((_cur_idx + 1))
                _add_flag "$_TOK_VAL"
            done
        fi

        set -f
        set --
        if [ "$_use_env" -eq 1 ]; then
            set -- "$@" "env"
            _eidx=1
            while [ $_eidx -le $_ENV_OPT_COUNT ]; do
                case $_eidx in
                    1) set -- "$@" "$_ENV_OPT_1" ;; 2) set -- "$@" "$_ENV_OPT_2" ;;
                    3) set -- "$@" "$_ENV_OPT_3" ;; 4) set -- "$@" "$_ENV_OPT_4" ;;
                    5) set -- "$@" "$_ENV_OPT_5" ;; 6) set -- "$@" "$_ENV_OPT_6" ;;
                    7) set -- "$@" "$_ENV_OPT_7" ;; 8) set -- "$@" "$_ENV_OPT_8" ;;
                    9) set -- "$@" "$_ENV_OPT_9" ;; 10) set -- "$@" "$_ENV_OPT_10" ;;
                    11) set -- "$@" "$_ENV_OPT_11" ;; 12) set -- "$@" "$_ENV_OPT_12" ;;
                    13) set -- "$@" "$_ENV_OPT_13" ;; 14) set -- "$@" "$_ENV_OPT_14" ;;
                    15) set -- "$@" "$_ENV_OPT_15" ;; 16) set -- "$@" "$_ENV_OPT_16" ;;
                esac
                _eidx=$((_eidx + 1))
            done
        fi

        _interp_base=$(basename "$_INTERP_BIN" 2>/dev/null || printf '%s\\n' "$_INTERP_BIN")
        _interp_base_lower=$(printf '%s\\n' "$_interp_base" | tr '[:upper:]' '[:lower:]')

        case "$_interp_base_lower" in
            bash|zsh|ksh)
                # Own child process. Pass the script file to its shebang
                # interpreter so bash arrays, [[ ]], and exec run there and
                # not inside this #!/bin/sh (dash) wrapper. `exec` in the
                # legacy hook replaces only that child; $? still propagates.
                _cmd="${{_INTERP_BIN:-bash}}"
                set -- "$@" "$_cmd"
                _fidx=1
                while [ $_fidx -le $_FLAG_COUNT ]; do
                    case $_fidx in
                        1) set -- "$@" "$_FLAG_1" ;; 2) set -- "$@" "$_FLAG_2" ;; 3) set -- "$@" "$_FLAG_3" ;; 4) set -- "$@" "$_FLAG_4" ;;
                        5) set -- "$@" "$_FLAG_5" ;; 6) set -- "$@" "$_FLAG_6" ;; 7) set -- "$@" "$_FLAG_7" ;; 8) set -- "$@" "$_FLAG_8" ;;
                        9) set -- "$@" "$_FLAG_9" ;; 10) set -- "$@" "$_FLAG_10" ;; 11) set -- "$@" "$_FLAG_11" ;; 12) set -- "$@" "$_FLAG_12" ;;
                        13) set -- "$@" "$_FLAG_13" ;; 14) set -- "$@" "$_FLAG_14" ;; 15) set -- "$@" "$_FLAG_15" ;; 16) set -- "$@" "$_FLAG_16" ;;
                    esac
                    _fidx=$((_fidx + 1))
                done
                set -- "$@" "$legacy_hook"
                ;;
            sh|dash|ash)
                # POSIX sh stays a child too. Source it with $0 set to the
                # pre-commit path so basename "$0" checks keep working.
                _cmd="${{_INTERP_BIN:-sh}}"
                set -- "$@" "$_cmd"
                _fidx=1
                while [ $_fidx -le $_FLAG_COUNT ]; do
                    case $_fidx in
                        1) set -- "$@" "$_FLAG_1" ;; 2) set -- "$@" "$_FLAG_2" ;; 3) set -- "$@" "$_FLAG_3" ;; 4) set -- "$@" "$_FLAG_4" ;;
                        5) set -- "$@" "$_FLAG_5" ;; 6) set -- "$@" "$_FLAG_6" ;; 7) set -- "$@" "$_FLAG_7" ;; 8) set -- "$@" "$_FLAG_8" ;;
                        9) set -- "$@" "$_FLAG_9" ;; 10) set -- "$@" "$_FLAG_10" ;; 11) set -- "$@" "$_FLAG_11" ;; 12) set -- "$@" "$_FLAG_12" ;;
                        13) set -- "$@" "$_FLAG_13" ;; 14) set -- "$@" "$_FLAG_14" ;; 15) set -- "$@" "$_FLAG_15" ;; 16) set -- "$@" "$_FLAG_16" ;;
                    esac
                    _fidx=$((_fidx + 1))
                done
                set -- "$@" -c 'script="$1"; shift; . "$script"' "$HOOK_DIR/pre-commit" "$legacy_hook"
                ;;
            python*|pypy*)
                _cmd="${{_INTERP_BIN:-python3}}"
                set -- "$@" "$_cmd"
                _fidx=1
                while [ $_fidx -le $_FLAG_COUNT ]; do
                    case $_fidx in
                        1) set -- "$@" "$_FLAG_1" ;; 2) set -- "$@" "$_FLAG_2" ;; 3) set -- "$@" "$_FLAG_3" ;; 4) set -- "$@" "$_FLAG_4" ;;
                        5) set -- "$@" "$_FLAG_5" ;; 6) set -- "$@" "$_FLAG_6" ;; 7) set -- "$@" "$_FLAG_7" ;; 8) set -- "$@" "$_FLAG_8" ;;
                        9) set -- "$@" "$_FLAG_9" ;; 10) set -- "$@" "$_FLAG_10" ;; 11) set -- "$@" "$_FLAG_11" ;; 12) set -- "$@" "$_FLAG_12" ;;
                        13) set -- "$@" "$_FLAG_13" ;; 14) set -- "$@" "$_FLAG_14" ;; 15) set -- "$@" "$_FLAG_15" ;; 16) set -- "$@" "$_FLAG_16" ;;
                    esac
                    _fidx=$((_fidx + 1))
                done
                set -- "$@" -c 'import os, sys; orig = sys.argv[1]; p = sys.argv[2]; sys.argv = [orig] + sys.argv[3:]; sys.path[0] = os.path.dirname(os.path.abspath(orig)); bp = os.path.dirname(os.path.abspath(p)); sys.path.insert(1, bp) if bp != sys.path[0] else None; m = sys.modules["__main__"]; m.__file__ = orig; f = open(p, "rb"); c = compile(f.read(), orig, "exec"); f.close(); exec(c, m.__dict__)' "$HOOK_DIR/pre-commit" "$legacy_hook"
                ;;
            *)
                if [ -n "$_INTERP_BIN" ]; then
                    set -- "$@" "$_INTERP_BIN"
                    _fidx=1
                    while [ $_fidx -le $_FLAG_COUNT ]; do
                        case $_fidx in
                            1) set -- "$@" "$_FLAG_1" ;; 2) set -- "$@" "$_FLAG_2" ;; 3) set -- "$@" "$_FLAG_3" ;; 4) set -- "$@" "$_FLAG_4" ;;
                            5) set -- "$@" "$_FLAG_5" ;; 6) set -- "$@" "$_FLAG_6" ;; 7) set -- "$@" "$_FLAG_7" ;; 8) set -- "$@" "$_FLAG_8" ;;
                            9) set -- "$@" "$_FLAG_9" ;; 10) set -- "$@" "$_FLAG_10" ;; 11) set -- "$@" "$_FLAG_11" ;; 12) set -- "$@" "$_FLAG_12" ;;
                            13) set -- "$@" "$_FLAG_13" ;; 14) set -- "$@" "$_FLAG_14" ;; 15) set -- "$@" "$_FLAG_15" ;; 16) set -- "$@" "$_FLAG_16" ;;
                        esac
                        _fidx=$((_fidx + 1))
                    done
                    set -- "$@" "$legacy_hook"
                elif [ -x "$legacy_hook" ]; then
                    set -- "$@" "$legacy_hook"
                else
                    set -- "$@" "sh" -c 'script="$1"; shift; . "$script"' "$HOOK_DIR/pre-commit" "$legacy_hook"
                fi
                ;;
        esac

        _idx=1
        while [ $_idx -le $_TRIAD_ORIG_COUNT ]; do
            case $_idx in
                1) set -- "$@" "$_TRIAD_ARG_1" ;; 2) set -- "$@" "$_TRIAD_ARG_2" ;;
                3) set -- "$@" "$_TRIAD_ARG_3" ;; 4) set -- "$@" "$_TRIAD_ARG_4" ;;
                5) set -- "$@" "$_TRIAD_ARG_5" ;; 6) set -- "$@" "$_TRIAD_ARG_6" ;;
                7) set -- "$@" "$_TRIAD_ARG_7" ;; 8) set -- "$@" "$_TRIAD_ARG_8" ;;
                9) set -- "$@" "$_TRIAD_ARG_9" ;; 10) set -- "$@" "$_TRIAD_ARG_10" ;;
                11) set -- "$@" "$_TRIAD_ARG_11" ;; 12) set -- "$@" "$_TRIAD_ARG_12" ;;
                13) set -- "$@" "$_TRIAD_ARG_13" ;; 14) set -- "$@" "$_TRIAD_ARG_14" ;;
                15) set -- "$@" "$_TRIAD_ARG_15" ;; 16) set -- "$@" "$_TRIAD_ARG_16" ;;
            esac
            _idx=$((_idx + 1))
        done

        set +f

        # Dispatch via _triad_exec_split_args compatibility wrapper -- "$@"
        _triad_exec_split_args "$@"
        LEGACY_EXIT=$?
        if [ $LEGACY_EXIT -ne 0 ]; then
            echo "[Triad Hook] Legacy pre-commit hook $(basename "$legacy_hook") failed (exit code $LEGACY_EXIT). Aborting commit."
            exit $LEGACY_EXIT
        fi
    fi
fi

# 2. Pre-commit gate enforcement
{hook_block}
"""

TRIAD_HOOK_TEMPLATE = _render_hook_template("none")


def get_git_common_dir(repo_path: Union[str, Path] = ".") -> Path:
    """Resolve the common git directory for a repo or linked worktree."""
    ret_c, out_c, _ = _lazy("run_subprocess_tree_safe")(["git", "rev-parse", "--git-common-dir"], cwd=repo_path)
    if ret_c == 0 and out_c.strip():
        p = Path(out_c.strip())
        if not p.is_absolute():
            p = (Path(repo_path) / p).resolve()
        return p
    ret_g, out_g, _ = _lazy("run_subprocess_tree_safe")(["git", "rev-parse", "--git-dir"], cwd=repo_path)
    if ret_g == 0 and out_g.strip():
        p = Path(out_g.strip())
        if not p.is_absolute():
            p = (Path(repo_path) / p).resolve()
        return p
    return (Path(repo_path) / ".git").resolve()


def get_git_hooks_dir(repo_path: str = ".") -> Path:
    """Resolve the git hooks directory for a repo or worktree."""
    ret, out, _ = _lazy("run_subprocess_tree_safe")(["git", "rev-parse", "--git-path", "hooks"], cwd=repo_path)
    if ret == 0 and out.strip():
        p = Path(out.strip())
        if not p.is_absolute():
            p = (Path(repo_path) / p).resolve()
        return p
    return (Path(repo_path) / ".git" / "hooks").resolve()


def resolve_target_hook_file(repo_root: Union[str, Path], hook_name: str = "pre-commit") -> Path:
    """
    Resolve the actual hook script to install into or manage.
    Handles standard git hooks, custom core.hooksPath, and modern Husky v9 bootstrap layouts.
    Strictly follows Git's effective hooks directory. Redirects to .husky only when Git's
    active hook entrypoint or core.hooksPath demonstrably delegates to Husky.
    Preserves symlinks on .husky hooks without resolving them to underlying targets.
    """
    repo_root = Path(repo_root).resolve()
    hooks_dir = get_git_hooks_dir(repo_root)
    primary_hook = hooks_dir / hook_name

    # Check for modern Husky layout:
    # Redirect to .husky only when Git's active hook entrypoint or core.hooksPath demonstrably delegates to Husky.
    # 1. hooks_dir is literally within .husky ('_') or is .husky
    if hooks_dir.name == "_" and hooks_dir.parent.name == _HUSKY_DIRNAME:
        return hooks_dir.parent / hook_name
    if hooks_dir.name == _HUSKY_DIRNAME:
        return hooks_dir / hook_name

    # 2. primary_hook delegates to a bootstrap like "${0%/*}/h" or "/_/h" or "husky.sh"
    if primary_hook.exists():
        try:
            content = primary_hook.read_text(encoding="utf-8", errors="replace")
            if "${0%/*}/h" in content or "/_/h" in content or "husky.sh" in content:
                husky_user_hook = repo_root / _HUSKY_DIRNAME / hook_name
                if husky_user_hook != primary_hook and (husky_user_hook.is_symlink() or husky_user_hook.exists() or (repo_root / _HUSKY_DIRNAME / "_").exists()):
                    return husky_user_hook
        except Exception:
            pass

    return primary_hook


def _shebang_interpreter_name(first_line: str) -> str:
    """Return the interpreter basename from a shebang, or ''."""
    if not first_line.startswith("#!"):
        return ""
    match = re.search(r"^#!\s*(?:[^\s]*/env(?:\s+-\S+)*\s+)?([^\s]+)", first_line)
    if not match:
        return ""
    return Path(match.group(1)).name.lower()


def _safe_to_inline_under_sh(first_line: str) -> bool:
    """True when the body can be inlined into the ``#!/bin/sh`` wrapper.

    bash, zsh, and ksh must be chained and executed as their own child so
    their shebang is honored. Inlining them runs that syntax under dash when
    Git invokes the hook with ``sh``.
    """
    return _shebang_interpreter_name(first_line) in {"sh", "dash", "ash"}


def is_posix_shell_shebang(first_line: str) -> bool:
    """
    Check if the first line is a valid shebang for a POSIX-compatible shell.
    Strictly allowlists POSIX shells: sh, bash, zsh, dash, ash, ksh.
    Rejects fish, pwsh, python, node, perl, ruby, etc.
    """
    interp = _shebang_interpreter_name(first_line)
    return interp in {"sh", "bash", "zsh", "dash", "ash", "ksh"}


def _update_brace_depth(code_part: str, func_depth: int, in_func_header: bool) -> Tuple[int, bool]:
    """Track shell function brace nesting depth across characters in a stripped line."""
    for char in code_part:
        if char == "{" and in_func_header:
            func_depth += 1
            in_func_header = False
        elif char == "}" and func_depth > 0:
            func_depth -= 1
    return func_depth, in_func_header


def _has_top_level_return(content: str) -> bool:
    """
    Detect if a shell script contains a top-level 'return' statement (outside function definitions).
    Scripts containing top-level returns are meant to be sourced, and fail inside subshells.
    """
    if not re.search(r"\breturn\b", content):
        return False

    func_depth = 0
    in_func_header = False
    for line in content.splitlines():
        code_part = re.sub(r"#.*$", "", line).strip()
        if not code_part:
            continue
        if re.search(r"\b(?:function\s+\w+|\w+\s*\(\s*\))", code_part):
            in_func_header = True
        func_depth, in_func_header = _update_brace_depth(code_part, func_depth, in_func_header)
        if func_depth == 0 and re.search(r"\breturn\b", code_part):
            return True
    return False


_TRIAD_GATE_BLOCK_RE = re.compile(
    r"\n?# --- # Triad Autonomous Pre-Commit Gate Hook \[START\] ---.*?# --- # Triad Autonomous Pre-Commit Gate Hook \[END\] ---\n?",
    re.DOTALL,
)


def _strip_single_edge_newline(text: str, *, leading: bool = False, trailing: bool = False) -> str:
    """Remove at most one CRLF/LF from the requested edge(s)."""
    if leading:
        if text.startswith("\r\n"):
            text = text[2:]
        elif text.startswith("\n"):
            text = text[1:]
    if trailing:
        if text.endswith("\r\n"):
            text = text[:-2]
        elif text.endswith("\n"):
            text = text[:-1]
    return text


def _unwrap_marked_user_body(content: str) -> Optional[str]:
    """Unwrap user hook body when explicit TRIAD_USER_BODY_START/END markers are present."""
    if not (
        TRIAD_USER_BODY_START in content
        and TRIAD_USER_BODY_END in content
        and content.count(TRIAD_USER_BODY_START) == 1
        and content.count(TRIAD_USER_BODY_END) == 1
    ):
        return None
    wrap_start = content.find(TRIAD_USER_WRAPPER_START)
    wrap_end = content.find(TRIAD_USER_WRAPPER_END)
    body_start = content.find(TRIAD_USER_BODY_START)
    body_end = content.find(TRIAD_USER_BODY_END)
    if not (0 <= wrap_start < body_start < body_end and wrap_end > body_end):
        return None
    raw_body = _strip_single_edge_newline(
        content[body_start + len(TRIAD_USER_BODY_START):body_end],
        leading=True, trailing=True,
    )
    prefix = content[:wrap_start]
    suffix = _strip_single_edge_newline(content[wrap_end + len(TRIAD_USER_WRAPPER_END):], leading=True)
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if raw_body and suffix and not raw_body.endswith("\n") and not suffix.startswith("\n"):
        raw_body += "\n"
    res = prefix + raw_body + suffix
    return (res + "\n") if (res and not res.endswith("\n")) else res


def _unwrap_triad_user_body(content: str) -> str:
    """
    Extracts and unwraps the original user hook body from a Triad-wrapped hook.
    Strips any trailing Triad pre-commit gate hook block, then unwraps the execution wrapper.
    Uses explicit TRIAD_USER_BODY_START and TRIAD_USER_BODY_END boundary markers to prevent
    truncation or corruption if the user hook body contains inner subshells with ')' or 'USER_EXIT=$?'.
    Validates that markers appear with unambiguous multiplicity (count == 1).
    Falls back gracefully to legacy wrapper regex if body boundary markers are not present.
    """
    content = _TRIAD_GATE_BLOCK_RE.sub("", content)
    if TRIAD_USER_WRAPPER_START not in content:
        return content

    marked = _unwrap_marked_user_body(content)
    if marked is not None:
        return marked

    chunks = content.split(TRIAD_USER_WRAPPER_START + "\n")
    restored = [chunks[0]]
    for chunk in chunks[1:]:
        wrapper, marker, suffix = chunk.partition("\n" + TRIAD_USER_WRAPPER_END)
        _, opening, body = wrapper.partition("(\n")
        body, closing, _ = body.partition("\n)\nUSER_EXIT=$?\n")
        if marker and opening and closing:
            restored.append(body.removeprefix(":\n") + "\n" + suffix.removeprefix("\n"))
        else:
            restored.append(TRIAD_USER_WRAPPER_START + "\n" + chunk)
    res = "".join(restored)
    return (res + "\n") if (res and not res.endswith("\n")) else res


def _split_shebang_and_body(cleaned: str) -> Tuple[str, str, bool]:
    """Split hook script into (shebang, user_body_clean, had_blank_after_shebang)."""
    lines = cleaned.splitlines(keepends=True)
    shebang = ""
    user_body = cleaned
    had_blank = False
    if lines[0].startswith("#!"):
        shebang = lines[0].rstrip("\r\n")
        remaining = "".join(lines[1:])
        had_blank = remaining.startswith(("\r\n", "\n"))
        user_body = _strip_single_edge_newline(remaining, leading=True)
    return shebang, _strip_single_edge_newline(user_body, trailing=True), had_blank


def _integrate_triad_into_hook(content: str, triad_block: str) -> str:
    """
    Integrates Triad gate into an existing shell hook script.
    Child-process contract:
    - User hook body executes in an isolated subshell preserving its exit status without trap interference.
    - User hook retains complete ownership of trap state (trap -p is untouched; custom EXIT traps run cleanly).
    - If the user hook calls exec, the child process exits cleanly and returns exit code to USER_EXIT.
    - If the user hook needs to export environment variables to Triad stages, it can write exports to $TRIAD_ENV_FILE.
    - If USER_EXIT != 0, exits immediately with USER_EXIT without running Triad.
    - Otherwise, execution flows seamlessly into Triad.
    Preserves exact user body bytes and boundary whitespace without stripping.
    """
    cleaned = _unwrap_triad_user_body(_TRIAD_GATE_BLOCK_RE.sub("", content))
    lines = cleaned.splitlines(keepends=True)
    if not lines or not "".join(lines).strip():
        return triad_block.strip() + "\n"

    shebang, user_body_clean, had_blank_after_shebang = _split_shebang_and_body(cleaned)
    shebang_sep = "\n\n" if had_blank_after_shebang else "\n"
    if not user_body_clean.strip():
        return f"{shebang}{shebang_sep}{triad_block.strip()}\n" if shebang else f"{triad_block.strip()}\n"

    wrapped_block = (
        f"{TRIAD_USER_WRAPPER_START}\n"
        f'TRIAD_ENV_FILE=$(mktemp "${{TMPDIR:-/tmp}}/triad_env.XXXXXX" 2>/dev/null || true)\n'
        f'if [ -n "$TRIAD_ENV_FILE" ] && [ -f "$TRIAD_ENV_FILE" ]; then\n'
        f"    export TRIAD_ENV_FILE\n"
        f"else\n"
        f'    TRIAD_ENV_FILE=""\n'
        f"fi\n"
        f"(\n"
        f":\n"
        f"{TRIAD_USER_BODY_START}\n"
        f"{user_body_clean}\n"
        f"{TRIAD_USER_BODY_END}\n"
        f")\n"
        f"USER_EXIT=$?\n"
        f'if [ -n "$TRIAD_ENV_FILE" ] && [ -f "$TRIAD_ENV_FILE" ]; then\n'
        f"    set -a\n"
        f'    . "$TRIAD_ENV_FILE" 2>/dev/null || true\n'
        f"    set +a\n"
        f'    rm -f "$TRIAD_ENV_FILE"\n'
        f"fi\n"
        f"if [ $USER_EXIT -ne 0 ]; then\n"
        f"    exit $USER_EXIT\n"
        f"fi\n"
        f"{TRIAD_USER_WRAPPER_END}"
    )

    if shebang:
        return f"{shebang}{shebang_sep}{wrapped_block}\n\n{triad_block.strip()}\n"
    return f"{wrapped_block}\n\n{triad_block.strip()}\n"


_integrate_triad_into_husky = _integrate_triad_into_hook


def _is_standalone_triad_hook(content: str) -> bool:
    """Return True if content represents an unintegrated standalone Triad hook template."""
    return (
        TRIAD_HOOK_SIGNATURE in content
        and ("Automatically verifies type safety, test suites" in content or "pre-commit.legacy" in content)
        and TRIAD_USER_WRAPPER_START not in content
    )


def _is_integrated_triad_hook(content: str) -> bool:
    """Return True if content represents an integrated Triad hook inside a user script."""
    return (
        TRIAD_HOOK_SIGNATURE in content
        and (
            TRIAD_USER_WRAPPER_START in content
            or "# --- # Triad Autonomous Pre-Commit Gate Hook [START] ---" in content
            or "USER_EXIT=$?" in content
        )
    )


def _is_hook_executable(mode: Optional[int], is_husky: bool = False) -> bool:
    """Check whether a hook's file mode is executable according to OS semantics."""
    if is_husky:
        return True
    if mode is None:
        return True
    if os.name != "nt":
        return (mode & 0o111) != 0
    return True


class _HookLock:
    """Exclusive cooperative lock using OS-level locking to serialize Triad hook mutations."""
    def __init__(self, hooks_dir: Path, timeout: float = 10.0):
        self.lock_file = hooks_dir / ".triad_hook.lock"
        self.timeout = timeout
        self.fd = None

    def __enter__(self):
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        self.fd = os.open(str(self.lock_file), flags, 0o600)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(self.fd, 0, os.SEEK_SET)
                    msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except (OSError, IOError):
                if time.monotonic() >= deadline:
                    try:
                        os.close(self.fd)
                    except Exception:
                        pass
                    self.fd = None
                    raise TimeoutError(f"Timed out acquiring exclusive hook lock on {self.lock_file}")
                time.sleep(0.05)

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.fd is not None:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(self.fd, 0, os.SEEK_SET)
                    msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.fd, fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                os.close(self.fd)
            except Exception:
                pass
            self.fd = None


# cli.hook and cli.mesh re-exports resolved lazily via _LAZY_EXPORTS.


def is_plausible_natural_language(first_arg: str, total_args: int, known_commands: set) -> bool:
    """Return True if argument looks like a natural language query or diff rather than a mistyped subcommand."""
    import difflib
    stripped = first_arg.strip()
    if not stripped:
        return False

    # If first_arg is a single word (no spaces inside):
    if " " not in stripped:
        lowered = stripped.lower()
        if lowered not in known_commands:
            near_matches = difflib.get_close_matches(lowered, [c for c in known_commands if not c.startswith("-")], n=1, cutoff=0.75)
            if near_matches:
                return False  # Near-miss typo of a known subcommand (e.g. 'revew', 'gaet', 'docter')

        # If it has path or query punctuation (e.g. 'path/to/file.py' or 'hello?'), allow it
        if any(c in stripped for c in ("?", "\n", "\t", "/", "\\", ":", ".")):
            return True

        # If multiple unquoted arguments were passed (e.g. 'triad why is this failing'), allow it
        if total_args > 2:
            return True

        # Otherwise it's a single bare unknown token like 'foo' -> reject
        return False

    # If first_arg contains spaces (quoted natural language prompt), allow it
    return True


try:
    from triad.cli.sync import cmd_sync
except ImportError:
    from cli.sync import cmd_sync


def _read_rewrite_inputs(args: Any) -> Tuple[str, str, str]:
    """Read (prompt, context, diff_content) from CLI args / files / stdin."""
    prompt = getattr(args, "prompt", "") or ""
    if isinstance(prompt, list):
        prompt = " ".join(prompt).strip()
    if not prompt and not sys.stdin.isatty():
        prompt = sys.stdin.read().strip()
    if not prompt:
        print("Usage: triad rewrite <prompt> | echo prompt | triad rewrite", file=sys.stderr)
        sys.exit(2)

    context = getattr(args, "context", "") or ""
    context_file = getattr(args, "context_file", "") or ""
    if context_file and os.path.exists(context_file):
        with open(context_file, "r", encoding="utf-8", errors="replace") as f:
            context = f.read()

    diff_content = ""
    diff_file = getattr(args, "diff_file", "") or ""
    if diff_file == "-" and getattr(args, "prompt", None) and not sys.stdin.isatty():
        diff_content = sys.stdin.read()
    elif diff_file and diff_file != "-" and os.path.exists(diff_file):
        with open(diff_file, "r", encoding="utf-8", errors="replace") as f:
            diff_content = f.read()
    return prompt, context, diff_content


def _int_opt(args, name: str, default: int) -> int:
    val = getattr(args, name, None)
    return default if val is None else max(0, int(val))


def _emit_rewritten_brief(args, brief, format_output) -> None:
    out_path = getattr(args, "output", "") or ""
    as_json = bool(getattr(args, "json", False))
    include_meta = not bool(getattr(args, "plain", False))
    text = format_output(brief, as_json=as_json, include_meta=include_meta)
    if out_path:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(text if text.endswith("\n") else text + "\n")
        print(f"[triad rewrite] wrote {out_path}")
        return
    print(text)


def cmd_rewrite(args):
    """Expand a sparse prompt into a fully-specified agent brief (local, zero-cost by default)."""
    try:
        from triad.prompt_rewriter import RepoContextOptions, format_output, polish_with_llm, rewrite_prompt
    except ImportError:
        from prompt_rewriter import RepoContextOptions, format_output, polish_with_llm, rewrite_prompt  # type: ignore

    prompt, context, diff_content = _read_rewrite_inputs(args)
    repo_opts = RepoContextOptions(
        max_agents_chars=_int_opt(args, "agents_chars", 2500),
        decision_log_limit=_int_opt(args, "decision_limit", 20),
        index_limit=_int_opt(args, "index_limit", 5),
    )
    brief = rewrite_prompt(
        prompt,
        context=context or None,
        diff=diff_content or None,
        cwd=os.getcwd(),
        extra_constraints=getattr(args, "constraint", None) or [],
        style=getattr(args, "style", "brief") or "brief",
        include_repo_context=bool(getattr(args, "repo_context", False)),
        repo_root=os.getcwd(),
        repo_context_opts=repo_opts,
    )

    if getattr(args, "llm", False):
        try:
            brief.rewritten = polish_with_llm(brief, engine=getattr(args, "engine", "auto") or "auto")
            brief.metadata["llm_polished"] = True
        except Exception as exc:
            print(f"[triad rewrite] LLM polish failed ({exc}); emitting local brief.", file=sys.stderr)

    _emit_rewritten_brief(args, brief, format_output)


def cmd_agent(args):
    """
    Launch Triad Agent: Autonomous zero-cost terminal AI agent with RouteLLM waterfall.
    """
    pkg_root = str(TRIAD_DIR.parent)
    if pkg_root not in sys.path:
        sys.path.insert(0, pkg_root)
    if str(TRIAD_DIR) not in sys.path:
        sys.path.insert(0, str(TRIAD_DIR))

    try:
        from triad.agent.cli import main as agent_cli_main
    except ImportError:
        from agent.cli import main as agent_cli_main

    argv = []
    if getattr(args, "prompt", None):
        argv.extend(["-p", args.prompt])
    if getattr(args, "resume", False):
        argv.append("-c")
    if getattr(args, "auto_approve", False):
        argv.append("-y")
    if getattr(args, "force_heavy", False):
        argv.append("--heavy")
    if getattr(args, "force_free", False):
        argv.append("--free")
    if getattr(args, "force_local", False):
        argv.append("--local")
    if getattr(args, "model", None):
        argv.extend(["--model", args.model])
    if getattr(args, "concise", False):
        argv.append("--concise")

    sys.exit(agent_cli_main(argv))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="triad", description="Autonomous Multi-Agent Triad Orchestrator")
    subparsers = parser.add_subparsers(dest="command", help="Triad command to execute")

    # auto / intent / run
    p_auto = subparsers.add_parser("auto", aliases=["intent", "run"], help="Auto-classify intent and autonomously route across Triad subsystems")
    p_auto.add_argument("prompt", nargs="*", default=[], help="Natural language request, diff, or query")
    p_auto.add_argument("--task", default="auto", choices=["auto", "architecture", "reasoning", "scraping", "browsing", "coding", "micro", "general"], help=_HELP_TASK_PROFILE)
    p_auto.add_argument("--diff-file", default="", help="Path to diff file or - for stdin")
    p_auto.add_argument("--context", default="", help="Inline context or error snippet")
    p_auto.add_argument("--context-file", default="", help=_HELP_CONTEXT_FILE)
    p_auto.add_argument("--competition", action="store_true", help="Force competition mode regardless of auto-stake assessment")
    p_auto.add_argument("--adversarial", action="store_true", help="Execute Red/Blue adversarial arena audit")
    p_auto.add_argument("--engine", default="auto", help="Advisor engine override")
    p_auto.add_argument("--cached", "--staged", action="store_true", help="Review staged changes if routing to review")
    p_auto.add_argument("--head", action="store_true", help="Review the most recent commit (HEAD~1..HEAD) if routing to review")
    p_auto.add_argument("--worktree", "-w", action="store_true", help="Execute in an isolated ephemeral git worktree")
    p_auto.add_argument("--init-submodules", action="store_true", help="With --worktree: initialize git submodules (off by default; only for repos you trust)")
    p_auto.add_argument("--allow-file-protocol", action="store_true", help="With --init-submodules: allow submodules from local file paths")
    p_auto.add_argument("--ref", default="HEAD", help="Git ref/branch/commit to base ephemeral worktree on (default: HEAD)")
    p_auto.add_argument("--apply-verified", action="store_true", help="Apply passing self-healing patches back to parent working tree")
    p_auto.add_argument("--test-timeout", type=int, default=600, help="Test runner timeout in seconds (default 600)")
    p_auto.add_argument("--target", default="", help="Targeted test pattern (e.g. test_circuit.py)")
    p_auto.add_argument("--targeted", action="store_true", help="Auto-resolve targeted test pattern from changed files")
    p_auto.add_argument("--parallel", action="store_true", help="Execute test suite in parallel using pytest-xdist when available")
    p_auto.add_argument("--classify-only", action="store_true", help="Print the intent classification as JSON and exit without executing")

    # doctor
    p_doc = subparsers.add_parser("doctor", help="Run comprehensive health and billing audit across all platforms (exit 1 if no advisor is usable)")
    p_doc.add_argument("--quick", action="store_true", help="Skip the live Claude probe (saves a Claude Pro turn)")
    p_doc.add_argument("--json", action="store_true", help="Emit the structured report as JSON")
    p_doc.add_argument("--strict", action="store_true", help="Fail if any enabled advisor has unknown billing or would receive a metered key/base-URL override")
    p_doc.add_argument("--reset-circuits", action="store_true", help="Clear advisor circuit-breaker cooldowns before the audit")
    p_doc.add_argument("--clear-cache", action="store_true", help="Clear cached advisor responses before the audit")

    # review
    p_rev = subparsers.add_parser("review", help="Review a git diff with the Advisory Council")
    p_rev.add_argument("prompt", nargs="?", default="", help="Specific review instructions or feature intent")
    p_rev.add_argument("--task", default="auto", choices=["auto", "architecture", "reasoning", "scraping", "browsing", "coding", "micro", "general"], help=_HELP_TASK_PROFILE)
    p_rev.add_argument("--diff-file", default="", help="Path to diff file or - for stdin")
    p_rev.add_argument("--cached", "--staged", action="store_true", help="Review staged changes")
    p_rev.add_argument("--head", action="store_true", help="Review the most recent commit (HEAD~1..HEAD)")
    p_rev.add_argument("--engine", default="auto", help=_HELP_ADVISOR_ENGINE)
    p_rev.add_argument("--competition", action="store_true", help=_HELP_COMPETITION)
    p_rev.add_argument("--adversarial", action="store_true", help="Execute Red/Blue adversarial arena security and resilience audit")

    # consult
    p_con = subparsers.add_parser("consult", help="Consult Advisory Council on architectural design")
    p_con.add_argument("prompt", nargs="?", default="", help="Architectural question or proposal")
    p_con.add_argument("--task", default="auto", choices=["auto", "architecture", "reasoning", "scraping", "browsing", "coding", "micro", "general"], help=_HELP_TASK_PROFILE)
    p_con.add_argument("--context", default="", help="Inline context or schema")
    p_con.add_argument("--context-file", default="", help=_HELP_CONTEXT_FILE)
    p_con.add_argument("--engine", default="auto", help=_HELP_ADVISOR_ENGINE)
    p_con.add_argument("--competition", action="store_true", help=_HELP_COMPETITION)
    p_con.add_argument("--adversarial", action="store_true", help="Execute Red/Blue adversarial arena architecture challenge")

    # debug
    p_dbg = subparsers.add_parser("debug", help="Diagnose a stubborn error or bug with Advisory Council")
    p_dbg.add_argument("error", nargs="?", default="", help="Error message or description")
    p_dbg.add_argument("--task", default="auto", choices=["auto", "architecture", "reasoning", "scraping", "browsing", "coding", "micro", "general"], help=_HELP_TASK_PROFILE)
    p_dbg.add_argument("--context", default="", help="Code snippet or context")
    p_dbg.add_argument("--context-file", default="", help=_HELP_CONTEXT_FILE)
    p_dbg.add_argument("--engine", default="auto", help=_HELP_ADVISOR_ENGINE)
    p_dbg.add_argument("--competition", action="store_true", help=_HELP_COMPETITION)
    p_dbg.add_argument("--adversarial", action="store_true", help="Execute Red/Blue adversarial diagnosis")

    # gate
    p_gate = subparsers.add_parser("gate", help="Run full pre-commit verification (tsc + tests + diff review)")
    p_gate.add_argument("--engine", default="auto", help=_HELP_ADVISOR_ENGINE)
    p_gate.add_argument("--competition", action="store_true", help=_HELP_COMPETITION)
    p_gate.add_argument("--max-retries", type=int, default=1, help="Max self-healing retries for tsc/tests (default 1)")
    p_gate.add_argument("--timeout", type=int, default=240, help="Advisor signoff timeout in seconds (default 240)")
    p_gate.add_argument("--test-timeout", type=int, default=600, help="Test runner timeout in seconds (default 600)")
    p_gate.add_argument("--target", default="", help="Targeted test pattern (e.g. test_circuit.py)")
    p_gate.add_argument("--targeted", action="store_true", help="Auto-resolve targeted test pattern from changed files")
    p_gate.add_argument("--parallel", action="store_true", help="Execute test suite in parallel using pytest-xdist when available")
    p_gate.add_argument("--worktree", "-w", action="store_true", help="Execute pre-commit gate in an isolated ephemeral git worktree")
    p_gate.add_argument("--init-submodules", action="store_true", help="With --worktree: initialize git submodules (off by default; only for repos you trust)")
    p_gate.add_argument("--allow-file-protocol", action="store_true", help="With --init-submodules: allow submodules from local file paths")
    p_gate.add_argument("--ref", default="HEAD", help="Git ref/branch/commit to base ephemeral worktree on (default: HEAD)")
    p_gate.add_argument("--apply-verified", action="store_true", help="Apply passing self-healing patches back to parent working tree")

    # bench
    p_bench = subparsers.add_parser("bench", help="Run benchmark harness to score review accuracy against known bugs")
    p_bench.add_argument("--suite", choices=["cases", "swebench"], default="cases", help="Benchmark suite ('cases' or 'swebench')")
    p_bench.add_argument("--cases-dir", default="", help="Path to cases directory (defaults to triad/bench/cases)")
    p_bench.add_argument("--engine", default="auto", help="Advisor engine override (e.g. auto, claude, codex, bare_single, mock)")
    p_bench.add_argument("--judge-engine", choices=["claude", "auto", "codex", "asymmetric"], default="claude", help="Judge engine (default: claude, then Codex if Claude cannot answer)")
    p_bench.add_argument("--docker", choices=["off", "auto", "on"], default="off", help="Repo-native tests in Docker when a local clone exists (default: off)")
    p_bench.add_argument("--workers", type=int, choices=[1, 2], default=2, help="Number of concurrent evaluation workers (1 or 2, default: 2)")
    p_bench.add_argument("--limit", type=int, default=0, help="Limit number of cases to test")
    p_bench.add_argument("--case", default="", help="Run single case ID (e.g. case_001 or astropy__astropy-12907)")
    p_bench.add_argument("--verbose", "-v", action="store_true", help="Print verbose review output")

    # worktree
    p_wt = subparsers.add_parser("worktree", help="Manage ephemeral git worktrees (create, remove, list, prune)")
    wt_sub = p_wt.add_subparsers(dest="wt_action", help="Worktree action")
    wt_sub.add_parser("list", help="List all active worktrees")
    p_wt_create = wt_sub.add_parser("create", help="Create a new isolated worktree")
    p_wt_create.add_argument("--ref", default="HEAD", help="Commit, branch, or tag (default HEAD)")
    p_wt_create.add_argument("--prefix", default="triad-work", help="Directory prefix")
    p_wt_remove = wt_sub.add_parser("remove", help="Remove an isolated worktree")
    p_wt_remove.add_argument("path", help="Path to worktree directory to remove")
    p_wt_remove.add_argument("--force", "-f", action="store_true", default=False, help="Force removal, including uncommitted changes")
    wt_sub.add_parser("prune", help="Prune orphaned worktree metadata")

    # hook
    p_hook = subparsers.add_parser("hook", help="Manage git hooks (install, uninstall, status)")
    hook_sub = p_hook.add_subparsers(dest="hook_action", help="Hook action")
    p_hook_install = hook_sub.add_parser("install", help="Install Triad pre-commit gate hook")
    p_hook_install.add_argument("--force", "-f", action="store_true", help="Force overwrite existing hook without backup")
    p_hook_uninstall = hook_sub.add_parser("uninstall", help="Uninstall Triad pre-commit gate hook")
    p_hook_uninstall.add_argument("--force", "-f", action="store_true", help="Force removal even if hook was modified")
    hook_sub.add_parser("status", help="Check pre-commit hook installation status")

    # listen / serve
    p_listen = subparsers.add_parser("listen", aliases=["serve"], help="Start Triad Ambient HTTP server daemon")
    p_listen.add_argument("--port", type=int, default=8789, help="HTTP daemon port (default 8789)")
    p_listen.add_argument("--host", default="127.0.0.1", help="HTTP daemon host (default 127.0.0.1)")

    # mesh / swarm
    p_mesh = subparsers.add_parser("mesh", aliases=["swarm"], help="Agent Mesh MCP coordination, status, and health supervision")
    p_mesh.add_argument("mesh_action", nargs="?", default="status", choices=["status", "doctor", "tools", "serve"], help="Mesh action (status, doctor, tools, serve)")
    p_mesh.add_argument("--origin", default="antigravity", help="Origin identity (antigravity, claude, codex, cursor, grok)")
    p_mesh.add_argument("--json", action="store_true", help="Output results in JSON format")

    # sync
    p_sync = subparsers.add_parser("sync", help="Synchronize runtime engine, launchers, skills, and multi-repo git hooks")
    p_sync.add_argument("component", nargs="?", default=None, choices=["engine", "launchers", "skills", "hooks", "profiles", "all"], help="Optional single component to synchronize")
    p_sync.add_argument("--all", "-a", action="store_true", help="Synchronize all components (engine, launchers, skills, and install missing repo hooks)")
    p_sync.add_argument("--engine", action="store_true", help="Synchronize triad engine to ~/.agents/triad (verify/establish live junction)")
    p_sync.add_argument("--launchers", action="store_true", help="Synchronize triad CLI launchers to ~/.local/bin")
    p_sync.add_argument("--skills", action="store_true", help="Synchronize claude-advisor skill to ~/.agents/skills/claude-advisor")
    p_sync.add_argument("--hooks", action="store_true", help="Audit and install/update pre-commit hooks in active ecosystem repos")
    p_sync.add_argument("--profiles", action="store_true", help="Synchronize Triad-owned advisor profiles under $TRIAD_STATE_DIR/profiles/")
    p_sync.add_argument("--dry-run", action="store_true", help="Preview synchronization actions without modifying filesystem")
    p_sync.add_argument("--check", action="store_true", help="Exit with code 2 if drift is detected in dry-run mode (useful for CI/gates)")
    p_sync.add_argument("--apply", action="store_true", help="Execute synchronization (overrides dry-run default from natural language)")
    p_sync.add_argument("--json", action="store_true", help="Output synchronization audit in structured JSON format")

    # profiles
    p_prof = subparsers.add_parser("profiles", help="Preview, check, or synchronize Triad-owned advisor profiles")
    p_prof.add_argument("--advisor", action="append", default=None, help="Scope to a specific managed advisor (repeatable)")
    p_prof.add_argument("--dry-run", action="store_true", help="Preview profile drift without modifying disk (default)")
    p_prof.add_argument("--check", action="store_true", help="Exit with code 2 if profile drift is detected")
    p_prof.add_argument("--apply", action="store_true", help="Write managed profiles with backups")
    p_prof.add_argument("--json", action="store_true", help="Emit structured JSON report")

    # rewrite / prompt
    p_rw = subparsers.add_parser(
        "rewrite",
        aliases=["prompt", "brief"],
        help="Expand a sparse prompt into a detailed agent brief (local/zero-cost; optional --llm polish)",
    )
    p_rw.add_argument("prompt", nargs="*", default=[], help="Raw prompt to expand (or pass via stdin)")
    p_rw.add_argument("--context", default="", help="Inline extra context")
    p_rw.add_argument("--context-file", default="", help=_HELP_CONTEXT_FILE)
    p_rw.add_argument("--diff-file", default="", help="Optional diff path (or - for stdin when prompt is on argv)")
    p_rw.add_argument("--constraint", action="append", default=[], help="Extra hard constraint (repeatable)")
    p_rw.add_argument(
        "--style",
        choices=["brief", "markdown", "compact"],
        default="brief",
        help="Output style (default: brief markdown)",
    )
    p_rw.add_argument("--json", action="store_true", help="Emit structured JSON instead of markdown")
    p_rw.add_argument("--plain", action="store_true", help="Omit the meta banner; print only the brief")
    p_rw.add_argument("-o", "--output", default="", help="Write result to a file instead of stdout")
    p_rw.add_argument("--llm", action="store_true", help="Optional polish pass via advisory council (task=micro)")
    p_rw.add_argument("--engine", default="auto", help="Engine for --llm polish (default auto)")
    p_rw.add_argument("--repo-context", action="store_true", help="Include sanitized AGENTS.md excerpt, recent decision log, and repo index matches")
    p_rw.add_argument("--agents-chars", type=int, default=2500, help="Max characters for truncated AGENTS.md excerpt (default 2500)")
    p_rw.add_argument("--decision-limit", type=int, default=20, help="Max recent decision-log entries for --repo-context (default 20)")
    p_rw.add_argument("--index-limit", type=int, default=5, help="Max repo index matches for --repo-context (default 5)")

    # agent
    p_agent = subparsers.add_parser("agent", help="Launch interactive or single-shot autonomous zero-cost agent")
    p_agent.add_argument("-p", "--print", "--prompt", dest="prompt", type=str, default="", help="Run a single prompt non-interactively")
    p_agent.add_argument("-c", "--continue", dest="resume", action="store_true", help="Resume most recent conversation session")
    p_agent.add_argument("-y", "--auto", "--dangerously-skip-permissions", dest="auto_approve", action="store_true", help="Auto-approve tool modifications")
    p_agent.add_argument("--heavy", "--pro", dest="force_heavy", action="store_true", help="Force high-tier primary model (primary Claude / Codex subscription advisor)")
    p_agent.add_argument("--free", "--nous", dest="force_free", action="store_true", help="Force Nous Research cloud tier")
    p_agent.add_argument("--local", "--fast", dest="force_local", action="store_true", help="Force local llama-server (:8080)")
    p_agent.add_argument("--model", dest="model", type=str, default=None, help="Override Nous cloud model ID")
    p_agent.add_argument("--concise", dest="concise", action="store_true", help="Enable answer-first concise mode")

    # dispatch
    p_disp = subparsers.add_parser("dispatch", help="Preview canonical lane, specialist, model, and effort routing")
    p_disp.add_argument("prompt", nargs="*", default=[], help="Task prompt to route (or pass via stdin)")
    p_disp.add_argument("--dry-run", action="store_true", help="Preview the selected route without spawning anything (default)")
    p_disp.add_argument("--lane", default=None, help="Explicit canonical lane or alias (micro, mechanical, coding, reasoning, long_context, deep_risky)")
    p_disp.add_argument("--role", default="advisor", choices=["advisor", "reviewer", "builder"], help="Target role (default advisor)")
    p_disp.add_argument("--strike", type=int, default=0, help="Current task strike count (0, 1, or 2)")
    p_disp.add_argument("--context", default="", help="Inline extra context")
    p_disp.add_argument("--context-file", default="", help=_HELP_CONTEXT_FILE)
    p_disp.add_argument("--file", action="append", default=None, dest="files", help="Workspace file path(s) for context-size estimation (repeatable)")
    p_disp.add_argument("--tokens", type=int, default=None, help="Explicit estimated token count override")
    p_disp.add_argument("--probe", action="store_true", help="Run live --help capability probe instead of cache-only lookup")
    p_disp.add_argument("--config", default=None, help="Optional advisors.json path override")
    p_disp.add_argument("--json", action="store_true", help="Emit structured JSON route plan")
    p_disp.add_argument("--execute", action="store_true", help="Execute builder dispatch inside an isolated worktree through gate and blind cross-vendor review")
    p_disp.add_argument("--apply-verified", action="store_true", help="Promote verified worktree diff into the main workspace via apply_verified_patch_to_workspace")
    p_disp.add_argument("--containment", default="auto", choices=["auto", "docker", "sandbox"], help="Builder containment mode (default auto)")
    p_disp.add_argument("--ref", default="HEAD", help="Git ref/commit to branch isolated worktree from (default HEAD)")
    p_disp.add_argument("--max-gate-retries", type=int, default=1, help="Intra-attempt gate self-heal retries before counting a task strike (default 1)")
    p_disp.add_argument("--log-path", default=None, help="Optional decision log JSONL path override for strike-stop records")

    # efficiency
    p_eff = subparsers.add_parser("efficiency", help="Summarize advisor calls, strikes, cache hits, and token-source totals")
    p_eff.add_argument("--days", type=int, default=None, help="Restrict summary to calls within the last N days")
    p_eff.add_argument("--repo", default=None, help="Filter summary by repository name")
    p_eff.add_argument("--log-path", default=None, help="Optional advisor_calls.jsonl path override")
    p_eff.add_argument("--strikes-path", default=None, help="Optional strikes.json path override")
    p_eff.add_argument("--json", action="store_true", help="Emit structured JSON report")

    # ledger
    p_ledger = subparsers.add_parser("ledger", help="Export state-dir execution ledger entries for sibling repos")
    p_ledger.add_argument("ledger_action", nargs="?", default="export", choices=["export"], help="Ledger subcommand (default export)")
    p_ledger.add_argument("--limit", type=int, default=50, help="Maximum recent entries to export (default 50)")
    p_ledger.add_argument("--days", type=int, default=None, help="Restrict export to entries within the last N days")
    p_ledger.add_argument("--repo", default=None, help="Filter entries by repository name")
    p_ledger.add_argument("--log-path", default=None, help="Optional advisor_calls.jsonl path override")
    p_ledger.add_argument("-o", "--output", default="", help="Write Markdown ledger to file instead of stdout")
    p_ledger.add_argument("--append", action="store_true", help="Append exported Markdown table instead of overwriting")
    p_ledger.add_argument("--json", action="store_true", help="Emit structured JSON ledger entries")

    return parser


def _normalize_cli_argv(known_commands: set) -> None:
    """Rewrite natural-language or `sync <subcommand>` invocations before argparse."""
    if len(sys.argv) <= 1:
        return
    if sys.argv[1] == "sync" and len(sys.argv) > 2 and not sys.argv[2].startswith("-"):
        sub = sys.argv[2].lower()
        if sub in {"engine", "launchers", "skills", "hooks", "profiles", "all"}:
            sys.argv[2] = sub
        elif sub in ("status", "preview", "check", "audit"):
            sys.argv[2] = "--dry-run"
        elif sub in ("apply", "force"):
            sys.argv[2] = "--apply"
        else:
            sys.argv[1:] = ["auto", "triad " + " ".join(sys.argv[1:])]
    elif sys.argv[1] not in known_commands and not sys.argv[1].startswith("-"):
        if is_plausible_natural_language(sys.argv[1], len(sys.argv), known_commands):
            sys.argv.insert(1, "auto")


def main():
    # Top-level intuitive auto-dispatch: if first arg is not a known command or flag and looks like natural language, route through auto
    known_commands = {
        "doctor", "review", "consult", "debug", "gate",
        "bench", "worktree", "auto", "intent", "run",
        "listen", "serve", "hook", "mesh", "swarm", "sync", "profiles", "dispatch",
        "efficiency", "ledger",
        "agent", "rewrite", "prompt", "brief",
        "-h", "--help"
    }
    _normalize_cli_argv(known_commands)

    parser = build_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(0)

    dispatch = {
        "auto": cmd_auto,
        "intent": cmd_auto,
        "run": cmd_auto,
        "doctor": lambda a: _lazy("cmd_doctor")(a),
        "review": lambda a: _lazy("cmd_review")(a),
        "consult": lambda a: _lazy("cmd_consult")(a),
        "debug": lambda a: _lazy("cmd_debug")(a),
        "gate": lambda a: _lazy("cmd_gate")(a),
        "bench": cmd_bench,
        "worktree": cmd_worktree,
        "hook": lambda a: _lazy("cmd_hook")(a),
        "listen": cmd_listen,
        "serve": cmd_listen,
        "mesh": lambda a: _lazy("cmd_mesh")(a),
        "swarm": lambda a: _lazy("cmd_mesh")(a),
        "sync": cmd_sync,
        "profiles": lambda a: _lazy("cmd_profiles")(a),
        "dispatch": lambda a: _lazy("cmd_dispatch")(a),
        "efficiency": lambda a: _lazy("cmd_efficiency")(a),
        "ledger": lambda a: _lazy("cmd_ledger")(a),
        "agent": cmd_agent,
        "rewrite": cmd_rewrite,
        "prompt": cmd_rewrite,
        "brief": cmd_rewrite,
    }

    handler = dispatch.get(args.command)
    if handler:
        handler(args)

if __name__ == "__main__":
    sys.modules.setdefault("triad_engine", sys.modules[__name__])
    main()

"""Worktree builder dispatch with containment, gate verification, blind review, and task strikes (`triad/dispatcher.py`)."""

# Tags: routing, worktree, verification, patching, review
# Links: triad/router.py, triad/strikes.py, triad/blind_review.py, triad/worktree.py, triad/patching.py, triad/docker_runner.py
# Queries: "how does triad dispatch builders safely in isolated worktrees", "how does apply-verified promote worktree diffs"

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

try:
    from triad.advisor_manager import (
        GLOBAL_MODEL_SESSION_LIMITER,
        SessionSlotUnavailable,
        _advisor_call_meta,
        _execute_single_advisor_raw,
        _format_nonzero_advisor_exit,
        effective_advisor,
        expand_advisor_routes,
        get_advisors,
        is_test_advisor,
        record_advisor_call,
    )
    from triad.blind_review import ADVISOR_ERROR_STATUSES, run_blind_review
    from triad.circuit import record_failure, record_success
    from triad.docker_runner import DockerRunner, IsolationUnavailable
    from triad.guard import get_advisor_roles, get_advisor_vendor
    from triad.patching import apply_verified_patch_to_workspace, capture_parent_state
    from triad.procutil import advisor_limit_class, classify_advisor_response, clean_git_env
    from triad.router import select_route
    from triad.strikes import (
        MAX_TASK_STRIKES,
        clear_task_strikes,
        get_task_strike,
        record_task_strike,
        truncate_failure_summary,
    )
    from triad.worktree import get_repo_root, isolated_worktree
except ImportError:
    from advisor_manager import (  # type: ignore
        GLOBAL_MODEL_SESSION_LIMITER,
        SessionSlotUnavailable,
        _advisor_call_meta,
        _execute_single_advisor_raw,
        _format_nonzero_advisor_exit,
        effective_advisor,
        expand_advisor_routes,
        get_advisors,
        is_test_advisor,
        record_advisor_call,
    )
    from blind_review import ADVISOR_ERROR_STATUSES, run_blind_review  # type: ignore
    from circuit import record_failure, record_success  # type: ignore
    from docker_runner import DockerRunner, IsolationUnavailable  # type: ignore
    from guard import get_advisor_roles, get_advisor_vendor  # type: ignore
    from patching import apply_verified_patch_to_workspace, capture_parent_state  # type: ignore
    from procutil import advisor_limit_class, classify_advisor_response, clean_git_env  # type: ignore
    from router import select_route  # type: ignore
    from strikes import (  # type: ignore
        MAX_TASK_STRIKES,
        clear_task_strikes,
        get_task_strike,
        record_task_strike,
        truncate_failure_summary,
    )
    from worktree import get_repo_root, isolated_worktree  # type: ignore

BANNED_BUILDER_FLAGS = frozenset({
    "--yolo",
    "-y",
    "--dangerously-skip-permissions",
    "--dangerously-bypass-approvals-and-sandbox",
    "--skip-permissions",
    "--no-sandbox",
    "--full-auto",
})

_SLOT_BUSY_PREFIX = "[Error: session slot unavailable"
_TERMINAL_STAGE_STATUS = {"review": "reviewer_unavailable", "infra": "worktree_failed"}
VALID_CONTAINMENT_MODES = ("auto", "docker", "sandbox")
_SCOPED_SANDBOX_FLAGS = frozenset({"-s", "--sandbox"})
_SCOPED_TOOLS_FLAGS = frozenset({"--allowedtools", "--allowed-tools"})

_MSG_DOCKER_READY = "Docker containment ready"
_MSG_SANDBOX_READY = "Scoped CLI workspace-write sandbox verified"
_STATUS_STOPPED = "stopped_by_strikes"
_PROMPT_SIDECAR_NAME = ".triad_builder_prompt.txt"

_GATE_SUBPROCESS_SCRIPT = (
    "import os, pathlib\n"
    "from types import SimpleNamespace\n"
    "from triad.cli import gate as gate_mod\n"
    "cwd = pathlib.Path.cwd()\n"
    "env = dict(os.environ)\n"
    "env['TRIAD_GATE_ACTIVE'] = '1'\n"
    "retries = max(0, int(env.get('TRIAD_GATE_MAX_RETRIES', '1')))\n"
    "timeout = int(env.get('TRIAD_TEST_TIMEOUT', '300'))\n"
    "args = SimpleNamespace(max_retries=retries, worktree=True, _in_worktree=True, _review_base='HEAD')\n"
    "base = gate_mod._resolve_gate_target_base('HEAD', cwd, env)\n"
    "attempt = 0\n"
    "c_tree = i_wt = ''\n"
    "i_fp = {}\n"
    "while attempt <= retries:\n"
    "    again, attempt, c_tree, i_wt, i_fp = gate_mod._run_step1_and_step2_attempt(\n"
    "        cwd, env, args, True, base, attempt, retries, timeout, None\n"
    "    )\n"
    "    if not again:\n"
    "        break\n"
    "rc_h, head_s, _ = gate_mod.run_subprocess_tree_safe(['git', 'rev-parse', '--verify', 'HEAD'], cwd=cwd, env=env)\n"
    "head_c = head_s.strip() if rc_h == 0 else 'UNBORN'\n"
    "gate_mod._verify_final_stability(cwd, env, head_c, c_tree, i_wt, i_fp, True)\n"
)


@dataclass(frozen=True)
class DispatchOptions:
    """Optional runtime tuning for :func:`run_builder_dispatch`."""

    max_gate_retries: int = 1
    timeout: int = 180
    probe_mode: str = "cache_only"
    log_path: Optional[Path] = None
    env: Optional[Dict[str, str]] = None


@dataclass(frozen=True)
class DispatchHooks:
    """Optional dependency-injection hooks for isolated testing."""

    docker_runner: Optional[DockerRunner] = None
    builder_executor: Optional[Callable[..., str]] = None
    gate_runner: Optional[Callable[..., Tuple[bool, str]]] = None
    review_executor: Optional[Callable[..., str]] = None
    review_readiness_fn: Optional[Callable[[Dict[str, Any]], Tuple[bool, str]]] = None
    review_advisors: Optional[List[Dict[str, Any]]] = None


def _extract_banned_flag(flags: Sequence[Any]) -> Optional[str]:
    tokens = [str(raw or "").strip() for raw in flags]
    for token in tokens:
        head = token.split("=", 1)[0].lower()
        if head in BANNED_BUILDER_FLAGS:
            return token
    for token in tokens:
        if "danger-full-access" in token.lower():
            return token
    if _has_value_flag(tokens, frozenset({"--permission-mode"}), lambda v: v.strip("\"'") == "bypasspermissions"):
        return "--permission-mode bypassPermissions"
    return None


def _has_value_flag(flags: Sequence[str], names: frozenset[str], predicate: Callable[[str], bool]) -> bool:
    for idx, token in enumerate(flags):
        lowered = token.lower()
        if "=" in lowered:
            key, val = lowered.split("=", 1)
            if key in names and predicate(val.strip()):
                return True
        elif lowered in names and idx + 1 < len(flags):
            if predicate(flags[idx + 1].strip().lower()):
                return True
    return False


def _has_scoped_cli_write_sandbox(flags: Sequence[Any]) -> bool:
    tokens = [str(f or "").strip() for f in flags]
    if not any("{worktree_dir}" in tok for tok in tokens):
        return False
    has_ws_sandbox = _has_value_flag(tokens, _SCOPED_SANDBOX_FLAGS, lambda v: v == "workspace-write")
    has_scoped_tools = _has_value_flag(tokens, _SCOPED_TOOLS_FLAGS, lambda v: bool(v) and v != "*")
    return has_ws_sandbox or has_scoped_tools


def _resolve_containment_backend(
    name: str,
    mode: str,
    *,
    has_profile: bool,
    has_sandbox: bool,
    docker_ok: bool,
    docker_reason: str,
) -> Tuple[bool, str, str]:
    if mode == "docker":
        if not has_profile:
            return False, "", f"Builder '{name}' has no docker_profile"
        return (True, "docker", _MSG_DOCKER_READY) if docker_ok else (False, "", docker_reason)
    if mode == "sandbox":
        if has_sandbox:
            return True, "sandbox", _MSG_SANDBOX_READY
        return False, "", "Builder lacks scoped workspace-write sandbox flags ({worktree_dir} + -s workspace-write or --allowedTools)"
    if has_profile and docker_ok:
        return True, "docker", _MSG_DOCKER_READY
    if has_sandbox:
        return True, "sandbox", _MSG_SANDBOX_READY
    return False, "", f"Builder '{name}' has no scoped write sandbox or docker_profile ({docker_reason})"


def validate_builder_containment(
    advisor: Dict[str, Any],
    *,
    containment: str = "auto",
    docker_runner: Optional[DockerRunner] = None,
) -> Tuple[bool, str, str]:
    """
    Enforce builder containment on Windows/Linux before spawning any builder CLI.

    Bans unrestricted flags (``--yolo``, ``--dangerously-skip-permissions``, etc.)
    and requires either a ``docker_profile`` with Docker ready or a scoped worktree
    write sandbox.
    """
    mode = str(containment or "auto").strip().lower()
    if mode not in VALID_CONTAINMENT_MODES:
        return False, "", f"Unsupported containment mode: {mode!r}"

    name = str(advisor.get("name") or "")
    if "builder" not in get_advisor_roles(advisor):
        return False, "", f"Advisor '{name}' lacks 'builder' role."

    eff = effective_advisor(advisor, role="builder")
    banned = _extract_banned_flag(eff.get("execution_flags") or [])
    if banned:
        return False, "", f"Banned unrestricted builder flag detected: {banned}"

    has_profile = bool(str(eff.get("docker_profile") or "").strip())
    has_sandbox = _has_scoped_cli_write_sandbox(eff.get("execution_flags") or [])
    runner = docker_runner or DockerRunner()
    docker_ok, docker_reason = runner.available()
    return _resolve_containment_backend(
        name,
        mode,
        has_profile=has_profile,
        has_sandbox=has_sandbox,
        docker_ok=docker_ok,
        docker_reason=docker_reason,
    )


def extract_worktree_diff(worktree_path: Path, *, env: Optional[Dict[str, str]] = None) -> str:
    """Capture a byte-exact unified binary diff of all tracked and new files inside ``worktree_path``."""
    git_env = clean_git_env(base_env=env)
    wt_str = str(worktree_path)
    subprocess.run(
        ["git", "add", "-N", "--", "."],
        cwd=wt_str,
        env=git_env,
        capture_output=True,
        check=True,
    )
    diff_res = subprocess.run(
        ["git", "diff", "--binary", "HEAD"],
        cwd=wt_str,
        env=git_env,
        capture_output=True,
        check=True,
    )
    return (diff_res.stdout or b"").decode("utf-8", errors="replace")


def _run_worktree_gate(
    worktree_path: Path,
    *,
    max_retries: int = 1,
    env: Optional[Dict[str, str]] = None,
) -> Tuple[bool, str]:
    """Run ``gate`` Step 1 + Step 2 verification inside the isolated worktree via child subprocess."""
    git_env = clean_git_env(base_env=env)
    wt_str = str(worktree_path)
    stage_res = subprocess.run(["git", "add", "-A", "--", "."], cwd=wt_str, env=git_env, capture_output=True)
    if stage_res.returncode != 0:
        return False, "Failed to stage builder edits in isolated worktree for gate inspection"

    pkg_root = str(Path(__file__).resolve().parent.parent)
    existing_pp = git_env.get("PYTHONPATH", "")
    git_env["PYTHONPATH"] = f"{pkg_root}{os.pathsep}{existing_pp}" if existing_pp else pkg_root
    git_env["TRIAD_GATE_MAX_RETRIES"] = str(max(0, int(max_retries)))
    git_env["TRIAD_GATE_ACTIVE"] = "1"

    test_timeout = int(git_env.get("TRIAD_TEST_TIMEOUT", "300"))
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _GATE_SUBPROCESS_SCRIPT],
            cwd=wt_str,
            env=git_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(60, test_timeout * max(1, max_retries + 1) + 30),
        )
    except subprocess.TimeoutExpired as exc:
        return False, f"Gate timed out after {exc.timeout}s in isolated worktree"
    except OSError as exc:
        return False, f"Gate error: {exc}"
    if proc.returncode == 0:
        return True, "Gate checks passed"
    detail = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part)
    return False, detail or f"Gate blocked candidate patch (exit {proc.returncode})"


def _build_builder_prompt(prompt: str, context: Optional[str], prior_summary: str) -> str:
    parts = [str(prompt or "").strip()]
    if context and str(context).strip():
        parts.append(f"Context:\n{str(context).strip()}")
    if prior_summary.strip():
        capped = truncate_failure_summary(prior_summary)
        parts.append(f"Previous Strike 1 failure summary (address these issues):\n{capped}")
    parts.append("Make the requested edits directly inside the assigned working tree only.")
    return "\n\n".join(parts)


def _run_docker_builder(
    builder: Dict[str, Any],
    builder_prompt: str,
    wt_path: Path,
    timeout: int,
    docker_runner: Optional[DockerRunner],
    *,
    lane: Optional[str] = None,
) -> str:
    eff = effective_advisor(builder, role="builder")
    profile = str(eff.get("docker_profile") or "").strip()
    if not profile:
        return f"[Error: docker builder '{builder.get('name')}' lacks docker_profile]"

    prompt_file = wt_path / _PROMPT_SIDECAR_NAME
    try:
        prompt_file.write_text(builder_prompt, encoding="utf-8")
        started = time.monotonic()
        res = (docker_runner or DockerRunner()).run(workspace=wt_path, profile=profile, timeout=timeout)
        name = str(eff.get("name") or "unknown")
        meta = _advisor_call_meta(eff, role="builder", task=lane, worktree_dir=wt_path)
        if res.returncode == 0:
            record_advisor_call(name, "passthrough", time.monotonic() - started,
                                classify_advisor_response(res.stdout), len(builder_prompt), call_meta=meta)
            return res.stdout
        return _format_nonzero_advisor_exit(
            res.returncode, "", res.stderr, name, str(eff.get("display_name") or name), "passthrough",
            builder_prompt, started, call_meta=meta, limit_patterns=eff.get("_limit_patterns"), stdout=res.stdout,
        )
    except (IsolationUnavailable, subprocess.TimeoutExpired, OSError) as exc:
        return f"[Error: docker containment failed ({type(exc).__name__}): {exc}]"
    finally:
        if prompt_file.exists():
            try:
                prompt_file.unlink()
            except OSError:
                pass


def _invoke_builder_backend(
    builder: Dict[str, Any],
    builder_prompt: str,
    wt_path: Path,
    backend: str,
    lane: str,
    timeout: int,
    hooks: DispatchHooks,
) -> str:
    try:
        with GLOBAL_MODEL_SESSION_LIMITER.acquire(timeout=timeout):
            if hooks.builder_executor is not None:
                return hooks.builder_executor(
                    builder,
                    builder_prompt,
                    worktree_path=wt_path,
                    role="builder",
                    containment=backend,
                    timeout=timeout,
                )
            if backend == "docker":
                return _run_docker_builder(builder, builder_prompt, wt_path, timeout, hooks.docker_runner, lane=lane)
            return _execute_single_advisor_raw(
                builder,
                builder_prompt,
                mode="passthrough",
                timeout=timeout,
                task=lane,
                role="builder",
                worktree_dir=wt_path,
            )
    except SessionSlotUnavailable as exc:
        return f"{_SLOT_BUSY_PREFIX}: {exc}]"


def _record_builder_circuit(builder: Dict[str, Any], kind: str, response: str = "",
                            call_start_time: Optional[float] = None) -> None:
    # A busy local session slot says nothing about the builder's health.
    if response.startswith(_SLOT_BUSY_PREFIX):
        return
    name = str(builder.get("route_id") or builder.get("name") or "")
    if not name or is_test_advisor(builder):
        return
    if kind == "ok":
        record_success(name, call_start_time=call_start_time)
    elif kind in ADVISOR_ERROR_STATUSES:
        record_failure(name, advisor_limit_class(response) or kind, call_start_time=call_start_time,
                       quota_pool=builder.get("quota_pool"), reset_at=getattr(response, "reset_at", None),
                       classes=builder.get("_cooldown_classes"))


def _attempt_failure(
    kind: str,
    summary: str,
    *,
    advisor_failure: bool = False,
    stage: str = "build",
    diff: str = "",
    reviews: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    return {
        "ok": False,
        "advisor_failure": advisor_failure,
        "stage": stage,
        "failure_kind": kind,
        "summary": summary,
        "diff": diff,
        "reviews": reviews or [],
    }


def _run_single_builder_attempt(
    *,
    repo_root: Path,
    ref: str,
    builder: Dict[str, Any],
    backend: str,
    prompt: str,
    context: Optional[str],
    prior_summary: str,
    lane: str,
    config_path: Optional[Union[str, Path]],
    options: DispatchOptions,
    hooks: DispatchHooks,
) -> Dict[str, Any]:
    git_env = clean_git_env(base_env=options.env)
    builder_prompt = _build_builder_prompt(prompt, context, prior_summary)
    with isolated_worktree(repo_root, branch_or_commit=ref, prefix="triad-dispatch", env=git_env) as wt_path:
        call_start = time.time()
        raw_out = _invoke_builder_backend(
            builder, builder_prompt, wt_path, backend, lane, options.timeout, hooks,
        )
        out_kind = classify_advisor_response(raw_out)
        _record_builder_circuit(builder, out_kind, raw_out, call_start_time=call_start)
        if out_kind in ADVISOR_ERROR_STATUSES:
            return _attempt_failure(out_kind, raw_out, advisor_failure=True)

        initial_diff = extract_worktree_diff(wt_path, env=git_env)
        if not initial_diff.strip():
            return _attempt_failure(
                "empty_diff",
                f"Builder '{builder.get('name')}' produced no changes in worktree.\n{raw_out[:400]}",
            )

        gate_fn = hooks.gate_runner or _run_worktree_gate
        gate_ok, gate_msg = gate_fn(wt_path, max_retries=options.max_gate_retries, env=git_env)
        if not gate_ok:
            return _attempt_failure("gate_failed", gate_msg, diff=initial_diff)

        # Re-extract diff after gate in case gate self-heal modified files inside wt_path.
        diff_text = extract_worktree_diff(wt_path, env=git_env)
        if not diff_text.strip():
            return _attempt_failure("empty_diff", "Verified worktree contains no remaining diff after gate.")

        review_res = run_blind_review(
            builder,
            prompt,
            diff_text,
            lane=lane,
            repo_root=repo_root,
            timeout=options.timeout,
            config_path=config_path,
            advisors=hooks.review_advisors,
            readiness_fn=hooks.review_readiness_fn,
            executor_fn=hooks.review_executor,
        )
        reviews = review_res.get("reviews") or []
        if review_res["advisor_failure"]:
            return _attempt_failure(
                str(review_res.get("failure_kind") or "error"),
                "\n".join(review_res.get("reasons") or ["Blind reviewer unavailable"]),
                advisor_failure=True,
                stage="review",
                diff=diff_text,
                reviews=reviews,
            )
        if not review_res["approved"]:
            fail_kind = str(review_res.get("failure_kind") or "review_rejected")
            return _attempt_failure(
                fail_kind,
                "\n".join(review_res.get("reasons") or ["Blind review rejected patch"]),
                diff=diff_text,
                reviews=reviews,
            )

        return {
            "ok": True,
            "advisor_failure": False,
            "failure_kind": None,
            "summary": "Verified by gate and blind cross-vendor review",
            "diff": diff_text,
            "reviews": reviews,
            "verdict": review_res.get("verdict"),
            "risk": review_res.get("risk"),
            "coverage": review_res.get("coverage"),
        }


def _run_builder_attempt_safely(**kwargs: Any) -> Dict[str, Any]:
    """Turn a failed git or worktree command into a structured failure instead of a traceback.

    It is an infrastructure failure, so it must not count as a task strike.
    """
    try:
        return _run_single_builder_attempt(**kwargs)
    except (subprocess.CalledProcessError, RuntimeError) as exc:
        detail = getattr(exc, "stderr", None) or b""
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")
        return _attempt_failure(
            "error", f"Git command failed in builder worktree: {exc} {detail}".strip(),
            advisor_failure=True, stage="infra",
        )


def _make_dispatch_result(
    *,
    ok: bool,
    status: str,
    strikes: int,
    summary: str,
    applied: bool = False,
    builder: Optional[str] = None,
    vendor: str = "",
    lane: str = "",
    containment: str = "",
    diff: str = "",
    reviews: Optional[List[Dict[str, Any]]] = None,
    decision_block_id: Optional[str] = None,
) -> Dict[str, Any]:
    return {
        "ok": ok,
        "status": status,
        "strikes": strikes,
        "applied": applied,
        "builder": builder,
        "vendor": vendor,
        "lane": lane,
        "containment": containment,
        "diff": diff,
        "reviews": reviews or [],
        "decision_block_id": decision_block_id,
        "summary": summary,
    }


def _format_skipped_reasons(plan: Dict[str, Any]) -> str:
    parts: List[str] = []
    for item in plan.get("skipped") or []:
        if isinstance(item, dict):
            parts.append(f"{item.get('advisor', 'unknown')}: {item.get('reason', 'skipped')}")
        elif item:
            parts.append(str(item))
    return "; ".join(parts)


def _apply_routed_overrides(adv: Dict[str, Any], selected: Dict[str, Any], sel_name: str) -> Dict[str, Any]:
    item = dict(adv)
    if str(adv.get("name") or "") == sel_name and not selected.get("used_default", True):
        if selected.get("model"):
            item["_routed_model"] = selected["model"]
        if selected.get("effort"):
            item["_routed_effort"] = selected["effort"]
    return item


def _plan_builder_candidates(
    plan: Dict[str, Any],
    config_path: Optional[Union[str, Path]],
) -> List[Dict[str, Any]]:
    selected = plan.get("selected") or {}
    sel_name = str(selected.get("name") or "")
    ordered_names = [sel_name] if sel_name else []
    for fb in plan.get("fallback_chain") or []:
        fb_name = str(fb or "")
        if fb_name and fb_name not in ordered_names:
            ordered_names.append(fb_name)
    if not ordered_names:
        return []
    by_name = {a["name"]: a for a in expand_advisor_routes(get_advisors(config_path=config_path))
               if a.get("_native_route") and a.get("enabled")}
    return [_apply_routed_overrides(by_name[n], selected, sel_name) for n in ordered_names if n in by_name]


def _select_contained_builder(
    plan: Dict[str, Any],
    config_path: Optional[Union[str, Path]],
    tried_builders: set[str],
    containment: str,
    docker_runner: Optional[DockerRunner],
) -> Tuple[Optional[Dict[str, Any]], str, List[str]]:
    errors: List[str] = []
    for cand in _plan_builder_candidates(plan, config_path):
        name = str(cand.get("name") or "")
        if not name or name in tried_builders:
            continue
        ok, backend, msg = validate_builder_containment(cand, containment=containment, docker_runner=docker_runner)
        if ok:
            return cand, backend, errors
        errors.append(f"{name}: {msg}")
    return None, "", errors


def _promote_verified_diff(
    *,
    apply_verified: bool,
    diff_text: str,
    repo_root: Path,
    parent_wt_tree: str,
    env: Optional[Dict[str, str]],
) -> Tuple[bool, bool, str]:
    if not apply_verified:
        return True, False, "Verified in isolated worktree (preview-only; pass --apply-verified to apply)"
    applied = apply_verified_patch_to_workspace(
        diff_text,
        cwd=repo_root,
        env=env,
        expected_baseline_tree=parent_wt_tree,
    )
    if applied:
        return True, True, "Verified patch promoted via --apply-verified"
    return False, False, "apply_verified_patch_to_workspace refused patch (baseline drift or git apply failure)"


def _finish_success(
    *,
    attempt: Dict[str, Any],
    apply_verified: bool,
    repo_root: Path,
    parent_wt_tree: str,
    prompt: str,
    lane: Optional[str],
    state_dir_override: Optional[Path],
    options: DispatchOptions,
    ctx: Dict[str, Any],
    strikes: int,
) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
    promo_ok, applied, promo_msg = _promote_verified_diff(
        apply_verified=apply_verified,
        diff_text=attempt["diff"],
        repo_root=repo_root,
        parent_wt_tree=parent_wt_tree,
        env=options.env,
    )
    if promo_ok:
        clear_task_strikes(repo_root, prompt, lane=lane, state_dir_override=state_dir_override)
        return (
            _make_dispatch_result(
                ok=True,
                status="applied" if applied else "verified",
                strikes=strikes,
                applied=applied,
                builder=ctx["builder"],
                vendor=ctx["vendor"],
                lane=ctx["lane"],
                containment=ctx["backend"],
                diff=attempt["diff"],
                reviews=ctx["reviews"],
                summary=promo_msg,
            ),
            attempt,
        )
    return None, _attempt_failure("patch_apply_failed", promo_msg, reviews=ctx["reviews"])


@dataclass
class _DispatchState:
    prompt: str
    repo_root: Path
    ref: str
    lane: Optional[str]
    context: Optional[str]
    files: Optional[Sequence[Union[str, Path]]]
    estimated_tokens: Optional[int]
    containment: str
    apply_verified: bool
    config_path: Optional[Union[str, Path]]
    state_dir_override: Optional[Path]
    opts: DispatchOptions
    hooks: DispatchHooks
    parent_wt_tree: str
    tried_on_advisor_error: set[str]
    ctx: Dict[str, Any]
    strikes: int
    prior_summary: str


def _run_dispatch_cycle(state: _DispatchState) -> Optional[Dict[str, Any]]:
    plan = select_route(
        state.prompt,
        context=state.context,
        files=state.files,
        estimated_tokens=state.estimated_tokens,
        role="builder",
        strike=state.strikes,
        explicit_lane=state.lane,
        probe_mode=state.opts.probe_mode,
        config_path=state.config_path,
        probe_cache_dir=state.state_dir_override,
    )
    ctx = state.ctx
    ctx["lane"] = str(plan.get("lane") or state.lane or "coding")
    builder, backend, contain_errors = _select_contained_builder(
        plan, state.config_path, state.tried_on_advisor_error, state.containment, state.hooks.docker_runner,
    )
    if builder is None:
        no_builder_msg = "; ".join(contain_errors) or _format_skipped_reasons(plan) or "No contained builder ready"
        return _make_dispatch_result(
            ok=False,
            status="no_contained_builder",
            strikes=state.strikes,
            builder=ctx["builder"],
            vendor=ctx["vendor"],
            lane=ctx["lane"],
            containment=ctx["backend"],
            reviews=ctx["reviews"],
            decision_block_id=ctx["block_id"],
            summary=no_builder_msg,
        )

    ctx["builder"] = str(builder.get("name") or "")
    ctx["vendor"] = get_advisor_vendor(builder)
    ctx["backend"] = backend

    attempt = _run_builder_attempt_safely(
        repo_root=state.repo_root,
        ref=state.ref,
        builder=builder,
        backend=backend,
        prompt=state.prompt,
        context=state.context,
        prior_summary=state.prior_summary,
        lane=ctx["lane"],
        config_path=state.config_path,
        options=state.opts,
        hooks=state.hooks,
    )
    ctx["reviews"] = attempt.get("reviews") or []

    if attempt["ok"]:
        done, attempt = _finish_success(
            attempt=attempt,
            apply_verified=state.apply_verified,
            repo_root=state.repo_root,
            parent_wt_tree=state.parent_wt_tree,
            prompt=state.prompt,
            lane=state.lane,
            state_dir_override=state.state_dir_override,
            options=state.opts,
            ctx=ctx,
            strikes=state.strikes,
        )
        if done is not None:
            return done

    if attempt["advisor_failure"]:
        # These failures do not depend on the builder, so trying another one cannot help.
        terminal_status = _TERMINAL_STAGE_STATUS.get(str(attempt.get("stage")))
        if terminal_status:
            return _make_dispatch_result(
                ok=False,
                status=terminal_status,
                strikes=state.strikes,
                builder=ctx["builder"],
                vendor=ctx["vendor"],
                lane=ctx["lane"],
                containment=ctx["backend"],
                reviews=ctx["reviews"],
                decision_block_id=ctx["block_id"],
                summary=str(attempt.get("summary") or terminal_status),
            )
        state.tried_on_advisor_error.add(ctx["builder"])
        return None

    state.tried_on_advisor_error.clear()
    strike_res = record_task_strike(
        state.repo_root,
        state.prompt,
        kind=str(attempt["failure_kind"] or "gate_failed"),
        summary=str(attempt["summary"] or ""),
        advisor=ctx["builder"],
        lane=state.lane,
        state_dir_override=state.state_dir_override,
        log_path=state.opts.log_path,
    )
    ctx["block_id"] = strike_res.get("decision_block_id")
    state.strikes = int(strike_res["strikes"])
    state.prior_summary = str(strike_res["summary"] or "")
    return None


def run_builder_dispatch(
    prompt: str,
    *,
    repo_path: Union[str, Path] = ".",
    ref: str = "HEAD",
    lane: Optional[str] = None,
    context: Optional[str] = None,
    files: Optional[Sequence[Union[str, Path]]] = None,
    estimated_tokens: Optional[int] = None,
    containment: str = "auto",
    apply_verified: bool = False,
    config_path: Optional[Union[str, Path]] = None,
    state_dir_override: Optional[Path] = None,
    options: Optional[DispatchOptions] = None,
    hooks: Optional[DispatchHooks] = None,
) -> Dict[str, Any]:
    """Execute bounded builder dispatch inside an isolated worktree through gate and blind review."""
    opts = options or DispatchOptions()
    active_hooks = hooks or DispatchHooks()
    repo_root = get_repo_root(repo_path, env=opts.env)
    parent_state = capture_parent_state(repo_root, env=opts.env)
    strike_entry = get_task_strike(repo_root, prompt, lane=lane, state_dir_override=state_dir_override)
    strikes = int(strike_entry.get("strikes") or 0)
    if strikes >= MAX_TASK_STRIKES:
        return _make_dispatch_result(
            ok=False,
            status=_STATUS_STOPPED,
            strikes=strikes,
            lane=lane or "",
            decision_block_id=strike_entry.get("decision_block_id"),
            summary=strike_entry.get("last_summary") or "Task stopped by two-strike rule",
        )

    state = _DispatchState(
        prompt=prompt,
        repo_root=repo_root,
        ref=ref,
        lane=lane,
        context=context,
        files=files,
        estimated_tokens=estimated_tokens,
        containment=containment,
        apply_verified=apply_verified,
        config_path=config_path,
        state_dir_override=state_dir_override,
        opts=opts,
        hooks=active_hooks,
        parent_wt_tree=parent_state["wt_tree"],
        tried_on_advisor_error=set(),
        ctx={"builder": None, "vendor": "", "lane": lane or "", "backend": "", "reviews": [], "block_id": None},
        strikes=strikes,
        prior_summary=str(strike_entry.get("last_summary") or ""),
    )

    while state.strikes < MAX_TASK_STRIKES:
        done = _run_dispatch_cycle(state)
        if done is not None:
            return done

    return _make_dispatch_result(
        ok=False,
        status=_STATUS_STOPPED,
        strikes=state.strikes,
        builder=state.ctx["builder"],
        vendor=state.ctx["vendor"],
        lane=state.ctx["lane"],
        containment=state.ctx["backend"],
        reviews=state.ctx["reviews"],
        decision_block_id=state.ctx["block_id"],
        summary=state.prior_summary,
    )

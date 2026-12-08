"""Worktree builder dispatch with containment, gate verification, blind review, and task strikes (`triad/dispatcher.py`)."""

# Tags: routing, worktree, verification, patching, review
# Links: triad/router.py, triad/strikes.py, triad/blind_review.py, triad/worktree.py, triad/patching.py, triad/docker_runner.py
# Queries: "how does triad dispatch builders safely in isolated worktrees", "how does apply-verified promote worktree diffs"

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

try:
    from triad.advisor_manager import (
        GLOBAL_MODEL_SESSION_LIMITER,
        _execute_single_advisor_raw,
        effective_advisor,
        get_advisors,
    )
    from triad.blind_review import ADVISOR_ERROR_STATUSES, run_blind_review
    from triad.circuit import record_failure, record_success
    from triad.docker_runner import DockerRunner
    from triad.guard import get_advisor_roles, get_advisor_vendor
    from triad.patching import apply_verified_patch_to_workspace, capture_parent_state
    from triad.procutil import classify_advisor_response, clean_git_env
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
        _execute_single_advisor_raw,
        effective_advisor,
        get_advisors,
    )
    from blind_review import ADVISOR_ERROR_STATUSES, run_blind_review  # type: ignore
    from circuit import record_failure, record_success  # type: ignore
    from docker_runner import DockerRunner  # type: ignore
    from guard import get_advisor_roles, get_advisor_vendor  # type: ignore
    from patching import apply_verified_patch_to_workspace, capture_parent_state  # type: ignore
    from procutil import classify_advisor_response, clean_git_env  # type: ignore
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
    "--skip-permissions",
    "--no-sandbox",
    "--full-auto",
})

VALID_CONTAINMENT_MODES = ("auto", "docker", "sandbox")
_SCOPED_SANDBOX_FLAGS = frozenset({"-s", "--sandbox"})
_SCOPED_TOOLS_FLAGS = frozenset({"--allowedtools", "--allowed-tools"})


def _extract_banned_flag(flags: Sequence[Any]) -> Optional[str]:
    for raw in flags:
        token = str(raw or "").strip()
        head = token.split("=", 1)[0].lower()
        if head in BANNED_BUILDER_FLAGS:
            return token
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
    has_worktree_target = any("{worktree_dir}" in tok for tok in tokens)
    if not has_worktree_target:
        return False
    has_ws_sandbox = _has_value_flag(tokens, _SCOPED_SANDBOX_FLAGS, lambda v: v == "workspace-write")
    has_scoped_tools = _has_value_flag(tokens, _SCOPED_TOOLS_FLAGS, lambda v: bool(v) and v != "*")
    return has_ws_sandbox or has_scoped_tools


def validate_builder_containment(
    advisor: Dict[str, Any],
    *,
    containment: str = "auto",
    docker_runner: Optional[DockerRunner] = None,
) -> Tuple[bool, str, str]:
    """
    Enforce builder containment on Windows/Linux before spawning any builder CLI.

    Bans unrestricted flags (``--yolo``, ``--dangerously-skip-permissions``, etc.)
    and requires either available Docker isolation or a scoped worktree write sandbox.
    """
    mode = str(containment or "auto").strip().lower()
    if mode not in VALID_CONTAINMENT_MODES:
        return False, "", f"Unsupported containment mode: {mode!r}"

    if "builder" not in get_advisor_roles(advisor):
        return False, "", f"Advisor '{advisor.get('name')}' lacks 'builder' role."

    eff = effective_advisor(advisor, role="builder")
    banned = _extract_banned_flag(eff.get("execution_flags") or [])
    if banned:
        return False, "", f"Banned unrestricted builder flag detected: {banned}"

    has_sandbox = _has_scoped_cli_write_sandbox(eff.get("execution_flags") or [])
    runner = docker_runner or DockerRunner()
    docker_ok, docker_reason = runner.available()

    if mode == "docker":
        return (True, "docker", "Docker containment ready") if docker_ok else (False, "", docker_reason)
    if mode == "sandbox":
        if has_sandbox:
            return True, "sandbox", "Scoped CLI workspace-write sandbox verified"
        return False, "", "Builder lacks scoped workspace-write sandbox flags ({worktree_dir} + -s workspace-write or --allowedTools)"

    if eff.get("docker_profile") and docker_ok:
        return True, "docker", "Docker containment ready"
    if has_sandbox:
        return True, "sandbox", "Scoped CLI workspace-write sandbox verified"
    if docker_ok:
        return True, "docker", "Docker containment ready"
    return (
        False,
        "",
        f"Builder '{advisor.get('name')}' has no scoped write sandbox and Docker is unavailable ({docker_reason})",
    )


def extract_worktree_diff(worktree_path: Path, *, env: Optional[Dict[str, str]] = None) -> str:
    """Capture a complete unified binary diff of all tracked and new files inside ``worktree_path``."""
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
    """Run ``gate`` Step 1 + Step 2 verification inside the isolated worktree only."""
    try:
        from triad.cli import gate as gate_mod
    except ImportError:
        from cli import gate as gate_mod  # type: ignore

    git_env = clean_git_env(base_env=env)
    git_env["TRIAD_GATE_ACTIVE"] = "1"
    if subprocess.run(["git", "add", "-A", "--", "."], cwd=str(worktree_path), env=git_env, capture_output=True).returncode != 0:
        return False, "Failed to stage builder edits in isolated worktree for gate inspection"

    args = SimpleNamespace(max_retries=max(0, int(max_retries)), worktree=True, _in_worktree=True, _review_base="HEAD")
    target_base = gate_mod._resolve_gate_target_base("HEAD", worktree_path, git_env)
    test_timeout = int(os.environ.get("TRIAD_TEST_TIMEOUT", "300"))
    attempt = 0
    try:
        while attempt <= args.max_retries:
            retry, attempt, candidate_tree, initial_wt_tree, initial_fingerprint = gate_mod._run_step1_and_step2_attempt(
                worktree_path, git_env, args, True, target_base, attempt, args.max_retries, test_timeout, None,
            )
            if not retry:
                break
        ret_head, head_sha, _ = gate_mod.run_subprocess_tree_safe(["git", "rev-parse", "--verify", "HEAD"], cwd=worktree_path, env=git_env)
        head_commit = head_sha.strip() if ret_head == 0 else "UNBORN"
        gate_mod._verify_final_stability(worktree_path, git_env, head_commit, candidate_tree, initial_wt_tree, initial_fingerprint, True)
        return True, "Gate checks passed"
    except SystemExit as exc:
        return False, f"Gate blocked candidate patch (exit {exc.code})"
    except Exception as exc:
        return False, f"Gate error: {exc}"


def _build_builder_prompt(prompt: str, context: Optional[str], prior_summary: str) -> str:
    parts = [str(prompt or "").strip()]
    if context and str(context).strip():
        parts.append(f"Context:\n{str(context).strip()}")
    if prior_summary.strip():
        capped = truncate_failure_summary(prior_summary)
        parts.append(f"Previous Strike 1 failure summary (address these issues):\n{capped}")
    parts.append("Make the requested edits directly inside the assigned working tree only.")
    return "\n\n".join(parts)


def _invoke_builder_backend(
    builder: Dict[str, Any],
    builder_prompt: str,
    wt_path: Path,
    backend: str,
    lane: str,
    timeout: int,
    docker_runner: Optional[DockerRunner],
    builder_executor: Optional[Callable[..., str]],
) -> str:
    with GLOBAL_MODEL_SESSION_LIMITER.acquire(timeout=timeout):
        if builder_executor is not None:
            return builder_executor(
                builder,
                builder_prompt,
                worktree_path=wt_path,
                role="builder",
                containment=backend,
                timeout=timeout,
            )
        if backend == "docker" and builder.get("docker_profile"):
            res = (docker_runner or DockerRunner()).run(
                workspace=wt_path,
                profile=str(builder["docker_profile"]),
                timeout=timeout,
            )
            return res.stdout if res.returncode == 0 else f"[Error from docker builder (exit {res.returncode})]: {res.stderr or res.stdout}"
        return _execute_single_advisor_raw(
            builder,
            builder_prompt,
            mode="passthrough",
            timeout=timeout,
            task=lane,
            role="builder",
            worktree_dir=wt_path,
        )


def _record_builder_circuit(builder: Dict[str, Any], kind: str) -> None:
    name = str(builder.get("name") or "")
    if not name or str(builder.get("role") or "").lower() == "test":
        return
    if kind == "ok":
        record_success(name, track_circuit=True)
    elif kind in ADVISOR_ERROR_STATUSES:
        record_failure(name, kind, track_circuit=True)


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
    timeout: int,
    max_gate_retries: int,
    config_path: Optional[Union[str, Path]],
    docker_runner: Optional[DockerRunner],
    builder_executor: Optional[Callable[..., str]],
    gate_runner: Optional[Callable[..., Tuple[bool, str]]],
    review_executor: Optional[Callable[..., str]],
    review_readiness_fn: Optional[Callable[[Dict[str, Any]], Tuple[bool, str]]],
    review_advisors: Optional[List[Dict[str, Any]]],
    env: Optional[Dict[str, str]],
) -> Dict[str, Any]:
    git_env = clean_git_env(base_env=env)
    builder_prompt = _build_builder_prompt(prompt, context, prior_summary)
    with isolated_worktree(repo_root, branch_or_commit=ref, prefix="triad-dispatch", env=git_env) as wt_path:
        raw_out = _invoke_builder_backend(
            builder, builder_prompt, wt_path, backend, lane, timeout, docker_runner, builder_executor,
        )
        out_kind = classify_advisor_response(raw_out)
        _record_builder_circuit(builder, out_kind)
        if out_kind in ADVISOR_ERROR_STATUSES:
            return {
                "ok": False,
                "advisor_failure": True,
                "failure_kind": out_kind,
                "summary": raw_out,
                "diff": "",
                "reviews": [],
            }

        diff_text = extract_worktree_diff(wt_path, env=git_env)
        if not diff_text.strip():
            return {
                "ok": False,
                "advisor_failure": False,
                "failure_kind": "empty_diff",
                "summary": f"Builder '{builder.get('name')}' produced no changes in worktree.\n{raw_out[:400]}",
                "diff": "",
                "reviews": [],
            }

        gate_fn = gate_runner or _run_worktree_gate
        gate_ok, gate_msg = gate_fn(wt_path, max_retries=max_gate_retries, env=git_env)
        if not gate_ok:
            return {
                "ok": False,
                "advisor_failure": False,
                "failure_kind": "gate_failed",
                "summary": gate_msg,
                "diff": diff_text,
                "reviews": [],
            }

        review_res = run_blind_review(
            builder,
            prompt,
            diff_text,
            lane=lane,
            repo_root=repo_root,
            timeout=timeout,
            config_path=config_path,
            advisors=review_advisors,
            readiness_fn=review_readiness_fn,
            executor_fn=review_executor,
        )
        if review_res["advisor_failure"]:
            return {
                "ok": False,
                "advisor_failure": True,
                "stage": "review",
                "failure_kind": str(review_res.get("failure_kind") or "error"),
                "summary": "\n".join(review_res.get("reasons") or ["Blind reviewer unavailable"]),
                "diff": diff_text,
                "reviews": review_res.get("reviews") or [],
            }
        if not review_res["approved"]:
            return {
                "ok": False,
                "advisor_failure": False,
                "failure_kind": "review_rejected",
                "summary": "\n".join(review_res.get("reasons") or ["Blind review rejected patch"]),
                "diff": diff_text,
                "reviews": review_res.get("reviews") or [],
            }

        return {
            "ok": True,
            "advisor_failure": False,
            "failure_kind": None,
            "summary": "Verified by gate and blind cross-vendor review",
            "diff": diff_text,
            "reviews": review_res.get("reviews") or [],
        }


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
    items = plan.get("skipped") or []
    parts: List[str] = []
    for item in items:
        if isinstance(item, dict):
            parts.append(f"{item.get('advisor', 'unknown')}: {item.get('reason', 'skipped')}")
        elif item:
            parts.append(str(item))
    return "; ".join(parts)


def _plan_builder_candidates(
    plan: Dict[str, Any],
    config_path: Optional[Union[str, Path]],
) -> List[Dict[str, Any]]:
    selected = plan.get("selected") or {}
    sel_name = str(selected.get("name") or "")
    ordered_names: List[str] = []
    if sel_name:
        ordered_names.append(sel_name)
    for fb in plan.get("fallback_chain") or []:
        fb_name = str(fb or "")
        if fb_name and fb_name not in ordered_names:
            ordered_names.append(fb_name)
    if not ordered_names:
        return []
    by_name = {str(a.get("name") or ""): a for a in get_advisors(config_path=config_path)}
    out: List[Dict[str, Any]] = []
    for name in ordered_names:
        adv = by_name.get(name)
        if adv is None:
            continue
        item = dict(adv)
        if name == sel_name and not selected.get("used_default", True):
            if selected.get("model"):
                item["_routed_model"] = selected["model"]
            if selected.get("effort"):
                item["_routed_effort"] = selected["effort"]
        out.append(item)
    return out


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
    max_gate_retries: int = 1,
    timeout: int = 180,
    probe_mode: str = "cache_only",
    config_path: Optional[Union[str, Path]] = None,
    state_dir_override: Optional[Path] = None,
    log_path: Optional[Path] = None,
    docker_runner: Optional[DockerRunner] = None,
    builder_executor: Optional[Callable[..., str]] = None,
    gate_runner: Optional[Callable[..., Tuple[bool, str]]] = None,
    review_executor: Optional[Callable[..., str]] = None,
    review_readiness_fn: Optional[Callable[[Dict[str, Any]], Tuple[bool, str]]] = None,
    review_advisors: Optional[List[Dict[str, Any]]] = None,
    env: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Execute bounded builder dispatch inside an isolated worktree through gate and blind review."""
    repo_root = get_repo_root(repo_path, env=env)
    parent_state = capture_parent_state(repo_root, env=env)
    strike_entry = get_task_strike(repo_root, prompt, lane=lane, state_dir_override=state_dir_override)
    strikes = int(strike_entry.get("strikes") or 0)
    if strikes >= MAX_TASK_STRIKES:
        return _make_dispatch_result(
            ok=False,
            status="stopped_by_strikes",
            strikes=strikes,
            lane=lane or "",
            decision_block_id=strike_entry.get("decision_block_id"),
            summary=strike_entry.get("last_summary") or "Task stopped by two-strike rule",
        )

    prior_summary = str(strike_entry.get("last_summary") or "")
    tried_on_advisor_error: set[str] = set()
    ctx = {
        "builder": None,
        "vendor": "",
        "lane": lane or "",
        "backend": "",
        "reviews": [],
        "block_id": None,
    }

    while strikes < MAX_TASK_STRIKES:
        plan = select_route(
            prompt,
            context=context,
            files=files,
            estimated_tokens=estimated_tokens,
            role="builder",
            strike=strikes,
            explicit_lane=lane,
            probe_mode=probe_mode,
            config_path=config_path,
            probe_cache_dir=state_dir_override,
        )
        ctx["lane"] = str(plan.get("lane") or lane or "coding")
        builder, backend, contain_errors = _select_contained_builder(
            plan, config_path, tried_on_advisor_error, containment, docker_runner,
        )
        if builder is None:
            no_builder_msg = (
                "; ".join(contain_errors)
                or _format_skipped_reasons(plan)
                or "No contained builder ready"
            )
            return _make_dispatch_result(
                ok=False,
                status="no_contained_builder",
                strikes=strikes,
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

        attempt = _run_single_builder_attempt(
            repo_root=repo_root,
            ref=ref,
            builder=builder,
            backend=backend,
            prompt=prompt,
            context=context,
            prior_summary=prior_summary,
            lane=ctx["lane"],
            timeout=timeout,
            max_gate_retries=max_gate_retries,
            config_path=config_path,
            docker_runner=docker_runner,
            builder_executor=builder_executor,
            gate_runner=gate_runner,
            review_executor=review_executor,
            review_readiness_fn=review_readiness_fn,
            review_advisors=review_advisors,
            env=env,
        )
        ctx["reviews"] = attempt.get("reviews") or []

        if attempt["ok"]:
            promo_ok, applied, promo_msg = _promote_verified_diff(
                apply_verified=apply_verified,
                diff_text=attempt["diff"],
                repo_root=repo_root,
                parent_wt_tree=parent_state["wt_tree"],
                env=env,
            )
            if promo_ok:
                clear_task_strikes(repo_root, prompt, lane=lane, state_dir_override=state_dir_override)
                return _make_dispatch_result(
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
                )
            attempt = {
                "ok": False,
                "advisor_failure": False,
                "failure_kind": "patch_apply_failed",
                "summary": promo_msg,
            }

        if attempt["advisor_failure"]:
            if attempt.get("stage") == "review":
                return _make_dispatch_result(
                    ok=False,
                    status="reviewer_unavailable",
                    strikes=strikes,
                    builder=ctx["builder"],
                    vendor=ctx["vendor"],
                    lane=ctx["lane"],
                    containment=ctx["backend"],
                    reviews=ctx["reviews"],
                    decision_block_id=ctx["block_id"],
                    summary=str(attempt.get("summary") or "Blind reviewer unavailable"),
                )
            tried_on_advisor_error.add(ctx["builder"])
            continue

        tried_on_advisor_error.clear()
        strike_res = record_task_strike(
            repo_root,
            prompt,
            kind=str(attempt["failure_kind"] or "gate_failed"),
            summary=str(attempt["summary"] or ""),
            advisor=ctx["builder"],
            lane=lane,
            state_dir_override=state_dir_override,
            log_path=log_path,
        )
        strikes = int(strike_res["strikes"])
        prior_summary = str(strike_res["summary"] or "")
        ctx["block_id"] = strike_res.get("decision_block_id")
        if strike_res["stopped"]:
            break

    return _make_dispatch_result(
        ok=False,
        status="stopped_by_strikes",
        strikes=strikes,
        builder=ctx["builder"],
        vendor=ctx["vendor"],
        lane=ctx["lane"],
        containment=ctx["backend"],
        reviews=ctx["reviews"],
        decision_block_id=ctx["block_id"],
        summary=prior_summary,
    )

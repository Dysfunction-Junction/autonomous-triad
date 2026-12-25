"""Blind cross-vendor review selection and execution (`triad/blind_review.py`)."""

# Tags: review, routing, advisor
# Links: triad/dispatcher.py, triad/advisor_manager.py, triad/guard.py
# Queries: "how are blind cross-vendor reviewers selected", "how is builder identity stripped from review prompts"

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

try:
    from triad.advisor_manager import (
        GLOBAL_MODEL_SESSION_LIMITER,
        advisor_circuit_args,
        expand_advisor_routes,
        _record_circuit_outcome,
        _advisor_lane_strength,
        _execute_single_advisor_raw,
        _safe_priority,
        advisor_is_ready,
        dispatch_allowed,
        effective_advisor,
        get_advisors,
        is_interactive_advisor,
        is_test_advisor,
        test_advisors_allowed,
    )
    from triad.circuit import is_circuit_open
    from triad.egress import sanitize_egress
    from triad.guard import check_advisor_zero_payg, get_advisor_roles, get_advisor_vendor
    from triad.procutil import classify_advisor_response, is_approved_verdict, strip_diff_bloat
    from triad.verdicts import (
        VERDICT_INCONCLUSIVE,
        build_coverage_manifest,
        classify_diff_risk,
        extract_diff_paths,
        record_verdict,
        resolve_review_verdict,
    )
except ImportError:
    from advisor_manager import (  # type: ignore
        GLOBAL_MODEL_SESSION_LIMITER,
        advisor_circuit_args,
        expand_advisor_routes,
        _record_circuit_outcome,
        _advisor_lane_strength,
        _execute_single_advisor_raw,
        _safe_priority,
        advisor_is_ready,
        dispatch_allowed,
        effective_advisor,
        get_advisors,
        is_interactive_advisor,
        is_test_advisor,
        test_advisors_allowed,
    )
    from circuit import is_circuit_open  # type: ignore
    from egress import sanitize_egress  # type: ignore
    from guard import check_advisor_zero_payg, get_advisor_roles, get_advisor_vendor  # type: ignore
    from procutil import classify_advisor_response, is_approved_verdict, strip_diff_bloat  # type: ignore
    from verdicts import (  # type: ignore
        VERDICT_INCONCLUSIVE,
        build_coverage_manifest,
        classify_diff_risk,
        extract_diff_paths,
        record_verdict,
        resolve_review_verdict,
    )

ADVISOR_ERROR_STATUSES = frozenset({"limit", "timeout", "empty", "error"})


def _reviewer_score(eff: Dict[str, Any], lane: str) -> float:
    judge_score = _advisor_lane_strength(eff, "judge")
    lane_score = _advisor_lane_strength(eff, lane)
    red_score = _advisor_lane_strength(eff, "red_team") if lane == "deep_risky" else 0.0
    return max(judge_score, lane_score, red_score)


def _evaluate_reviewer_candidate(
    adv: Dict[str, Any],
    builder_vendor: str,
    lane: str,
    readiness_fn: Callable[[Dict[str, Any]], Tuple[bool, str]],
) -> Tuple[Optional[Tuple[float, int, str, Dict[str, Any]]], Optional[str]]:
    name = str(adv.get("name") or "unknown")
    if not adv.get("enabled", True):
        return None, f"{name}: disabled"
    if not dispatch_allowed(adv):
        return None, f"{name}: dispatch disabled"
    if is_test_advisor(adv) and not test_advisors_allowed():
        return None, f"{name}: test advisor"
    if is_interactive_advisor(adv):
        return None, f"{name}: interactive"
    if "reviewer" not in get_advisor_roles(adv):
        return None, f"{name}: missing 'reviewer' role"

    eff = effective_advisor(adv, role="reviewer")
    rev_vendor = get_advisor_vendor(eff)
    if not rev_vendor:
        return None, f"{name}: missing vendor"
    if rev_vendor == builder_vendor:
        return None, f"{name}: shares builder vendor '{builder_vendor}'"

    allowed, guard_err, _ = check_advisor_zero_payg(eff)
    if not allowed:
        return None, f"{name}: {guard_err or 'blocked by zero-PAYG guard'}"
    if is_circuit_open(*advisor_circuit_args(eff)):
        return None, f"{name}: circuit open"

    score = _reviewer_score(eff, lane)
    if score <= 0:
        return None, f"{name}: zero review score"

    ready, why = readiness_fn(eff)
    if not ready:
        return None, f"{name}: {why or 'not ready'}"
    return (-score, _safe_priority(eff), name, eff), None


def select_blind_reviewers(
    builder_advisor: Dict[str, Any],
    *,
    lane: str = "coding",
    config_path: Optional[Union[str, Path]] = None,
    advisors: Optional[List[Dict[str, Any]]] = None,
    readiness_fn: Optional[Callable[[Dict[str, Any]], Tuple[bool, str]]] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    Pick ready cross-vendor reviewers for a patch produced by ``builder_advisor``.

    Every selected reviewer must have a non-empty ``vendor`` differing from the builder's
    vendor, and ``deep_risky`` tasks require 2 reviewers with pairwise distinct vendors.
    """
    builder_vendor = get_advisor_vendor(builder_advisor)
    if not builder_vendor:
        return [], ["Builder advisor has no 'vendor' field; blind cross-vendor review fails closed."]

    required = 2 if str(lane or "").strip().lower() == "deep_risky" else 1
    pool = advisors if advisors is not None else get_advisors(config_path=config_path)
    check_ready = readiness_fn or advisor_is_ready

    scored: List[Tuple[float, int, str, Dict[str, Any]]] = []
    notes: List[str] = []
    for adv in expand_advisor_routes(pool):
        row, skip_reason = _evaluate_reviewer_candidate(adv, builder_vendor, lane, check_ready)
        if row is not None:
            scored.append(row)
        elif skip_reason:
            notes.append(skip_reason)

    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    chosen: List[Dict[str, Any]] = []
    seen_vendors = {builder_vendor}
    for _, _, _, candidate in scored:
        cand_vendor = get_advisor_vendor(candidate)
        if cand_vendor in seen_vendors:
            notes.append(f"{candidate.get('name')}: duplicate vendor '{cand_vendor}'")
            continue
        seen_vendors.add(cand_vendor)
        chosen.append(candidate)
        if len(chosen) >= required:
            break

    if len(chosen) < required:
        notes.append(
            f"Need {required} ready reviewer(s) with distinct vendor != '{builder_vendor}'; found {len(chosen)}."
        )
        return [], notes
    return chosen, notes


def build_blind_review_prompt(
    brief: str,
    diff_text: str,
    *,
    repo_root: Optional[Path] = None,
) -> str:
    """
    Build a blind review prompt from the sanitized diff and brief alone.

    Never embeds builder name, vendor, or execution transcript.
    """
    safe_brief = sanitize_egress((brief or "").strip(), root=repo_root)
    safe_diff = strip_diff_bloat(sanitize_egress(diff_text or "", root=repo_root))
    return (
        "You are performing a BLIND code review of an unattributed patch.\n"
        "Review ONLY the task brief and sanitized diff below for correctness, security, regressions, and edge cases.\n"
        "First line MUST be exact: 'VERDICT: APPROVED' or 'VERDICT: REJECTED'.\n"
        "Follow with specific findings citing path:line and severity [BLOCKER|MAJOR|MINOR|NIT].\n\n"
        f"TASK BRIEF:\n{safe_brief}\n\n"
        f"SANITIZED DIFF:\n```diff\n{safe_diff}\n```\n"
    )


def _execute_single_blind_reviewer(
    reviewer: Dict[str, Any],
    review_prompt: str,
    *,
    timeout: int,
    executor_fn: Optional[Callable[..., str]],
) -> str:
    with GLOBAL_MODEL_SESSION_LIMITER.acquire(timeout=timeout):
        if executor_fn is not None:
            return executor_fn(reviewer, review_prompt, role="reviewer", timeout=timeout)
        if is_circuit_open(*advisor_circuit_args(reviewer)):
            return "[Triad Circuit Open]: Reviewer entered cooldown while waiting for a session slot."
        started = time.time()
        result = _execute_single_advisor_raw(
            reviewer,
            review_prompt,
            mode="passthrough",
            timeout=timeout,
            role="reviewer",
        )
        _record_circuit_outcome(reviewer, result, call_start_time=started)
        return result


def _persist_blind_verdict(
    *,
    repo_root: Optional[Path],
    effective_lane: str,
    risk: Dict[str, Any],
    coverage: Dict[str, Any],
    resolved: Dict[str, Any],
    reviews: List[Dict[str, Any]],
) -> None:
    record_verdict({
        "repo": repo_root.name if repo_root else "",
        "lane": effective_lane,
        "verdict": resolved["verdict"],
        "approved": resolved["approved"],
        "high_risk": bool(risk.get("high_risk")),
        "risk_reasons": list(risk.get("reasons") or []),
        "coverage_complete": bool(coverage.get("complete", True)),
        "total_files": int(coverage.get("total_files") or 0),
        "omitted_count": len(coverage.get("omitted_files") or []),
        "truncated_count": len(coverage.get("truncated_files") or []),
        "warning": resolved.get("warning"),
        "reviewers": [r.get("reviewer") for r in reviews if r.get("reviewer")],
    })


def run_blind_review(
    builder_advisor: Dict[str, Any],
    brief: str,
    diff_text: str,
    *,
    lane: str = "coding",
    repo_root: Optional[Path] = None,
    timeout: int = 120,
    config_path: Optional[Union[str, Path]] = None,
    advisors: Optional[List[Dict[str, Any]]] = None,
    readiness_fn: Optional[Callable[[Dict[str, Any]], Tuple[bool, str]]] = None,
    executor_fn: Optional[Callable[..., str]] = None,
) -> Dict[str, Any]:
    """Run blind cross-vendor review against a builder's sanitized diff and brief."""
    raw_diff = diff_text or ""
    risk = classify_diff_risk(extract_diff_paths(raw_diff))
    effective_lane = "deep_risky" if risk["high_risk"] else lane
    sanitized_diff = strip_diff_bloat(sanitize_egress(raw_diff, root=repo_root))
    coverage = build_coverage_manifest(raw_diff, sanitized_diff)

    reviewers, notes = select_blind_reviewers(
        builder_advisor,
        lane=effective_lane,
        config_path=config_path,
        advisors=advisors,
        readiness_fn=readiness_fn,
    )
    if not reviewers:
        resolved = resolve_review_verdict(
            reviewers_approved=False, reviewer_error=True, risk=risk, coverage=coverage,
        )
        _persist_blind_verdict(
            repo_root=repo_root, effective_lane=effective_lane,
            risk=risk, coverage=coverage, resolved=resolved, reviews=[],
        )
        return {
            "approved": False,
            "status": "unavailable",
            "verdict": resolved["verdict"],
            "warning": resolved["warning"],
            "effective_lane": effective_lane,
            "risk": risk,
            "coverage": coverage,
            "advisor_failure": True,
            "failure_kind": "error",
            "reasons": notes,
            "reviews": [],
        }

    review_prompt = build_blind_review_prompt(brief, diff_text, repo_root=repo_root)
    reviews: List[Dict[str, Any]] = []
    for rev in reviewers:
        raw_resp = _execute_single_blind_reviewer(
            rev,
            review_prompt,
            timeout=timeout,
            executor_fn=executor_fn,
        )
        kind = classify_advisor_response(raw_resp)
        approved_item = kind == "ok" and is_approved_verdict(raw_resp)
        reviews.append({
            "reviewer": str(rev.get("name") or ""),
            "route_id": rev.get("route_id"),
            "vendor": get_advisor_vendor(rev),
            "kind": kind,
            "approved": approved_item,
            "response": raw_resp,
        })
        if kind in ADVISOR_ERROR_STATUSES:
            resolved = resolve_review_verdict(
                reviewers_approved=False, reviewer_error=True, risk=risk, coverage=coverage,
            )
            _persist_blind_verdict(
                repo_root=repo_root, effective_lane=effective_lane,
                risk=risk, coverage=coverage, resolved=resolved, reviews=reviews,
            )
            return {
                "approved": False,
                "status": "advisor_error",
                "verdict": resolved["verdict"],
                "warning": resolved["warning"],
                "effective_lane": effective_lane,
                "risk": risk,
                "coverage": coverage,
                "advisor_failure": True,
                "failure_kind": kind,
                "reasons": [f"Reviewer '{rev.get('name')}' failed ({kind}): {raw_resp[:240]}"],
                "reviews": reviews,
            }

    rejected = [r for r in reviews if not r["approved"]]
    resolved = resolve_review_verdict(
        reviewers_approved=not rejected, reviewer_error=False, risk=risk, coverage=coverage,
    )
    _persist_blind_verdict(
        repo_root=repo_root, effective_lane=effective_lane,
        risk=risk, coverage=coverage, resolved=resolved, reviews=reviews,
    )
    if rejected:
        reasons = [
            f"Reviewer '{r['reviewer']}' ({r['vendor']}) rejected: {r['response'][:240]}"
            for r in rejected
        ]
        failure_kind: Optional[str] = "review_rejected"
    elif resolved["verdict"] == VERDICT_INCONCLUSIVE:
        reasons = [str(resolved.get("warning") or "High-risk change has incomplete diff coverage.")]
        failure_kind = "review_inconclusive"
    else:
        reasons = []
        failure_kind = None

    return {
        "approved": resolved["approved"],
        "status": resolved["status"],
        "verdict": resolved["verdict"],
        "warning": resolved["warning"],
        "effective_lane": effective_lane,
        "risk": risk,
        "coverage": coverage,
        "advisor_failure": False,
        "failure_kind": failure_kind,
        "reasons": reasons,
        "reviews": reviews,
    }

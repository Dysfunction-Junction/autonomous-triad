"""Canonical lane router, specialist preservation, and dispatch preview (`triad/router.py`).

Implements Phase 2 routing:
- Canonical lanes: ``micro``, ``mechanical``, ``coding``, ``reasoning``, ``long_context``, ``deep_risky``
- Specialist preservation (Claude quota rule): avoids routing routine/mechanical/coding/long_context
  work to Claude by default when capable specialists are available.
- Lazy candidate filtering: disabled or unselected connectors are never probed.
- Capability-probe-gated model/effort selection with CLI-default fallback.
"""

# Tags: routing, advisor, intent, cost
# Links: triad/intent_engine.py, triad/advisor_manager.py, triad/capability_probe.py, triad/guard.py
# Queries: "how does canonical lane routing work", "how is Claude quota preserved", "how does triad dispatch select a route"

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

try:
    from triad.advisor_manager import (
        _advisor_lane_strength,
        _safe_priority,
        advisor_circuit_args,
        advisor_is_ready,
        dispatch_allowed,
        effective_advisor,
        get_advisors,
        is_interactive_advisor,
        is_test_advisor,
        test_advisors_allowed,
    )
    from triad.capability_probe import probe_advisor_capabilities, resolve_lane_model_and_effort
    from triad.circuit import is_circuit_open
    from triad.guard import check_advisor_zero_payg, get_advisor_roles, get_advisor_vendor
    from triad.intent_engine import classify_intent
except ImportError:
    from advisor_manager import (
        _advisor_lane_strength,
        _safe_priority,
        advisor_circuit_args,
        advisor_is_ready,
        dispatch_allowed,
        effective_advisor,
        get_advisors,
        is_interactive_advisor,
        is_test_advisor,
        test_advisors_allowed,
    )
    from capability_probe import probe_advisor_capabilities, resolve_lane_model_and_effort
    from circuit import is_circuit_open
    from guard import check_advisor_zero_payg, get_advisor_roles, get_advisor_vendor
    from intent_engine import classify_intent

CANONICAL_LANES: Tuple[str, ...] = (
    "micro",
    "mechanical",
    "coding",
    "reasoning",
    "long_context",
    "deep_risky",
)

LANE_ALIASES: Dict[str, str] = {
    "standard": "coding",
    "hard_reasoning": "reasoning",
    "hard reasoning": "reasoning",
    "large_context": "long_context",
    "large context": "long_context",
    "deep/risky": "deep_risky",
    "deep-risky": "deep_risky",
    "deep risky": "deep_risky",
}

CLAUDE_PRESERVED_LANES = frozenset({"micro", "mechanical", "coding", "long_context"})
DEFAULT_LONG_CONTEXT_TOKENS = 32000
WINDOWS_ARGV_CHAR_LIMIT = 30000

_DEEP_RISKY_RE = re.compile(
    r"\b(?:auth|authentication|authorization|oauth|jwt|crypto|cryptograph\w*|hmac|"
    r"password|secret|private\s+key|database\s+migration|schema\s+migration|db[\s-]+migration|"
    r"auth[\s-]+token|api[\s-]+token|access[\s-]+token|rls|row\s+level\s+security|"
    r"stripe|billing|payment|webhook|pci|data\s+loss|irreversible)\b",
    re.IGNORECASE,
)

_REASONING_LANE_RE = re.compile(
    r"\b(?:race\s+condition|deadlock|concurrency|state\s+machine|formal\s+proof|"
    r"invariant|livelock|memory\s+leak|claims\s+lock|distributed\s+lock|"
    r"consensus|ordering\s+bug)\b",
    re.IGNORECASE,
)

_LONG_CONTEXT_SCOPE_RE = re.compile(
    r"\b(?:across\s+all\s+\d+\s+packages|across\s+the\s+monorepo|entire\s+monorepo|"
    r"all\s+packages\s+in\s+monorepo|whole\s+codebase|multi-package\s+refactor|"
    r"across\s+all\s+packages)\b",
    re.IGNORECASE,
)

_MECHANICAL_RE = re.compile(
    r"\b(?:rename\s+(?:variable|function|class|method|symbol)|boilerplate|"
    r"simple\s+(?:unit\s+)?test|extract\s+constant|scaffold|stub\s+out|"
    r"add\s+(?:getters|setters))\b",
    re.IGNORECASE,
)


def normalize_lane(lane: Optional[str]) -> str:
    """Normalize a lane name or alias to a canonical lane."""
    raw = str(lane or "").strip().lower()
    if not raw:
        return "coding"
    mapped = LANE_ALIASES.get(raw, raw)
    return mapped if mapped in CANONICAL_LANES else "coding"


def estimate_input_tokens(
    prompt: str,
    context: Optional[str] = None,
    diff: Optional[str] = None,
    files: Optional[Iterable[Union[str, Path]]] = None,
    estimated_tokens: Optional[int] = None,
) -> Tuple[int, int]:
    """Return ``(estimated_chars, estimated_tokens)`` using ``chars / 3.5``."""
    total_chars = len(prompt or "") + len(context or "") + len(diff or "")
    for item in (files or ()):
        try:
            p = Path(item)
            if p.is_file():
                total_chars += p.stat().st_size
        except OSError:
            continue
    if estimated_tokens is not None and estimated_tokens > 0:
        est_tokens = int(estimated_tokens)
        est_chars = max(total_chars, int(est_tokens * 3.5))
        return est_chars, est_tokens
    return total_chars, int(total_chars / 3.5)


def _select_base_lane(
    combined: str,
    intent_res: Any,
    est_tokens: int,
    long_context_tokens: int,
) -> Tuple[str, bool, str]:
    if _DEEP_RISKY_RE.search(combined):
        return "deep_risky", True, "High-stakes security/migration/billing keywords matched deep_risky lane"
    if _REASONING_LANE_RE.search(combined) or intent_res.intent == "REASONING":
        return "reasoning", bool(intent_res.high_stakes), "Concurrency/state-machine/proof signals matched reasoning lane"
    if est_tokens >= long_context_tokens or _LONG_CONTEXT_SCOPE_RE.search(combined):
        return "long_context", bool(intent_res.high_stakes), "Multi-package scope or token budget matched long_context lane"
    if intent_res.intent == "MICRO" and not intent_res.high_stakes:
        return "micro", False, "Micro-task keywords matched micro lane"
    if _MECHANICAL_RE.search(combined) and not intent_res.high_stakes:
        return "mechanical", False, "Mechanical refactor/boilerplate keywords matched mechanical lane"
    return "coding", bool(intent_res.high_stakes), f"Standard coding/review task ({intent_res.intent})"


def classify_lane(
    prompt: str,
    context: Optional[str] = None,
    diff: Optional[str] = None,
    *,
    files: Optional[Iterable[Union[str, Path]]] = None,
    estimated_tokens: Optional[int] = None,
    strike: int = 0,
    explicit_lane: Optional[str] = None,
    long_context_tokens: int = DEFAULT_LONG_CONTEXT_TOKENS,
) -> Dict[str, Any]:
    """Classify a prompt into one of the 6 canonical lanes."""
    intent_res = classify_intent(prompt, context=context, diff=diff)
    est_chars, est_tokens = estimate_input_tokens(
        prompt, context=context, diff=diff, files=files, estimated_tokens=estimated_tokens
    )
    combined = f"{prompt or ''}\n{context or ''}\n{diff or ''}".strip()

    if explicit_lane and str(explicit_lane).strip():
        lane = normalize_lane(explicit_lane)
        high_stakes = bool(intent_res.high_stakes) or lane == "deep_risky"
        reason = f"Explicit lane override ({explicit_lane!r} -> {lane})"
    else:
        lane, high_stakes, reason = _select_base_lane(combined, intent_res, est_tokens, long_context_tokens)

    escalated_from: Optional[str] = None
    if strike == 1 and lane in ("micro", "mechanical", "coding"):
        escalated_from = lane
        lane = "reasoning"
        reason = f"Strike 1 escalated {escalated_from} -> reasoning"

    return {
        "lane": lane,
        "input_lane_alias": explicit_lane,
        "high_stakes": high_stakes,
        "intent": intent_res.intent,
        "estimated_chars": est_chars,
        "estimated_tokens": est_tokens,
        "strike": strike,
        "lane_reason": reason,
        "escalated_from_lane": escalated_from,
    }


def _is_windows() -> bool:
    return os.name == "nt"


def _evaluate_candidate(
    adv: Dict[str, Any],
    lane: str,
    role: str,
    est_chars: int,
) -> Tuple[Optional[Tuple[float, int, Dict[str, Any]]], Optional[str]]:
    if not adv.get("enabled", True):
        return None, "disabled"
    if not dispatch_allowed(adv):
        return None, "dispatch disabled"
    if is_test_advisor(adv) and not test_advisors_allowed():
        return None, "test advisor"
    if is_interactive_advisor(adv):
        return None, "interactive advisor"
    if role not in get_advisor_roles(adv):
        return None, f"missing role '{role}'"

    strength = _advisor_lane_strength(adv, lane)
    if strength <= 0:
        return None, f"zero strength for '{lane}'"

    eff = effective_advisor(adv, role=role)
    allowed, guard_err, _ = check_advisor_zero_payg(eff)
    if not allowed:
        return None, guard_err or "blocked by zero-PAYG guard"
    if is_circuit_open(*advisor_circuit_args(eff)):
        return None, "circuit open"
    if _is_windows() and est_chars > WINDOWS_ARGV_CHAR_LIMIT and eff.get("input_mode") == "arg":
        return None, f"argv input_mode exceeds {WINDOWS_ARGV_CHAR_LIMIT}-char Windows limit"

    ready, why = advisor_is_ready(eff)
    if not ready:
        return None, why or "not ready"
    return (-strength, _safe_priority(eff), eff), None


def _rank_route_candidates(
    scored: List[Tuple[float, int, Dict[str, Any]]],
    lane: str,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    scored.sort(key=lambda row: (row[0], row[1]))
    ordered = [row[2] for row in scored]
    policy_notes: List[str] = []
    if lane in CLAUDE_PRESERVED_LANES and len(ordered) > 1:
        non_claude = [a for a in ordered if str(a.get("name") or "").lower() != "claude"]
        claude_only = [a for a in ordered if str(a.get("name") or "").lower() == "claude"]
        if non_claude and claude_only:
            ordered = non_claude + claude_only
            policy_notes.append(
                f"Claude quota preserved: deferred 'claude' behind specialist(s) for '{lane}' lane."
            )
    return ordered, policy_notes


def _probe_and_resolve(
    candidate: Dict[str, Any],
    lane: str,
    strike: int,
    probe_mode: str,
    probe_cache_dir: Optional[Path],
    log_stream: Any,
) -> Dict[str, Any]:
    if probe_mode == "skip":
        probe_res: Dict[str, Any] = {"ok": False, "status": "skipped", "supported_flags": [], "confirmed_models": []}
    else:
        probe_res = probe_advisor_capabilities(
            candidate,
            cache_only=(probe_mode == "cache_only"),
            base_dir=probe_cache_dir,
        )
    return resolve_lane_model_and_effort(candidate, lane, probe_res, strike=strike, log_stream=log_stream)


def _selected_payload(candidate: Dict[str, Any], lane: str, resolved: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "name": candidate.get("name"),
        "display_name": candidate.get("display_name"),
        "vendor": get_advisor_vendor(candidate),
        "billing": candidate.get("billing"),
        "strength": _advisor_lane_strength(candidate, lane),
        "priority": _safe_priority(candidate),
        "model": resolved["model"],
        "effort": resolved["effort"],
        "used_default": resolved["used_default"],
        "fallback_reason": resolved["fallback_reason"],
        "probe_status": resolved["probe_status"],
        "input_mode": candidate.get("input_mode", "stdin"),
    }


def select_route(
    prompt: str,
    *,
    context: Optional[str] = None,
    diff: Optional[str] = None,
    files: Optional[Iterable[Union[str, Path]]] = None,
    estimated_tokens: Optional[int] = None,
    role: str = "advisor",
    strike: int = 0,
    explicit_lane: Optional[str] = None,
    probe_mode: str = "cache_only",
    config_path: Optional[Union[str, Path]] = None,
    probe_cache_dir: Optional[Path] = None,
    log_stream: Any = None,
) -> Dict[str, Any]:
    """Select the best specialist, model, and effort for a prompt without spawning it."""
    lane_info = classify_lane(
        prompt,
        context=context,
        diff=diff,
        files=files,
        estimated_tokens=estimated_tokens,
        strike=strike,
        explicit_lane=explicit_lane,
    )
    lane = lane_info["lane"]
    est_chars = lane_info["estimated_chars"]

    if strike >= 2:
        return {
            "lane": lane,
            "high_stakes": lane_info["high_stakes"],
            "requires_dual_review": lane == "deep_risky",
            "role": role,
            "strike": strike,
            "stopped_by_strikes": True,
            "estimated_chars": est_chars,
            "estimated_tokens": lane_info["estimated_tokens"],
            "dry_run": True,
            "selected": None,
            "fallback_chain": [],
            "skipped": [],
            "reasons": ["Strike 2 reached: stopping to preserve quota; human review required."],
            "warnings": [],
            "policy_notes": [],
        }

    scored: List[Tuple[float, int, Dict[str, Any]]] = []
    skipped: List[Dict[str, str]] = []
    for adv in get_advisors(config_path=config_path):
        entry, skip_reason = _evaluate_candidate(adv, lane, role, est_chars)
        if entry is not None:
            scored.append(entry)
        else:
            skipped.append({"advisor": str(adv.get("name") or "unknown"), "reason": skip_reason or "ineligible"})

    ranked, policy_notes = _rank_route_candidates(scored, lane)
    reasons = [lane_info["lane_reason"]]
    warnings: List[str] = []

    if not ranked:
        return {
            "lane": lane,
            "high_stakes": lane_info["high_stakes"],
            "requires_dual_review": lane == "deep_risky",
            "role": role,
            "strike": strike,
            "stopped_by_strikes": False,
            "estimated_chars": est_chars,
            "estimated_tokens": lane_info["estimated_tokens"],
            "dry_run": True,
            "selected": None,
            "fallback_chain": [],
            "skipped": skipped,
            "reasons": reasons + ["No eligible advisor matched role, guard, and readiness checks."],
            "warnings": warnings,
            "policy_notes": policy_notes,
        }

    chosen_idx = 0
    resolved = _probe_and_resolve(ranked[0], lane, strike, probe_mode, probe_cache_dir, log_stream)
    if strike == 1 and not resolved.get("effort_escalated") and len(ranked) > 1:
        chosen_idx = 1
        resolved = _probe_and_resolve(ranked[1], lane, strike, probe_mode, probe_cache_dir, log_stream)
        reasons.append(f"Strike 1 advanced to next specialist: {ranked[1].get('name')}")

    chosen = ranked[chosen_idx]
    if lane == "long_context" and chosen.get("input_mode") == "arg":
        warnings.append(
            f"Selected advisor '{chosen.get('name')}' uses input_mode='arg' (capped at {WINDOWS_ARGV_CHAR_LIMIT} chars on Windows)."
        )

    fallback_chain = [str(a.get("name")) for i, a in enumerate(ranked) if i != chosen_idx]
    return {
        "lane": lane,
        "high_stakes": lane_info["high_stakes"],
        "requires_dual_review": lane == "deep_risky",
        "role": role,
        "strike": strike,
        "stopped_by_strikes": False,
        "estimated_chars": est_chars,
        "estimated_tokens": lane_info["estimated_tokens"],
        "dry_run": True,
        "selected": _selected_payload(chosen, lane, resolved),
        "fallback_chain": fallback_chain,
        "skipped": skipped,
        "reasons": reasons,
        "warnings": warnings,
        "policy_notes": policy_notes,
    }


__all__ = [
    "CANONICAL_LANES",
    "LANE_ALIASES",
    "CLAUDE_PRESERVED_LANES",
    "DEFAULT_LONG_CONTEXT_TOKENS",
    "WINDOWS_ARGV_CHAR_LIMIT",
    "normalize_lane",
    "estimate_input_tokens",
    "classify_lane",
    "select_route",
]

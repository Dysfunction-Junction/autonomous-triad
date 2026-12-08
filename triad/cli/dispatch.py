"""Routing preview CLI command (`triad dispatch`)."""

# Tags: cli, routing, advisor, cost
# Links: triad/router.py, triad/capability_probe.py, triad/triad_engine.py
# Queries: "how do I preview a routed dispatch without spawning an advisor"

from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict

try:
    from triad.router import select_route
except ImportError:
    from router import select_route

_SECTION_RULE = "=" * 80


def _read_dispatch_prompt(args: Any) -> str:
    raw = getattr(args, "prompt", "") or ""
    prompt = " ".join(raw).strip() if isinstance(raw, list) else str(raw).strip()
    if not prompt and not sys.stdin.isatty():
        prompt = sys.stdin.read().strip()
    return prompt


def _read_dispatch_context(args: Any) -> str:
    context = getattr(args, "context", "") or ""
    ctx_file = getattr(args, "context_file", "") or ""
    if ctx_file and os.path.exists(ctx_file):
        with open(ctx_file, "r", encoding="utf-8", errors="replace") as fh:
            context = fh.read()
    return context


def _print_route_plan(plan: Dict[str, Any]) -> None:
    print(_SECTION_RULE)
    print("               AUTONOMOUS MULTI-AGENT TRIAD: DISPATCH ROUTE PREVIEW             ")
    print(_SECTION_RULE)
    print(
        f"Lane: {plan.get('lane')} | High-Stakes: {plan.get('high_stakes')} | "
        f"Dual-Review: {plan.get('requires_dual_review')} | Role: {plan.get('role')}"
    )
    print(
        f"Context: ~{plan.get('estimated_tokens', 0)} tokens ({plan.get('estimated_chars', 0)} chars) | "
        f"Strike: {plan.get('strike', 0)}"
    )

    sel = plan.get("selected")
    if sel:
        print(
            f"\nSelected: {sel.get('name')} ({sel.get('display_name')}) "
            f"[vendor={sel.get('vendor')}, billing={sel.get('billing')}, strength={sel.get('strength')}]"
        )
        print(
            f"  Model: {sel.get('model') or 'default'} | Effort: {sel.get('effort')} | "
            f"Probe: {sel.get('probe_status')}"
        )
        if sel.get("fallback_reason"):
            print(f"  Fallback: {sel['fallback_reason']}")
    else:
        print("\nSelected: NONE")

    if plan.get("fallback_chain"):
        print(f"Fallback chain: {', '.join(plan['fallback_chain'])}")
    for note in plan.get("policy_notes") or []:
        print(f"Policy: {note}")
    for reason in plan.get("reasons") or []:
        print(f"Reason: {reason}")
    for warn in plan.get("warnings") or []:
        print(f"Warning: {warn}")
    print(_SECTION_RULE)


def cmd_dispatch(args: Any) -> None:
    """Preview the selected canonical lane, specialist, model, and effort."""
    prompt = _read_dispatch_prompt(args)
    if not prompt:
        print("Usage: triad dispatch [--dry-run] [--json] <prompt>", file=sys.stderr)
        sys.exit(2)

    context = _read_dispatch_context(args)
    probe_mode = "live" if getattr(args, "probe", False) else "cache_only"
    plan = select_route(
        prompt,
        context=context or None,
        files=getattr(args, "files", None),
        estimated_tokens=getattr(args, "tokens", None),
        role=getattr(args, "role", "advisor") or "advisor",
        strike=int(getattr(args, "strike", 0) or 0),
        explicit_lane=getattr(args, "lane", None),
        probe_mode=probe_mode,
        config_path=getattr(args, "config", None),
    )

    if getattr(args, "json", False):
        print(json.dumps(plan, indent=2))
    else:
        _print_route_plan(plan)

    if getattr(args, "execute", False) and not getattr(args, "dry_run", False):
        print("[Triad Dispatch] Worktree builder execution lands in Phase 3; preview only.", file=sys.stderr)
        sys.exit(2)

    if plan.get("stopped_by_strikes") or plan.get("selected") is None:
        sys.exit(1)


__all__ = ["cmd_dispatch"]

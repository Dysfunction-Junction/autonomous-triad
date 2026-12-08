"""Routing preview CLI command (`triad dispatch`)."""

# Tags: cli, routing, advisor, cost
# Links: triad/router.py, triad/capability_probe.py, triad/triad_engine.py
# Queries: "how do I preview a routed dispatch without spawning an advisor"

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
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


def _print_dispatch_execution(result: Dict[str, Any]) -> None:
    print(_SECTION_RULE)
    print(f"Triad Builder Dispatch: {str(result.get('status') or 'unknown').upper()}")
    print(f"Builder: {result.get('builder') or 'NONE'} (vendor={result.get('vendor') or 'none'})")
    print(f"Lane: {result.get('lane') or ''} | Containment: {result.get('containment') or 'none'} | Strikes: {result.get('strikes', 0)}")
    print(f"Applied to workspace: {'yes' if result.get('applied') else 'no'}")
    if result.get("decision_block_id"):
        print(f"Decision block: {result['decision_block_id']}")
    if result.get("summary"):
        print(f"Summary:\n{result['summary']}")
    print(_SECTION_RULE)


def _execute_builder_cli(args: Any, prompt: str, context: str, probe_mode: str) -> None:
    try:
        from triad.dispatcher import DispatchOptions, run_builder_dispatch
    except ImportError:
        from dispatcher import DispatchOptions, run_builder_dispatch  # type: ignore

    raw_log = getattr(args, "log_path", None)
    opts = DispatchOptions(
        max_gate_retries=int(getattr(args, "max_gate_retries", 1) or 0),
        probe_mode=probe_mode,
        log_path=Path(raw_log) if raw_log else None,
    )
    result = run_builder_dispatch(
        prompt,
        ref=getattr(args, "ref", "HEAD") or "HEAD",
        lane=getattr(args, "lane", None),
        context=context or None,
        files=getattr(args, "files", None),
        estimated_tokens=getattr(args, "tokens", None),
        containment=getattr(args, "containment", "auto") or "auto",
        apply_verified=bool(getattr(args, "apply_verified", False)),
        config_path=getattr(args, "config", None),
        options=opts,
    )
    if getattr(args, "json", False):
        print(json.dumps(result, indent=2))
    else:
        _print_dispatch_execution(result)
    if not result.get("ok"):
        sys.exit(1)


def cmd_dispatch(args: Any) -> None:
    """Preview the selected route or execute bounded worktree builder dispatch."""
    prompt = _read_dispatch_prompt(args)
    if not prompt:
        print("Usage: triad dispatch [--dry-run] [--execute] [--json] <prompt>", file=sys.stderr)
        sys.exit(2)

    context = _read_dispatch_context(args)
    probe_mode = "live" if getattr(args, "probe", False) else "cache_only"
    if getattr(args, "execute", False) and not getattr(args, "dry_run", False):
        _execute_builder_cli(args, prompt, context, probe_mode)
        return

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

    if plan.get("stopped_by_strikes") or plan.get("selected") is None:
        sys.exit(1)


__all__ = ["cmd_dispatch"]

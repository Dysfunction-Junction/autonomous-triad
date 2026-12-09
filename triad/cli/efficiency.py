"""Efficiency summary CLI command (`triad efficiency`)."""

# Tags: cli, ledger, cost
# Links: triad/efficiency.py, triad/triad_engine.py
# Queries: "how do I inspect calls, success rate, strikes, cache hits, and tokens by advisor and lane"

from __future__ import annotations

import json
from typing import Any, Dict

try:
    from triad.efficiency import compute_efficiency_report
except ImportError:
    from efficiency import compute_efficiency_report  # type: ignore

_RULE = "=" * 80


def _format_token_summary(tokens: Dict[str, Any]) -> str:
    rep = tokens["reported"]
    est = tokens["estimated"]
    nm = tokens["not_metered"]
    unav = tokens.get("unavailable") or {"calls": 0}
    return (
        f"total={tokens['total']} "
        f"(reported={rep['input']}+{rep['output']}/cached={rep['cached']}, "
        f"estimated={est['input']}+{est['output']}, "
        f"not_metered={nm['calls']} calls, "
        f"unavailable={unav['calls']} calls)"
    )


def _print_efficiency_report(report: Dict[str, Any]) -> None:
    tot = report["totals"]
    strikes = report["strikes"]
    print(_RULE)
    print("                          TRIAD EFFICIENCY REPORT                               ")
    print(_RULE)
    print(
        f"Calls: {tot['calls']} | OK: {tot['ok']} | Failures: {tot['failures']} | "
        f"Success rate: {tot['success_rate'] * 100:.1f}% | Cache hits: {tot['cache_hits']} "
        f"({tot['cache_hit_rate'] * 100:.1f}%)"
    )
    print(f"Task strikes: {strikes['total']} (stopped tasks: {strikes['stopped_tasks']})")
    print(f"Tokens: {_format_token_summary(tot['tokens'])}")
    if tot.get("estimated_cost_usd") is not None:
        print(f"Estimated cost (reported tokens w/ known rates): ${tot['estimated_cost_usd']:.6f}")

    if report["by_advisor"]:
        print("\nBy Advisor:")
        for name, row in report["by_advisor"].items():
            cost_note = f" | cost=${row['estimated_cost_usd']:.6f}" if row.get("estimated_cost_usd") is not None else ""
            print(
                f"  - {name:<14} calls={row['calls']} ok={row['ok']} "
                f"rate={row['success_rate'] * 100:.1f}% strikes={row['strikes']} "
                f"tokens={row['tokens']['total']}{cost_note}"
            )

    if report["by_lane"]:
        print("\nBy Lane:")
        for lane, row in report["by_lane"].items():
            print(
                f"  - {lane:<14} calls={row['calls']} ok={row['ok']} "
                f"rate={row['success_rate'] * 100:.1f}% strikes={row['strikes']} "
                f"tokens={row['tokens']['total']}"
            )
    print(_RULE)


def cmd_efficiency(args: Any) -> None:
    """Summarize advisor call telemetry, strikes, cache hits, and labeled tokens."""
    report = compute_efficiency_report(
        log_path=getattr(args, "log_path", None),
        strikes_path=getattr(args, "strikes_path", None),
        since_days=getattr(args, "days", None),
        repo=getattr(args, "repo", None),
    )
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2))
        return
    _print_efficiency_report(report)


__all__ = ["cmd_efficiency"]

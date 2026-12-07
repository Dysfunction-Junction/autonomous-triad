"""Triad-owned advisor profiles CLI command (`triad profiles`)."""

# Tags: cli, sync, cost, ops-runbook
# Links: triad/profiles.py, triad/triad_engine.py
# Queries: "how do I preview, check, or apply Triad-owned advisor profiles"

from __future__ import annotations

import json
import sys
from typing import Any, Dict

try:
    from triad.profiles import sync_profiles
except ImportError:
    from profiles import sync_profiles

_SECTION_RULE = "=" * 80


def _print_profiles_report(report: Dict[str, Any]) -> None:
    print(_SECTION_RULE)
    print("               AUTONOMOUS MULTI-AGENT TRIAD: TRIAD-OWNED PROFILES                ")
    print(_SECTION_RULE)
    mode_str = "[DRY-RUN PREVIEW]" if report.get("dry_run") else "[ACTIVE SYNCHRONIZATION]"
    print(f"Status: {mode_str} | Root: {report.get('root', '')}\n")

    for adv, info in sorted((report.get("advisors") or {}).items()):
        print(f"  - {adv:<12} {str(info.get('status', '')).upper():<16} ({info.get('dir', '')})")

    drifted = report.get("drifted_items") or []
    if drifted:
        print("\nDrifted items:")
        for item in drifted:
            print(f"  * [{item.get('advisor')}] {item.get('reason')}: {item.get('path')}")

    if report.get("backup_path"):
        print(f"\nBackup created: {report['backup_path']}")
    print(f"\n{report.get('detail', '')}")
    print(_SECTION_RULE)


def cmd_profiles(args: Any) -> None:
    """Preview, check, or apply Triad-owned profiles under ``$TRIAD_STATE_DIR/profiles/``."""
    apply_flag = bool(getattr(args, "apply", False))
    check_mode = bool(getattr(args, "check", False))
    dry_run = bool(getattr(args, "dry_run", False)) or check_mode or not apply_flag
    advisors = getattr(args, "advisor", None)

    report = sync_profiles(dry_run=dry_run, advisors=advisors)
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2))
    else:
        _print_profiles_report(report)

    if report.get("has_error"):
        sys.exit(1)
    if check_mode and report.get("has_drift"):
        sys.exit(2)


__all__ = ["cmd_profiles"]

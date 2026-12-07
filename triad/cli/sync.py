"""Ecosystem synchronization CLI command (`triad sync`)."""

# Tags: cli, sync, ops-runbook
# Links: triad/sync_manager.py
# Queries: "what does triad sync install", "how do I keep the live install from drifting"

import json
import sys

_SECTION_RULE = "=" * 80
_SECTION_RULE_NL = f"{_SECTION_RULE}\n"


def _print_sync_report(report: dict, dry_run: bool) -> None:
    print(_SECTION_RULE)
    print("               AUTONOMOUS MULTI-AGENT TRIAD: ECOSYSTEM SYNCHRONIZATION           ")
    print(_SECTION_RULE)
    mode_str = "[DRY-RUN PREVIEW]" if dry_run else "[ACTIVE SYNCHRONIZATION]"
    print(f"Status: {mode_str}\n")

    e = report["engine"]
    if e.get("status") != "skipped":
        print(f"[1] Runtime Engine: {e['status'].upper()}")
        print(f"    - Target:  {e.get('target', '')}")
        print(f"    - Source:  {e.get('source', '')}")
        print(f"    - Details: {e.get('detail', '')}\n")

    l = report["launchers"]
    if l.get("status") != "skipped":
        path_badge = "OK (on PATH)" if l.get("path_ok") else "WARNING: not on PATH"
        print(f"[2] CLI Launchers: {l['status'].upper()} | {path_badge}")
        print(f"    - Target:  {l.get('target', '')}")
        print(f"    - Details: {l.get('detail', '')}\n")

    s = report["skills"]
    if s.get("status") != "skipped":
        print(f"[3] Claude Advisor Skill Bridge: {s['status'].upper()}")
        print(f"    - Target:  {s.get('target', '')}")
        print(f"    - Details: {s.get('detail', '')}\n")

    if report.get("hooks"):
        print("[4] Active Repository Pre-Commit Hooks:")
        for h in report["hooks"]:
            status_tag = f"[{h['hook_status'].upper()}]"
            action_note = f" -> {h['action_taken']}" if h.get("action_taken") != "none" else ""
            print(f"    - {h['repo']:<22} {status_tag:<16} {h['detail']}{action_note}")
        print()

    p = report.get("profiles") or {}
    if p and p.get("status") != "skipped":
        print(f"[5] Triad-Owned Profiles: {p['status'].upper()}")
        print(f"    - Root:    {p.get('root', '')}")
        print(f"    - Details: {p.get('detail', '')}\n")

    print(_SECTION_RULE)


def _print_sync_outcome(report: dict, dry_run: bool, check_mode: bool) -> None:
    statuses = [report[k]["status"] for k in ("engine", "launchers", "skills", "profiles") if report.get(k)]
    hook_actions = [h.get("action_taken") for h in report.get("hooks", [])]
    has_drift = (
        any(st in ("drift_detected", "warning", "degraded") for st in statuses)
        or any(a in ("would_install", "installed") for a in hook_actions)
        or any(h.get("hook_status") != "installed" for h in report.get("hooks", []))
    )
    has_warning = any(st in ("warning", "degraded") for st in statuses)

    if report.get("has_error"):
        print("[ERROR] TRIAD SYNC FAILED: Errors encountered during synchronization.")
        print(_SECTION_RULE_NL)
        sys.exit(1)
    if has_drift and dry_run:
        print("TRIAD SYNC: DRIFT DETECTED (Run with --apply to synchronize ecosystem)")
        print(_SECTION_RULE_NL)
        if check_mode:
            sys.exit(2)
        return
    if has_warning:
        print("TRIAD SYNC WARNING: Synchronization completed with warnings (e.g. junction failed, copied fallback).")
        print(_SECTION_RULE_NL)
        return
    print("TRIAD SYNC COMPLETE: Zero drift maintained across development and runtime.")
    print(_SECTION_RULE_NL)


def cmd_sync(args):
    """
    Synchronize Triad runtime engine, CLI launchers, skills, and multi-repo pre-commit hooks.
    Ensures zero drift between repository development and the live user execution environment.
    """
    try:
        from triad.sync_manager import run_full_sync
    except ImportError:
        from sync_manager import run_full_sync

    apply_flag = getattr(args, "apply", False)
    dry_run = getattr(args, "dry_run", False) or not apply_flag
    is_json = getattr(args, "json", False)

    flags = {
        "all": getattr(args, "all", False),
        "engine": getattr(args, "engine", False),
        "launchers": getattr(args, "launchers", False),
        "skills": getattr(args, "skills", False),
        "hooks": getattr(args, "hooks", False),
        "profiles": getattr(args, "profiles", False),
    }
    comp = getattr(args, "component", None)
    if comp in flags:
        flags[comp] = True

    if not any(flags.values()):
        flags["engine"] = True
        flags["launchers"] = True
        flags["skills"] = True

    report = run_full_sync(
        dry_run=dry_run,
        sync_all=flags["all"],
        include_engine=flags["engine"],
        include_launchers=flags["launchers"],
        include_skills=flags["skills"],
        include_hooks=flags["hooks"],
        include_profiles=flags["profiles"],
    )

    if is_json:
        print(json.dumps(report, indent=2))
        if report.get("has_error"):
            sys.exit(1)
        return

    _print_sync_report(report, dry_run)
    _print_sync_outcome(report, dry_run, getattr(args, "check", False))

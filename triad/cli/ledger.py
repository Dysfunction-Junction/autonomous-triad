"""Ledger export CLI command (`triad ledger export`)."""

# Tags: cli, ledger, cost
# Links: triad/efficiency.py, triad/triad_engine.py
# Queries: "how do I export state-dir JSONL call telemetry to LEDGER.md format"

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

try:
    from triad.efficiency import export_ledger_markdown, load_advisor_calls
except ImportError:
    from efficiency import export_ledger_markdown, load_advisor_calls  # type: ignore


def cmd_ledger(args: Any) -> None:
    """Export state-dir telemetry entries into Markdown for sibling repo LEDGER.md files."""
    action = str(getattr(args, "ledger_action", "export") or "export").strip().lower()
    if action != "export":
        print(f"Unsupported ledger action: {action!r}", file=sys.stderr)
        sys.exit(2)

    entries = load_advisor_calls(
        log_path=getattr(args, "log_path", None),
        since_days=getattr(args, "days", None),
        repo=getattr(args, "repo", None),
    )
    limit = max(0, int(getattr(args, "limit", 50) or 0))
    if limit > 0:
        entries = entries[-limit:]

    if getattr(args, "json", False):
        print(json.dumps({"count": len(entries), "entries": entries}, indent=2))
        return

    markdown = export_ledger_markdown(entries, limit=limit)
    out_raw = str(getattr(args, "output", "") or "").strip()
    if out_raw:
        out_path = Path(out_raw)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if getattr(args, "append", False) else "w"
        with open(out_path, mode, encoding="utf-8") as fh:
            if mode == "a" and out_path.exists() and out_path.stat().st_size > 0:
                fh.write("\n")
            fh.write(markdown)
        print(f"[triad ledger] exported {len(entries)} entries to {out_path}")
        return

    print(markdown, end="")


__all__ = ["cmd_ledger"]

"""Efficiency analytics and Markdown ledger exporter (`triad/efficiency.py`)."""

# Tags: ledger, cost, advisor, routing
# Links: triad/advisor_manager.py, triad/strikes.py, triad/cli/efficiency.py, triad/cli/ledger.py
# Queries: "how does triad compute efficiency and token source breakdowns", "how does triad export ledger entries"

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

try:
    from triad.advisor_manager import _UNAVAILABLE_STATUSES
    from triad.paths import state_dir
    from triad.strikes import load_strikes, strikes_file_path
except ImportError:
    from advisor_manager import _UNAVAILABLE_STATUSES  # type: ignore
    from paths import state_dir  # type: ignore
    from strikes import load_strikes, strikes_file_path  # type: ignore

_TOKEN_SOURCES = ("reported", "estimated", "not_metered", "unavailable")
_TS_FORMATS = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ")


def default_calls_log_path() -> Path:
    """Return the active ``logs/advisor_calls.jsonl`` path under ``TRIAD_STATE_DIR``."""
    return state_dir() / "logs" / "advisor_calls.jsonl"


def _parse_entry_timestamp(raw: Any) -> Optional[datetime]:
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt in _TS_FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _matches_filters(
    row: Dict[str, Any],
    *,
    cutoff: Optional[datetime],
    repo_norm: str,
) -> bool:
    if repo_norm and str(row.get("repo") or "").strip().lower() != repo_norm:
        return False
    if cutoff is not None:
        ts = _parse_entry_timestamp(row.get("timestamp"))
        if ts is None or ts < cutoff:
            return False
    return True


def load_advisor_calls(
    log_path: Optional[Union[str, Path]] = None,
    *,
    since_days: Optional[int] = None,
    repo: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Load recorded advisor call entries from JSONL with optional date and repo filters."""
    target = Path(log_path) if log_path is not None else default_calls_log_path()
    if not target.is_file():
        return []

    cutoff: Optional[datetime] = None
    if since_days is not None and since_days >= 0:
        cutoff = datetime.now(timezone.utc) - timedelta(days=int(since_days))
    repo_norm = str(repo or "").strip().lower()

    entries: List[Dict[str, Any]] = []
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict) and _matches_filters(item, cutoff=cutoff, repo_norm=repo_norm):
                    entries.append(item)
    except OSError:
        return []
    return entries


def _empty_token_map() -> Dict[str, Any]:
    out: Dict[str, Any] = {src: {"input": 0, "output": 0, "cached": 0, "calls": 0} for src in _TOKEN_SOURCES}
    out["total"] = 0
    return out


def _new_bucket() -> Dict[str, Any]:
    return {
        "calls": 0,
        "ok": 0,
        "failures": 0,
        "cache_hits": 0,
        "elapsed_sum": 0.0,
        "tokens": _empty_token_map(),
        "_cost_sum": 0.0,
        "_has_known_cost": False,
    }


def _entry_token_source(entry: Dict[str, Any]) -> str:
    src = str(entry.get("token_source") or "").strip().lower()
    if src in _TOKEN_SOURCES:
        return src
    if any(isinstance(entry.get(k), int) and not isinstance(entry.get(k), bool) for k in ("input_tokens", "output_tokens")):
        return "reported"
    if str(entry.get("billing") or "").strip().lower() == "local":
        return "not_metered"
    if str(entry.get("status") or "").strip().lower() in _UNAVAILABLE_STATUSES:
        return "unavailable"
    return "estimated"


def _compute_entry_cost(
    entry: Dict[str, Any],
    source: str,
    rate_table: Optional[Dict[str, Dict[str, float]]],
) -> Optional[float]:
    if source != "reported" or not rate_table:
        return None
    model = str(entry.get("model") or "").strip()
    advisor = str(entry.get("advisor") or "").strip()
    rates = rate_table.get(model) or rate_table.get(advisor)
    if not isinstance(rates, dict):
        return None
    in_tok = int(entry.get("input_tokens") or 0)
    out_tok = int(entry.get("output_tokens") or 0)
    cached_tok = int(entry.get("cached_tokens") or 0)
    cost = (
        in_tok * float(rates.get("input_per_1m") or 0.0)
        + out_tok * float(rates.get("output_per_1m") or 0.0)
        + cached_tok * float(rates.get("cached_per_1m") or 0.0)
    ) / 1_000_000.0
    return cost


def _accumulate_bucket(
    bucket: Dict[str, Any],
    entry: Dict[str, Any],
    rate_table: Optional[Dict[str, Dict[str, float]]],
) -> None:
    bucket["calls"] += 1
    status = str(entry.get("status") or "").strip().lower()
    if status == "ok":
        bucket["ok"] += 1
    else:
        bucket["failures"] += 1
    if entry.get("cache_hit"):
        bucket["cache_hits"] += 1
    try:
        bucket["elapsed_sum"] += float(entry.get("elapsed_seconds") or 0.0)
    except (TypeError, ValueError):
        pass

    src = _entry_token_source(entry)
    in_tok = int(entry.get("input_tokens") or 0)
    out_tok = int(entry.get("output_tokens") or 0)
    cached_tok = int(entry.get("cached_tokens") or 0)

    src_row = bucket["tokens"][src]
    src_row["input"] += in_tok
    src_row["output"] += out_tok
    src_row["cached"] += cached_tok
    src_row["calls"] += 1
    bucket["tokens"]["total"] += in_tok + out_tok

    cost = _compute_entry_cost(entry, src, rate_table)
    if cost is not None:
        bucket["_cost_sum"] += cost
        bucket["_has_known_cost"] = True


def _finalize_bucket(bucket: Dict[str, Any], strikes: int = 0) -> Dict[str, Any]:
    calls = bucket["calls"]
    return {
        "calls": calls,
        "ok": bucket["ok"],
        "failures": bucket["failures"],
        "success_rate": round(bucket["ok"] / calls, 4) if calls else 0.0,
        "cache_hits": bucket["cache_hits"],
        "cache_hit_rate": round(bucket["cache_hits"] / calls, 4) if calls else 0.0,
        "avg_elapsed_seconds": round(bucket["elapsed_sum"] / calls, 3) if calls else 0.0,
        "strikes": strikes,
        "tokens": bucket["tokens"],
        "estimated_cost_usd": round(bucket["_cost_sum"], 6) if bucket["_has_known_cost"] else None,
    }


def _accumulate_strike_entry(
    entry: Dict[str, Any],
    by_advisor: Dict[str, int],
    by_lane: Dict[str, int],
) -> Tuple[int, int]:
    count = int(entry.get("strikes") or 0)
    stopped = 1 if entry.get("status") == "stopped" else 0
    lane_key = str(entry.get("lane") or "unspecified")
    by_lane[lane_key] = by_lane.get(lane_key, 0) + count
    for hist in entry.get("history") or []:
        if isinstance(hist, dict) and hist.get("advisor"):
            adv_key = str(hist["advisor"])
            by_advisor[adv_key] = by_advisor.get(adv_key, 0) + 1
    return count, stopped


def _summarize_strikes(
    strikes_path: Optional[Union[str, Path]],
    repo_norm: str,
) -> Tuple[int, int, Dict[str, int], Dict[str, int]]:
    target = Path(strikes_path) if strikes_path is not None else strikes_file_path()
    store = load_strikes(target)
    total_strikes = 0
    stopped = 0
    by_advisor: Dict[str, int] = {}
    by_lane: Dict[str, int] = {}
    for entry in (store.get("tasks") or {}).values():
        if not isinstance(entry, dict):
            continue
        if repo_norm and str(entry.get("repo") or "").strip().lower() != repo_norm:
            continue
        count, stopped_delta = _accumulate_strike_entry(entry, by_advisor, by_lane)
        total_strikes += count
        stopped += stopped_delta
    return total_strikes, stopped, by_advisor, by_lane


def compute_efficiency_report(
    *,
    log_path: Optional[Union[str, Path]] = None,
    strikes_path: Optional[Union[str, Path]] = None,
    since_days: Optional[int] = None,
    repo: Optional[str] = None,
    rate_table: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, Any]:
    """Summarize calls, success rates, strikes, cache hits, and labeled tokens by advisor and lane."""
    entries = load_advisor_calls(log_path=log_path, since_days=since_days, repo=repo)
    repo_norm = str(repo or "").strip().lower()
    total_strikes, stopped_tasks, adv_strikes, lane_strikes = _summarize_strikes(strikes_path, repo_norm)

    totals = _new_bucket()
    advisor_buckets: Dict[str, Dict[str, Any]] = {}
    lane_buckets: Dict[str, Dict[str, Any]] = {}

    for entry in entries:
        _accumulate_bucket(totals, entry, rate_table)
        adv_name = str(entry.get("advisor") or "unknown")
        adv_bucket = advisor_buckets.setdefault(adv_name, _new_bucket())
        _accumulate_bucket(adv_bucket, entry, rate_table)

        lane_name = str(entry.get("lane") or entry.get("mode") or "general")
        lane_bucket = lane_buckets.setdefault(lane_name, _new_bucket())
        _accumulate_bucket(lane_bucket, entry, rate_table)

    return {
        "filters": {"since_days": since_days, "repo": repo or None},
        "totals": _finalize_bucket(totals, strikes=total_strikes),
        "strikes": {
            "total": total_strikes,
            "stopped_tasks": stopped_tasks,
            "by_advisor": adv_strikes,
            "by_lane": lane_strikes,
        },
        "by_advisor": {
            name: _finalize_bucket(bucket, strikes=adv_strikes.get(name, 0))
            for name, bucket in sorted(advisor_buckets.items())
        },
        "by_lane": {
            name: _finalize_bucket(bucket, strikes=lane_strikes.get(name, 0))
            for name, bucket in sorted(lane_buckets.items())
        },
    }


def _md_cell(val: Any) -> str:
    return str(val if val is not None else "-").replace("|", "\\|").replace("\n", " ").strip() or "-"


def export_ledger_markdown(
    entries: Iterable[Dict[str, Any]],
    *,
    limit: int = 50,
    title: str = "Triad Execution Ledger",
) -> str:
    """Format state-dir call entries into a Markdown ledger table for sibling repos."""
    rows = list(entries)
    if limit > 0:
        rows = rows[-int(limit):]

    lines = [
        f"## {title}",
        "",
        "| Timestamp | Advisor | Lane | Role | Model | Status | Input / Output / Cached (Source) | Latency |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | ---: |",
    ]
    if not rows:
        lines.append("| - | - | - | - | - | empty | 0 / 0 / 0 (-) | 0.00s |")
        return "\n".join(lines) + "\n"

    for entry in rows:
        src = _entry_token_source(entry)
        tok_str = (
            f"{int(entry.get('input_tokens') or 0)} / "
            f"{int(entry.get('output_tokens') or 0)} / "
            f"{int(entry.get('cached_tokens') or 0)} ({src})"
        )
        lines.append(
            f"| {_md_cell(entry.get('timestamp'))} "
            f"| {_md_cell(entry.get('advisor'))} "
            f"| {_md_cell(entry.get('lane') or entry.get('mode'))} "
            f"| {_md_cell(entry.get('role') or 'advisor')} "
            f"| {_md_cell(entry.get('model') or 'default')} "
            f"| {_md_cell(entry.get('status'))} "
            f"| {tok_str} "
            f"| {float(entry.get('elapsed_seconds') or 0.0):.2f}s |"
        )
    return "\n".join(lines) + "\n"


__all__ = [
    "default_calls_log_path",
    "load_advisor_calls",
    "compute_efficiency_report",
    "export_ledger_markdown",
]

"""Task-level two-strike ledger and escalation helpers (`triad/strikes.py`)."""

# Tags: routing, failover, ledger
# Links: triad/dispatcher.py, triad/decision_log.py, triad/paths.py
# Queries: "how are builder task strikes tracked", "when does strike 2 write to decision log"

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

try:
    from triad.paths import state_dir
except ImportError:
    from paths import state_dir  # type: ignore

MAX_TASK_STRIKES = 2
MAX_FAILURE_SUMMARY_LINES = 120

STRIKE_FAILURE_KINDS = frozenset({
    "patch_apply_failed",
    "gate_failed",
    "review_rejected",
    "empty_diff",
    "containment_failed",
})

ADVISOR_FAILURE_KINDS = frozenset({
    "limit",
    "timeout",
    "empty",
    "error",
})


def strikes_file_path(state_dir_override: Optional[Path] = None) -> Path:
    """Return the path to the state-dir ``strikes.json`` file."""
    base = Path(state_dir_override) if state_dir_override is not None else state_dir()
    return base / "strikes.json"


def _repo_key(repo_root: Union[str, Path]) -> str:
    try:
        return Path(repo_root).resolve().as_posix().lower()
    except OSError:
        return str(repo_root).replace("\\", "/").lower()


def task_fingerprint(repo_root: Union[str, Path], prompt: str, lane: Optional[str] = None) -> str:
    """Compute a deterministic fingerprint keyed by repository and task prompt."""
    norm_prompt = " ".join(str(prompt or "").split())
    norm_lane = str(lane or "").strip().lower()
    payload = f"{_repo_key(repo_root)}\n{norm_lane}\n{norm_prompt}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def _sanitize_text(text: str) -> str:
    try:
        from triad.egress import sanitize_egress
    except ImportError:
        from egress import sanitize_egress  # type: ignore
    return sanitize_egress(text or "")


def truncate_failure_summary(summary: str, max_lines: int = MAX_FAILURE_SUMMARY_LINES) -> str:
    """Sanitize and cap failure summaries to at most ``max_lines`` lines."""
    limit = max(1, int(max_lines))
    cleaned = _sanitize_text(summary or "").strip()
    if not cleaned:
        return "(no failure summary recorded)"
    lines = cleaned.splitlines()
    if len(lines) <= limit:
        return "\n".join(lines)
    if limit == 1:
        return lines[0][:240]
    omitted = len(lines) - (limit - 1)
    notice = f"... [truncated {omitted} lines; capped at {limit} lines]"
    return "\n".join(lines[: limit - 1] + [notice])


def _empty_store() -> Dict[str, Any]:
    return {"schema_version": 1, "tasks": {}}


def load_strikes(path: Optional[Path] = None) -> Dict[str, Any]:
    """Load persisted task strike records from disk (fail-open to empty store)."""
    target = Path(path) if path is not None else strikes_file_path()
    if not target.exists():
        return _empty_store()
    try:
        data = json.loads(target.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return _empty_store()
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), dict):
        return _empty_store()
    return {"schema_version": int(data.get("schema_version") or 1), "tasks": dict(data["tasks"])}


def save_strikes(data: Dict[str, Any], path: Optional[Path] = None) -> Path:
    """Atomically persist task strike records under the Triad state dir."""
    target = Path(path) if path is not None else strikes_file_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2, ensure_ascii=False)
    fd, tmp_name = tempfile.mkstemp(prefix=".strikes_", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass
        raise
    return target


def get_task_strike(
    repo_root: Union[str, Path],
    prompt: str,
    *,
    lane: Optional[str] = None,
    state_dir_override: Optional[Path] = None,
) -> Dict[str, Any]:
    """Return the persisted strike entry for ``(repo_root, prompt)`` or a fresh baseline."""
    fp = task_fingerprint(repo_root, prompt, lane=lane)
    store = load_strikes(strikes_file_path(state_dir_override))
    entry = store["tasks"].get(fp)
    if isinstance(entry, dict):
        return dict(entry)
    return {
        "fingerprint": fp,
        "repo": Path(repo_root).name,
        "repo_key": _repo_key(repo_root),
        "lane": str(lane or ""),
        "prompt_preview": " ".join(str(prompt or "").split())[:160],
        "strikes": 0,
        "status": "clear",
        "last_summary": "",
        "history": [],
        "decision_block_id": None,
    }


def list_task_strikes(*, state_dir_override: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Return all recorded task strike entries ordered most-recent first."""
    store = load_strikes(strikes_file_path(state_dir_override))
    rows = [dict(v) for v in store["tasks"].values() if isinstance(v, dict)]
    rows.sort(key=lambda r: float(r.get("updated_at") or 0.0), reverse=True)
    return rows


def _write_strike_stop_block(
    *,
    repo_root: Union[str, Path],
    fp: str,
    strikes: int,
    kind: str,
    summary_trimmed: str,
    advisor: Optional[str],
    log_path: Optional[Path],
) -> Optional[str]:
    try:
        from triad.decision_log import add_block
    except ImportError:
        from decision_log import add_block  # type: ignore

    first_line = summary_trimmed.splitlines()[0][:180] if summary_trimmed else kind
    block = add_block(
        intent=f"triad dispatch stopped after {strikes} task strikes ({fp})",
        reasoning=(
            f"NEEDS HUMAN intervention: stopped after strike {strikes} ({kind}) "
            f"without spending extra quota. Summary: {first_line}"
        ),
        actions=[{"type": "strike_stop", "fingerprint": fp, "strikes": strikes, "kind": kind}],
        verification=f"needs_human=true;strikes={strikes};kind={kind};fp={fp}",
        project=Path(repo_root).name,
        agent=advisor or "triad-dispatcher",
        trace_id=f"strike-{fp}",
        status="failed",
        log_path=log_path,
    )
    return str(block.get("id") or "") or None


def record_task_strike(
    repo_root: Union[str, Path],
    prompt: str,
    *,
    kind: str,
    summary: str,
    advisor: Optional[str] = None,
    lane: Optional[str] = None,
    state_dir_override: Optional[Path] = None,
    log_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Record a task-level failure strike; advisor outages never increment strikes."""
    norm_kind = str(kind or "").strip().lower()
    if not norm_kind:
        raise ValueError("Failure kind is required")
    trimmed = truncate_failure_summary(summary)
    existing = get_task_strike(repo_root, prompt, lane=lane, state_dir_override=state_dir_override)

    if norm_kind in ADVISOR_FAILURE_KINDS:
        return {
            "counted": False,
            "stopped": False,
            "strikes": int(existing.get("strikes") or 0),
            "task_fingerprint": existing["fingerprint"],
            "kind": norm_kind,
            "summary": trimmed,
            "decision_block_id": existing.get("decision_block_id"),
            "entry": existing,
        }

    path = strikes_file_path(state_dir_override)
    store = load_strikes(path)
    fp = existing["fingerprint"]
    now = time.time()
    new_strikes = int(existing.get("strikes") or 0) + 1
    history = list(existing.get("history") or [])
    history.append({
        "strike": new_strikes,
        "kind": norm_kind,
        "advisor": advisor or "",
        "timestamp": now,
        "summary": trimmed,
    })

    stopped = new_strikes >= MAX_TASK_STRIKES
    block_id = existing.get("decision_block_id")
    if stopped and not block_id:
        block_id = _write_strike_stop_block(
            repo_root=repo_root,
            fp=fp,
            strikes=new_strikes,
            kind=norm_kind,
            summary_trimmed=trimmed,
            advisor=advisor,
            log_path=log_path,
        )

    entry = {
        **existing,
        "strikes": new_strikes,
        "status": "stopped" if stopped else "retryable",
        "last_kind": norm_kind,
        "last_summary": trimmed,
        "updated_at": now,
        "history": history,
        "decision_block_id": block_id,
    }
    store["tasks"][fp] = entry
    save_strikes(store, path)

    return {
        "counted": True,
        "stopped": stopped,
        "strikes": new_strikes,
        "task_fingerprint": fp,
        "kind": norm_kind,
        "summary": trimmed,
        "decision_block_id": block_id,
        "entry": entry,
    }


def clear_task_strikes(
    repo_root: Union[str, Path],
    prompt: str,
    *,
    lane: Optional[str] = None,
    state_dir_override: Optional[Path] = None,
) -> bool:
    """Remove any stored strike record for ``(repo_root, prompt)`` after task success."""
    path = strikes_file_path(state_dir_override)
    if not path.exists():
        return False
    store = load_strikes(path)
    fp = task_fingerprint(repo_root, prompt, lane=lane)
    if fp not in store["tasks"]:
        return False
    store["tasks"].pop(fp, None)
    save_strikes(store, path)
    return True

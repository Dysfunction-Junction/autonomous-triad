#!/usr/bin/env python3
"""
Autonomous Multi-Agent Triad: Advisor Manager (advisor_manager.py).
Config-driven management and dynamic query routing for advisory models:
- Loads declarative configurations from advisors.json.
- Supports runtime inspection (get_advisors, get_active_advisor).
- Executes queries against configured advisors (Claude, Codex, Ollama, Mock, or custom).
- Allows dynamic registration of new advisors without modifying engine code.
"""

# Tags: advisor, routing, failover, cost
# Links: triad/advisors.json, triad/circuit.py, triad/triad_engine.py
# Queries: "which advisor runs for this task", "how does the cascade order work", "what happens when an advisor is unhealthy", "how is a free tier preferred"

import copy
import sys
import os
import re
import subprocess
import json
import time
import tempfile
import shutil
import threading
import uuid
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, List, Optional, Any, Union, Tuple, Generator

try:
    from triad.procutil import (
        kill_process_tree, is_failed_advisor_response, classify_advisor_response,
        is_port_open, strip_diff_bloat, is_approved_verdict,
        AdvisorResponse, advisor_limit_class, explicit_host_error, scan_advisor_limit,
    )
    from triad.paths import (
        expand_path, PORT_OLLAMA, get_connector_path,
        local_backend, local_llm_port, llama_cpp_url,
        exceeds_context_budget, state_dir, write_state_file,
    )
    from triad.circuit import (
        is_circuit_open, circuit_remaining, circuit_reason,
        record_success, record_failure, is_pool_open, default_quota_pool, default_route_id, failure_uses_pool, LIMIT_CLASSES,
    )
    from triad.guard import check_advisor_zero_payg, strip_metered_env, get_advisor_vendor
except ImportError:  # flat install (~/.agents/triad) without the package prefix
    from procutil import (
        kill_process_tree, is_failed_advisor_response, classify_advisor_response,
        is_port_open, strip_diff_bloat, is_approved_verdict,
        AdvisorResponse, advisor_limit_class, explicit_host_error, scan_advisor_limit,
    )
    from paths import (
        expand_path, PORT_OLLAMA, get_connector_path,
        local_backend, local_llm_port, llama_cpp_url,
        exceeds_context_budget, state_dir, write_state_file,
    )
    from circuit import (
        is_circuit_open, circuit_remaining, circuit_reason,
        record_success, record_failure, is_pool_open, default_quota_pool, default_route_id, failure_uses_pool, LIMIT_CLASSES,
    )
    from guard import check_advisor_zero_payg, strip_metered_env, get_advisor_vendor

# Ensure UTF-8 console output
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

_AGENTS_DIRNAME = ".agents"
_ADVISOR_CALLS_FILENAME = "advisor_calls.jsonl"
_ADVISORS_LOCAL_FILENAME = "advisors.local.json"
_PROMPT_PLACEHOLDER = "{prompt}"
_OUTPUT_FILE_PLACEHOLDER = "{output_file}"

TRIAD_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = TRIAD_DIR / "advisors.json"
DEFAULT_EMPTY_MCP = TRIAD_DIR / "empty-mcp.json"
LOGS_DIR = state_dir() / "logs"
ADVISOR_CALLS_LOG = LOGS_DIR / _ADVISOR_CALLS_FILENAME
_LEGACY_CALL_LOGS = (
    TRIAD_DIR / "logs" / _ADVISOR_CALLS_FILENAME,
    Path.home() / _AGENTS_DIRNAME / "triad" / "logs" / _ADVISOR_CALLS_FILENAME,
)

TEST_ROLES = frozenset({"test", "mock"})
_ROUTE_FIELDS = ("route_id", "host", "host_vendor", "model_vendor", "model_family", "quota_pool")

_STRENGTH_WARNED: set = set()


def dispatch_allowed(advisor: Dict[str, Any]) -> bool:
    """Env kill switches. Grok is skipped when TRIAD_GROK is 0/false/no/off."""
    name = str(advisor.get("name") or "").lower()
    if name == "grok":
        raw = os.environ.get("TRIAD_GROK", "").strip().lower()
        if raw in ("0", "false", "no", "off"):
            return False
    return True


def _safe_priority(adv: Dict[str, Any]) -> int:
    try:
        val = adv.get("priority")
        return int(val) if val is not None else 99
    except (ValueError, TypeError):
        return 99


def _advisor_lane_strength(adv: Dict[str, Any], norm: str) -> float:
    raw = adv.get("strengths")
    if not isinstance(raw, dict) or norm not in raw:
        return 0.5
    try:
        return float(raw[norm])
    except (TypeError, ValueError):
        name = str(adv.get("name") or "")
        if name and name not in _STRENGTH_WARNED:
            print(f"[Triad] non-numeric strength for {name}.{norm}; excluding", file=sys.stderr)
            _STRENGTH_WARNED.add(name)
        return 0.0


_TASK_LANE_ALIASES: Dict[str, str] = {
    "standard": "coding",
    "hard_reasoning": "reasoning",
    "hard reasoning": "reasoning",
    "large_context": "long_context",
    "large context": "long_context",
    "deep/risky": "deep_risky",
    "deep-risky": "deep_risky",
    "deep risky": "deep_risky",
}


def rank_advisors_for_task(advisors: List[Dict[str, Any]], task: Optional[str] = None) -> List[Dict[str, Any]]:
    """Rank by lane strengths. Missing map = 0.5 then priority. Strength 0 is excluded."""
    raw_norm = (task or "").strip().lower()
    norm = _TASK_LANE_ALIASES.get(raw_norm, raw_norm)
    use_lane = bool(norm) and norm not in ("general", "auto")

    scored = []
    for adv in advisors:
        if not use_lane:
            scored.append((0.0, _safe_priority(adv), adv))
            continue
        score = _advisor_lane_strength(adv, norm)
        if score > 0:
            scored.append((-score, _safe_priority(adv), adv))
    scored.sort(key=lambda row: (row[0], row[1]))
    return [row[2] for row in scored]


def test_advisors_allowed() -> bool:
    """Explicit ``--engine mock`` still works; this only gates *auto* failover."""
    return os.environ.get("TRIAD_ALLOW_MOCK", "").strip().lower() in ("1", "true", "yes", "on")


def is_test_advisor(advisor: Dict[str, Any]) -> bool:
    name = str(advisor.get("name") or "").lower()
    role = str(advisor.get("role") or "").lower()
    return name == "mock" or role in TEST_ROLES


def is_interactive_advisor(advisor: Dict[str, Any]) -> bool:
    return str(advisor.get("role") or "").lower() == "interactive"


def advisor_can_judge(advisor: Dict[str, Any]) -> bool:
    """Production advisors judge. A strengths map requires strengths.judge > 0.

    An advisor with no strengths map can judge only on the subprocess transport,
    which keeps the local HTTP model out of the judge seat.
    """
    if str(advisor.get("role") or "production").lower() != "production":
        return False
    strengths = advisor.get("strengths")
    if isinstance(strengths, dict):
        try:
            return float(strengths.get("judge", 0) or 0) > 0
        except (TypeError, ValueError):
            return False
    return str(advisor.get("transport") or "subprocess") != "openai_http"


def _apply_role_override(advisor: Dict[str, Any], role: Optional[str]) -> Dict[str, Any]:
    if not role:
        return advisor
    role_overrides = advisor.get("role_overrides")
    if not isinstance(role_overrides, dict):
        return advisor
    block = role_overrides.get(role.strip().lower())
    if not isinstance(block, dict):
        return advisor
    merged = dict(advisor)
    if isinstance(block.get("env"), dict):
        merged_env = dict(advisor.get("env") or {})
        merged_env.update(block["env"])
        merged["env"] = merged_env
    if isinstance(block.get("deny_env"), list):
        merged["deny_env"] = _merge_deny_env(advisor.get("deny_env"), block["deny_env"])
    for k, v in block.items():
        if k not in ("name", "env", "deny_env"):
            merged[k] = v
    merged["name"] = advisor.get("name")
    return merged


def effective_advisor(advisor: Dict[str, Any], role: Optional[str] = None) -> Dict[str, Any]:
    """Apply ``backend_overrides[local_backend()]`` and optional ``role_overrides[role]``."""
    if advisor.get("_alternate_route"):
        # Host overrides may redirect the invocation back to its native model.
        return advisor
    overrides = advisor.get("backend_overrides")
    if not isinstance(overrides, dict):
        overrides = {}
    else:
        overrides = dict(overrides)
    legacy = advisor.get("ollama_override")
    if isinstance(legacy, dict) and "ollama" not in overrides:
        overrides["ollama"] = legacy
    block = overrides.get(local_backend())
    if not isinstance(block, dict):
        return _apply_role_override(advisor, role)
    merged = {
        k: v for k, v in advisor.items()
        if k not in ("transport", "model", "ollama_override", "backend_overrides")
    }
    merged.update(block)
    merged["name"] = advisor.get("name")
    merged["deny_env"] = _merge_deny_env(advisor.get("deny_env"), block.get("deny_env"))
    return _apply_role_override(merged, role)


def _resolve_readiness_port(advisor: Dict[str, Any]) -> Optional[int]:
    raw = advisor.get("readiness_port")
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        token = raw.strip()
        if token in ("{port_ollama}", "ollama"):
            return PORT_OLLAMA
        if token == "{port_local_llm}":
            return local_llm_port()
        if token.isdigit():
            return int(token)
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def advisor_is_ready(advisor: Dict[str, Any]) -> Tuple[bool, str]:
    """
    Cheap preflight: skip disabled advisors or those whose local daemon is down
    or whose binary cannot be resolved, instead of burning the full subprocess timeout.
    """
    if not advisor.get("enabled", True):
        return False, "disabled"
    advisor = effective_advisor(advisor)
    port = _resolve_readiness_port(advisor)
    if port is not None and not is_port_open("127.0.0.1", port, timeout=0.2):
        return False, f"port {port} closed"
    if advisor.get("transport") == "openai_http":
        return True, ""
    raw = advisor.get("binary_path", "")
    fallback = advisor.get("fallback_binary")
    if not raw and not fallback:
        return True, ""
    resolved = resolve_binary(str(raw), fallback, advisor_name=advisor.get("name"))
    if not resolved:
        return False, "no binary resolved"
    if resolved in ("python", "python3", sys.executable):
        return True, ""
    path = Path(resolved)
    try:
        if path.exists() or shutil.which(resolved):
            return True, ""
    except OSError:
        pass
    return False, f"binary not found: {resolved}"


def _record_circuit_outcome(advisor: Dict[str, Any], text: str, track_circuit: bool = True,
                            call_start_time: Optional[float] = None, *, force_probe: bool = False) -> None:
    if not track_circuit:
        return
    if is_test_advisor(advisor):
        return
    name = str(advisor.get("route_id") or advisor.get("name") or "")
    if not name:
        return
    try:
        kind = classify_advisor_response(text)
        if kind == "ok":
            record_success(name, call_start_time=call_start_time, quota_pool=advisor.get("quota_pool"), force_probe=force_probe)
        elif kind in ("limit", "error", "empty", "timeout"):
            record_failure(
                name, advisor_limit_class(text) or kind, track_circuit=True, call_start_time=call_start_time,
                quota_pool=advisor.get("quota_pool"), reset_at=getattr(text, "reset_at", None),
                classes=advisor.get("_cooldown_classes"),
            )
    except Exception:
        pass


def _telemetry_enabled() -> bool:
    return os.environ.get("TRIAD_TELEMETRY", "1").strip().lower() not in ("0", "false", "no", "off")


TOKEN_SOURCE_REPORTED = "reported"
TOKEN_SOURCE_ESTIMATED = "estimated"
TOKEN_SOURCE_NOT_METERED = "not_metered"
TOKEN_SOURCE_UNAVAILABLE = "unavailable"
_VALID_TOKEN_SOURCES = frozenset({
    TOKEN_SOURCE_REPORTED,
    TOKEN_SOURCE_ESTIMATED,
    TOKEN_SOURCE_NOT_METERED,
    TOKEN_SOURCE_UNAVAILABLE,
})
_UNAVAILABLE_STATUSES = frozenset({"error", "timeout", "limit"})
_LAST_CALL_USAGE = threading.local()


def clear_last_advisor_usage() -> None:
    """Clear the thread-local last advisor usage summary."""
    _LAST_CALL_USAGE.value = None


def get_last_advisor_usage() -> Optional[Dict[str, Any]]:
    """Return a copy of the most recent advisor call's usage summary on this thread."""
    val = getattr(_LAST_CALL_USAGE, "value", None)
    return dict(val) if isinstance(val, dict) else None


def _extract_reported_usage_from_dict(usage: Any) -> Dict[str, int]:
    if not isinstance(usage, dict):
        return {}
    out: Dict[str, int] = {}
    in_tok = usage.get("input_tokens") if usage.get("input_tokens") is not None else usage.get("prompt_tokens")
    out_tok = usage.get("output_tokens") if usage.get("output_tokens") is not None else usage.get("completion_tokens")
    cached_tok = usage.get("cached_tokens")
    if cached_tok is None:
        cached_tok = usage.get("cache_read_input_tokens")
    if cached_tok is None and isinstance(usage.get("prompt_tokens_details"), dict):
        cached_tok = usage["prompt_tokens_details"].get("cached_tokens")
    for key, val in (("input_tokens", in_tok), ("output_tokens", out_tok), ("cached_tokens", cached_tok)):
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
            out[key] = int(val)
    return out


def _extract_cli_reported_usage(raw_text: str) -> Dict[str, int]:
    text = (raw_text or "").strip()
    if not text or "usage" not in text:
        return {}
    for candidate in reversed(text.splitlines()):
        line = candidate.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            parsed = _extract_reported_usage_from_dict(obj.get("usage"))
            if parsed:
                return parsed
    return {}


def _choose_token_source(meta: Dict[str, Any], in_tok: Any, out_tok: Any, status: str = "ok") -> str:
    explicit_src = str(meta.get("token_source") or "").strip().lower()
    if explicit_src in _VALID_TOKEN_SOURCES:
        return explicit_src
    if (isinstance(in_tok, int) and not isinstance(in_tok, bool)) or (
        isinstance(out_tok, int) and not isinstance(out_tok, bool)
    ):
        return TOKEN_SOURCE_REPORTED
    if str(meta.get("billing") or "").strip().lower() == "local":
        return TOKEN_SOURCE_NOT_METERED
    if str(status or "").strip().lower() in _UNAVAILABLE_STATUSES:
        return TOKEN_SOURCE_UNAVAILABLE
    return TOKEN_SOURCE_ESTIMATED


def _resolve_ledger_token_fields(
    meta: Dict[str, Any],
    prompt_chars: int,
    status: str = "ok",
) -> Dict[str, Any]:
    in_tok = meta.get("input_tokens")
    out_tok = meta.get("output_tokens")
    cached_tok = meta.get("cached_tokens")
    source = _choose_token_source(meta, in_tok, out_tok, status=status)

    output_chars = max(0, int(meta.get("output_chars") or 0))
    if source == TOKEN_SOURCE_ESTIMATED:
        resolved_in = int(round(max(0, int(prompt_chars)) / 3.5)) if in_tok is None else int(in_tok)
        resolved_out = int(round(output_chars / 3.5)) if out_tok is None else int(out_tok)
    else:
        resolved_in = int(in_tok or 0)
        resolved_out = int(out_tok or 0)

    return {
        "input_tokens": resolved_in,
        "output_tokens": resolved_out,
        "cached_tokens": int(cached_tok or 0),
        "token_source": source,
    }


def _resolve_repo_name(worktree_dir: Optional[Union[str, Path]] = None) -> str:
    if worktree_dir:
        try:
            wt = Path(worktree_dir).resolve()
            res = subprocess.run(
                ["git", "-C", str(wt), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if res.returncode == 0 and res.stdout.strip():
                common = Path(res.stdout.strip())
                if common.name == ".git":
                    return common.parent.name
                return common.name
        except Exception:
            pass
    try:
        return Path(os.getcwd()).name
    except OSError:
        return ""


def _advisor_call_meta(
    advisor: Dict[str, Any],
    task: Optional[str] = None,
    role: Optional[str] = None,
    worktree_dir: Optional[Union[str, Path]] = None,
    parent_call_id: Optional[str] = None,
    attempt: Optional[int] = None,
) -> Dict[str, Any]:
    meta: Dict[str, Any] = {
        "lane": task or "",
        "role": role or "advisor",
        "vendor": advisor.get("vendor") or "",
        "billing": advisor.get("billing") or "",
        "repo": _resolve_repo_name(worktree_dir),
    }
    if advisor.get("route_id"):
        meta.update({key: advisor.get(key) for key in _ROUTE_FIELDS})
        meta.update(limit_class=None, failover_tier=advisor.get("_failover_tier", "primary"),
                    skipped_pools=advisor.get("_skipped_pools", []))
    model = advisor.get("_routed_model") or advisor.get("model")
    if model:
        meta["model"] = model
    if advisor.get("_routed_effort"):
        meta["effort"] = advisor.get("_routed_effort")
    if parent_call_id:
        meta["parent_call_id"] = parent_call_id
    if attempt is not None:
        meta["attempt"] = int(attempt)
    return meta


def _seed_legacy_calls_log(path: Path) -> None:
    if path.exists():
        return
    for old in _LEGACY_CALL_LOGS:
        try:
            if old.is_file() and old.resolve() != path.resolve():
                path.write_bytes(old.read_bytes())
                return
        except OSError:
            continue


def _build_telemetry_record(
    advisor_name: str,
    mode: str,
    elapsed_seconds: float,
    status: str,
    prompt_chars: int,
    merged_meta: Dict[str, Any],
) -> Dict[str, Any]:
    token_fields = _resolve_ledger_token_fields(merged_meta, prompt_chars, status=status)
    record: Dict[str, Any] = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "call_id": str(merged_meta.get("call_id") or uuid.uuid4().hex[:12]),
        "advisor": advisor_name,
        "mode": mode,
        "status": status,
        "elapsed_seconds": round(elapsed_seconds, 2),
        "prompt_chars": prompt_chars,
        **token_fields,
    }
    for key in (
        "lane", "role", "model", "effort", "vendor", "billing",
        "strike", "output_chars", "cache_hit", "repo",
        "parent_call_id", "attempt", "trace_id",
    ):
        val = merged_meta.get(key)
        if val is not None and val != "":
            record[key] = val
    for key in (*_ROUTE_FIELDS, "limit_class", "failover_tier", "skipped_pools"):
        if key in merged_meta:
            record[key] = merged_meta[key]
    return record


def record_advisor_call(
    advisor_name: str,
    mode: str,
    elapsed_seconds: float,
    status: str,
    prompt_chars: int = 0,
    *,
    call_meta: Optional[Dict[str, Any]] = None,
    **fields: Any,
) -> None:
    """
    Append one line of per-call telemetry (advisor, mode, latency, outcome, and
    token/routing metadata) to ``logs/advisor_calls.jsonl``.

    Best-effort and silent; disable with TRIAD_TELEMETRY=0.
    """
    merged_meta: Dict[str, Any] = dict(call_meta or {})
    merged_meta.update(fields)
    try:
        record = _build_telemetry_record(advisor_name, mode, elapsed_seconds, status, prompt_chars, merged_meta)
        _LAST_CALL_USAGE.value = {
            "advisor": record.get("advisor") or advisor_name,
            "model": record.get("model") or "",
            "input_tokens": int(record.get("input_tokens") or 0),
            "output_tokens": int(record.get("output_tokens") or 0),
            "cached_tokens": int(record.get("cached_tokens") or 0),
            "token_source": record.get("token_source") or TOKEN_SOURCE_ESTIMATED,
            "status": record.get("status") or status,
            "call_id": record.get("call_id") or "",
            "parent_call_id": record.get("parent_call_id"),
            "attempt": record.get("attempt"),
        }
    except Exception:
        return
    if not _telemetry_enabled():
        return
    try:
        path = write_state_file("logs/advisor_calls.jsonl")
        _seed_legacy_calls_log(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
    except Exception:
        pass


def build_advisor_prompt(prompt: str, context: Optional[str] = None, diff: Optional[str] = None, mode: str = "general") -> str:
    """Construct structured advisor prompt based on query mode."""
    try:
        from triad.egress import sanitize_egress
    except ImportError:
        from egress import sanitize_egress
    prompt = sanitize_egress(prompt or "")
    if mode == "passthrough":
        return prompt
    if context:
        context = sanitize_egress(context)
    if diff:
        diff = strip_diff_bloat(sanitize_egress(diff))

    system_preamble = "Advisory reviewer for Antigravity. Dense, specific, cite path:line.\n"

    if mode == "review_diff":
        return (
            f"{system_preamble}\n"
            "TASK: Review this git diff for subtle bugs, race conditions, edge cases, type soundness, and architectural regressions.\n"
            "Cite every finding as path:line with severity [BLOCKER|MAJOR|MINOR|NIT].\n\n"
            f"DIFF:\n```\n{diff or context or ''}\n```\n\n"
            f"ADDITIONAL CONTEXT / GOAL:\n{prompt}\n"
        )
    elif mode == "architect":
        return (
            f"{system_preamble}\n"
            "TASK: Evaluate this architectural proposal / design. Spot missing edge cases, security risks, or scalability flaws, and suggest the optimal pattern.\n\n"
            f"PROPOSAL / PROBLEM:\n{prompt}\n\n"
            f"CONTEXT:\n{context or ''}\n"
        )
    elif mode == "debug":
        return (
            f"{system_preamble}\n"
            "TASK: Diagnose this persistent error. Identify the root cause and provide the cleanest surgical fix.\n\n"
            f"ERROR / PROBLEM:\n{prompt}\n\n"
            f"SNIPPET / CONTEXT:\n{context or ''}\n"
        )
    else:
        return f"{system_preamble}\nQUERY:\n{prompt}\n\nCONTEXT:\n{context or ''}\n"


def _adv_list(d: Any) -> List[Any]:
    v = d.get("advisors") if isinstance(d, dict) else None
    return v if isinstance(v, list) else []


def _adv_name(a: Any) -> str:
    return str(a.get("name") or "").lower() if isinstance(a, dict) else ""


def _merge_deny_env(base_list: Any, overlay_list: Any) -> List[str]:
    merged: List[str] = []
    seen: set[str] = set()
    for src in (base_list, overlay_list):
        if not isinstance(src, list):
            continue
        for item in src:
            if not isinstance(item, str):
                continue
            cleaned = item.strip()
            upper = cleaned.upper()
            if cleaned and upper not in seen:
                seen.add(upper)
                merged.append(cleaned)
    return merged


def _merge_single_role_override(existing: Dict[str, Any], block: Dict[str, Any]) -> Dict[str, Any]:
    combined = dict(existing)
    if isinstance(block.get("env"), dict):
        c_env = dict(existing.get("env") or {})
        c_env.update(block["env"])
        combined["env"] = c_env
    if isinstance(block.get("deny_env"), list):
        combined["deny_env"] = _merge_deny_env(existing.get("deny_env"), block["deny_env"])
    for k, v in block.items():
        if k not in ("env", "deny_env"):
            combined[k] = copy.deepcopy(v)
    return combined


def _merge_role_overrides(base_ro: Any, overlay_ro: Any) -> Dict[str, Any]:
    merged: Dict[str, Any] = copy.deepcopy(base_ro) if isinstance(base_ro, dict) else {}
    if not isinstance(overlay_ro, dict):
        return merged
    for role_name, block in overlay_ro.items():
        if not isinstance(block, dict):
            continue
        existing = merged.get(role_name)
        merged[role_name] = (
            _merge_single_role_override(existing, block)
            if isinstance(existing, dict)
            else copy.deepcopy(block)
        )
    return merged


def _merge_existing_advisor(base: Dict[str, Any], adv: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(base)
    for key, value in adv.items():
        if key == "name":
            continue
        if key == "deny_env":
            merged["deny_env"] = _merge_deny_env(base.get("deny_env"), value)
        elif key == "role_overrides":
            merged["role_overrides"] = _merge_role_overrides(base.get("role_overrides"), value)
        elif key == "routes":
            merged["routes"] = _merge_routes(base, value)
        else:
            merged[key] = value
    merged["name"] = base.get("name")
    return merged


def _route_rows(advisor: dict) -> List[dict]:
    rows = advisor.get("routes")
    if isinstance(rows, list):
        return [route for route in rows if isinstance(route, dict)]
    name = _adv_name(advisor)
    family = str(advisor.get("model_family") or name).lower()
    return [{"route_id": advisor.get("route_id") or f"{name}:{family}", "model_family": family}]


def _merge_routes(base: dict, overlay: Any) -> List[dict]:
    rows = {row["route_id"]: row for row in _route_rows(base) if isinstance(row.get("route_id"), str)}
    for row in overlay if isinstance(overlay, list) else []:
        if isinstance(row, dict) and isinstance(route_id := row.get("route_id"), str):
            merged = _merge_existing_advisor(rows.get(route_id, {}), row)
            merged.pop("name", None)
            rows[route_id] = merged
    return list(rows.values())


def _normalize_host(host: dict) -> None:
    name = _adv_name(host)
    vendor = host.get("vendor") or ""
    family = _native_family(host)
    host.setdefault("host", name)
    host.setdefault("host_vendor", vendor)
    host.setdefault("model_vendor", vendor)
    host.setdefault("model_family", family)
    host.setdefault("quota_pool", default_quota_pool(name))
    if "routes" not in host:
        host["routes"] = [{
            "route_id": f"{name}:{family}", "host": host["host"], "host_vendor": host["host_vendor"],
            "model_vendor": host["model_vendor"], "model_family": family, "quota_pool": host["quota_pool"],
        }]


def _native_family(host: dict) -> str:
    if host.get("model_family"):
        return str(host["model_family"]).lower()
    # Schema v4 permits a multi-model host to declare the native family only on
    # its route. Infer it only when exactly one route matches the host vendor.
    vendor = host.get("host_vendor") or host.get("vendor")
    matches = [row["model_family"] for row in _route_rows(host)
               if vendor and row.get("model_vendor") == vendor and isinstance(row.get("model_family"), str)]
    return matches[0].lower() if len(matches) == 1 else _adv_name(host)


def expand_advisor_routes(advisors: List[dict]) -> List[dict]:
    """Expand hosts without allowing route priority to establish a primary host."""
    primaries = {"claude": "claude"}
    native_hosts: Dict[str, set[str]] = {}
    marked: Dict[str, set[str]] = {}
    for host in advisors:
        name = _adv_name(host)
        if not host.get("route_id"):
            family = _native_family(host)
            native_hosts.setdefault(family, set()).add(name)
            if any(row.get("route_id") == f"{name}:{family}" and row.get("primary") is True
                   for row in _route_rows(host)):
                marked.setdefault(family, set()).add(name)
    for family, names in native_hosts.items():
        if len(marked.get(family, ())) == 1:
            primaries.setdefault(family, next(iter(marked[family])))
        elif family in names:
            primaries.setdefault(family, family)
        elif len(names) == 1:
            primaries.setdefault(family, next(iter(names)))

    routes: Dict[str, dict] = {}
    alternate_strengths: set[str] = set()
    for advisor in advisors:
        name = _adv_name(advisor)
        if not name:
            continue
        native_family = _native_family(advisor)
        for row in _route_rows(advisor):
            route_id = row.get("route_id")
            family = str(row.get("model_family") or native_family).lower()
            if route_id != f"{name}:{family}" or route_id in routes:
                continue
            flat = bool(advisor.get("route_id")) and "routes" not in advisor
            native = advisor.get("_native_route", family == native_family) if flat else family == native_family
            alternate = (advisor.get("_alternate_route", name != primaries.get(family, name)) if flat
                         else name != primaries.get(family))
            route = _merge_existing_advisor({k: v for k, v in advisor.items() if k != "routes"}, row)
            model_vendor = row.get("model_vendor") or (get_advisor_vendor(advisor) if native or flat else "")
            route.update(
                host=advisor.get("host") or name,
                host_vendor=advisor.get("host_vendor") or advisor.get("vendor") or "",
                model_vendor=model_vendor,
                model_family=family,
                quota_pool=row.get("quota_pool") or (advisor.get("quota_pool") if native or flat else None)
                or (default_quota_pool(name) if not alternate else None),
                enabled=bool(advisor.get("enabled", True) and row.get("enabled", native)),
                _native_route=native,
                _alternate_route=alternate,
            )
            if alternate:
                for field in ("zero_payg_verified", "tos_automation_verified", "model", "model_flag"):
                    route[field] = (advisor if flat else row).get(field)
                route["model_vendor"] = (advisor if flat else row).get("model_vendor")
                # Never inherit a native lane's model selection on an alternate.
                route.pop("lanes", None)
                # A native route may keep its own host's scores, including zeros.
                if not flat and "strengths" not in row and (not native or "strengths" not in advisor):
                    route.pop("strengths", None)
                    alternate_strengths.add(route_id)
            patterns = advisor.get("_limit_patterns_table") or {}
            ref = route.get("limit_patterns_ref") or route["host"]
            profile = patterns.get(ref) or patterns.get("default") or advisor.get("_limit_patterns")
            route["_limit_patterns"] = profile if isinstance(profile, dict) else None
            routes[route_id] = route
    for route_id in alternate_strengths:
        route = routes[route_id]
        family = route["model_family"]
        primary = routes.get(f"{primaries.get(family)}:{family}", {})
        if isinstance(primary.get("strengths"), dict):
            route["strengths"] = copy.deepcopy(primary["strengths"])
    return list(routes.values())


def advisor_circuit_args(advisor: dict) -> tuple:
    if advisor.get("route_id"):
        return (advisor["route_id"], advisor.get("quota_pool"))
    name = _adv_name(advisor) or "unknown"
    native_id = f"{name}:{_native_family(advisor) or name}"
    native = next((row for row in _route_rows(advisor) if row.get("route_id") == native_id), {})
    pool = native.get("quota_pool") or advisor.get("quota_pool")
    if pool or native_id != default_route_id(name):
        return (native_id, pool or default_quota_pool(name))
    return (name,)


def _merge_policy(base: Any, overlay: dict) -> dict:
    """Merge keyed tables recursively; limit rules are keyed by class."""
    merged = dict(base) if isinstance(base, dict) else {}
    for key, value in overlay.items():
        old = merged.get(key)
        if isinstance(value, dict):
            merged[key] = _merge_policy(old, value)
        elif key == "rules" and isinstance(old, list) and isinstance(value, list):
            rules = list(old)
            for rule in value:
                if not isinstance(rule, dict) or not isinstance(rule.get("class"), str):
                    continue
                index = next((i for i, entry in enumerate(rules) if isinstance(entry, dict)
                              and entry.get("class") == rule["class"]), None)
                if index is None:
                    rules.append(rule)
                else:
                    rules[index] = _merge_policy(rules[index], rule)
            merged[key] = rules
        else:
            merged[key] = value
    return merged


def _merge_overlay_entries(data: Dict[str, Any], o_data: Any, alias_to_canon: Dict[str, str], index_by_canon: Dict[str, int]) -> None:
    for adv in _adv_list(o_data):
        n = _adv_name(adv)
        if not n:
            continue
        canon = alias_to_canon.get(n)
        if canon:
            data["advisors"][index_by_canon[canon]] = _merge_existing_advisor(data["advisors"][index_by_canon[canon]], adv)
            continue
        data["advisors"].append(adv)
        alias_to_canon[n] = n
        index_by_canon[n] = len(data["advisors"]) - 1


def _index_base_advisors(advisors: List[Any]) -> Tuple[Dict[str, str], Dict[str, int]]:
    alias_to_canon: Dict[str, str] = {}
    index_by_canon: Dict[str, int] = {}
    for i, adv in enumerate(advisors):
        canon = _adv_name(adv)
        if not canon:
            continue
        alias_to_canon[canon] = canon
        for alias in adv.get("aliases") or []:
            alias_to_canon[str(alias).lower()] = canon
        index_by_canon[canon] = i
    return alias_to_canon, index_by_canon


_CONFIG_CACHE: Dict[Any, Dict[str, Any]] = {}


def clear_config_cache() -> None:
    """Clear the mtime-keyed advisor config cache."""
    _CONFIG_CACHE.clear()


def _stat_sig(p: Path) -> Optional[Tuple[str, int, int]]:
    try:
        st = p.stat()
        return (str(p), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def load_config(config_path: Optional[Union[str, Path]] = None, include_overlay: bool = True) -> Dict[str, Any]:
    """Load advisor configuration JSON from disk with mtime/size-keyed lazy caching."""
    path = Path(config_path).resolve() if config_path else DEFAULT_CONFIG_PATH
    no_overlay = os.environ.get("TRIAD_NO_OVERLAY", "")
    use_overlay = include_overlay and no_overlay != "1"
    overlay_candidates = [
        state_dir() / _ADVISORS_LOCAL_FILENAME,
        Path.home() / _AGENTS_DIRNAME / "triad" / _ADVISORS_LOCAL_FILENAME,
        Path.home() / _AGENTS_DIRNAME / _ADVISORS_LOCAL_FILENAME,
    ] if use_overlay else []
    overlay_sigs = tuple(_stat_sig(c) for c in overlay_candidates)
    cache_key = (str(path), _stat_sig(path), use_overlay, str(state_dir()) if use_overlay else "", overlay_sigs)
    cached = _CONFIG_CACHE.get(cache_key)
    if cached is not None:
        return copy.deepcopy(cached)

    if not path.exists():
        data: Dict[str, Any] = {"advisors": []}
    else:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            data = json.load(f)

    if not isinstance(data, dict):
        raise ValueError(f"Invalid advisor configuration JSON in {path}: expected root object")
    data["advisors"] = _adv_list(data)

    alias_to_canon, index_by_canon = _index_base_advisors(data["advisors"])

    for o in dict.fromkeys(c.resolve() for c in overlay_candidates if c.exists()):
        if o == path or not o.is_file():
            continue
        try:
            o_data = json.loads(o.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        _merge_overlay_entries(data, o_data, alias_to_canon, index_by_canon)
        if isinstance(o_data, dict):
            for field in ("limit_patterns", "cooldown_classes"):
                if isinstance(o_data.get(field), dict):
                    data[field] = _merge_policy(data.get(field), o_data[field])
    for host in data["advisors"]:
        if _adv_name(host):
            _normalize_host(host)
    _CONFIG_CACHE[cache_key] = copy.deepcopy(data)
    return data


def save_config(config_data: Dict[str, Any], config_path: Optional[Union[str, Path]] = None) -> None:
    """Save advisor configuration JSON to disk."""
    path = Path(config_path).resolve() if config_path else DEFAULT_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(config_data, f, indent=2)
    clear_config_cache()


def get_advisors(
    config_path: Optional[Union[str, Path]] = None,
    enabled_only: bool = False,
    production_only: bool = False,
) -> List[Dict[str, Any]]:
    """
    Return all configured advisors ordered by priority (lower priority number = higher precedence).

    ``production_only`` drops test/mock advisors so auto-failover can never
    rubber-stamp a gate with ``VERDICT: APPROVED`` from the mock engine.
    """
    data = load_config(config_path)
    advisors = [
        {**host,
         "_limit_patterns_table": data["limit_patterns"] if isinstance(data.get("limit_patterns"), dict) else {},
         "_cooldown_classes": data["cooldown_classes"] if isinstance(data.get("cooldown_classes"), dict) else {}}
        for host in data["advisors"] if _adv_name(host)
    ]
    if enabled_only:
        advisors = [adv for adv in advisors if adv.get("enabled", True)]
    if production_only:
        advisors = [adv for adv in advisors if not is_test_advisor(adv) and not is_interactive_advisor(adv)]
    return sorted(advisors, key=_safe_priority)


def get_active_advisor(name: Optional[str] = None, config_path: Optional[Union[str, Path]] = None) -> Optional[Dict[str, Any]]:
    """
    Retrieve advisor configuration by name (case-insensitive).
    If name is None or 'auto', returns the highest priority active advisor available.
    """
    advisors = expand_advisor_routes(get_advisors(config_path=config_path))
    advisors = [route for route in advisors if route.get("enabled")]
    if not advisors:
        return None

    if name and name.lower() not in ("auto", "none"):
        target = "claude" if name.lower() == "bare_single" else name.lower()
        if ":" in target:
            return next((adv for adv in advisors if adv["route_id"] == target), None)
        for adv in advisors:
            canon = str(adv.get("name") or "").lower()
            aliases = [str(alias).lower() for alias in (adv.get("aliases") or [])]
            if adv.get("_native_route") and (target == canon or target in aliases):
                return adv
        return None

    # 'auto' or None: return highest-priority enabled advisor
    return next((adv for adv in advisors if adv.get("_native_route")), None)


def _resolve_one(candidate: str) -> Optional[str]:
    """Resolve a single binary spec: python alias -> expanded absolute path -> PATH lookup."""
    if not candidate:
        return None
    if candidate in ("python", "python3"):
        return sys.executable
    expanded = expand_path(candidate)
    if "/" in candidate or "\\" in candidate:
        p = Path(expanded)
        try:
            if p.exists():
                return str(p)
        except OSError:
            pass
    which_bin = shutil.which(expanded) or shutil.which(candidate)
    return which_bin


def expand_env_value(key: str, value: str) -> str:
    """
    Expand path tokens in an advisor env value.

    Ordinary values are returned unchanged. ``expand_path`` rewrites ``$``,
    ``%VAR%`` and a leading ``~``, which corrupts tokens and API keys.
    """
    key_up = key.upper()
    path_key_names = {"PATH", "TEMP", "TMP", "OLLAMA_MODELS", "GOOGLE_APPLICATION_CREDENTIALS"}
    path_like = (
        key_up in path_key_names
        or key_up.endswith(("_PATH", "_DIR", "_FILE", "_HOME", "_ROOT"))
        or "{home}" in value
        or "{localappdata}" in value
        or value == "~"
        or value.startswith("~/")
        or value.startswith("~\\")
    )
    if not path_like:
        return value
    if "://" in value:
        return value
    return str(expand_path(value))


def _resolve_env_binary_override(name: str) -> Optional[str]:
    if not name:
        return None
    env_names = ["TRIAD_AGY_PATH"] if name == "antigravity" else []
    env_names.append(f"TRIAD_{name.upper()}_PATH")
    for env_var in env_names:
        env_override = os.environ.get(env_var, "").strip()
        if env_override:
            res_env = _resolve_one(env_override)
            if res_env:
                return res_env
    return None


def resolve_binary(binary_path: str, fallback_binary: Optional[str] = None, advisor_name: Optional[str] = None) -> str:
    """
    Resolve an advisor executable with strict precedence:
      1. Explicit environment override (e.g. TRIAD_CLAUDE_PATH)
      2. Configured binary_path
      3. Discovered / canonical default binary (paths.py)
      4. fallback_binary
    """
    name = (advisor_name or "").lower()
    canonical_key_map = {
        "claude": "CLAUDE_PATH",
        "codex": "CODEX_PATH",
        "ollama": "OLLAMA_PATH",
        "llama": "LLAMA_SERVER_PATH",
        "llama-server": "LLAMA_SERVER_PATH",
        "antigravity": "AGY_PATH",
        "hermes": "HERMES_PATH",
        "kimi": "KIMI_PATH",
        "opencode": "OPENCODE_PATH",
        "muse": "MUSE_PATH",
    }

    res_env = _resolve_env_binary_override(name)
    if res_env:
        return res_env
    if binary_path:
        res_cfg = _resolve_one(binary_path)
        if res_cfg:
            return res_cfg
    if name in canonical_key_map:
        try:
            p = get_connector_path(canonical_key_map[name])
            if p.exists():
                return str(p)
        except OSError:
            pass
    if fallback_binary:
        res_fallback = _resolve_one(fallback_binary)
        if res_fallback:
            return res_fallback
    return binary_path


def add_advisor(advisor_config: Dict[str, Any], config_path: Optional[Union[str, Path]] = None) -> None:
    """
    Dynamically register or update an advisor in the configuration without touching code.
    """
    data = load_config(config_path, include_overlay=False)
    advisors = data.setdefault("advisors", [])

    name = advisor_config.get("name", "").lower()
    updated = False
    for i, adv in enumerate(advisors):
        if adv.get("name", "").lower() == name:
            advisors[i] = advisor_config
            updated = True
            break

    if not updated:
        advisors.append(advisor_config)

    save_config(data, config_path)


def remove_advisor(advisor_name: str, config_path: Optional[Union[str, Path]] = None) -> bool:
    """Remove an advisor by name from the configuration."""
    data = load_config(config_path, include_overlay=False)
    advisors = data.get("advisors", [])
    target = advisor_name.lower()
    filtered = [adv for adv in advisors if adv.get("name", "").lower() != target]

    if len(filtered) != len(advisors):
        data["advisors"] = filtered
        save_config(data, config_path)
        return True
    return False


def _execute_openai_http_advisor(
    advisor: Dict[str, Any],
    prompt: str,
    context: Optional[str],
    diff: Optional[str],
    mode: str,
    timeout: int,
    *,
    call_meta: Optional[Dict[str, Any]] = None,
) -> str:
    """Query llama-server over /v1/chat/completions. Loopback only, no system proxy."""
    allowed, guard_err, _ = check_advisor_zero_payg(advisor)
    if not allowed:
        return f"[Error: {guard_err}]"
    advisor_name = advisor.get("name", "unknown")
    display_name = advisor.get("display_name", advisor_name)
    full_prompt = build_advisor_prompt(prompt, context=context, diff=diff, mode=mode)
    started = time.monotonic()
    try:
        max_tokens = int(advisor.get("max_tokens") or 1024)
    except (TypeError, ValueError):
        max_tokens = 1024
    meta = call_meta if call_meta is not None else _advisor_call_meta(advisor)
    try:
        url = llama_cpp_url() + "/v1/chat/completions"
    except ValueError as exc:
        record_advisor_call(advisor_name, mode, time.monotonic() - started, "error", len(full_prompt), call_meta=meta)
        return f"[Error calling {display_name}: {exc}]"
    budget = exceeds_context_budget(full_prompt, max_tokens=max_tokens)
    if budget:
        record_advisor_call(advisor_name, mode, time.monotonic() - started, "error", len(full_prompt), call_meta=meta)
        return f"[Error: {budget}]"
    try:
        body = json.dumps({
            "model": advisor.get("model", "qwen3:1.7b"),
            "stream": False,
            "temperature": 0.2,
            "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "user", "content": full_prompt + " /no_think"}],
        }).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            envelope = json.loads(resp.read().decode("utf-8", errors="replace"))
        usage = _extract_reported_usage_from_dict(envelope.get("usage"))
        text = str(((envelope.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
        call_meta = {**meta, **usage, "output_chars": len(text)}
        record_advisor_call(advisor_name, mode, time.monotonic() - started, "ok" if text else "empty", len(full_prompt), call_meta=call_meta)
        return AdvisorResponse(text, "ok" if text else "empty")
    except TimeoutError:
        record_advisor_call(advisor_name, mode, time.monotonic() - started, "timeout", len(full_prompt), call_meta=meta)
        return f"[Error: {display_name} timed out after {timeout}s]"
    except Exception as exc:
        record_advisor_call(advisor_name, mode, time.monotonic() - started, "error", len(full_prompt), call_meta=meta)
        return f"[Error calling {display_name}: {exc}]"


def _write_temp_prompt_file(full_prompt: str) -> str:
    prompt_fd, temp_prompt_path = tempfile.mkstemp(suffix=".txt", prefix="triad_prompt_")
    try:
        os.write(prompt_fd, full_prompt.encode("utf-8"))
    finally:
        os.close(prompt_fd)
    try:
        os.chmod(temp_prompt_path, 0o600)
    except OSError:
        pass
    return temp_prompt_path


def _unlink_if_exists(path: Optional[str]) -> None:
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except Exception:
            pass


def _interpolate_flags(
    base_flags: List[str],
    input_mode: str,
    prompt_arg: str,
    out_path: Optional[str],
    prompt_path: Optional[str],
) -> List[str]:
    resolved: List[str] = []
    for flag in base_flags:
        if out_path:
            flag = flag.replace(_OUTPUT_FILE_PLACEHOLDER, out_path)
        if input_mode == "arg":
            flag = flag.replace(_PROMPT_PLACEHOLDER, prompt_arg)
        elif input_mode == "file" and prompt_path:
            flag = flag.replace("{prompt_file}", prompt_path).replace("{prompt_dir}", str(Path(prompt_path).parent))
        resolved.append(flag)
    return resolved


def _measure_cmdline_len(resolved_bin: str, flags: List[str], fallback_len: int) -> int:
    try:
        return len(subprocess.list2cmdline([resolved_bin] + flags))
    except Exception:
        return fallback_len + 2000


def _shrink_prompt_to_argv_limit(
    resolved_bin: str,
    base_flags: List[str],
    prompt_arg: str,
    preview_out: str,
    preview_prompt: str,
    expanded_len: int,
    cmd_limit: int,
    is_batch: bool,
) -> tuple[str, Optional[str]]:
    mark = (
        " ... [Context truncated for CLI length limits] ... "
        if is_batch
        else "\n\n... [Context truncated for CLI command-line length limits] ...\n\n"
    )
    n = min(len(prompt_arg), max(200, len(prompt_arg) - (expanded_len - cmd_limit) - 500))
    while n >= 200:
        half = n // 2
        cand = prompt_arg[:half] + mark + prompt_arg[-half:]
        cand_flags = _interpolate_flags(base_flags, "arg", cand, preview_out, preview_prompt)
        cand_len = _measure_cmdline_len(resolved_bin, cand_flags, len(cand))
        if cand_len <= cmd_limit:
            return cand, None
        n = max(100, n - (cand_len - cmd_limit) - 200)
    return prompt_arg, f"[Error: Prompt and flags ({expanded_len} chars) exceed Windows argv limit ({cmd_limit}) even after context truncation]"


def _fit_windows_argv_limit(
    resolved_bin: str,
    bin_path: str,
    base_flags: List[str],
    input_mode: str,
    prompt_arg: str,
    temp_out_path: Optional[str],
    temp_prompt_path: Optional[str],
    mode: str,
    diff: Optional[str],
) -> tuple[str, Optional[str]]:
    if not (input_mode in ("arg", "file") and os.name == "nt"):
        return prompt_arg, None
    is_batch = str(resolved_bin).lower().endswith((".cmd", ".bat"))
    if is_batch and input_mode == "arg":
        if any(c in prompt_arg for c in ('&', '|', '<', '>', '^', '%', '"', '\n', '\r')):
            return prompt_arg, (
                f"[Error: Advisor binary {bin_path} is a Windows batch script (.cmd/.bat). Passing prompts containing "
                "shell metacharacters via cmd.exe argv is unsafe; configure input_mode: stdin or use a native .exe binary]"
            )
        cmd_limit = 7500
    else:
        cmd_limit = 30000

    preview_out = temp_out_path or str(Path.home() / "AppData" / "Local" / "Temp" / "triad_preview_out.txt")
    preview_prompt = temp_prompt_path or str(Path.home() / "AppData" / "Local" / "Temp" / "triad_preview_prompt.txt")
    preview_flags = _interpolate_flags(base_flags, input_mode, prompt_arg, preview_out, preview_prompt)
    expanded_len = _measure_cmdline_len(
        resolved_bin, preview_flags, len(prompt_arg) if input_mode == "arg" else len(preview_prompt)
    )
    if expanded_len <= cmd_limit:
        return prompt_arg, None
    if mode in ("review_diff", "gate") or diff or input_mode == "file":
        return prompt_arg, f"[Error: command line ({expanded_len} chars) exceeds Windows argv limit ({cmd_limit}); advisor cannot review full diff safely]"

    return _shrink_prompt_to_argv_limit(
        resolved_bin, base_flags, prompt_arg, preview_out, preview_prompt, expanded_len, cmd_limit, is_batch
    )


def _build_advisor_env(advisor: Dict[str, Any], task: Optional[str]) -> Dict[str, str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    if task:
        env["TRIAD_TASK"] = task
    else:
        env.pop("TRIAD_TASK", None)
    for k, v in advisor.get("env", {}).items():
        env[k] = expand_env_value(str(k), str(v))
    return strip_metered_env(env, advisor)


def _read_advisor_output(output_mode: str, temp_out_path: Optional[str], stdout: str) -> str:
    output = ""
    if output_mode == "file" and temp_out_path and os.path.exists(temp_out_path):
        try:
            with open(temp_out_path, "r", encoding="utf-8", errors="replace") as f:
                output = f.read()
        except Exception:
            output = ""
    return output if output.strip() else stdout


def _strip_codex_envelope(output: str) -> str:
    clean_lines = []
    capture = False
    for line in output.splitlines():
        if line.strip() == "codex":
            capture = True
            continue
        if "tokens used" in line:
            capture = False
            continue
        if capture:
            clean_lines.append(line)
    parsed = "\n".join(clean_lines).strip()
    return parsed or output


def _clean_advisor_output(advisor_name: str, output_mode: str, output: str) -> str:
    lower_name = advisor_name.lower()
    if lower_name == "claude":
        clean_lines = [
            line for line in output.splitlines()
            if "Permission allow rule" not in line and "Warning: no stdin data received" not in line
        ]
        return "\n".join(clean_lines).strip()
    if lower_name == "codex" and output_mode != "file":
        return _strip_codex_envelope(output)
    return output


def _format_nonzero_advisor_exit(
    returncode: int,
    output: str,
    stderr: str,
    advisor_name: str,
    display_name: str,
    mode: str,
    full_prompt: str,
    started: float,
    call_meta: Optional[Dict[str, Any]] = None,
    *,
    limit_patterns: Optional[dict] = None,
    host_error: bool = False,
    stdout: str = "",
) -> str:
    err_msg = "\n".join(dict.fromkeys(s for stream in (stderr, stdout, output) if (s := stream.strip())))
    limit_class, reset_at = scan_advisor_limit(returncode, stderr, output, limit_patterns, host_error=host_error, stdout=stdout)
    if limit_class:
        record_advisor_call(advisor_name, mode, time.monotonic() - started, "limit", len(full_prompt),
                            call_meta=call_meta, limit_class=limit_class)
        label = limit_class.replace("_", " ").title()
        return AdvisorResponse(f"[{display_name} {label}]: {err_msg}", "limit", limit_class, reset_at)
    record_advisor_call(advisor_name, mode, time.monotonic() - started, "error", len(full_prompt), call_meta=call_meta)
    reason = "host error envelope" if returncode == 0 else f"exit code {returncode}"
    return AdvisorResponse(f"[Error from {display_name} ({reason})]: {err_msg}", "error")


def _finalize_spawned_output(
    proc: subprocess.Popen,
    stdout: str,
    stderr: str,
    *,
    output_mode: str,
    temp_out_path: Optional[str],
    advisor_name: str,
    display_name: str,
    mode: str,
    full_prompt: str,
    started: float,
    call_meta: Optional[Dict[str, Any]],
    limit_patterns: Optional[dict] = None,
) -> str:
    output = _read_advisor_output(output_mode, temp_out_path, stdout)
    usage = _extract_cli_reported_usage(output) or _extract_cli_reported_usage(stderr)
    final_meta = {**(call_meta or {}), **usage, "output_chars": len(output)}
    host_error = proc.returncode == 0 and explicit_host_error(output, limit_patterns)
    if proc.returncode != 0 or host_error:
        return _format_nonzero_advisor_exit(
            proc.returncode, output, stderr, advisor_name, display_name, mode, full_prompt, started,
            call_meta=final_meta, limit_patterns=limit_patterns, host_error=host_error,
            stdout=stdout if stdout != output else "",
        )
    output = _clean_advisor_output(advisor_name, output_mode, output.strip())
    final_meta["output_chars"] = len(output)
    status = "ok" if output else "empty"
    record_advisor_call(
        advisor_name, mode, time.monotonic() - started, status, len(full_prompt), call_meta=final_meta
    )
    return AdvisorResponse(output, status)


def _spawn_and_wait_advisor(
    cmd: List[str],
    env: Dict[str, str],
    input_mode: str,
    output_mode: str,
    full_prompt: str,
    temp_out_path: Optional[str],
    advisor_name: str,
    display_name: str,
    mode: str,
    timeout: int,
    call_meta: Optional[Dict[str, Any]] = None,
    limit_patterns: Optional[dict] = None,
) -> str:
    started = time.monotonic()
    proc = None
    try:
        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.PIPE if input_mode == "stdin" else None,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": env,
        }
        if os.name != "nt":
            popen_kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **popen_kwargs)
        stdin_text = full_prompt if input_mode == "stdin" else None
        stdout, stderr = proc.communicate(input=stdin_text, timeout=timeout)
        return _finalize_spawned_output(
            proc,
            stdout,
            stderr,
            output_mode=output_mode,
            temp_out_path=temp_out_path,
            advisor_name=advisor_name,
            display_name=display_name,
            mode=mode,
            full_prompt=full_prompt,
            started=started,
            call_meta=call_meta,
            limit_patterns=limit_patterns,
        )
    except subprocess.TimeoutExpired:
        if proc:
            kill_process_tree(proc.pid)
        record_advisor_call(advisor_name, mode, time.monotonic() - started, "timeout", len(full_prompt), call_meta=call_meta)
        return f"[Error: {display_name} timed out after {timeout}s (process tree killed)]"
    except Exception as e:
        if proc:
            kill_process_tree(proc.pid)
        record_advisor_call(advisor_name, mode, time.monotonic() - started, "error", len(full_prompt), call_meta=call_meta)
        return f"[Error calling {display_name}: {e}]"
    finally:
        if proc:
            try:
                kill_process_tree(proc.pid)
            except Exception:
                pass


def _execute_single_advisor_raw(
    advisor: Dict[str, Any],
    prompt: str,
    context: Optional[str] = None,
    diff: Optional[str] = None,
    mode: str = "general",
    timeout: int = 120,
    *,
    task: Optional[str] = None,
    role: Optional[str] = None,
    worktree_dir: Optional[Union[str, Path]] = None,
    parent_call_id: Optional[str] = None,
    attempt: Optional[int] = None,
) -> str:
    """Execute a single advisor using its declared configuration."""
    advisor = effective_advisor(advisor, role=role)
    allowed, guard_err, _ = check_advisor_zero_payg(advisor)
    if not allowed:
        return f"[Error: {guard_err}]"
    meta = _advisor_call_meta(advisor, task=task, role=role, worktree_dir=worktree_dir,
                              parent_call_id=parent_call_id, attempt=attempt)
    if advisor.get("transport") == "openai_http":
        return _execute_openai_http_advisor(advisor, prompt, context, diff, mode, timeout, call_meta=meta)
    fallback_bin = advisor.get("fallback_binary")
    resolve_name = "ollama" if str(fallback_bin or "").lower() == "ollama" else advisor.get("name")
    bin_path = resolve_binary(advisor.get("binary_path", ""), fallback_bin, advisor_name=resolve_name)

    full_prompt = build_advisor_prompt(prompt, context=context, diff=diff, mode=mode)
    input_mode = str(advisor.get("input_mode", "stdin") or "stdin").strip().lower()
    output_mode = advisor.get("output_mode", "stdout")
    advisor_name = advisor.get("name", "unknown")
    display_name = advisor.get("display_name", advisor_name)

    if input_mode not in ("stdin", "arg", "file"):
        return f"[Error: unrecognized input_mode '{input_mode}']"

    temp_out_path = None
    if output_mode == "file":
        temp_fd, temp_out_path = tempfile.mkstemp(suffix=".txt")
        os.close(temp_fd)

    base_flags = [
        (
            f.replace("{empty_mcp}", str(DEFAULT_EMPTY_MCP))
            .replace("{triad_dir}", str(TRIAD_DIR))
            .replace("{worktree_dir}", str(worktree_dir) if worktree_dir else "{worktree_dir}")
        )
        for f in advisor.get("execution_flags", [])
    ]
    if advisor.get("model") and advisor.get("model_flag"):
        flag = advisor["model_flag"]
        if not isinstance(flag, str) or not re.fullmatch(r"--?[\w-]+", flag):
            _unlink_if_exists(temp_out_path)
            return "[Error: Invalid model flag]"
        if flag in base_flags or any(f.startswith(flag + "=") for f in base_flags):
            _unlink_if_exists(temp_out_path)
            return "[Error: Route model flag already present in execution flags]"
        # Insert before the delimiter (or trailing stdin operand), not after it.
        insert_at = base_flags.index("--") if "--" in base_flags else len(base_flags) - int(base_flags[-1:] == ["-"])
        base_flags[insert_at:insert_at] = [flag, advisor["model"]]
    resolved_bin = shutil.which(bin_path) or bin_path
    temp_prompt_path = _write_temp_prompt_file(full_prompt) if input_mode == "file" else None

    try:
        prompt_arg, argv_err = _fit_windows_argv_limit(
            resolved_bin, bin_path, base_flags, input_mode, full_prompt, temp_out_path, temp_prompt_path, mode, diff
        )
        if argv_err is not None:
            return argv_err
        cmd = [resolved_bin] + _interpolate_flags(base_flags, input_mode, prompt_arg, temp_out_path, temp_prompt_path)
        env = _build_advisor_env(advisor, task)
        return _spawn_and_wait_advisor(
            cmd, env, input_mode, output_mode, full_prompt, temp_out_path, advisor_name, display_name, mode, timeout,
            call_meta=meta, limit_patterns=advisor.get("_limit_patterns"),
        )
    finally:
        _unlink_if_exists(temp_out_path)
        _unlink_if_exists(temp_prompt_path)


class SessionSlotUnavailable(TimeoutError):
    """A live model session slot could not be acquired. This is not an advisor failure."""


class RouteInCooldown(RuntimeError):
    """The circuit opened after selection (possibly while waiting for a slot)."""


class ModelSessionLimiter:
    """
    Global concurrency gate for LLM advisory model sessions (Non-negotiable #2: never exceed 2 concurrent sessions).
    Enforces concurrency bounds both intra-process (BoundedSemaphore) and inter-process (slot file locks).

    Take slots with ``acquire()``. One advisor call takes one slot. Do not wrap a call that
    already acquires internally; that consumes both slots and stalls the second worker.
    """
    def __init__(self, max_concurrent: int = 2, timeout: float = 300.0, slot_dir: Optional[Union[str, Path]] = None):
        self.max_concurrent = max(1, min(int(max_concurrent), 2))
        self.timeout = timeout
        self._thread_semaphore = threading.BoundedSemaphore(self.max_concurrent)
        self._slot_dir = Path(slot_dir) if slot_dir is not None else Path(tempfile.gettempdir()) / "triad_session_slots"
        self._ctx_local = threading.local()

    def _lock_slot(self, fd: int) -> None:
        if os.name == "nt":
            import msvcrt
            # msvcrt.locking fails on an empty file because the locked byte is past EOF.
            if os.lseek(fd, 0, os.SEEK_END) < 1:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock_slot(self, fd: int) -> None:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)

    def _try_acquire_any_slot(self) -> Tuple[Optional[int], int, int, int, Optional[BaseException]]:
        open_failures = 0
        lock_failures = 0
        open_error: Optional[BaseException] = None
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        for idx in range(self.max_concurrent):
            slot_path = self._slot_dir / f"slot_{idx}.lock"
            try:
                fd = os.open(str(slot_path), flags, 0o600)
            except OSError as exc:
                open_failures += 1
                open_error = exc
                continue
            try:
                self._lock_slot(fd)
                return fd, idx, open_failures, lock_failures, open_error
            except (OSError, IOError):
                lock_failures += 1
                try:
                    os.close(fd)
                except Exception:
                    pass
        return None, -1, open_failures, lock_failures, open_error

    @staticmethod
    def _release_slot_fd(self_ref, slot_fd: Optional[int]) -> None:
        if slot_fd is None:
            return
        try:
            self_ref._unlock_slot(slot_fd)
        except Exception:
            pass
        try:
            os.close(slot_fd)
        except Exception:
            pass

    @contextmanager
    def acquire(self, timeout: Optional[float] = None) -> Generator[int, None, None]:
        wait_timeout = timeout if timeout is not None else self.timeout
        start_time = time.monotonic()

        if not self._thread_semaphore.acquire(timeout=wait_timeout):
            raise SessionSlotUnavailable("Timed out waiting for intra-process model session slot")

        slot_fd = None
        slot_idx = -1
        try:
            try:
                self._slot_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise SessionSlotUnavailable(f"Could not create session slot dir {self._slot_dir}: {exc}") from exc
            deadline = start_time + wait_timeout

            while slot_fd is None:
                slot_fd, slot_idx, open_failures, lock_failures, open_error = self._try_acquire_any_slot()
                if slot_fd is not None:
                    break
                if open_failures == self.max_concurrent and lock_failures == 0:
                    raise SessionSlotUnavailable(f"Could not open model session slots in {self._slot_dir}: {open_error}")
                if time.monotonic() >= deadline:
                    raise SessionSlotUnavailable("Timed out waiting for inter-process model session slot")
                if not getattr(self, "_announced_wait", False):
                    print("[Triad] Waiting for a model session slot (2 live calls max). This wait is not a model failure.", file=sys.stderr)
                    self._announced_wait = True
                time.sleep(0.05)

            yield slot_idx
        finally:
            self._release_slot_fd(self, slot_fd)
            self._thread_semaphore.release()

    def __enter__(self):
        ctx = self.acquire()
        self._ctx_local.ctx = ctx
        return ctx.__enter__()

    def __exit__(self, exc_type, exc_val, exc_tb):
        ctx = getattr(self._ctx_local, "ctx", None)
        if ctx is not None:
            self._ctx_local.ctx = None
            return ctx.__exit__(exc_type, exc_val, exc_tb)


GLOBAL_MODEL_SESSION_LIMITER = ModelSessionLimiter(max_concurrent=2)


_VERDICT_CACHE_MODES = {"review_diff", "gate", "pre_commit"}


def _resolve_cache_repo_head() -> str:
    """Return current git HEAD SHA for cache keying, or '' if not in a git repo."""
    try:
        try:
            from triad.procutil import clean_git_env
        except ImportError:
            from procutil import clean_git_env
        res = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
            env=clean_git_env(),
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def _advisor_model_signature(advisor: Dict[str, Any]) -> str:
    """Build a short config signature so model/flag changes invalidate cached replies."""
    return json.dumps(
        {
            "model": advisor.get("model") or "",
            "model_flag": advisor.get("model_flag") or "",
            "route_id": advisor.get("route_id") or "",
            "display_name": advisor.get("display_name") or "",
            "transport": advisor.get("transport") or "",
            "execution_flags": advisor.get("execution_flags") or [],
        },
        sort_keys=True,
    )


def _lookup_cached_advisor_response(
    advisor: Dict[str, Any],
    adv_name: str,
    mode: str,
    task: Optional[str],
    prompt: str,
    diff: Optional[str],
    context: Optional[str],
) -> Tuple[Optional[str], Optional[str]]:
    try:
        try:
            from triad.egress import sanitize_egress
            from triad.response_cache import cache_enabled, get_cached_response, make_cache_key
        except ImportError:
            from egress import sanitize_egress
            from response_cache import cache_enabled, get_cached_response, make_cache_key
        if not cache_enabled():
            return None, None
        repo_head = _resolve_cache_repo_head()
        if not repo_head:
            return None, None
        cache_key = make_cache_key(
            adv_name,
            mode,
            task,
            sanitize_egress(prompt or ""),
            diff=strip_diff_bloat(sanitize_egress(diff)) if diff else None,
            context=sanitize_egress(context) if context else None,
            repo_head=repo_head,
            model_sig=_advisor_model_signature(advisor),
        )
        return cache_key, get_cached_response(cache_key)
    except Exception:
        return None, None


def _store_cached_advisor_response(cache_key: Optional[str], result: str, adv_name: str, mode: str) -> None:
    if not cache_key or is_failed_advisor_response(result):
        return
    if mode in _VERDICT_CACHE_MODES and not is_approved_verdict(result):
        return
    try:
        try:
            from triad.response_cache import put_cached_response
        except ImportError:
            from response_cache import put_cached_response
        put_cached_response(cache_key, result, advisor=adv_name)
    except Exception:
        pass


def _execute_single_advisor(
    advisor: Dict[str, Any],
    prompt: str,
    context: Optional[str] = None,
    diff: Optional[str] = None,
    mode: str = "general",
    timeout: int = 120,
    track_circuit: bool = True,
    *,
    task: Optional[str] = None,
    use_cache: bool = True,
    role: Optional[str] = None,
    respect_circuit: bool = False,
    force_probe: bool = False,
    parent_call_id: Optional[str] = None,
    attempt: Optional[int] = None,
) -> str:
    adv_name = str(advisor.get("name", "")).lower()
    _is_test = str(advisor.get("role", "")).lower() == "test" or adv_name == "mock"
    cache_key: Optional[str] = None
    if _is_test:
        start_time = time.time()
        result = _execute_single_advisor_raw(
            advisor, prompt, context=context, diff=diff, mode=mode, task=task, timeout=timeout,
            parent_call_id=parent_call_id, attempt=attempt, role=role,
        )
    else:
        if respect_circuit and is_circuit_open(*advisor_circuit_args(advisor)):
            raise RouteInCooldown
        if use_cache and not force_probe:
            cache_key, cached = _lookup_cached_advisor_response(advisor, adv_name, mode, task, prompt, diff, context)
            if cached is not None:
                hit_meta = {
                    **_advisor_call_meta(advisor, task=task, role=role, parent_call_id=parent_call_id, attempt=attempt),
                    "cache_hit": True,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cached_tokens": 0,
                    "output_chars": len(cached),
                }
                record_advisor_call(adv_name, mode, 0.0, "ok", len(prompt or ""), call_meta=hit_meta)
                return AdvisorResponse(cached, "ok")
        try:
            slot_budget = (2 * float(timeout)) + 30.0
        except (TypeError, ValueError):
            slot_budget = 270.0
        try:
            with GLOBAL_MODEL_SESSION_LIMITER.acquire(timeout=slot_budget):
                if respect_circuit and is_circuit_open(*advisor_circuit_args(advisor)):
                    raise RouteInCooldown
                start_time = time.time()
                result = _execute_single_advisor_raw(
                    advisor, prompt, context=context, diff=diff, mode=mode, task=task, timeout=timeout,
                    parent_call_id=parent_call_id, attempt=attempt, role=role,
                )
                _record_circuit_outcome(advisor, result, track_circuit=track_circuit, call_start_time=start_time,
                                        force_probe=force_probe)
        except SessionSlotUnavailable as exc:
            return f"[Error: session slot unavailable: {exc}]"
    if not _is_test:
        _store_cached_advisor_response(cache_key, result, adv_name, mode)
    return result


def _probe_candidates_readiness(advisors: List[Dict[str, Any]]) -> Dict[str, Tuple[bool, str]]:
    candidates = [
        adv for adv in advisors
        if dispatch_allowed(adv) and not is_circuit_open(*advisor_circuit_args(adv))
    ]
    ready_map: Dict[str, Tuple[bool, str]] = {}
    if candidates:
        from concurrent.futures import ThreadPoolExecutor
        pool = ThreadPoolExecutor(max_workers=min(len(candidates), 6))
        try:
            futs = {advisor_circuit_args(a)[0]: pool.submit(advisor_is_ready, a) for a in candidates}
            deadline = time.monotonic() + 1.5
            for cname, fut in futs.items():
                rem = max(0.0, deadline - time.monotonic())
                try:
                    ready_map[cname] = fut.result(timeout=rem)
                except Exception as exc:
                    ready_map[cname] = (False, f"readiness probe error: {exc}")
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    return ready_map


def _effective_adv_timeout(advisor: Dict[str, Any], timeout: int) -> int:
    raw_adv_timeout = advisor.get("timeout")
    if raw_adv_timeout is None or raw_adv_timeout == "":
        return int(timeout)
    return min(int(raw_adv_timeout), int(timeout))


def _preflight_auto_advisor(
    adv: Dict[str, Any], ready_map: Dict[str, Tuple[bool, str]], skipped: List[str], skipped_pools: Dict[str, None],
) -> bool:
    keys = advisor_circuit_args(adv)
    name = keys[0]
    if not dispatch_allowed(adv):
        skipped.append(f"{name}: dispatch disabled")
        print(f"[Triad] Skipping {name} (dispatch disabled)", file=sys.stderr)
        return False
    allowed, guard_err, _ = check_advisor_zero_payg(adv)
    if not allowed:
        skipped.append(f"{name}: {guard_err}")
        print(f"[Triad Guard] Skipping {name} ({guard_err})", file=sys.stderr)
        return False
    pool = adv.get("quota_pool")
    pool_skipped = bool(pool and (pool in skipped_pools or is_pool_open(pool)))
    if pool_skipped or is_circuit_open(*keys):
        rem = int(circuit_remaining(*keys))
        reason = circuit_reason(*keys) or "cooldown"
        if pool_skipped:
            skipped_pools[pool] = None
            reason = f"pool {pool}: {reason}"
        skipped.append(f"{name}: circuit open ({reason}, {rem}s left)")
        print(f"[Triad Circuit] Skipping {name} (open: {reason}, {rem}s remaining)", file=sys.stderr)
        return False
    ready, why = ready_map.get(name, (False, "not probed"))
    if not ready:
        skipped.append(f"{name}: {why}")
        print(f"[Triad Ready] Skipping {name} ({why})", file=sys.stderr)
        return False
    return True


def _run_auto_failover_advisors(
    advisors: List[Dict[str, Any]],
    ready_map: Dict[str, Tuple[bool, str]],
    prompt: str,
    context: Optional[str],
    diff: Optional[str],
    mode: str,
    timeout: int,
    track_circuit: bool,
    task: Optional[str],
    *,
    target_family: Optional[str] = None,
    role: Optional[str] = None,
    skipped_pools: Optional[Dict[str, None]] = None,
) -> Tuple[Optional[str], List[str], List[str]]:
    fail_notes: List[str] = []
    skipped: List[str] = []
    if skipped_pools is None:
        skipped_pools = {}
    parent_call_id = uuid.uuid4().hex[:12]
    attempt_idx = 0
    for adv in advisors:
        if not _preflight_auto_advisor(adv, ready_map, skipped, skipped_pools):
            continue
        keys = advisor_circuit_args(adv)
        name = keys[0]
        if target_family and adv.get("model_family") != target_family:
            tier = "tier2_cross_family"
        else:
            tier = "primary" if attempt_idx == 0 else "tier1_same_family"
        adv_timeout = _effective_adv_timeout(adv, timeout)
        try:
            res = _execute_single_advisor(
                {**adv, "_failover_tier": tier, "_skipped_pools": list(skipped_pools)},
                prompt, context=context, diff=diff, mode=mode, timeout=adv_timeout,
                track_circuit=track_circuit, task=task, parent_call_id=parent_call_id, attempt=attempt_idx + 1,
                role=role, respect_circuit=True,
            )
        except RouteInCooldown:
            if (pool := adv.get("quota_pool")) and is_pool_open(pool):
                skipped_pools[pool] = None
            skipped.append(f"{name}: circuit opened before dispatch ({circuit_reason(*keys)}, {int(circuit_remaining(*keys))}s left)")
            continue
        attempt_idx += 1
        if not is_failed_advisor_response(res):
            if fail_notes or skipped:
                prior = "; ".join(fail_notes + skipped)
                wrapped = f"[Advisor Auto-Failover: Preceding advisors failed ({prior}). Active Advisor: {adv.get('display_name') or name}]\n\n{res}"
                return AdvisorResponse(wrapped, "ok"), fail_notes, skipped
            return res, fail_notes, skipped
        limit_class = advisor_limit_class(res)
        kind = limit_class or classify_advisor_response(res)
        if (pool := adv.get("quota_pool")) and failure_uses_pool(kind, adv.get("_cooldown_classes")):
            # Also suppress the pool if persistence is disabled or contended.
            if limit_class or is_pool_open(pool):
                skipped_pools[pool] = None
        detail = f"{limit_class}, {int(circuit_remaining(*keys))}s left" if limit_class else " ".join(res.split())[:60]
        fail_notes.append(f"{name}: {detail}")
    return None, fail_notes, skipped


def _probe_or_report_open_circuits(
    advisors: List[Dict[str, Any]],
    fail_notes: List[str],
    force_probe: bool,
    prompt: str,
    context: Optional[str],
    diff: Optional[str],
    mode: str,
    timeout: int,
    track_circuit: bool,
    *,
    task: Optional[str] = None,
    role: Optional[str] = None,
    target_family: Optional[str] = None,
    skipped_pools: Optional[Dict[str, None]] = None,
) -> Optional[str]:
    if fail_notes:
        return None
    circuit_skipped = sorted((adv for adv in advisors if is_circuit_open(*advisor_circuit_args(adv))),
                             key=lambda adv: (circuit_remaining(*advisor_circuit_args(adv)), advisor_circuit_args(adv)[0]))
    if not circuit_skipped:
        return None
    earliest_adv = circuit_skipped[0]
    keys = advisor_circuit_args(earliest_adv)
    if force_probe:
        earliest_adv = next((adv for adv in circuit_skipped if advisor_is_ready(adv)[0]), None)
        if earliest_adv is None:
            return None
        keys = advisor_circuit_args(earliest_adv)
        print(f"[Triad Circuit Fallback] Force-probing {keys[0]} (earliest cooldown)...", file=sys.stderr)
        tier = "tier2_cross_family" if earliest_adv.get("model_family") != target_family else "primary"
        res = _execute_single_advisor(
            {**earliest_adv, "_failover_tier": tier, "_skipped_pools": list(skipped_pools or {})},
            prompt, context=context, diff=diff, mode=mode, timeout=_effective_adv_timeout(earliest_adv, timeout),
            track_circuit=track_circuit, task=task, role=role, parent_call_id=uuid.uuid4().hex[:12], attempt=1,
            force_probe=True,
        )
        if not is_failed_advisor_response(res):
            return f"[Advisor Circuit Fallback: Preceding advisors in cooldown. Active Advisor: {earliest_adv.get('display_name')}]\n\n{res}"
        fail_notes.append(f"{keys[0]} (fallback): {' '.join(res.split())[:60]}")
        return None
    rem = int(circuit_remaining(*keys))
    reason = circuit_reason(*keys) or "cooldown"
    return f"[Advisor Auto-Failover Exhausted]: All ready advisors are in cooldown ({keys[0]}: {reason}, {rem}s remaining)"


def _independent_model(advisor: dict, role: Optional[str], builder_vendor: Optional[str]) -> bool:
    vendor = (builder_vendor or "").strip().lower()
    return not vendor or role not in ("reviewer", "judge") or get_advisor_vendor(advisor) not in ("", vendor)


def query_configured_advisor(
    advisor_name: str,
    prompt: str,
    context: Optional[str] = None,
    diff: Optional[str] = None,
    mode: str = "general",
    timeout: int = 120,
    config_path: Optional[Union[str, Path]] = None,
    track_circuit: bool = True,
    force_probe: bool = False,
    *,
    use_cache: bool = True,
    respect_circuit: bool = True,
    task: Optional[str] = None,
    requested_family: Optional[str] = None,
    role: Optional[str] = None,
    builder_vendor: Optional[str] = None,
) -> str:
    """
    Query an advisor defined in advisors.json by name.
    'auto' resolves a family by lane, or pins it with requested_family. A host name
    or full route ID without requested_family still explicitly selects one connector.
    For a directly selected connector, force_probe bypasses the response cache and
    open breaker. The two checks can also be disabled independently. track_circuit
    controls breaker updates, not reads.
    """
    role = role.strip().lower() if role else None
    if advisor_name.lower() == "auto" or requested_family:
        advisors = expand_advisor_routes(get_advisors(config_path=config_path))
        advisors = [adv for adv in advisors if adv.get("enabled") and dispatch_allowed(adv)
                    and not is_interactive_advisor(adv) and (test_advisors_allowed() or not is_test_advisor(adv))
                    and _independent_model(eff := effective_advisor(adv, role=role), role, builder_vendor)
                    and check_advisor_zero_payg(eff)[0]]
        if not advisors:
            return "[Error: No enabled advisors found in configuration]"

        ranked = rank_advisors_for_task(sorted(advisors, key=lambda a: a["route_id"]), task=task)
        target = requested_family.strip().lower() if requested_family else (ranked[0]["model_family"] if ranked else None)
        same_family = sorted((a for a in advisors if a["model_family"] == target), key=lambda a: (_safe_priority(a), a["route_id"]))
        advisors = same_family + [a for a in ranked if a["model_family"] != target]
        skipped_pools = {a["quota_pool"]: None for a in advisors if is_pool_open(a["quota_pool"])}
        ready_map = _probe_candidates_readiness([a for a in advisors if a["quota_pool"] not in skipped_pools])
        answer, fail_notes, skipped = _run_auto_failover_advisors(
            advisors, ready_map, prompt, context, diff, mode, timeout, track_circuit, task,
            target_family=target, role=role, skipped_pools=skipped_pools,
        )
        if answer is not None:
            return answer

        circuit_resp = _probe_or_report_open_circuits(
            advisors, fail_notes, force_probe, prompt, context, diff, mode, timeout, track_circuit,
            task=task, role=role, target_family=target, skipped_pools=skipped_pools,
        )
        if circuit_resp is not None:
            return circuit_resp

        parts = fail_notes + skipped
        detail = "; ".join(parts) if parts else "none ready"
        return f"[Advisor Auto-Failover Exhausted]: All configured advisors failed: {detail}"

    advisor = get_active_advisor(advisor_name, config_path=config_path)
    if not advisor:
        return f"[Error: Advisor '{advisor_name}' not found in configuration]"
    if not dispatch_allowed(advisor):
        return f"[Error: {advisor_name} dispatch disabled (TRIAD_GROK=0)]"
    eff = effective_advisor(advisor, role=role)
    if not _independent_model(eff, role, builder_vendor):
        return f"[Error: {advisor_name} does not provide an independent review model vendor]"
    allowed, reason, _ = check_advisor_zero_payg(eff)
    if not allowed:
        return f"[Error: {reason}]"

    named_timeout = _effective_adv_timeout(advisor, timeout)
    try:
        return _execute_single_advisor(advisor, prompt, context=context, diff=diff, mode=mode, timeout=named_timeout,
                                       track_circuit=track_circuit, task=task, role=role,
                                       respect_circuit=respect_circuit and not force_probe, force_probe=force_probe,
                                       use_cache=use_cache and not force_probe)
    except RouteInCooldown:
        keys = advisor_circuit_args(advisor)
        reason = circuit_reason(*keys)
        limit_class = "session_limit" if reason == "limit" else reason if reason in LIMIT_CLASSES else None
        return AdvisorResponse(f"[Triad Circuit Open]: {keys[0]}: {reason}, {int(circuit_remaining(*keys))}s remaining",
                               "limit" if limit_class else "error", limit_class)


if __name__ == "__main__":
    advisors = get_advisors()
    print(f"Loaded {len(advisors)} advisors from configuration:")
    for a in advisors:
        print(f"  - [{a.get('priority')}] {a.get('name')}: {a.get('display_name')} (binary: {a.get('binary_path')})")

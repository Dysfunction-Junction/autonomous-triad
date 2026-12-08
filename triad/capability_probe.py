"""Capability probe and TTL cache for advisor CLIs (`triad/capability_probe.py`).

Probes each enabled CLI lazily (only when selected for a route) and caches
supported flags and models under ``$TRIAD_STATE_DIR/capability_probes/`` with
configurable TTL. Disabled connectors are never probed. When a probe fails or
a flag is unconfirmed, callers fall back to the CLI's default behavior.
"""

# Tags: advisor, routing, cache, verification
# Links: triad/advisor_manager.py, triad/router.py, triad/paths.py
# Queries: "how are CLI flags and models probed", "where are capability probe results cached", "what happens when a capability probe fails"

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

try:
    from triad.paths import state_dir
    from triad.guard import strip_metered_env
    from triad.advisor_manager import effective_advisor, resolve_binary
except ImportError:
    from paths import state_dir
    from guard import strip_metered_env
    from advisor_manager import effective_advisor, resolve_binary

DEFAULT_PROBE_TTL_HOURS = 24.0
DEFAULT_PROBE_TIMEOUT_SECONDS = 5.0
_MAX_CAPTURE_BYTES = 65536
_SAFE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_FLAG_RE = re.compile(r"(?<![\w-])(--[a-zA-Z0-9][a-zA-Z0-9-]*|-[a-zA-Z])(?![\w-])")
_EFFORT_STEPS = ("low", "medium", "high", "max")


def probe_cache_dir(base_dir: Optional[Path] = None) -> Path:
    """Return directory for cached capability probe results."""
    return Path(base_dir) if base_dir is not None else state_dir() / "capability_probes"


def _cache_file_path(advisor_name: str, base_dir: Optional[Path] = None) -> Path:
    norm = str(advisor_name or "").strip().lower()
    if not norm or not _SAFE_NAME_RE.match(norm):
        raise ValueError(f"Invalid advisor name for probe cache: {advisor_name!r}")
    root = probe_cache_dir(base_dir)
    target = root / f"{norm}.json"
    if target.resolve().parent != root.resolve():
        raise ValueError(f"Probe cache path escapes root: {target}")
    return target


def _probe_settings(advisor: Mapping[str, Any]) -> Tuple[List[str], float, List[str]]:
    cfg = advisor.get("capability_probe")
    if not isinstance(cfg, dict):
        return ["--help"], DEFAULT_PROBE_TTL_HOURS, []
    raw_args = cfg.get("args")
    args = [str(a) for a in raw_args] if isinstance(raw_args, list) and raw_args else ["--help"]
    try:
        ttl = float(cfg.get("ttl_hours", DEFAULT_PROBE_TTL_HOURS))
    except (TypeError, ValueError):
        ttl = DEFAULT_PROBE_TTL_HOURS
    raw_exp = cfg.get("expected_flags")
    expected = [str(f) for f in raw_exp] if isinstance(raw_exp, list) else []
    return args, max(0.0, ttl), expected


def _binary_mtime_ns(binary_path: str) -> Optional[int]:
    try:
        p = Path(binary_path)
        return p.stat().st_mtime_ns if p.is_file() else None
    except OSError:
        return None


def read_cached_probe(
    advisor: Mapping[str, Any],
    *,
    base_dir: Optional[Path] = None,
    binary_sig: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return cached probe dict if present, unexpired, and matching, else None."""
    name = str(advisor.get("name") or "").strip().lower()
    if not name:
        return None
    try:
        path = _cache_file_path(name, base_dir=base_dir)
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("ok"):
        return None
    _, ttl_hours, _ = _probe_settings(advisor)
    try:
        probed_at = float(data.get("probed_at", 0.0))
    except (TypeError, ValueError):
        return None
    if ttl_hours <= 0 or (time.time() - probed_at) > (ttl_hours * 3600.0):
        return None
    if binary_sig is not None:
        for key in ("binary", "binary_mtime_ns", "args"):
            if data.get(key) != binary_sig.get(key):
                return None
    cached = dict(data)
    cached["from_cache"] = True
    return cached


def _write_probe_cache(advisor_name: str, payload: Dict[str, Any], *, base_dir: Optional[Path] = None) -> None:
    path = _cache_file_path(advisor_name, base_dir=base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    try:
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _resolve_probe_binary(eff: Mapping[str, Any]) -> Optional[str]:
    raw_bin = str(eff.get("binary_path") or "")
    fallback = eff.get("fallback_binary")
    name = str(eff.get("name") or "")
    resolved = resolve_binary(raw_bin, fallback, advisor_name=name)
    if not resolved:
        return None
    if resolved in ("python", "python3", sys.executable):
        return sys.executable
    if Path(resolved).is_file():
        return resolved
    return shutil.which(resolved)


def _run_live_probe(
    eff: Mapping[str, Any],
    resolved_bin: str,
    probe_args: List[str],
    ttl_hours: float,
    expected_flags: List[str],
    timeout: float,
) -> Dict[str, Any]:
    name = str(eff.get("name") or "").strip().lower()
    env = strip_metered_env(os.environ.copy(), eff)
    try:
        res = subprocess.run(
            [resolved_bin] + probe_args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "ok": False,
            "status": "probe_failed",
            "advisor": name,
            "binary": resolved_bin,
            "supported_flags": [],
            "confirmed_models": [],
            "from_cache": False,
            "error": str(exc),
        }

    if res.returncode != 0:
        err_detail = (res.stderr or res.stdout or f"exit code {res.returncode}").strip()[:240]
        return {
            "ok": False,
            "status": "probe_failed",
            "advisor": name,
            "binary": resolved_bin,
            "supported_flags": [],
            "confirmed_models": [],
            "from_cache": False,
            "error": f"probe exited {res.returncode}: {err_detail}",
        }

    combined = ((res.stdout or "") + "\n" + (res.stderr or ""))[:_MAX_CAPTURE_BYTES]
    flags = sorted(set(_FLAG_RE.findall(combined)))
    missing = [f for f in expected_flags if f not in flags]
    return {
        "ok": True,
        "status": "ok",
        "advisor": name,
        "binary": resolved_bin,
        "binary_mtime_ns": _binary_mtime_ns(resolved_bin),
        "args": probe_args,
        "supported_flags": flags,
        "missing_expected_flags": missing,
        "confirmed_models": [],
        "probed_at": time.time(),
        "ttl_hours": ttl_hours,
        "from_cache": False,
        "error": None,
    }


def probe_advisor_capabilities(
    advisor: Mapping[str, Any],
    *,
    force_refresh: bool = False,
    cache_only: bool = False,
    timeout: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    base_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Probe CLI flags/capabilities lazily with TTL caching."""
    name = str(advisor.get("name") or "").strip().lower()
    if not advisor.get("enabled", True):
        return {
            "ok": False,
            "status": "disabled",
            "advisor": name,
            "supported_flags": [],
            "confirmed_models": [],
            "from_cache": False,
            "error": "advisor is disabled",
        }

    eff = effective_advisor(dict(advisor))
    if eff.get("transport") == "openai_http":
        model = eff.get("model")
        return {
            "ok": True,
            "status": "http_transport",
            "advisor": name,
            "supported_flags": [],
            "confirmed_models": [model] if isinstance(model, str) and model else [],
            "from_cache": False,
            "error": None,
        }

    resolved_bin = _resolve_probe_binary(eff)
    if not resolved_bin:
        return {
            "ok": False,
            "status": "binary_missing",
            "advisor": name,
            "supported_flags": [],
            "confirmed_models": [],
            "from_cache": False,
            "error": "advisor binary not found",
        }

    probe_args, ttl_hours, expected_flags = _probe_settings(eff)
    binary_sig = {
        "binary": resolved_bin,
        "binary_mtime_ns": _binary_mtime_ns(resolved_bin),
        "args": probe_args,
    }
    if not force_refresh:
        cached = read_cached_probe(eff, base_dir=base_dir, binary_sig=binary_sig)
        if cached is not None:
            return cached

    if cache_only:
        return {
            "ok": False,
            "status": "unprobed",
            "advisor": name,
            "supported_flags": [],
            "confirmed_models": [],
            "from_cache": False,
            "error": "no cached capability probe",
        }

    result = _run_live_probe(eff, resolved_bin, probe_args, ttl_hours, expected_flags, timeout)
    if result.get("ok"):
        try:
            _write_probe_cache(name, result, base_dir=base_dir)
        except OSError:
            pass
    return result


def _escalate_effort(effort: Optional[str], strike: int) -> Tuple[Optional[str], bool]:
    if strike < 1 or not isinstance(effort, str):
        return effort, False
    norm = effort.strip().lower()
    if norm in _EFFORT_STEPS[:-1]:
        return _EFFORT_STEPS[_EFFORT_STEPS.index(norm) + 1], True
    return effort, False


def _log_probe_fallback(advisor_name: str, reason: str, probe_status: Any, log_stream: Any) -> None:
    if log_stream is not None:
        print(f"[Triad Probe] {advisor_name}: {reason}; using CLI default.", file=log_stream)
    elif probe_status in ("probe_failed", "binary_missing"):
        print(f"[Triad Probe] {advisor_name}: {reason}; using CLI default.", file=sys.stderr)


def _check_probe_confirmation(
    advisor: Mapping[str, Any],
    probe_result: Mapping[str, Any],
    req_model: Optional[str],
    eff_effort: Optional[str],
) -> Optional[str]:
    if not probe_result.get("ok"):
        return str(probe_result.get("error") or probe_result.get("status") or "probe unavailable")
    probe_cfg = advisor.get("capability_probe") if isinstance(advisor.get("capability_probe"), dict) else {}
    effort_flag = str(probe_cfg.get("effort_flag") or "--effort")
    model_flag = str(probe_cfg.get("model_flag") or "--model")
    supported = set(probe_result.get("supported_flags") or [])
    confirmed_models = set(probe_result.get("confirmed_models") or [])
    if eff_effort and effort_flag not in supported:
        return f"flag {effort_flag} not confirmed by capability probe"
    if req_model and model_flag not in supported:
        return f"flag {model_flag} not confirmed by capability probe"
    if req_model and confirmed_models and req_model not in confirmed_models:
        return f"model {req_model!r} not confirmed by capability probe"
    return None


def resolve_lane_model_and_effort(
    advisor: Mapping[str, Any],
    lane: str,
    probe_result: Mapping[str, Any],
    *,
    strike: int = 0,
    log_stream: Any = None,
) -> Dict[str, Any]:
    """Resolve model and effort for *lane*, falling back to CLI defaults if unconfirmed."""
    name = str(advisor.get("name") or "unknown")
    lanes = advisor.get("lanes") if isinstance(advisor.get("lanes"), dict) else {}
    lane_cfg = lanes.get(lane) if isinstance(lanes.get(lane), dict) else {}
    req_model = lane_cfg.get("model") if isinstance(lane_cfg.get("model"), str) else None
    req_effort = lane_cfg.get("effort") if isinstance(lane_cfg.get("effort"), str) else None
    eff_effort, escalated = _escalate_effort(req_effort, strike)

    fallback_reason = _check_probe_confirmation(advisor, probe_result, req_model, eff_effort)

    if fallback_reason is not None:
        _log_probe_fallback(name, fallback_reason, probe_result.get("status"), log_stream)
        return {
            "model": None,
            "effort": "default",
            "requested_model": req_model,
            "requested_effort": req_effort,
            "effort_escalated": False,
            "used_default": True,
            "fallback_reason": fallback_reason,
            "probe_status": probe_result.get("status"),
        }

    return {
        "model": req_model,
        "effort": eff_effort or "default",
        "requested_model": req_model,
        "requested_effort": req_effort,
        "effort_escalated": escalated,
        "used_default": eff_effort is None and req_model is None,
        "fallback_reason": None,
        "probe_status": probe_result.get("status"),
    }


__all__ = [
    "DEFAULT_PROBE_TTL_HOURS",
    "DEFAULT_PROBE_TIMEOUT_SECONDS",
    "probe_cache_dir",
    "read_cached_probe",
    "probe_advisor_capabilities",
    "resolve_lane_model_and_effort",
]

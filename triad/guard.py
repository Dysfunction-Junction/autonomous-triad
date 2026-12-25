"""Zero-PAYG guard and advisor schema validation helpers (`triad/guard.py`).

Enforces deny-by-default environment stripping for metered API keys and base-URL
overrides, validates advisor billing classes and model slugs, and provides
schema field accessors without any eager filesystem, network, or subprocess
probing at import time.
"""

# Tags: advisor, cost, routing
# Links: triad/advisor_manager.py, triad/advisors.json, triad/cli/doctor.py
# Queries: "which env vars are stripped from advisor subprocesses", "how is billing validated", "which model prefixes are refused"

from __future__ import annotations

import os
import re
import sys
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Tuple

SCHEMA_VERSION_CURRENT = 4

VALID_BILLING_CLASSES: FrozenSet[str] = frozenset({"subscription", "free_tier", "local"})
VALID_ADVISOR_ROLES: FrozenSet[str] = frozenset({"advisor", "builder", "reviewer"})

GLOBAL_DENY_API_KEYS: Tuple[str, ...] = (
    "OPENAI_API_KEY",
    "CODEX_API_KEY",
    "ANTHROPIC_API_KEY",
    "XAI_API_KEY",
    "OPENROUTER_API_KEY",
    "FEATHERLESS_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENAI_API_KEY",
    "MOONSHOT_API_KEY",
    "KIMI_API_KEY",
    "MUSE_API_KEY",
)

GLOBAL_DENY_BASE_URLS: Tuple[str, ...] = (
    "OPENAI_BASE_URL",
    "OPENAI_API_BASE",
    "ANTHROPIC_BASE_URL",
    "GOOGLE_GEMINI_BASE_URL",
)

GLOBAL_DENY_ENV: Tuple[str, ...] = GLOBAL_DENY_API_KEYS + GLOBAL_DENY_BASE_URLS
_BASE_URL_UPPER: FrozenSet[str] = frozenset(k.upper() for k in GLOBAL_DENY_BASE_URLS)

METERED_MODEL_PREFIXES: Tuple[str, ...] = ("openrouter/", "featherless/")
_TRUTHY: FrozenSet[str] = frozenset({"1", "true", "yes", "on"})

_DEFAULT_ADVISOR_API_KEYS: Dict[str, FrozenSet[str]] = {
    "claude": frozenset({"ANTHROPIC_API_KEY"}),
    "codex": frozenset({"OPENAI_API_KEY", "CODEX_API_KEY"}),
    "antigravity": frozenset({"GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_API_KEY"}),
    "grok": frozenset({"XAI_API_KEY"}),
    "kimi": frozenset({"MOONSHOT_API_KEY", "KIMI_API_KEY"}),
    "muse": frozenset({"MUSE_API_KEY"}),
}

_MISSING_BILLING_WARNED: set[str] = set()


def clear_guard_warnings() -> None:
    """Reset one-shot deprecation warnings (for tests)."""
    _MISSING_BILLING_WARNED.clear()


def is_missing_billing_enforced() -> bool:
    """Return True when missing ``billing`` should fail closed instead of warning."""
    return os.environ.get("TRIAD_STRICT_BILLING_ENFORCE", "").strip().lower() in _TRUTHY


def advisor_env_override_name(advisor_name: str, suffix: str = "ALLOW_API_KEY") -> str:
    """Build the canonical ``TRIAD_<NAME>_<SUFFIX>`` env override variable name."""
    norm = re.sub(r"[^A-Z0-9_]", "_", str(advisor_name or "").strip().upper())
    return f"TRIAD_{norm}_{suffix}"


def _is_override_enabled(advisor_name: str, suffix: str, environ: Optional[Mapping[str, str]]) -> bool:
    if not str(advisor_name or "").strip():
        return False
    source = os.environ if environ is None else environ
    var_name = advisor_env_override_name(advisor_name, suffix)
    return str(source.get(var_name, "")).strip().lower() in _TRUTHY


def is_api_key_override_enabled(advisor_name: str, environ: Optional[Mapping[str, str]] = None) -> bool:
    """Return True when ``TRIAD_<NAME>_ALLOW_API_KEY`` is truthy."""
    return _is_override_enabled(advisor_name, "ALLOW_API_KEY", environ)


def is_base_url_override_enabled(advisor_name: str, environ: Optional[Mapping[str, str]] = None) -> bool:
    """Return True when ``TRIAD_<NAME>_ALLOW_BASE_URL`` is truthy."""
    return _is_override_enabled(advisor_name, "ALLOW_BASE_URL", environ)


def get_advisor_vendor(advisor: Mapping[str, Any]) -> str:
    """Return normalized vendor identifier for an advisor."""
    raw = advisor.get("model_vendor") or advisor.get("vendor")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().lower()
    return ""


def get_advisor_roles(advisor: Mapping[str, Any]) -> Tuple[str, ...]:
    """Return normalized valid roles for an advisor, defaulting to ``('advisor',)``."""
    raw = advisor.get("roles")
    if not isinstance(raw, list):
        return ("advisor",)
    roles: List[str] = []
    for item in raw:
        if isinstance(item, str):
            norm = item.strip().lower()
            if norm in VALID_ADVISOR_ROLES and norm not in roles:
                roles.append(norm)
    return tuple(roles) if roles else ("advisor",)


def is_lazy_load(advisor: Mapping[str, Any]) -> bool:
    """Return whether an advisor connector is lazy-loaded (default True)."""
    return bool(advisor.get("lazy_load", True))


def get_advisor_deny_env(advisor: Mapping[str, Any]) -> Tuple[str, ...]:
    """Return deduplicated union of ``GLOBAL_DENY_ENV`` and advisor ``deny_env``."""
    merged: List[str] = []
    seen: set[str] = set()
    extra = advisor.get("deny_env")
    candidates = list(GLOBAL_DENY_ENV) + (list(extra) if isinstance(extra, list) else [])
    for item in candidates:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        upper = cleaned.upper()
        if cleaned and upper not in seen:
            seen.add(upper)
            merged.append(cleaned)
    return tuple(merged)


def validate_billing(advisor: Mapping[str, Any]) -> Tuple[str, Optional[str]]:
    """Validate advisor ``billing`` field.

    Returns ``("ok", None)``, ``("missing", warning_msg)``, or ``("unknown", error_msg)``.
    """
    name = str(advisor.get("name") or "unknown")
    raw = advisor.get("billing")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return (
            "missing",
            f"Advisor '{name}' is missing 'billing' (expected one of {sorted(VALID_BILLING_CLASSES)}); "
            "this will fail closed in the next release.",
        )
    if not isinstance(raw, str) or raw.strip().lower() not in VALID_BILLING_CLASSES:
        return (
            "unknown",
            f"Advisor '{name}' has invalid billing {raw!r}; expected one of {sorted(VALID_BILLING_CLASSES)}.",
        )
    return ("ok", None)


def is_metered_model_slug(model: Optional[str]) -> bool:
    """Return True if *model* targets a refused metered provider prefix."""
    if not model:
        return False
    return str(model).strip().lower().startswith(METERED_MODEL_PREFIXES)


def validate_model_slug(model: Optional[str]) -> Optional[str]:
    """Return an error message if *model* uses a refused metered prefix, else None."""
    if is_metered_model_slug(model):
        return f"Refusing metered model slug {str(model).strip()!r} (openrouter/ and featherless/ are blocked)."
    return None


def extract_advisor_models(advisor: Mapping[str, Any]) -> List[str]:
    """Collect configured model strings from top-level ``model`` and ``lanes``."""
    models: List[str] = []
    top = advisor.get("model")
    if isinstance(top, str) and top.strip():
        models.append(top.strip())
    lanes = advisor.get("lanes")
    if isinstance(lanes, dict):
        for lane_cfg in lanes.values():
            if isinstance(lane_cfg, dict):
                lane_model = lane_cfg.get("model")
                if isinstance(lane_model, str) and lane_model.strip():
                    models.append(lane_model.strip())
    return models


def _is_test_entry(advisor: Mapping[str, Any]) -> bool:
    name = str(advisor.get("name") or "").strip().lower()
    role = str(advisor.get("role") or "").strip().lower()
    return name == "mock" or role in ("test", "mock")


def _check_missing_billing(
    advisor: Mapping[str, Any],
    msg: Optional[str],
    enforce_missing_billing: Optional[bool],
    warn_stream: Any,
) -> Tuple[bool, Optional[str], Optional[str]]:
    if _is_test_entry(advisor) and enforce_missing_billing is not True:
        return (True, None, None)
    enforce = is_missing_billing_enforced() if enforce_missing_billing is None else enforce_missing_billing
    if enforce:
        return (False, msg, None)
    adv_name = str(advisor.get("name") or "unknown").lower()
    if adv_name not in _MISSING_BILLING_WARNED:
        _MISSING_BILLING_WARNED.add(adv_name)
        stream = sys.stderr if warn_stream is None else warn_stream
        print(f"[Triad Guard] {msg}", file=stream)
    return (True, None, msg)


def check_advisor_zero_payg(
    advisor: Mapping[str, Any],
    *,
    model: Optional[str] = None,
    enforce_missing_billing: Optional[bool] = None,
    warn_stream: Any = None,
) -> Tuple[bool, Optional[str], Optional[str]]:
    """Evaluate zero-PAYG policy for an advisor.

    Returns ``(allowed, error_message, warning_message)``.
    """
    if advisor.get("_alternate_route"):
        if advisor.get("zero_payg_verified") is not True or advisor.get("tos_automation_verified") is not True:
            return (False, "Alternate route requires explicit zero-PAYG and ToS verification.", None)
        if not all(isinstance(advisor.get(k), str) and advisor[k].strip() for k in ("model", "model_flag", "model_vendor", "quota_pool")):
            return (False, "Alternate route requires explicit model, model flag, model vendor and quota pool.", None)
        if not re.fullmatch(r"--?[\w-]+", advisor["model_flag"]) or advisor["model"].lstrip().startswith("-"):
            return (False, "Invalid alternate route model or flag.", None)

    for candidate in (model, advisor.get("model")):
        if isinstance(candidate, str) and candidate.strip():
            err = validate_model_slug(candidate)
            if err:
                return (False, err, None)

    status, msg = validate_billing(advisor)
    if status == "unknown":
        return (False, msg, None)
    if status == "missing" and advisor.get("_alternate_route"):
        return (False, msg, None)
    if status == "missing":
        return _check_missing_billing(advisor, msg, enforce_missing_billing, warn_stream)
    return (True, None, None)


def _exempt_api_keys(advisor: Mapping[str, Any], source_env: Mapping[str, str]) -> set[str]:
    name = str(advisor.get("name") or "").strip().lower()
    if not is_api_key_override_enabled(name, source_env):
        return set()
    raw_deny = advisor.get("deny_env")
    if isinstance(raw_deny, list):
        own_keys = {
            item.strip().upper()
            for item in raw_deny
            if isinstance(item, str) and item.strip() and item.strip().upper() not in _BASE_URL_UPPER
        }
        if own_keys:
            return own_keys
    if name in _DEFAULT_ADVISOR_API_KEYS:
        return set(_DEFAULT_ADVISOR_API_KEYS[name])
    return set()


def strip_metered_env(
    env: Mapping[str, str],
    advisor: Mapping[str, Any],
    *,
    host_environ: Optional[Mapping[str, str]] = None,
) -> Dict[str, str]:
    """Return a copy of *env* with all metered API keys and base-URL overrides stripped."""
    source_env = os.environ if host_environ is None else host_environ
    deny_upper = {k.upper() for k in get_advisor_deny_env(advisor)}
    if advisor.get("_alternate_route"):
        # Host-level exceptions must never enable metered fallback on another model.
        return {k: v for k, v in env.items() if k.upper() not in deny_upper}
    exempt = _exempt_api_keys(advisor, source_env)
    name = str(advisor.get("name") or "").strip().lower()
    if is_base_url_override_enabled(name, source_env):
        exempt |= _BASE_URL_UPPER
    blocked = deny_upper - exempt
    return {k: v for k, v in env.items() if k.upper() not in blocked}


def find_present_denied_env(env: Mapping[str, str], advisor: Mapping[str, Any]) -> List[str]:
    """Return sorted list of non-empty denied env var names present in *env*."""
    deny_upper = {k.upper() for k in get_advisor_deny_env(advisor)}
    found = [k for k, v in env.items() if k.upper() in deny_upper and str(v or "").strip()]
    return sorted(found)


__all__ = [
    "SCHEMA_VERSION_CURRENT",
    "VALID_BILLING_CLASSES",
    "VALID_ADVISOR_ROLES",
    "GLOBAL_DENY_API_KEYS",
    "GLOBAL_DENY_BASE_URLS",
    "GLOBAL_DENY_ENV",
    "METERED_MODEL_PREFIXES",
    "clear_guard_warnings",
    "is_missing_billing_enforced",
    "advisor_env_override_name",
    "is_api_key_override_enabled",
    "is_base_url_override_enabled",
    "get_advisor_vendor",
    "get_advisor_roles",
    "is_lazy_load",
    "get_advisor_deny_env",
    "validate_billing",
    "is_metered_model_slug",
    "validate_model_slug",
    "extract_advisor_models",
    "check_advisor_zero_payg",
    "strip_metered_env",
    "find_present_denied_env",
]

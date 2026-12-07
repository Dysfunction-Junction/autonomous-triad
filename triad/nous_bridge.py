#!/usr/bin/env python3
"""
Autonomous Multi-Agent Triad: Nous Research Bridge (triad/nous_bridge.py).
Zero-cost advisory inference via the Nous Portal API, using task-aware free
model cascades (see TASK_MODEL_CASCADES) with automatic 429/empty-content
failover across each cascade. Worst case is len(cascade) sequential HTTP
calls, each up to `timeout` seconds — not sub-second.
- Reads the Nous OAuth bearer token from Hermes auth.json or NOUS_API_KEY.
- Integrates into advisor_manager.py and advisors.json as the "nous" advisor.
"""

# Tags: nous, routing, cost
# Links: triad/advisor_manager.py, triad/cli/doctor.py
# Queries: "which nous models are tried and in what order", "what is the per-model timeout", "when does the free cascade fall through"

import sys
import os
import re
import json
import time
import math
import threading
import urllib.request
import urllib.error
from pathlib import Path
from typing import Optional, Tuple, List

def _default_hermes_home() -> Path:
    # Path components, not a raw "~\..." string -- os.path.expanduser only
    # expands "~" when it's followed by "/" or end-of-string, so a literal
    # "~\AppData\..." never expands on POSIX and yields a broken relative path.
    return Path.home() / "AppData" / "Local" / "hermes"


_hermes_home_env = os.environ.get("HERMES_HOME")
if _hermes_home_env:
    HERMES_HOME = Path(os.path.expanduser(_hermes_home_env))
else:
    HERMES_HOME = _default_hermes_home()
AUTH_FILE = HERMES_HOME / "auth.json"
INFERENCE_URL = "https://inference-api.nousresearch.com/v1/chat/completions"

_MODEL_SOLAR_MINI4 = "upstage/solar-mini4:free"
_MODEL_LONGCAT = "meituan/longcat-2.5:free"
_MODEL_HY4_FLASH = "tencent/hy4-flash:free"
_MODEL_STEP_FLASH = "stepfun/step-3.7-flash:free"

# Task-specific prioritized free model cascades:
# Directs each query to the best model for that specific job, with automatic cascading failover
TASK_MODEL_CASCADES = {
    "coding": [
        _MODEL_SOLAR_MINI4,          # Nous 4 free cascade lead
        _MODEL_LONGCAT,              # Fast long-context free fallback
        _MODEL_HY4_FLASH,            # Free flash fallback
        _MODEL_STEP_FLASH,           # General flash fallback
    ],
    "architecture": [
        _MODEL_SOLAR_MINI4,          # Nous 4 free cascade lead
        _MODEL_LONGCAT,              # Long-context structural critique
        _MODEL_HY4_FLASH,            # Free flash fallback
        _MODEL_STEP_FLASH,
    ],
    "reasoning": [
        _MODEL_SOLAR_MINI4,          # Nous 4 free cascade lead
        _MODEL_LONGCAT,              # Deep reasoning fallback
        _MODEL_HY4_FLASH,
        _MODEL_STEP_FLASH,
    ],
    "scraping": [
        _MODEL_SOLAR_MINI4,
        _MODEL_HY4_FLASH,
        _MODEL_LONGCAT,
        _MODEL_STEP_FLASH,
    ],
    "browsing": [
        _MODEL_SOLAR_MINI4,
        _MODEL_HY4_FLASH,
        _MODEL_LONGCAT,
        _MODEL_STEP_FLASH,
    ],
    "mobile": [
        _MODEL_SOLAR_MINI4,
        _MODEL_HY4_FLASH,
        _MODEL_LONGCAT,
        _MODEL_STEP_FLASH,
    ],
    "micro": [
        _MODEL_HY4_FLASH,
        _MODEL_SOLAR_MINI4,
        _MODEL_LONGCAT,
    ],
    "sync": [
        _MODEL_SOLAR_MINI4,
        _MODEL_HY4_FLASH,
        _MODEL_LONGCAT,
    ],
    "general": [
        _MODEL_SOLAR_MINI4,          # Nous 4 free cascade lead
        _MODEL_LONGCAT,
        _MODEL_HY4_FLASH,
        _MODEL_STEP_FLASH,
    ],
}


_MODE_CATEGORY_MAP = {
    "review_diff": "coding",
    "debug": "coding",
    "gate": "coding",
    "coding": "coding",
    "architect": "architecture",
    "consult": "architecture",
    "architecture": "architecture",
    "scraping": "scraping",
    "scrape": "scraping",
    "browsing": "browsing",
    "browse": "browsing",
    "reasoning": "reasoning",
    "logic": "reasoning",
    "micro": "micro",
    "sync": "sync",
}

_PROMPT_KEYWORD_CATEGORIES = (
    ("scraping", ("scrape", "scraping", "extract table", "parse html", "dom traversal", "html dump", "crawl", "soup")),
    ("browsing", ("browse", "file tree", "find file", "locate path", "directory tree", "where is file")),
    ("reasoning", ("formal proof", "state machine", "deadlock", "race condition", "invariant proof", "recurrence")),
    ("architecture", ("architecture", "system design", "schema", "scalability", "tradeoff", "consensus")),
    ("mobile", ("phone", "android", "screen", "sms", "notification", "battery", "relay")),
)


def detect_task_category(prompt: str, mode: Optional[str] = None, task: Optional[str] = None) -> str:
    """Classifies prompt into task category to select the optimal free model."""
    env_task = os.environ.get("TRIAD_TASK", "").strip().lower()
    candidate_task = (task or env_task).lower()
    if candidate_task and candidate_task not in ("general", "auto") and candidate_task in TASK_MODEL_CASCADES:
        return candidate_task

    if mode in _MODE_CATEGORY_MAP:
        return _MODE_CATEGORY_MAP[mode]

    p_lower = prompt.lower()
    # Code diffs, compiler diagnostics, and bug remediation take precedence
    if any(k in p_lower for k in ("diff --git", "traceback (most recent call last)", "syntaxerror", "typeerror", "referenceerror")) or re.search(r"```(?:python|py|ts|tsx|js|jsx)\b", p_lower):
        return "coding"
    if re.search(r"\b(?:debug|bug|patch|refactor|compil)\w*", p_lower) or any(k in p_lower for k in ("unittest", "pytest", "nullpointer")):
        return "coding"
    if re.search(r"^\s*(def|class|import)\s", prompt, re.M):
        return "coding"
    for category, keywords in _PROMPT_KEYWORD_CATEGORIES:
        if any(k in p_lower for k in keywords):
            return category
    return candidate_task if candidate_task in TASK_MODEL_CASCADES else "general"


def get_nous_token() -> Optional[str]:
    """Retrieve Nous API token from environment or Hermes auth.json."""
    env_token = os.environ.get("NOUS_API_KEY")
    if env_token and env_token.strip():
        return env_token.strip()

    if AUTH_FILE.exists():
        try:
            with open(AUTH_FILE, "r", encoding="utf-8", errors="replace") as f:
                data = json.load(f)
            nous_auth = data.get("providers", {}).get("nous", {})
            # Validate each candidate before accepting it -- a whitespace-only
            # or non-string agent_key must not shadow a valid access_token.
            for key in ("agent_key", "access_token"):
                token = nous_auth.get(key)
                if isinstance(token, str) and token.strip():
                    return token.strip()
        except Exception:
            pass
    return None


_MODEL_COOLDOWNS: dict = {}  # candidate_model -> monotonic_expiry
_COOLDOWN_LOCK = threading.Lock()


def is_model_on_cooldown(model_name: str) -> bool:
    with _COOLDOWN_LOCK:
        expiry = _MODEL_COOLDOWNS.get(model_name, 0.0)
        return time.monotonic() < expiry


def record_model_cooldown(model_name: str, seconds: float = 60.0) -> None:
    with _COOLDOWN_LOCK:
        _MODEL_COOLDOWNS[model_name] = time.monotonic() + seconds


def clear_model_cooldowns() -> None:
    with _COOLDOWN_LOCK:
        _MODEL_COOLDOWNS.clear()


def partition_by_cooldown(models: List[str]) -> Tuple[List[str], List[str]]:
    """Atomically partition candidate models into (fresh, cooling) under lock."""
    now = time.monotonic()
    with _COOLDOWN_LOCK:
        cool = {m for m in models if _MODEL_COOLDOWNS.get(m, 0.0) > now}
    fresh = [m for m in models if m not in cool]
    cooling = [m for m in models if m in cool]
    return fresh, cooling


def is_free_nous_model(model: str) -> bool:
    """Return True if *model* is an explicit ``:free`` Nous Portal slug."""
    return bool(model) and str(model).strip().endswith(":free")


def nous_paid_allowed() -> bool:
    """Return True only when the owner explicitly sets NOUS_ALLOW_PAID=1."""
    return os.environ.get("NOUS_ALLOW_PAID", "").strip().lower() in ("1", "true", "yes", "on")


def validate_nous_model_pin(model: str) -> str:
    """Refuse metered provider prefixes and non-``:free`` Nous model pins unless NOUS_ALLOW_PAID=1."""
    cleaned = str(model or "").strip()
    if cleaned:
        try:
            from triad.guard import validate_model_slug
        except ImportError:
            from guard import validate_model_slug
        metered_err = validate_model_slug(cleaned)
        if metered_err:
            raise ValueError(metered_err)
    if cleaned and not is_free_nous_model(cleaned) and not nous_paid_allowed():
        raise ValueError(f"Refusing non-free Nous model pin {cleaned!r}; set NOUS_ALLOW_PAID=1 to override")
    return cleaned


def _select_nous_models(model: Optional[str], task_category: str) -> List[str]:
    cascade = TASK_MODEL_CASCADES.get(task_category, TASK_MODEL_CASCADES["general"])
    models_to_try: List[str] = []
    pinned: List[str] = []
    if model:
        validated = validate_nous_model_pin(model)
        models_to_try.append(validated)
        pinned.append(validated)
    env_model = os.environ.get("NOUS_MODEL")
    if env_model and env_model not in models_to_try:
        validated_env = validate_nous_model_pin(env_model)
        models_to_try.append(validated_env)
        pinned.append(validated_env)
    for m in cascade:
        if m not in models_to_try:
            models_to_try.append(m)
    rest = [m for m in models_to_try if m not in pinned]
    fresh, cooling = partition_by_cooldown(rest)
    return pinned + fresh + cooling


def _parse_retry_after_seconds(err: urllib.error.HTTPError) -> float:
    retry_after_hdr = err.headers.get("Retry-After") if (hasattr(err, "headers") and err.headers) else None
    if not retry_after_hdr:
        return 60.0
    try:
        val = float(retry_after_hdr)
        if math.isfinite(val):
            return min(max(val, 1.0), 300.0)
    except (ValueError, TypeError):
        pass
    return 60.0


def _handle_nous_http_error(
    err: urllib.error.HTTPError, candidate_model: str, task_category: str
) -> Tuple[str, bool, Optional[str]]:
    """Return (last_error, is_rate_limited, fatal_auth_message_or_none)."""
    err_body = ""
    try:
        err_body = err.read().decode("utf-8")
    except Exception:
        pass
    err_body = " ".join(err_body.split())[:300]
    last_error = f"HTTP {err.code}: {err_body or err.reason}"
    if err.code == 429:
        record_model_cooldown(candidate_model, seconds=_parse_retry_after_seconds(err))
        return last_error, True, None
    if err.code >= 500:
        record_model_cooldown(candidate_model, seconds=30.0)
    elif err.code in (401, 403):
        last_error = f"HTTP {err.code}: auth rejected ({err_body or err.reason})"
        print(f"[Nous Failover] Auth rejected ({last_error}); aborting cascade early.", file=sys.stderr)
        return last_error, False, f"Nous auth failed: {last_error}"
    print(f"[Nous Failover] Model {candidate_model} unavailable ({last_error}). Falling back to next free model in {task_category} cascade...", file=sys.stderr)
    return last_error, False, None


def _extract_nous_content(res_data: dict, candidate_model: str, task_category: str) -> Tuple[bool, str]:
    choices = res_data.get("choices", [])
    if choices:
        finish_reason = choices[0].get("finish_reason")
        content = ((choices[0].get("message") or {}).get("content") or "").strip()
        if content and finish_reason != "length":
            with _COOLDOWN_LOCK:
                _MODEL_COOLDOWNS.pop(candidate_model, None)
            return True, content
        err = f"truncated response (finish_reason=length) from {candidate_model}" if content else f"empty content from {candidate_model}"
    else:
        err = f"no choices in response from {candidate_model}"
    print(f"[Nous Failover] Model {candidate_model} response unusable ({err}). Falling back to next free model in {task_category} cascade...", file=sys.stderr)
    return False, err


def _attempt_nous_model(
    candidate_model: str,
    prompt: str,
    token: str,
    attempt_timeout: float,
    task_category: str,
) -> Tuple[bool, str, bool, bool]:
    """Attempt one model. Returns (ok, content_or_err, rate_limited, abort_cascade)."""
    payload = {
        "model": candidate_model,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are an expert AI software architect and code reviewer on the Autonomous Triad Advisory Council. "
                    "Provide dense, direct, technically rigorous analysis and exact code snippets with zero conversational filler."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
    }
    req = urllib.request.Request(
        INFERENCE_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "Autonomous-Triad/3.0",
        },
    )
    try:
        # B310 suppressed below: INFERENCE_URL is a hardcoded https:// constant, no injection surface
        with urllib.request.urlopen(req, timeout=attempt_timeout) as response:  # nosec B310
            res_data = json.loads(response.read().decode("utf-8"))
        ok, content_or_err = _extract_nous_content(res_data, candidate_model, task_category)
        return ok, content_or_err, False, False
    except urllib.error.HTTPError as e:
        last_error, is_rl, auth_msg = _handle_nous_http_error(e, candidate_model, task_category)
        if auth_msg is not None:
            return False, auth_msg, False, True
        if is_rl:
            print(f"[Nous Failover] Model {candidate_model} unavailable ({last_error}). Falling back to next free model in {task_category} cascade...", file=sys.stderr)
        return False, last_error, is_rl, False
    except urllib.error.URLError as e:
        last_error = f"network error: {e.reason}"
        record_model_cooldown(candidate_model, seconds=15.0)
        print(f"[Nous Failover] Model {candidate_model} network error ({last_error}). Falling back to next free model in {task_category} cascade...", file=sys.stderr)
        return False, last_error, False, False
    except Exception as e:
        last_error = str(e)
        print(f"[Nous Failover] Model {candidate_model} failed ({last_error}). Falling back to next free model in {task_category} cascade...", file=sys.stderr)
        return False, last_error, False, False


def _run_nous_cascade(
    models_to_try: List[str],
    prompt: str,
    token: str,
    timeout: int,
    budget_seconds: float,
    task_category: str,
) -> Tuple[bool, str, str, bool]:
    last_error = ""
    attempted_count = 0
    rate_limited_count = 0
    deadline = time.monotonic() + budget_seconds
    for candidate_model in models_to_try:
        remaining = deadline - time.monotonic()
        if remaining < 2:
            last_error = last_error or "wall-clock budget exhausted before all models were attempted"
            break
        attempted_count += 1
        ok, msg, is_rl, abort = _attempt_nous_model(
            candidate_model, prompt, token, min(timeout, remaining), task_category
        )
        if ok:
            return True, msg, candidate_model, False
        if abort:
            return False, msg, "", False
        last_error = msg
        if is_rl:
            rate_limited_count += 1

    all_rate_limited = attempted_count > 0 and rate_limited_count == attempted_count
    verdict = "a rate limit" if all_rate_limited else "an error"
    return False, f"All Nous models hit {verdict} in {task_category} cascade. Last error: {last_error}", "", all_rate_limited


def query_nous(
    prompt: str,
    model: Optional[str] = None,
    mode: Optional[str] = None,
    timeout: int = 45,
    budget_seconds: float = 100.0,  # wall-clock ceiling, stays under advisor_manager's 120s subprocess timeout
    *,
    task: Optional[str] = None,
) -> Tuple[bool, str, str, bool]:
    """
    Query Nous Portal API with task-aware optimal model routing and automatic cascading failover.
    Returns: (success, content_or_error, model_used, all_rate_limited)
    `all_rate_limited` is True only when every attempted model failed with HTTP 429 --
    callers (main()) use this to decide whether to signal a rate-limit verdict, instead
    of re-parsing the error string.
    """
    token = get_nous_token()
    if not token:
        return False, "Error: No Nous credentials found (checked NOUS_API_KEY and Hermes auth.json)", "", False

    try:
        from triad.egress import sanitize_egress
    except ImportError:
        from egress import sanitize_egress
    prompt = sanitize_egress(prompt)

    task_category = detect_task_category(prompt, mode=mode, task=task)
    try:
        models_to_try = _select_nous_models(model, task_category)
    except ValueError as exc:
        return False, f"Error: {exc}", model or os.environ.get("NOUS_MODEL") or "", False

    return _run_nous_cascade(models_to_try, prompt, token, timeout, budget_seconds, task_category)


def main():
    # Ensure UTF-8 I/O — scoped to CLI entry so importing this module (e.g. from
    # triad_engine.py's cmd_doctor) doesn't reconfigure the importer's own streams.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")

    import argparse
    parser = argparse.ArgumentParser(description="Nous Research Portal Bridge")
    parser.add_argument("prompt", nargs="?", default="", help="Prompt text")
    parser.add_argument("--mode", default=None, help="Query mode (review_diff, debug, architect, etc.)")
    parser.add_argument("--task", default=None, help="Task profile (architecture, reasoning, scraping, browsing, etc.)")
    parser.add_argument("--model", default=None, help="Explicit model override")
    args, _ = parser.parse_known_args()

    prompt = args.prompt
    if not prompt:
        prompt = sys.stdin.read().strip()

    if not prompt:
        print("Error: Empty prompt provided to nous_bridge", file=sys.stderr)
        sys.exit(1)

    success, result, _, all_rate_limited = query_nous(prompt, model=args.model, mode=args.mode, task=args.task)
    if success:
        print(result)
        sys.exit(0)
    elif all_rate_limited:
        # Printed to stdout (not stderr) so advisor_manager.py's existing
        # "rate limit" in output.lower() check recognizes this as a session
        # limit without any change to that shared classifier.
        print(f"[Nous Rate Limit]: {result}")
        sys.exit(1)
    else:
        print(f"[Nous Error]: {result}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

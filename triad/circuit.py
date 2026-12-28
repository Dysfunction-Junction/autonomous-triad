"""
Persistent advisor circuit breaker.

When Claude (or any advisor) hits a session/rate limit, the next ``triad review``
used to wait the full subprocess timeout (often 120s) before failing over.
This module records the failure and skips that advisor until the cooldown
expires, turning the common "Claude is rate-limited" case from a two-minute
hang into an instant skip.

State is shared across the repo checkout and the ``~/.agents/triad`` install
so a limit discovered by ``triad doctor`` is visible to ``triad gate`` and
the ambient HTTP daemon.

Disable with ``TRIAD_CIRCUIT=0``. Override the state file with
``TRIAD_CIRCUIT_PATH``. Cooldown lengths: ``TRIAD_CIRCUIT_LIMIT_SECONDS``
(session, default 1800), ``TRIAD_CIRCUIT_RATE_LIMIT_SECONDS`` (300),
``TRIAD_CIRCUIT_WEEKLY_LIMIT_SECONDS`` (21600), ``TRIAD_CIRCUIT_ERROR_SECONDS`` (45),
and ``TRIAD_CIRCUIT_TIMEOUT_SECONDS`` (90).
"""

# Tags: advisor, failover
# Links: triad/advisor_manager.py
# Queries: "when is an advisor marked unhealthy", "how long does the breaker stay open", "what does auto-failover skip"

from __future__ import annotations

import json
import os
import sys
import time
import tempfile
import threading
import contextlib
from pathlib import Path
from typing import Any, Dict, Optional

_CIRCUIT_LOCK = threading.RLock()


def _try_lock_fd(lock_fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(lock_fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_and_close_fd(lock_fd: Optional[int], acquired: bool) -> None:
    if acquired and lock_fd is not None:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock_fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except Exception:
            pass
    if lock_fd is not None:
        try:
            os.close(lock_fd)
        except Exception:
            pass


@contextlib.contextmanager
def _interprocess_file_lock(timeout: float = 2.0):
    lock_path = circuit_state_path().with_suffix(".lock")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    lock_fd = None
    acquired = False
    deadline = time.time() + timeout
    try:
        lock_fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o666)
        while time.time() < deadline:
            try:
                _try_lock_fd(lock_fd)
                acquired = True
                break
            except (IOError, OSError):
                time.sleep(0.02)
    except Exception:
        acquired = False

    try:
        yield acquired
    finally:
        _unlock_and_close_fd(lock_fd, acquired)

_COOLDOWN_DEFAULTS = {
    "rate_limit": (300, 1, "TRIAD_CIRCUIT_RATE_LIMIT_SECONDS"),
    "session_limit": (1800, 1, "TRIAD_CIRCUIT_LIMIT_SECONDS"),
    "weekly_limit": (21600, 1, "TRIAD_CIRCUIT_WEEKLY_LIMIT_SECONDS"),
    "error": (45, 2, "TRIAD_CIRCUIT_ERROR_SECONDS"),
    "timeout": (90, 2, "TRIAD_CIRCUIT_TIMEOUT_SECONDS"),
    "empty": (45, 2, "TRIAD_CIRCUIT_ERROR_SECONDS"),
}
POOL_LIMIT_CLASSES = frozenset({"session_limit", "weekly_limit"})
LIMIT_CLASSES = POOL_LIMIT_CLASSES | {"rate_limit"}
MAX_RESET_SECONDS = 604800


def _canonical_kind(kind: str) -> str:
    return "session_limit" if kind == "limit" else kind if kind in _COOLDOWN_DEFAULTS else "error"


def default_route_id(name: str) -> str:
    """Legacy advisor-name API refers to the native route, never all routes on a host."""
    name = name.lower()
    if ":" in name:
        return name
    return f"{name}:{'gemini' if name == 'antigravity' else name}"


def default_quota_pool(name: str) -> str:
    return f"pool_{name.lower()}_default"


def circuits_enabled() -> bool:
    return os.environ.get("TRIAD_CIRCUIT", "1").strip().lower() not in ("0", "false", "no", "off")


def _circuit_override_path() -> Optional[Path]:
    override = os.environ.get("TRIAD_CIRCUIT_PATH", "").strip()
    if not override:
        return None
    return Path(os.path.expanduser(os.path.expandvars(override)))


_CIRCUIT_STATE_FILENAME = "circuit_state.json"


def circuit_state_path() -> Path:
    """Write path. ``TRIAD_CIRCUIT_PATH`` wins; otherwise ``$TRIAD_STATE_DIR/circuit_state.json``."""
    override = _circuit_override_path()
    if override is not None:
        return override
    try:
        from triad.paths import write_state_file
    except ImportError:
        from paths import write_state_file
    return write_state_file(_CIRCUIT_STATE_FILENAME)


def circuit_read_path() -> Path:
    """Read path. Uses the legacy file only when the new file is absent and no override is set."""
    override = _circuit_override_path()
    if override is not None:
        return override
    try:
        from triad.paths import read_state_file
    except ImportError:
        from paths import read_state_file
    return read_state_file(
        _CIRCUIT_STATE_FILENAME,
        Path.home() / ".agents" / "triad" / "logs" / _CIRCUIT_STATE_FILENAME,
    )


def _class_config(kind: str, classes: Optional[dict]) -> dict:
    block = (classes or {}).get(_canonical_kind(kind))
    return block if isinstance(block, dict) else {}


def _config_int(block: dict, key: str, default: int, minimum: int = 0) -> int:
    value = block.get(key)
    return value if type(value) is int and value >= minimum else default


def cooldown_seconds(kind: str, classes: Optional[dict] = None) -> int:
    seconds, _, env_name = _COOLDOWN_DEFAULTS[_canonical_kind(kind)]
    block = _class_config(kind, classes)
    configured_env = block.get("env_override", env_name)
    raw = os.environ.get(configured_env, "").strip() if isinstance(configured_env, str) and configured_env else ""
    if raw.isdigit():
        return int(raw)
    return _config_int(block, "seconds", seconds)


def failure_uses_pool(kind: str, classes: Optional[dict] = None) -> bool:
    scope = _class_config(kind, classes).get("scope")
    if scope in ("route", "pool"):
        return scope == "pool"
    return _canonical_kind(kind) in POOL_LIMIT_CLASSES



def _empty_state() -> dict:
    return {"schema_version": 2, "routes": {}, "pools": {}}


def _as_v2(data: dict) -> dict:
    state = _empty_state()
    if data.get("schema_version") == 2:
        for section in ("routes", "pools"):
            entries = data.get(section)
            if isinstance(entries, dict):
                state[section] = {k: v for k, v in entries.items() if isinstance(v, dict)}
        return state
    for name, raw in data.items():
        if not isinstance(raw, dict):
            continue
        route_id = default_route_id(name)
        entry = dict(raw)
        if entry.get("state") == "open" and entry.get("reason") == "limit":
            entry.update(limit_class="session_limit", reset_at_source="default_cooldown")
            state["pools"][default_quota_pool(name)] = {**entry, "reason": "session_limit", "tripped_by": route_id}
        state["routes"][route_id] = entry
    return state


def _load_unlocked(path: Path) -> Dict[str, Any]:
    try:
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return _as_v2(data)
    except Exception:
        pass
    return _empty_state()


def _save_unlocked(path: Path, data: Dict[str, Any]) -> None:
    tmp_path = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        tmp_path = Path(tmp)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        replaced = False
        for i in range(5):
            try:
                os.replace(str(tmp_path), str(path))
                replaced = True
                break
            except PermissionError:
                time.sleep(0.02 * (i + 1))
        if not replaced and tmp_path.exists():
            tmp_path.unlink()
    except Exception:
        if tmp_path and tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass


def _load() -> Dict[str, Any]:
    # Writes are atomic via tempfile + os.replace; lockless reads eliminate
    # multi-round-trip lock contention on status and routing checks.
    with _CIRCUIT_LOCK:
        return _load_unlocked(circuit_read_path())


def _save(data: Dict[str, Any]) -> None:
    with _CIRCUIT_LOCK, _interprocess_file_lock() as acquired:
        if not acquired:
            return
        _save_unlocked(circuit_state_path(), data)


def _entry_open(entry: Dict[str, Any], now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    try:
        return float(entry.get("until", 0) or 0) > now
    except (TypeError, ValueError):
        return False


def _expiry(entry: dict) -> float:
    try:
        return float(entry.get("until") or 0)
    except (TypeError, ValueError):
        return 0.0


def _route_entry(state: dict, advisor_name: str, quota_pool: Optional[str]) -> dict:
    route = state["routes"].get(default_route_id(advisor_name), {})
    if quota_pool is None and ":" not in advisor_name:
        quota_pool = default_quota_pool(advisor_name)
    pool = state["pools"].get(quota_pool, {})
    return pool if _entry_open(pool) and _expiry(pool) > _expiry(route) else route


def is_pool_open(quota_pool: str) -> bool:
    return bool(quota_pool and circuits_enabled() and _entry_open(_load()["pools"].get(quota_pool, {})))


def is_circuit_open(advisor_name: str, quota_pool: Optional[str] = None) -> bool:
    """True when the route or its quota pool is in cooldown."""
    return bool(advisor_name and circuits_enabled() and _entry_open(_route_entry(_load(), advisor_name, quota_pool)))


def circuit_remaining(advisor_name: str, quota_pool: Optional[str] = None) -> float:
    if not circuits_enabled() or not advisor_name:
        return 0.0
    return max(0.0, _expiry(_route_entry(_load(), advisor_name, quota_pool)) - time.time())


def circuit_reason(advisor_name: str, quota_pool: Optional[str] = None) -> str:
    entry = _route_entry(_load(), advisor_name or "", quota_pool)
    reason = entry.get("limit_class") if ":" in (advisor_name or "") else None
    return str(reason or entry.get("reason") or "")


def record_success(advisor_name: str, track_circuit: bool = True, call_start_time: Optional[float] = None,
                   *, quota_pool: Optional[str] = None, force_probe: bool = False) -> None:
    """Close the circuit and reset the failure streak."""
    if not circuits_enabled() or not advisor_name or not track_circuit:
        return
    key = default_route_id(advisor_name)
    path = circuit_state_path()
    with _CIRCUIT_LOCK, _interprocess_file_lock() as acquired:
        if not acquired:
            print(f"[Triad Circuit Warning] Could not acquire circuit lock to record success for {advisor_name}; skipping update", file=sys.stderr)
            return  # Skip best-effort update on contention; never mutate unlocked
        data = _load_unlocked(circuit_read_path())
        routes = data["routes"]
        prev = routes.get(key, {})

        now = time.time()
        call_start = call_start_time if call_start_time is not None else now
        prev_fail_start = float(prev.get("last_failure_start") or prev.get("last_failure") or 0)
        prev_success_start = float(prev.get("last_success_start") or prev.get("last_success") or 0)
        if call_start_time is not None and prev_success_start > call_start:
            return

        # Stale completion protection:
        # A success is stale if a newer request that started AFTER this success has already failed.
        is_stale_for_failure = (
            call_start_time is not None
            and prev_fail_start > call_start
        )
        legacy_reset = ":" not in advisor_name and prev.get("reason") == "limit"
        preserve_quota = prev.get("limit_class") in POOL_LIMIT_CLASSES and not (legacy_reset or force_probe)
        if _entry_open(prev, now) and (is_stale_for_failure or preserve_quota):
            return  # A success cannot clear a quota reset deadline or a newer failure.

        # If this success started before the last failure, update last_success without clearing failures streak
        if is_stale_for_failure:
            routes[key] = {
                **prev,
                "last_success": now,
                "last_success_start": call_start,
                "last_call_start": max(call_start, float(prev.get("last_call_start") or 0)),
            }
        else:
            routes[key] = {
                "state": "closed",
                "reason": None,
                "limit_class": None,
                "failures": 0,
                "until": 0,
                "last_success": now,
                "last_success_start": call_start,
                "last_failure": prev.get("last_failure"),
                "last_failure_start": prev.get("last_failure_start"),
                "last_call_start": call_start,
            }
            if force_probe:
                if quota_pool is None and ":" not in advisor_name:
                    quota_pool = default_quota_pool(advisor_name)
                pools = data["pools"]
                pool = pools.get(quota_pool, {})
                if quota_pool and float(pool.get("last_call_start") or pool.get("last_failure") or 0) <= call_start:
                    # Keep the watermark so an older failure on a sibling cannot reopen the pool.
                    pools[quota_pool] = {"state": "closed", "until": 0, "failures": 0,
                                         "last_success": now, "last_success_start": call_start,
                                         "last_call_start": call_start}
            elif legacy_reset:
                pool = default_quota_pool(advisor_name)
                if data["pools"].get(pool, {}).get("tripped_by") == key:
                    data["pools"].pop(pool)
        _save_unlocked(path, data)


def _compute_open_cooldown(kind: str, failures: int, threshold: int, prev: dict, now: float,
                           reset_at: Optional[float], classes: Optional[dict]) -> tuple[float, str, str]:
    canonical = _canonical_kind(kind)
    base = cooldown_seconds(kind, classes)
    source = "default_cooldown"
    if canonical in LIMIT_CLASSES:
        delay = base
        if canonical in POOL_LIMIT_CLASSES and reset_at is not None and reset_at > now:
            cap = _config_int(_class_config(kind, classes), "max_reset_seconds", MAX_RESET_SECONDS, 1)
            delay = min(reset_at - now, cap, MAX_RESET_SECONDS)
            source = "parsed_reset_at"
    else:
        multiplier = 2 ** min(max(failures - threshold, 0), 3)
        delay = min(base * multiplier, 600)
    until = now + delay
    prev_until = _expiry(prev)
    # Preserve longer existing cooldowns (e.g. rate limit of 1800s should not be shortened by 45s error)
    if _entry_open(prev, now=now) and prev_until >= until:
        return prev_until, prev.get("reason") or kind, prev.get("reset_at_source") or "default_cooldown"
    return until, kind, source


def _build_failure_entry(
    kind: str,
    prev: dict,
    now: float,
    call_start: float,
    reset_at: Optional[float],
    classes: Optional[dict],
) -> dict:
    last_failure = float(prev.get("last_failure") or 0)
    prev_cooldown = cooldown_seconds(prev.get("reason") or kind, classes)
    failures = 1 if (last_failure > 0 and (now - last_failure) > max(prev_cooldown, 300)) else int(prev.get("failures") or 0) + 1
    _, default_threshold, _ = _COOLDOWN_DEFAULTS[_canonical_kind(kind)]
    threshold = _config_int(_class_config(kind, classes), "trip_after", default_threshold, 1)
    base_fields = {
        "failures": failures,
        "last_failure": now,
        "last_failure_start": max(call_start, float(prev.get("last_failure_start") or 0)),
        "last_success": prev.get("last_success"),
        "last_success_start": prev.get("last_success_start"),
        "last_call_start": max(call_start, float(prev.get("last_call_start") or 0)),
    }
    if failures < threshold and not _entry_open(prev, now=now):
        return {"state": "closed", "reason": None, "limit_class": None, "until": 0, **base_fields}

    until, effective_reason, source = _compute_open_cooldown(kind, failures, threshold, prev, now, reset_at, classes)
    limit_class = _canonical_kind(effective_reason)
    return {
        "state": "open",
        "reason": effective_reason,
        "limit_class": limit_class if limit_class in LIMIT_CLASSES else None,
        "reset_at_source": source,
        "until": until,
        "until_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(until)),
        **base_fields,
    }


def record_failure(advisor_name: str, kind: str, track_circuit: bool = True, call_start_time: Optional[float] = None,
                   *, quota_pool: Optional[str] = None, reset_at: Optional[float] = None, classes: Optional[dict] = None) -> None:
    """
    Record an advisor failure. Opens the breaker on limits (1 failure) or after 2 consecutive
    transient errors/timeouts to prevent cold-starts and short timeouts from poisoning circuits.
    """
    if not circuits_enabled() or not advisor_name or not track_circuit:
        return
    key = default_route_id(advisor_name)
    kind = (kind or "error").lower()
    if kind != "limit":
        kind = _canonical_kind(kind)
    if quota_pool is None and ":" not in advisor_name:
        quota_pool = default_quota_pool(advisor_name)
    path = circuit_state_path()
    with _CIRCUIT_LOCK, _interprocess_file_lock() as acquired:
        if not acquired:
            print(f"[Triad Circuit Warning] Could not acquire circuit lock to record failure for {advisor_name}; skipping update", file=sys.stderr)
            return  # Skip best-effort update on contention; never mutate unlocked
        data = _load_unlocked(circuit_read_path())
        routes, pools = data["routes"], data["pools"]
        prev = routes.get(key, {})

        now = time.time()
        call_start = call_start_time if call_start_time is not None else now

        # Stale failure protection: if a newer request that started AFTER this call started has
        # already succeeded, discard this failure to prevent an obsolete timeout/error from reopening or poisoning the circuit.
        last_succ_start = float(prev.get("last_success_start") or prev.get("last_success") or 0)
        if call_start_time is not None and last_succ_start > call_start:
            return

        if quota_pool and failure_uses_pool(kind, classes):
            prior_pool = pools.get(quota_pool, {})
            if call_start_time is not None and float(prior_pool.get("last_success_start") or 0) > call_start:
                return
            pool_entry = _build_failure_entry(_canonical_kind(kind), prior_pool, now, call_start, reset_at, classes)
            tripped_by = prior_pool.get("tripped_by") if pool_entry["until"] == prior_pool.get("until") else key
            pools[quota_pool] = {**pool_entry, "tripped_by": tripped_by or key}
        routes[key] = _build_failure_entry(kind, prev, now, call_start, reset_at, classes)
        _save_unlocked(path, data)


def reset_circuit(advisor_name: Optional[str] = None) -> None:
    """Clear one advisor's circuit, or every circuit when ``advisor_name`` is None."""
    path = circuit_state_path()
    with _CIRCUIT_LOCK, _interprocess_file_lock() as acquired:
        if not acquired:
            return
        if advisor_name:
            data = _load_unlocked(circuit_read_path())
            key = default_route_id(advisor_name)
            data["routes"].pop(key, None)
            for pool, entry in list(data["pools"].items()):
                if entry.get("tripped_by") == key:
                    del data["pools"][pool]
            _save_unlocked(path, data)
            return
        try:
            if path.exists():
                path.unlink()
        except Exception:
            _save_unlocked(path, {})


def snapshot_circuits() -> Dict[str, Any]:
    """Structured view for ``triad doctor`` and ``GET /health``."""
    now = time.time()
    if not circuits_enabled():
        return {**_empty_state(), "enabled": False, "advisors": {}}
    state = _load()
    advisors = {}
    for key in state["routes"]:
        name = key.split(":", 1)[0]
        if default_route_id(name) != key:
            continue
        entry = _route_entry(state, name, None)
        opened = _entry_open(entry, now)
        advisors[name] = {
            "state": "open" if opened else "closed",
            "reason": entry.get("reason"),
            "failures": int(entry.get("failures") or 0),
            "remaining_seconds": max(0, int(_expiry(entry) - now)) if opened else 0,
            "until": entry.get("until_iso") or "",
        }
    for section in ("routes", "pools"):
        for entry in state[section].values():
            opened = _entry_open(entry, now)
            entry["state"] = "open" if opened else "closed"
            entry["remaining_seconds"] = max(0, int(_expiry(entry) - now)) if opened else 0
    return {**state, "enabled": True, "advisors": advisors, "path": str(circuit_state_path())}


__all__ = [
    "circuits_enabled",
    "circuit_state_path",
    "cooldown_seconds",
    "is_circuit_open",
    "is_pool_open",
    "circuit_remaining",
    "circuit_reason",
    "record_success",
    "record_failure",
    "reset_circuit",
    "snapshot_circuits",
]

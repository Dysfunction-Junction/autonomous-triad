"""Usage & Sliding Window Tracker for Zero-Cost Model Routing.

Inspired by LiteLLM's cooldown circuit breakers and Anthropic's rolling 5-hour usage windows.
Maintains a local append-only ledger in ~/.triad/usage_ledger.json to calculate real-time
utilization and proactively shed load before hitting hard provider rate limits.
"""

# Tags: agent, cost
# Links: triad/agent/router.py
# Queries: "how is the quota window tracked", "when does a tier count as used up"

import contextlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Dict, Any

def _default_ledger_path() -> Path:
    try:
        from triad.paths import write_state_file
    except ImportError:
        from paths import write_state_file
    path = write_state_file("usage_ledger.json")
    legacy = Path.home() / ".triad" / "usage_ledger.json"
    try:
        if not path.exists() and legacy.is_file() and legacy.resolve() != path.resolve():
            path.write_bytes(legacy.read_bytes())
    except OSError:
        pass
    return path


DEFAULT_LEDGER_PATH = _default_ledger_path()
FIVE_HOURS_SECONDS = 18000  # 5 hours * 3600s
MAX_PRIMARY_TURNS_PER_WINDOW = 45
MAX_PRIMARY_TOKENS_PER_WINDOW = 120_000
DEFAULT_SOFT_LIMIT = 0.80  # Proactively switch non-essential traffic at 80% usage


class RollingWindowTracker:
    _thread_lock = threading.Lock()

    def __init__(self, ledger_path: Path = DEFAULT_LEDGER_PATH):
        self.ledger_path = Path(ledger_path)
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_ledger_file()

    @staticmethod
    def _acquire_file_lock(fh, lock_path: Path) -> None:
        if os.name == "nt":
            import msvcrt
            deadline = time.monotonic() + 5.0
            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    return
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"Timed out acquiring ledger lock: {lock_path}")
                    time.sleep(0.02)
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)

    @staticmethod
    def _release_file_lock(fh) -> None:
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

    @contextlib.contextmanager
    def _ledger_lock(self):
        """Serialize read-modify-write ledger updates across threads and processes."""
        lock_path = self.ledger_path.with_suffix(".lock")
        with self._thread_lock:
            fh = open(lock_path, "a+b")
            locked = False
            try:
                self._acquire_file_lock(fh, lock_path)
                locked = True
                yield
            finally:
                if locked:
                    self._release_file_lock(fh)
                fh.close()

    def _ensure_ledger_file(self) -> None:
        if not self.ledger_path.exists():
            initial_data = {
                "version": 1,
                "requests": [],
                "cooldowns": {},  # provider -> timestamp when cooldown ends
            }
            try:
                self.ledger_path.write_text(json.dumps(initial_data, indent=2), encoding="utf-8")
            except Exception:
                pass

    def _load_ledger(self) -> Dict[str, Any]:
        self._ensure_ledger_file()
        try:
            return json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except Exception:
            return {"version": 1, "requests": [], "cooldowns": {}}

    def _save_ledger(self, data: Dict[str, Any]) -> None:
        try:
            # Prune records older than 24 hours to keep file compact
            cutoff = time.time() - 86400
            data["requests"] = [r for r in data.get("requests", []) if r.get("timestamp", 0) > cutoff]
            tmp_path = self.ledger_path.with_suffix(f".tmp.{os.getpid()}")
            tmp_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(tmp_path, self.ledger_path)
        except Exception:
            pass

    def record_request(
        self,
        provider: str,
        model: str,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        task_type: str = "interactive",
        status: str = "success",
        token_source: str = "estimated",
        cached_tokens: int = 0,
    ) -> None:
        with self._ledger_lock():
            data = self._load_ledger()
            entry = {
                "timestamp": time.time(),
                "provider": provider,
                "model": model,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "cached_tokens": int(cached_tokens or 0),
                "total_tokens": prompt_tokens + completion_tokens,
                "token_source": str(token_source or "estimated"),
                "task_type": task_type,
                "status": status,
            }
            data.setdefault("requests", []).append(entry)
            self._save_ledger(data)

    def mark_circuit_break(self, provider: str, cooldown_seconds: int = 300) -> None:
        """Mark a provider as cooling down (e.g. after receiving HTTP 429 or CLI rate limit error)."""
        with self._ledger_lock():
            data = self._load_ledger()
            data.setdefault("cooldowns", {})[provider] = time.time() + cooldown_seconds
            self._save_ledger(data)

    def is_cooling_down(self, provider: str) -> bool:
        """Check if provider is currently in a cooldown window."""
        data = self._load_ledger()
        expiry = data.get("cooldowns", {}).get(provider, 0)
        return time.time() < expiry

    def get_window_stats(self, provider: str = "primary", window_seconds: int = FIVE_HOURS_SECONDS) -> Dict[str, Any]:
        """Compute aggregate turn count and tokens used in the rolling window."""
        data = self._load_ledger()
        now = time.time()
        cutoff = now - window_seconds

        window_requests = [
            r for r in data.get("requests", [])
            if r.get("provider") == provider and r.get("timestamp", 0) > cutoff and r.get("status") == "success"
        ]

        total_turns = len(window_requests)
        total_tokens = sum(r.get("total_tokens", 0) for r in window_requests)
        reported_tokens = sum(
            int(r.get("total_tokens") or 0)
            for r in window_requests
            if str(r.get("token_source") or "").strip().lower() == "reported"
        )

        turn_utilization = total_turns / MAX_PRIMARY_TURNS_PER_WINDOW
        token_utilization = reported_tokens / MAX_PRIMARY_TOKENS_PER_WINDOW
        max_utilization = max(turn_utilization, token_utilization)

        by_token_source: Dict[str, Dict[str, int]] = {
            src: {"turns": 0, "tokens": 0}
            for src in ("reported", "estimated", "not_metered", "unavailable")
        }
        for req in window_requests:
            src = str(req.get("token_source") or "estimated").strip().lower()
            if src not in by_token_source:
                src = "estimated"
            by_token_source[src]["turns"] += 1
            by_token_source[src]["tokens"] += int(req.get("total_tokens") or 0)

        return {
            "provider": provider,
            "window_seconds": window_seconds,
            "total_turns": total_turns,
            "total_tokens": total_tokens,
            "by_token_source": by_token_source,
            "utilization": round(max_utilization, 3),
            "soft_limit_reached": max_utilization >= DEFAULT_SOFT_LIMIT,
            "is_cooling_down": self.is_cooling_down(provider),
        }

    def get_utilization(self, provider: str = "primary") -> float:
        return self.get_window_stats(provider=provider).get("utilization", 0.0)

    def is_soft_limit_reached(self, provider: str = "primary", threshold: float = DEFAULT_SOFT_LIMIT) -> bool:
        stats = self.get_window_stats(provider=provider)
        return stats.get("utilization", 0.0) >= threshold or stats.get("is_cooling_down", False)

    def record_savings(self, chars_saved: int, source: str = "compaction") -> None:
        """Record characters/tokens saved via compaction or tool-output truncation."""
        if chars_saved <= 0:
            return
        with self._ledger_lock():
            data = self._load_ledger()
            savings = data.setdefault("savings", {"chars_saved": 0, "events": 0, "by_source": {}})
            savings["chars_saved"] = int(savings.get("chars_saved", 0)) + int(chars_saved)
            savings["events"] = int(savings.get("events", 0)) + 1
            by_src = savings.setdefault("by_source", {})
            by_src[source] = int(by_src.get(source, 0)) + int(chars_saved)
            self._save_ledger(data)

    def get_savings_stats(self) -> Dict[str, Any]:
        """Return cumulative context savings statistics."""
        data = self._load_ledger()
        savings = data.get("savings") or {}
        chars_saved = int(savings.get("chars_saved", 0))
        return {
            "chars_saved": chars_saved,
            "estimated_tokens_saved": chars_saved // 4,
            "events": int(savings.get("events", 0)),
        }

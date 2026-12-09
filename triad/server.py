#!/usr/bin/env python3
"""
Autonomous Multi-Agent Triad: Ambient HTTP Server (server.py).
Provides high-availability, zero-token-rent HTTP daemon for:
- /health: Subsystem status and advisor health checks
- /telemetry: Real-time Council session metrics & adjudication history
- /auto: Remote intent classification and autonomous routing
- /review: Dual-advisor diff review & consensus synthesis
"""

# Tags: server, protocol-contract, advisor
# Links: triad/triad_engine.py, triad/intent_engine.py, AGENTS.md
# Queries: "which port does the daemon listen on", "which routes does it expose", "how does a phone or mesh call it"

import sys
import os
from ipaddress import ip_address
import subprocess
import threading
import hmac
import hashlib
import json
from html import escape
import time
import socket
import urllib.parse
import urllib.request
import urllib.error
import logging

_UTC_ISO_FMT = "%Y-%m-%dT%H:%M:%SZ"
_ERR_UNAUTHORIZED_TOKEN = "Unauthorized: sensitive action requires valid TRIAD_SERVER_TOKEN"
_ERR_INVALID_ATTESTATION = "Invalid biometric_attestation (must be non-empty string <= 4096 UTF-8 bytes)"
_REASON_MOBILE_APPROVED = "Approved via Mobile 1-Tap Bridge"
_REASON_MOBILE_REJECTED = "Rejected via Mobile 1-Tap Bridge"
_DEFAULT_REVIEW_PROMPT = "Review this diff"

import re
import unicodedata

from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from typing import Dict, Any, Optional, List, Tuple

try:
    from triad import __version__ as TRIAD_VERSION
except Exception:
    TRIAD_VERSION = "0.0.0"

try:
    from triad.advisor_manager import query_configured_advisor, get_advisors, ADVISOR_CALLS_LOG
    from triad.competition import query_competition_council, COUNCIL_SESSIONS_LOG
    from triad.intent_engine import classify_intent
    from triad.procutil import is_port_open, clean_git_env
    from triad.paths import (
        get_connector_path, PORT_HERMES_RELAY, PORT_PIECES_PROXY, PORT_PIECES_OS, local_llm_port, PORT_TRIAD_SERVER,
        read_state_file, write_state_file, TRIAD_DIR, HOME,
    )
    from triad.circuit import snapshot_circuits
except ImportError:
    from advisor_manager import query_configured_advisor, get_advisors, ADVISOR_CALLS_LOG
    from competition import query_competition_council, COUNCIL_SESSIONS_LOG
    from intent_engine import classify_intent
    from procutil import is_port_open, clean_git_env
    from paths import (
        get_connector_path, PORT_HERMES_RELAY, PORT_PIECES_PROXY, PORT_PIECES_OS, local_llm_port, PORT_TRIAD_SERVER,
        read_state_file, write_state_file, TRIAD_DIR, HOME,
    )
    from circuit import snapshot_circuits

logger = logging.getLogger("triad.server")
_ID_RE = re.compile(r"[A-Za-z0-9_\-]{1,128}")
_PAYLOAD_HASH_RE = re.compile(r"^[a-fA-F0-9]{64}$")
APPROVAL_VERSION = 2


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _upstream_base() -> str:
    up = os.environ.get("REGISTRY_APP_UPSTREAM", "http://127.0.0.1:39403").rstrip("/")
    p = urllib.parse.urlparse(up)
    if p.scheme not in ("http", "https") or p.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("REGISTRY_APP_UPSTREAM must be loopback http(s)")
    return up

def _safe_int_env(var: str, default: int) -> int:
    try:
        val = os.environ.get(var, "").strip()
        return int(val) if val else default
    except (ValueError, TypeError):
        return default

MAX_BODY_BYTES = _safe_int_env("TRIAD_MAX_BODY_BYTES", 4 * 1024 * 1024)  # 4 MiB
SERVER_TOKEN = os.environ.get("TRIAD_SERVER_TOKEN", "").strip()
try:
    PATCHES_DIR = write_state_file("patches").resolve()
except Exception:
    PATCHES_DIR = (Path.home() / ".triad" / "patches").resolve()
try:
    PATCHES_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


_REPO_LOCKS: Dict[str, threading.Lock] = {}
_REPO_LOCKS_GUARD = threading.Lock()


def _get_repo_lock(repo_dir: Path) -> threading.Lock:
    key = str(repo_dir.resolve()).lower() if sys.platform == "win32" else str(repo_dir.resolve())
    with _REPO_LOCKS_GUARD:
        if key not in _REPO_LOCKS:
            _REPO_LOCKS[key] = threading.Lock()
        return _REPO_LOCKS[key]


class RepoNotAllowed(Exception):
    """Raised when a requested repo path falls outside the allowed repo roots."""

    def __init__(self, repo_path: str):
        super().__init__(repo_path)
        self.repo_path = repo_path


def _git_toplevel(directory: str) -> Optional[Path]:
    try:
        ret = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=directory, env=clean_git_env(), capture_output=True, text=True, timeout=5)
        if ret.returncode == 0 and ret.stdout.strip():
            return Path(ret.stdout.strip()).resolve()
    except Exception:
        pass
    return None


def _allowed_repo_roots() -> List[str]:
    """Allowed repo roots as real, case-normalized strings (TRIAD_ALLOWED_REPOS, else this repo only)."""
    raw = os.environ.get("TRIAD_ALLOWED_REPOS", "").strip()
    if raw:
        roots = [p for p in raw.split(os.pathsep) if p.strip()]
    else:
        # Default-deny: only the server's own repository root when TRIAD_ALLOWED_REPOS is unset
        own = _git_toplevel(str(Path(__file__).resolve().parent.parent))
        roots = [str(own)] if own else []
    return [os.path.normcase(os.path.realpath(r)) for r in roots]


def _within_roots(path: str, roots: List[str]) -> bool:
    norm = os.path.normcase(path)
    return any(norm == r or norm.startswith(r + os.sep) for r in roots)


def _resolve_repo_path(repo_arg: Optional[str]) -> Optional[Path]:
    """Resolve repo_arg to its git toplevel. Raises RepoNotAllowed outside the allowed roots; None if not a repo."""
    roots = _allowed_repo_roots()
    target = os.path.realpath(repo_arg or os.getcwd())
    if not _within_roots(target, roots):
        raise RepoNotAllowed(target)
    top = _git_toplevel(target)
    if top is not None and not _within_roots(str(top), roots):
        raise RepoNotAllowed(str(top))
    return top
def _public_advisors() -> List[Dict[str, Any]]:
    """Return public, sanitized advisor list stripped of sensitive env vars and local paths."""
    return [
        {
            "name": a.get("name"),
            "display_name": a.get("display_name", a.get("name")),
            "enabled": a.get("enabled", True),
            "priority": a.get("priority", 99),
            "role": a.get("role", "general"),
            "vendor": a.get("vendor", ""),
            "billing": a.get("billing", ""),
            "roles": a.get("roles", ["advisor"]),
        }
        for a in get_advisors()
    ]


def _public_circuits() -> Dict[str, Any]:
    """Sanitize circuit snapshot to omit internal file paths."""
    snap = snapshot_circuits()
    return {
        "enabled": snap.get("enabled", True),
        "advisors": snap.get("advisors", {}),
    }


def _safe_patch_path(p: str) -> Optional[Path]:
    if not p:
        return None
    try:
        base = os.path.normcase(os.path.realpath(str(PATCHES_DIR)))
        real = os.path.normcase(os.path.realpath(p))
        # Containment first, before touching the filesystem; trailing sep blocks sibling dirs like "patches_evil".
        if not real.startswith(base + os.sep):
            return None
        if not os.path.isfile(real):
            return None
        return Path(real)
    except Exception:
        return None


def _is_safe_patch_path(p: str) -> bool:
    return _safe_patch_path(p) is not None


def _is_allowed_origin(origin: str) -> bool:
    if not origin or origin.lower() == "null":
        return False
    try:
        parts = urllib.parse.urlsplit(origin)
        if parts.scheme not in ("http", "https"):
            return False
        hostname = (parts.hostname or "").lower()
        return hostname in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def _read_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if not path.exists():
        return rows
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except Exception as e:
        print(f"[Server Warning] Failed reading {path.name}: {e}", file=sys.stderr)
    return rows


def _subsystem_status() -> Dict[str, bool]:
    probes = {
        "pieces_os": PORT_PIECES_OS,
        "hermes_relay": PORT_HERMES_RELAY,
        "pieces_proxy": PORT_PIECES_PROXY,
        "llama": local_llm_port(),
    }
    out: Dict[str, bool] = {}
    with ThreadPoolExecutor(max_workers=len(probes)) as pool:
        futures = {
            name: pool.submit(is_port_open, "127.0.0.1", port, 0.5)
            for name, port in probes.items()
        }
        for name, fut in futures.items():
            try:
                out[name] = bool(fut.result())
            except Exception:
                out[name] = False
    return out


def get_telemetry_summary(limit: int = 50) -> Dict[str, Any]:
    """
    Aggregate council_sessions.jsonl (competition adjudications) and
    advisor_calls.jsonl (every single-advisor call: latency + outcome).
    """
    sessions = _read_jsonl(read_state_file(
        "logs/council_sessions.jsonl",
        COUNCIL_SESSIONS_LOG,
        TRIAD_DIR / "logs" / "council_sessions.jsonl",
        HOME / ".agents" / "triad" / "logs" / "council_sessions.jsonl",
    ))

    total_sessions = len(sessions)
    modes: Dict[str, int] = {}
    advisors_count: Dict[str, int] = {}
    total_elapsed = 0.0

    for s in sessions:
        m = s.get("mode", "unknown")
        modes[m] = modes.get(m, 0) + 1
        for adv in s.get("advisors", []):
            advisors_count[adv] = advisors_count.get(adv, 0) + 1
        total_elapsed += _safe_float(s.get("elapsed_seconds", 0.0))

    avg_elapsed = round(total_elapsed / total_sessions, 2) if total_sessions > 0 else 0.0
    recent_sessions = list(reversed(sessions[-limit:]))

    # Per-advisor call statistics
    calls = _read_jsonl(read_state_file(
        "logs/advisor_calls.jsonl",
        ADVISOR_CALLS_LOG,
        TRIAD_DIR / "logs" / "advisor_calls.jsonl",
        HOME / ".agents" / "triad" / "logs" / "advisor_calls.jsonl",
    ))
    per_advisor: Dict[str, Dict[str, Any]] = {}
    for c in calls:
        name = str(c.get("advisor", "unknown"))
        entry = per_advisor.setdefault(name, {"calls": 0, "ok": 0, "limit": 0, "error": 0, "timeout": 0, "empty": 0, "_elapsed": 0.0})
        entry["calls"] += 1
        status = str(c.get("status", "error"))
        if status in entry:
            entry[status] += 1
        entry["_elapsed"] += _safe_float(c.get("elapsed_seconds", 0.0))
    for name, entry in per_advisor.items():
        n = entry["calls"] or 1
        entry["avg_elapsed_seconds"] = round(entry.pop("_elapsed") / n, 2)
        entry["success_rate"] = round(entry["ok"] / n, 3)

    return {
        "total_sessions": total_sessions,
        "modes": modes,
        "advisors_used": advisors_count,
        "avg_elapsed_seconds": avg_elapsed,
        "sessions": recent_sessions,
        "advisor_calls": {
            "total": len(calls),
            "per_advisor": per_advisor,
            "recent": list(reversed(calls[-limit:])),
        },
    }


_MAX_SCAN_CHARS = 256 * 1024
_SEG_SPLIT = re.compile(r"[;&|\n]+")
_TOKEN = re.compile(r"[^\s\"'`()\[\]{}<>,]+")
_GIT_VALUE_OPTS = {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--exec-path"}

_KEYWORD_DESTRUCTIVE = re.compile(
    r"(?<![a-z0-9])(?:delet|drop|destroy|truncat|wip|purg|eras|uninstall|kill|rmdir|rmtree|unlink|mkfs|shred|rimraf)"
    r"|(?:^|[^a-z0-9])(?:pkill|killall|wipefs|dd\s+(?:if|of)=)",
    re.I,
)

_DEVICE_ACTUATION = re.compile(
    r"(?<![a-z0-9])(?:tap|click|swipe|press|type|input|send|call|install|reset|reboot|restart|"
    r"shutdown|power|set|enable|disable|unlock|lock|launch|open|pay|format|flash|push|pull|"
    r"reply|respond|answer|dial|text|forward|transfer|toggle|turn|grant|revoke|allow|deny|share|post|"
    r"write|approve|confirm|buy|purchase|play|record|mute|unmute|accept|decline|connect|disconnect|pair|"
    r"sync|run|execute|trigger|schedule|submit|upload|download|move|copy|rename|clear|change|update|edit|"
    r"add|remove|sign|authori[sz]e|book|order|cancel|stop|start|silence|dismiss|wake|sleep|volume|brightness)",
    re.I,
)

_READONLY_DEVICE_PATTERN = re.compile(
    r"\b(?:status|battery|list|show|get|read|check|screenshot|inspect|health)\b",
    re.I,
)


_DASH_RE = re.compile(r"[\u2010\u2011\u2012\u2013\u2014\u2015\u2212]")
_RM = {"rm", "remove-item", "del", "rd", "rmdir"}


def _cmd(tok: str) -> str:
    """Normalize command token: strip leading backslashes, path prefixes, and .exe extension."""
    tok = tok.lstrip("\\").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return tok[:-4] if tok.endswith(".exe") else tok


def _git_sub(rest: List[str]) -> Tuple[str, List[str]]:
    """Extract git subcommand skipping global flags and flag values (like -C repo)."""
    i = 0
    while i < len(rest):
        x = rest[i]
        if x in _GIT_VALUE_OPTS:
            i += 2
            continue
        if x.startswith("-"):
            i += 1
            continue
        return x, rest[i + 1:]
    return "", []


def _has_short_flag(flags: List[str], chars: str) -> bool:
    """Return True if any single-dash flag contains one of chars."""
    return any(f.startswith("-") and not f.startswith("--") and any(c in f for c in chars) for f in flags)


def _git_checkout_destructive(flags: List[str], args: List[str]) -> bool:
    """Check if git checkout invocation discards working-tree changes."""
    if "--" in args or "." in args or any(f in ("-f", "--force", "--ours", "--theirs", "-p", "--patch") for f in flags):
        return True
    positionals = [a for a in args if not a.startswith("-")]
    return len(positionals) > 1 and "-b" not in flags


def _git_push_destructive(args: List[str]) -> bool:
    """Check if git push arguments force-update or delete remote refs."""
    return any(
        f.startswith(("--force", "+", ":"))
        or (f.startswith("-") and not f.startswith("--") and ("f" in f or "d" in f))
        or f in ("--delete", "--mirror", "--prune")
        for f in args
    )


def _git_branch_or_ref_destructive(sub: str, flags: List[str], args: List[str]) -> bool:
    """Check destructive flags for branch, tag, update-ref, switch, worktree, and gc."""
    if sub == "switch":
        return any(f in ("-f", "--force", "--discard-changes") for f in flags)
    if sub == "branch":
        return any(f in ("-d", "--delete", "-f", "--force") for f in flags) or _has_short_flag(flags, "df")
    if sub in ("tag", "update-ref"):
        return any(f in ("-d", "--delete") for f in flags)
    if sub == "worktree":
        return any(f in ("-f", "--force") for f in flags) and any(a in ("remove", "prune") for a in args)
    if sub == "gc":
        return any(a.startswith("--prune") for a in args)
    return False


def _git_sub_destructive(sub: str, args: List[str]) -> bool:
    """Check if git subcommand and arguments constitute a destructive operation."""
    flags = [x for x in args if x.startswith(("-", "+", ":"))]
    if sub in ("rebase", "filter-branch"):
        return True
    if sub == "reset":
        return "--hard" in flags or "--merge" in flags
    if sub == "clean":
        return "--force" in flags or _has_short_flag(flags, "f")
    if sub == "push":
        return _git_push_destructive(args)
    if sub in ("switch", "branch", "tag", "update-ref", "worktree", "gc"):
        return _git_branch_or_ref_destructive(sub, flags, args)
    if sub == "stash":
        return any(a in ("clear", "drop") for a in args)
    if sub == "reflog":
        return "expire" in args
    if sub == "restore":
        return set(flags) != {"--staged"}
    if sub == "checkout":
        return _git_checkout_destructive(flags, args)
    return False


def _git_destructive(tokens: List[str]) -> bool:
    """Check git invocations in linear time across whole token list."""
    idxs = [i for i, t in enumerate(tokens) if _cmd(t) == "git"]
    for n, i in enumerate(idxs):
        end = idxs[n + 1] if n + 1 < len(idxs) else len(tokens)
        sub, args = _git_sub(tokens[i + 1:end])
        if _git_sub_destructive(sub, args):
            return True
    return False


def _is_shell_cmd_destructive(cmd_name: str, args: List[str]) -> bool:
    """Check if a single rm / del / rd / rmdir / remove-item command is destructive."""
    if cmd_name == "rm":
        return "--recursive" in args or _has_short_flag(args, "r")
    lowered = [a.lower() for a in args]
    if cmd_name in ("del", "rd", "rmdir"):
        return any(a in ("/s", "/q", "/f", "/s/q", "/q/s") for a in lowered)
    if cmd_name == "remove-item":
        return any(a in ("-r", "-recurse", "-force") or a.startswith("-rec") for a in lowered)
    return False


def _shell_destructive(tokens: List[str]) -> bool:
    """Check rm, PowerShell, and cmd destructive file deletions in linear time."""
    idxs = [i for i, t in enumerate(tokens) if _cmd(t) in _RM]
    for n, i in enumerate(idxs):
        end = idxs[n + 1] if n + 1 < len(idxs) else len(tokens)
        if _is_shell_cmd_destructive(_cmd(tokens[i]), tokens[i + 1:end]):
            return True
    return False


def _scan_for_destructive_commands(text: str) -> bool:
    """Scan text across linear token segments and bounded keywords."""
    if _KEYWORD_DESTRUCTIVE.search(text):
        return True
    segments = _SEG_SPLIT.split(text)
    for seg in segments:
        tokens = _TOKEN.findall(seg)
        if not tokens:
            continue
        if _git_destructive(tokens) or _shell_destructive(tokens):
            return True
    return False


def _normalize_text(*parts: Optional[str]) -> Tuple[str, bool]:
    raw = "\n".join(p or "" for p in parts)
    raw = raw.replace("\\\r\n", " ").replace("\\\n", " ")
    oversized = len(raw) > _MAX_SCAN_CHARS
    truncated = raw[:_MAX_SCAN_CHARS]
    normalized = unicodedata.normalize("NFKC", truncated)
    cleaned = _DASH_RE.sub("-", normalized)
    if not cleaned.isascii():
        cleaned = "".join(c for c in cleaned if unicodedata.category(c) != "Cf")
    return re.sub(r"[^\S\n]+", " ", cleaned).casefold(), oversized


def _scan_payload_text(payload_text: Optional[str], reasons: List[str]) -> None:
    """Normalize optional context/diff text and append oversized/destructive reasons."""
    if not payload_text:
        return
    norm_payload, is_oversized = _normalize_text(payload_text)
    if is_oversized and "oversized_input" not in reasons:
        reasons.append("oversized_input")
    if _scan_for_destructive_commands(norm_payload) and "destructive_payload" not in reasons:
        reasons.append("destructive_payload")


def _extract_diff_to_scan(diff: Optional[str], intent: str) -> Optional[str]:
    """Return added lines for REVIEW/GATE diffs or full diff for other intents."""
    if not diff:
        return None
    if intent in ("REVIEW", "GATE"):
        return "\n".join(
            line[1:] for line in diff.splitlines()
            if line.startswith("+") and not line.startswith("+++")
        )
    return diff


def _classify_intent_risk(intent: str, norm_prompt: str) -> Tuple[str, bool, List[str]]:
    """Map non-destructive intent and prompt into (risk_level, approval_required, reasons)."""
    if intent in ("MEMORY", "DOCTOR", "MICRO", "ARCHITECT", "GENERAL", "GATE", "REVIEW"):
        return "low", False, []
    if intent == "DEVICE":
        if _READONLY_DEVICE_PATTERN.search(norm_prompt) and not _DEVICE_ACTUATION.search(norm_prompt):
            return "low", False, []
        return "medium", True, ["device_actuation"]
    if intent == "MESH":
        return "medium", False, []
    return "medium", True, ["unclassified_intent"]


def _evaluate_action_risk(
    classification: Any,
    text: Optional[str] = "",
    context: Optional[str] = "",
    diff: Optional[str] = ""
) -> Tuple[str, bool, List[str]]:
    """
    Evaluate risk tier and 1-tap approval requirement for autonomous loop gating.
    Fails closed: any error, missing required attribute, oversized input, or destructive command triggers ('high', True).
    Returns (risk_level, approval_required, risk_reasons).
    """
    reasons: List[str] = []

    try:
        high_stakes = getattr(classification, "high_stakes", None)
        if high_stakes is None:
            raise AttributeError("classification object missing required high_stakes attribute")
        if bool(high_stakes):
            reasons.append("high_stakes_domain")

        norm_prompt, prompt_oversized = _normalize_text(text)
        if prompt_oversized:
            reasons.append("oversized_input")
        if _scan_for_destructive_commands(norm_prompt):
            reasons.append("destructive_instruction")

        _scan_payload_text(context, reasons)
        intent_raw = getattr(classification, "intent", "")
        intent = str(getattr(intent_raw, "value", intent_raw) or "").upper()
        _scan_payload_text(_extract_diff_to_scan(diff, intent), reasons)

        if reasons:
            return "high", True, reasons
        return _classify_intent_risk(intent, norm_prompt)
    except Exception as e:
        return "high", True, [f"risk_eval_error:{type(e).__name__}"]


def _registry_call(action: str, payload: Dict[str, Any], timeout: float = 3.0) -> Tuple[str, Any]:
    """
    Execute loopback call to registry-app with deterministic deduplication and fail-closed error classification.
    Returns: (status_type, detail)
    - ("ok", response_dict)
    - ("rejected", response_dict)
    - ("http", http_status_code)
    - ("unknown", error_str)   # timeout / json decode error / connection reset after send
    - ("unreachable", error_str)  # connection refused / pre-send network error
    """
    try:
        up = _upstream_base()
    except ValueError as e:
        logger.error("Invalid REGISTRY_APP_UPSTREAM configuration: %s", e)
        return "unreachable", str(e)

    prop_id = str(payload.get("proposalId") or payload.get("proposal_id") or "")
    nonce_val = str(payload.get("nonce") or "")
    seed = f"{action}:{prop_id}:{nonce_val}".encode("utf-8")
    det_id = f"triad-{action[:3]}-{hashlib.sha256(seed).hexdigest()[:16]}"
    body = json.dumps({
        "v": 1,
        "id": det_id,
        "from": "autonomous-triad",
        "to": "registry-app",
        "capability": "staging",
        "action": action,
        "payload": payload,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{up}/mishmash/delegate",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            data = json.loads(raw)
        if isinstance(data, dict) and data.get("ok") is True:
            return "ok", data
        return "rejected", data
    except urllib.error.HTTPError as e:
        code = e.code
        e.close()
        return "http", code
    except urllib.error.URLError as e:
        r = e.reason
        if isinstance(r, (ConnectionRefusedError, socket.gaierror)):
            return "unreachable", str(e)
        return "unknown", str(e)
    except ConnectionRefusedError as e:
        return "unreachable", str(e)
    except Exception as e:
        return "unknown", f"{type(e).__name__}: {e}"


class TriadRequestHandler(BaseHTTPRequestHandler):
    """Multi-threaded request handler for Triad Ambient HTTP Bridge."""

    server_version = "TriadHTTP/1.0"

    def _drain_best_effort(self):
        """Drain already-buffered incoming request body with strict 50ms deadline to prevent Winsock RST."""
        try:
            raw_len = self.headers.get("Content-Length", "")
            if not raw_len:
                return
            length = min(int(raw_len), MAX_BODY_BYTES)
            if length <= 0:
                return
            orig_timeout = None
            try:
                if hasattr(self.connection, "gettimeout"):
                    orig_timeout = self.connection.gettimeout()
                    self.connection.settimeout(0.05)
                self.rfile.read(length)
            except (TimeoutError, OSError):
                pass
            finally:
                if orig_timeout is not None and hasattr(self.connection, "settimeout"):
                    try:
                        self.connection.settimeout(orig_timeout)
                    except Exception:
                        pass
        except Exception:
            pass

    def _send_cors_headers(self):
        origin = (self.headers.get("Origin") or "").strip()
        if "\r" not in origin and "\n" not in origin and _is_allowed_origin(origin):
            try:
                parts = urllib.parse.urlsplit(origin)
                # Rebuild from constants + parsed parts so no raw request text is reflected.
                host = {"127.0.0.1": "127.0.0.1", "localhost": "localhost", "::1": "[::1]"}[(parts.hostname or "").lower()]
                port = f":{int(parts.port)}" if parts.port else ""
                safe_origin = f"{parts.scheme}://{host}{port}"
            except ValueError:
                return
            self.send_header("Access-Control-Allow-Origin", safe_origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, x-webhook-token")
            self.send_header("Vary", "Origin")

    def _send_json(self, status_code: int, data: Any):
        body_str = (
            escape(json.dumps(data, indent=2), quote=False)
            .replace("&lt;", "\\u003c")
            .replace("&gt;", "\\u003e")
            .replace("&amp;", "\\u0026")
        )
        payload = body_str.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(payload)))
        if status_code >= 400:
            self.send_header("Connection", "close")
            self.close_connection = True
        self._send_cors_headers()
        self.end_headers()
        self.wfile.write(payload)
        try:
            self.wfile.flush()
        except Exception:
            pass
        if status_code >= 400:
            self._drain_best_effort()

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_cors_headers()
        self.end_headers()

    # --- Auth -----------------------------------------------------------------
    def _is_authorized(self) -> bool:
        """
        When TRIAD_SERVER_TOKEN is set, every POST (and the sensitive GET /telemetry,
        GET /doctor) must present it as ``Authorization: Bearer <token>`` or
        ``x-webhook-token: <token>``. With no token configured the server stays open,
        preserving the original loopback-only trust model.
        """
        if not SERVER_TOKEN:
            return True
        presented = ""
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            presented = auth[7:].strip()
        if not presented:
            presented = (self.headers.get("x-webhook-token") or "").strip()
        return bool(presented) and hmac.compare_digest(presented.encode("utf-8"), SERVER_TOKEN.encode("utf-8"))

    def _require_auth(self, require_token_configured: bool = False) -> bool:
        if require_token_configured and not SERVER_TOKEN:
            self._send_json(401, {
                "error": "Unauthorized: TRIAD_SERVER_TOKEN must be configured on server to allow this sensitive endpoint",
                "hint": "Set TRIAD_SERVER_TOKEN in server environment"
            })
            return False
        if self._is_authorized():
            return True
        self._send_json(401, {"error": "Unauthorized", "hint": "Set Authorization: Bearer <TRIAD_SERVER_TOKEN>"})
        return False

    def _validate_host(self) -> bool:
        host = self.headers.get("Host", "").strip()
        if not host:
            return True
        if host.startswith("["):
            end_bracket = host.find("]")
            host_name = host[1:end_bracket].lower() if end_bracket != -1 else host.lower()
        else:
            host_name = host.rpartition(":")[0].lower() or host.lower()
        if host_name not in ("localhost", "127.0.0.1", "::1"):
            self._send_json(403, {"error": f"Forbidden Host: {host}"})
            return False
        return True

    # --- GET ------------------------------------------------------------------
    def _handle_get_telemetry(self, query_params: Dict[str, List[str]]) -> None:
        if not self._require_auth(require_token_configured=True):
            return
        limit_val = 50
        if "limit" in query_params:
            try:
                limit_val = max(1, min(500, int(query_params["limit"][0])))
            except ValueError:
                pass
        self._send_json(200, get_telemetry_summary(limit=limit_val))

    def _send_pwa_asset(self, payload: bytes, content_type: str, cache_control: str, *, is_sw: bool = False) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; manifest-src 'self'; worker-src 'self'; frame-ancestors 'none'",
        )
        if is_sw:
            self.send_header("Service-Worker-Allowed", "/")
        self._send_cors_headers()
        self.end_headers()
        self.wfile.write(payload)

    def _handle_get_doctor(self, query_params: Dict[str, List[str]]) -> None:
        probe = query_params.get("probe", ["0"])[0] in ("1", "true", "yes")
        strict = query_params.get("strict", ["0"])[0] in ("1", "true", "yes")
        if not self._require_auth(require_token_configured=True):
            return
        try:
            try:
                from triad.triad_engine import collect_doctor_report
            except ImportError:
                from triad_engine import collect_doctor_report
            self._send_json(200, collect_doctor_report(probe_advisors=probe, strict=strict))
        except Exception as e:
            self._send_json(500, {"error": f"doctor failed: {e}"})

    def _handle_get_efficiency(self, query_params: Dict[str, List[str]]) -> None:
        if not self._require_auth(require_token_configured=True):
            return
        since_days: Optional[int] = None
        if "days" in query_params and query_params["days"][0].strip():
            try:
                since_days = max(0, int(query_params["days"][0]))
            except ValueError:
                self._send_json(400, {"error": "days must be an integer"})
                return
        repo = (query_params.get("repo", [""])[0] or "").strip() or None
        fmt = (query_params.get("format", [""])[0] or "").strip().lower()
        try:
            from triad.efficiency import compute_efficiency_report, export_ledger_markdown, load_advisor_calls
        except ImportError:
            from efficiency import compute_efficiency_report, export_ledger_markdown, load_advisor_calls  # type: ignore
        report = compute_efficiency_report(since_days=since_days, repo=repo)
        if fmt == "markdown":
            entries = load_advisor_calls(since_days=since_days, repo=repo)
            self._send_json(200, {"report": report, "markdown": export_ledger_markdown(entries, limit=50)})
            return
        self._send_json(200, report)

    def _handle_get_strikes(self, _query_params: Dict[str, List[str]]) -> None:
        if not self._require_auth(require_token_configured=True):
            return
        try:
            from triad.strikes import list_task_strikes
        except ImportError:
            from strikes import list_task_strikes  # type: ignore
        self._send_json(200, {"strikes": list_task_strikes()})

    def _handle_get_profiles(self, _query_params: Dict[str, List[str]]) -> None:
        if not self._require_auth(require_token_configured=True):
            return
        try:
            from triad.profiles import sync_profiles
        except ImportError:
            from profiles import sync_profiles  # type: ignore
        self._send_json(200, sync_profiles(dry_run=True))

    def _handle_get_decision_log(self, query_params: Dict[str, List[str]]) -> None:
        if not self._require_auth(require_token_configured=True):
            return
        limit_val = 20
        if "limit" in query_params and query_params["limit"][0].strip():
            try:
                limit_val = max(1, min(100, int(query_params["limit"][0])))
            except ValueError:
                pass
        project = (query_params.get("project", [""])[0] or "").strip() or None
        try:
            from triad.decision_log import query_blocks
        except ImportError:
            from decision_log import query_blocks  # type: ignore
        self._send_json(200, {"entries": query_blocks(limit=limit_val, project=project)})

    def _handle_get_verdicts(self, query_params: Dict[str, List[str]]) -> None:
        if not self._require_auth(require_token_configured=True):
            return
        limit_val = 20
        if "limit" in query_params and query_params["limit"][0].strip():
            try:
                limit_val = max(1, min(200, int(query_params["limit"][0])))
            except ValueError:
                pass
        repo = (query_params.get("repo", [""])[0] or "").strip() or None
        try:
            from triad.verdicts import load_verdicts
        except ImportError:
            from verdicts import load_verdicts  # type: ignore
        self._send_json(200, {"verdicts": load_verdicts(limit=limit_val, repo=repo)})

    def do_GET(self):
        if not self._validate_host():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query_params = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/health"):
            resp = {
                "status": "ok",
                "service": "autonomous-triad",
                "version": TRIAD_VERSION,
                "timestamp": time.strftime(_UTC_ISO_FMT, time.gmtime()),
                "auth_required": bool(SERVER_TOKEN),
                "advisors": _public_advisors(),
                "subsystems": _subsystem_status(),
                "circuits": _public_circuits(),
            }
            self._send_json(200, resp)
            return

        get_handlers = {
            "/telemetry": self._handle_get_telemetry,
            "/doctor": self._handle_get_doctor,
            "/efficiency": self._handle_get_efficiency,
            "/strikes": self._handle_get_strikes,
            "/profiles": self._handle_get_profiles,
            "/decision-log": self._handle_get_decision_log,
            "/verdicts": self._handle_get_verdicts,
        }
        handler = get_handlers.get(path)
        if handler is not None:
            handler(query_params)
            return

        try:
            from triad.pwa import read_pwa_asset
        except ImportError:
            from pwa import read_pwa_asset  # type: ignore
        asset = read_pwa_asset(path)
        if asset is not None:
            payload, content_type, cache_control = asset
            self._send_pwa_asset(payload, content_type, cache_control, is_sw=(path == "/sw.js"))
            return

        self._send_json(404, {"error": "Not Found", "path": path})

    # --- POST -----------------------------------------------------------------
    def _read_json_body(self) -> Optional[Dict[str, Any]]:
        """Parse the JSON body defensively; sends the error response itself and returns None on failure."""
        if not self._validate_host():
            return None
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("application/json"):
            self._send_json(415, {"error": "Unsupported Media Type: Content-Type must be application/json"})
            return None
        raw_len = self.headers.get("Content-Length", "")
        try:
            content_len = int(raw_len or 0)
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length header"})
            return None
        if content_len <= 0:
            self._send_json(400, {"error": "Empty or missing request body"})
            return None
        if content_len > MAX_BODY_BYTES:
            self._send_json(413, {"error": f"Request body exceeds {MAX_BODY_BYTES} bytes"})
            return None

        orig_timeout = None
        try:
            if hasattr(self.connection, "gettimeout"):
                orig_timeout = self.connection.gettimeout()
                self.connection.settimeout(10.0)
            body_raw = self.rfile.read(content_len).decode("utf-8", errors="replace")
        except (TimeoutError, OSError) as e:
            self._send_json(408, {"error": f"Request body read timed out: {e}"})
            return None
        finally:
            if orig_timeout is not None and hasattr(self.connection, "settimeout"):
                try:
                    self.connection.settimeout(orig_timeout)
                except Exception:
                    pass

        try:
            body = json.loads(body_raw)
        except Exception as e:
            self._send_json(400, {"error": f"Invalid JSON body: {e}"})
            return None
        if not isinstance(body, dict):
            self._send_json(400, {"error": "JSON body must be an object"})
            return None
        return body

    def _is_loopback(self) -> bool:
        host = self.client_address[0] if self.client_address else ""
        return host in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _send_delegate_reply(self, envelope_id: str, sender: str, ok: bool, extra: Dict[str, Any], status: int = 200) -> None:
        """Send a standardized v1 delegate reply envelope."""
        resp: Dict[str, Any] = {
            "v": 1,
            "inReplyTo": envelope_id,
            "from": "autonomous-triad",
            "to": sender,
            "ok": ok,
        }
        resp.update(extra)
        self._send_json(status, resp)

    def _delegate_classify(self, envelope_id: str, sender: str, payload: Dict[str, Any]) -> None:
        """Handle delegated classify action."""
        raw_text = str(payload.get("text") or payload.get("prompt") or "").strip()
        effective_text = raw_text or "status"
        context = str(payload.get("context") or "")
        diff = str(payload.get("diff") or "")
        classification = classify_intent(effective_text, context=context, diff=diff)
        risk_level, approval_required, risk_reasons = _evaluate_action_risk(classification, effective_text, context, diff)
        reasons_list = risk_reasons if isinstance(risk_reasons, (list, tuple, set)) else [risk_reasons]
        reasons_set = {str(r) for r in reasons_list}
        requires_biometric = (risk_level == "high") or ("device_actuation" in reasons_set)
        res_dict = {
            "intent": classification.intent,
            "mode": getattr(classification, "suggested_mode", None),
            "confidence": classification.confidence,
            "reason": classification.reason,
            "suggested_engine": classification.suggested_engine,
            "suggested_mode": classification.suggested_mode,
            "high_stakes": bool(getattr(classification, "high_stakes", True)),
            "risk_level": risk_level,
            "approval_required": approval_required,
            "requires_biometric": requires_biometric,
            "risk_reasons": risk_reasons,
        }
        if hasattr(classification, "__dict__"):
            for k, v in classification.__dict__.items():
                if k not in res_dict and isinstance(v, (str, int, float, bool, type(None))):
                    res_dict[k] = v
        self._send_delegate_reply(envelope_id, sender, True, {"result": res_dict})

    @staticmethod
    def _parse_delegate_approve_payload(payload: Dict[str, Any]) -> Tuple[str, str, str, Any, str, bool]:
        """Extract normalized approval fields from delegate payload."""
        proposal_id = str(payload.get("proposal_id") or payload.get("proposalId") or "").strip()
        nonce = str(payload.get("nonce") or payload.get("approval_nonce") or payload.get("approvalNonce") or "").strip()
        reason = str(payload.get("reason") or _REASON_MOBILE_APPROVED).strip()
        attestation = payload.get("biometric_attestation")
        payload_hash = str(payload.get("payload_hash") or payload.get("payloadHash") or "").strip()
        require_hash = bool(payload.get("require_payload_hash") or payload.get("requirePayloadHash"))
        try:
            if int(payload.get("approval_version") or payload.get("approvalVersion") or 0) >= 2:
                require_hash = True
        except (TypeError, ValueError):
            pass
        return proposal_id, nonce, reason, attestation, payload_hash, require_hash

    def _delegate_approve(self, envelope_id: str, sender: str, payload: Dict[str, Any]) -> None:
        """Handle delegated approve action."""
        if SERVER_TOKEN and not self._is_authorized():
            self._send_delegate_reply(envelope_id, sender, False, {"error": _ERR_UNAUTHORIZED_TOKEN}, status=401)
            return
        proposal_id, nonce, reason, attestation, payload_hash, require_hash = self._parse_delegate_approve_payload(payload)
        if not proposal_id or not nonce:
            self._send_delegate_reply(envelope_id, sender, False, {"error": "proposal approval requires proposal_id and nonce"}, status=400)
            return
        if require_hash and not _PAYLOAD_HASH_RE.fullmatch(payload_hash):
            self._send_delegate_reply(envelope_id, sender, False, {"error": "v2 approval requires payload_hash (64-char sha256 hex)"}, status=400)
            return
        status_code, resp_data = self._approve_proposal_flow(
            proposal_id, nonce, reason, attestation,
            payload_hash=payload_hash or None,
            require_payload_hash=require_hash,
        )
        self._send_delegate_reply(envelope_id, sender, bool(resp_data.get("ok")), resp_data, status=status_code)

    def _delegate_reject(self, envelope_id: str, sender: str, payload: Dict[str, Any]) -> None:
        """Handle delegated reject action."""
        if SERVER_TOKEN and not self._is_authorized():
            self._send_delegate_reply(envelope_id, sender, False, {"error": _ERR_UNAUTHORIZED_TOKEN}, status=401)
            return
        proposal_id = str(payload.get("proposal_id") or payload.get("proposalId") or "").strip()
        reason = str(payload.get("reason") or _REASON_MOBILE_REJECTED).strip()
        if not proposal_id:
            self._send_delegate_reply(envelope_id, sender, False, {"error": "proposal rejection requires proposal_id"}, status=400)
            return
        status_code, resp_data = self._reject_proposal_flow(proposal_id, reason)
        self._send_delegate_reply(envelope_id, sender, bool(resp_data.get("ok")), resp_data, status=status_code)

    def _handle_delegate(self, body: Dict[str, Any]):
        if body.get("v") != 1 or body.get("to") != "autonomous-triad":
            self._send_json(400, {"error": "envelope is not addressed to autonomous-triad"})
            return
        envelope_id = body.get("id", "")
        sender = body.get("from", "")
        action = body.get("action", "")
        payload = body.get("payload") or {}

        # When TRIAD_SERVER_TOKEN is configured, every delegated action needs the bearer
        # (including ping/classify/approval_contract). Exocortex always sends it.
        if SERVER_TOKEN and not self._is_authorized():
            self._send_delegate_reply(envelope_id, sender, False, {"error": _ERR_UNAUTHORIZED_TOKEN}, status=401)
            return

        if action == "ping":
            self._send_delegate_reply(envelope_id, sender, True, {"result": {
                "status": "ok",
                "service": "autonomous-triad",
                "node": "autonomous-triad",
                "host": "lubuntu",
                "action": "ping",
            }})
            return
        if action == "classify":
            self._delegate_classify(envelope_id, sender, payload)
            return
        if action == "approval_contract":
            self._send_delegate_reply(envelope_id, sender, True, {"result": {
                "approvalVersion": APPROVAL_VERSION,
                "enforcesPayloadHash": True,
                "service": "autonomous-triad",
            }})
            return
        if action == "approve":
            self._delegate_approve(envelope_id, sender, payload)
            return
        if action == "reject":
            self._delegate_reject(envelope_id, sender, payload)
            return
        self._send_delegate_reply(envelope_id, sender, False, {"error": f"Unknown mishmash action: {action}"}, status=400)

    _handle_mishmash_delegate = _handle_delegate

    def _handle_delegate_post(self) -> None:
        if not self._is_loopback():
            self._send_json(403, {"error": "delegate is only accepted from this PC"})
            return
        body = self._read_json_body()
        if body is None:
            return
        try:
            self._handle_delegate(body)
        except Exception as e:
            self._send_json(500, {"error": f"Internal error: {e}"})

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/mishmash/delegate":
            self._handle_delegate_post()
            return

        handlers = {
            "/auto": self._handle_auto,
            "/review": self._handle_review,
            "/dispatch/preview": self._handle_dispatch_preview,
            "/action/approve": self._handle_action_approve,
            "/action/reject": self._handle_action_reject,
        }
        handler = handlers.get(path)
        if handler is None:
            self._send_json(404, {"error": "Not Found", "path": path})
            return
        if not self._require_auth(require_token_configured=path.startswith("/action/")):
            return

        body = self._read_json_body()
        if body is None:
            return
        try:
            handler(body)
        except Exception as e:
            self._send_json(500, {"error": f"Internal error: {e}"})

    @staticmethod
    def _validate_approve_inputs(
        proposal_id: str,
        nonce: str,
        biometric_attestation: Optional[str],
        payload_hash: Optional[str],
        require_payload_hash: bool,
    ) -> Optional[Tuple[int, Dict[str, Any]]]:
        """Validate proposal_id, nonce, payload_hash, and biometric_attestation."""
        if not _ID_RE.fullmatch(proposal_id):
            return 400, {"ok": False, "error": "Invalid proposal_id format (must be 1-128 chars alphanumeric/-/_)"}
        if not _ID_RE.fullmatch(nonce):
            return 400, {"ok": False, "error": "Invalid nonce format (must be 1-128 chars alphanumeric/-/_)"}
        if require_payload_hash and not _PAYLOAD_HASH_RE.fullmatch(payload_hash or ""):
            return 400, {"ok": False, "error": "v2 approval requires payload_hash (64-char sha256 hex)"}
        if payload_hash and not _PAYLOAD_HASH_RE.fullmatch(payload_hash):
            return 400, {"ok": False, "error": "Invalid payload_hash (must be 64-char sha256 hex)"}
        if biometric_attestation is None:
            return None
        if not isinstance(biometric_attestation, str) or not biometric_attestation.strip():
            return 400, {"ok": False, "error": _ERR_INVALID_ATTESTATION}
        if len(biometric_attestation) > 4096:
            return 400, {"ok": False, "error": _ERR_INVALID_ATTESTATION}
        try:
            att_bytes = biometric_attestation.encode("utf-8")
        except UnicodeEncodeError:
            return 400, {"ok": False, "error": _ERR_INVALID_ATTESTATION}
        if len(att_bytes) > 4096:
            return 400, {"ok": False, "error": _ERR_INVALID_ATTESTATION}
        return None

    def _approve_proposal_flow(
        self,
        proposal_id: str,
        nonce: str,
        reason: str,
        biometric_attestation: Optional[str] = None,
        payload_hash: Optional[str] = None,
        require_payload_hash: bool = False,
    ) -> Tuple[int, Dict[str, Any]]:
        """Validate format, execute upstream release via _registry_call, and construct standardized response."""
        validation_err = self._validate_approve_inputs(
            proposal_id, nonce, biometric_attestation, payload_hash, require_payload_hash
        )
        if validation_err is not None:
            return validation_err

        clean_reason = str(reason or _REASON_MOBILE_APPROVED)[:500]

        release_payload: Dict[str, Any] = {
            "proposalId": proposal_id,
            "nonce": nonce,
            "reason": clean_reason,
            "biometric_attestation": biometric_attestation,
        }
        if payload_hash:
            release_payload["payloadHash"] = payload_hash.lower()
            release_payload["payload_hash"] = payload_hash.lower()
            release_payload["require_payload_hash"] = True
            release_payload["approval_version"] = APPROVAL_VERSION

        call_status, call_detail = _registry_call("release", release_payload, timeout=3.0)

        if call_status == "ok":
            return 200, {
                "ok": True,
                "status": "approved",
                "action": "approve",
                "proposal_id": proposal_id,
                "reason": clean_reason,
                "release": call_detail,
                "timestamp": time.strftime(_UTC_ISO_FMT, time.gmtime()),
            }
        if call_status == "http":
            if call_detail >= 500:
                logger.warning("Upstream release server error HTTP %r for proposal %r", call_detail, proposal_id)
                return 504, {
                    "ok": False,
                    "status": "release_unknown",
                    "proposal_id": proposal_id,
                    "upstream_status": call_detail,
                    "error": f"Upstream returned HTTP {call_detail}; release state unconfirmed",
                }
            if call_detail in (401, 403, 409, 410):
                mapped_code = 409
            elif call_detail == 404:
                mapped_code = 404
            else:
                mapped_code = 502
            logger.warning("Upstream release rejected with HTTP %r for proposal %r", call_detail, proposal_id)
            return mapped_code, {
                "ok": False,
                "status": "release_failed",
                "proposal_id": proposal_id,
                "upstream_status": call_detail,
                "error": f"Upstream rejected release with HTTP {call_detail}",
            }
        if call_status == "unknown":
            logger.warning("Upstream release timeout or malformed body for proposal %r: %r", proposal_id, call_detail)
            return 504, {
                "ok": False,
                "status": "release_unknown",
                "proposal_id": proposal_id,
                "error": "Upstream timed out or returned malformed response; release state unconfirmed",
            }
        if call_status == "rejected":
            return 409, {
                "ok": False,
                "status": "release_rejected",
                "proposal_id": proposal_id,
                "release": call_detail,
                "error": "Upstream release did not indicate success",
            }
        # unreachable
        logger.warning("Upstream release unreachable for proposal %r: %r", proposal_id, call_detail)
        return 502, {
            "ok": False,
            "status": "release_failed",
            "proposal_id": proposal_id,
            "error": "Upstream unreachable or unresponsive",
        }

    def _reject_proposal_flow(self, proposal_id: str, reason: str) -> Tuple[int, Dict[str, Any]]:
        """Validate format, execute upstream rejection via _registry_call, and construct standardized response."""
        if not _ID_RE.fullmatch(proposal_id):
            return 400, {"ok": False, "error": "Invalid proposal_id format (must be 1-128 chars alphanumeric/-/_)"}

        clean_reason = str(reason or _REASON_MOBILE_REJECTED)[:500]

        call_status, call_detail = _registry_call("reject", {
            "proposalId": proposal_id,
            "reason": clean_reason,
        }, timeout=2.0)

        if call_status == "ok":
            return 200, {
                "ok": True,
                "status": "rejected",
                "action": "reject",
                "proposal_id": proposal_id,
                "upstream_notified": True,
                "reason": clean_reason,
                "timestamp": time.strftime(_UTC_ISO_FMT, time.gmtime()),
            }
        if call_status == "unknown":
            logger.warning("Upstream reject timeout for proposal %r: %r", proposal_id, call_detail)
            return 504, {
                "ok": False,
                "status": "reject_unconfirmed",
                "proposal_id": proposal_id,
                "upstream_notified": False,
                "error": "Upstream timed out during proposal rejection",
            }
        logger.warning("Upstream reject failed (%r) for proposal %r: %r", call_status, proposal_id, call_detail)
        return 502, {
            "ok": False,
            "status": "reject_unconfirmed",
            "proposal_id": proposal_id,
            "upstream_notified": False,
            "upstream_status": call_detail if call_status == "http" else None,
            "error": f"Upstream failed to confirm rejection ({call_status})",
        }

    def _verify_and_read_patch(self, patch_file: str, patch_sha256: str) -> Tuple[Optional[bytes], Optional[Tuple[int, Dict[str, Any]]]]:
        """Validate patch_file location and SHA256 digest; return (patch_bytes, err_response)."""
        safe_patch = _safe_patch_path(patch_file)
        if not safe_patch:
            return None, (400, {"error": "Invalid patch_file: must be an existing file within allowed patch directory"})
        if not patch_sha256:
            return None, (400, {"error": "patch_sha256 required"})
        try:
            patch_bytes = safe_patch.read_bytes()
        except Exception as e:
            return None, (400, {"error": f"Failed reading patch file: {e}"})
        actual_sha = hashlib.sha256(patch_bytes).hexdigest()
        if not hmac.compare_digest(actual_sha.lower(), patch_sha256.lower()):
            return None, (409, {
                "status": "conflict",
                "error": f"Patch SHA256 digest mismatch (expected {patch_sha256}, got {actual_sha})",
            })
        return patch_bytes, None

    @staticmethod
    def _run_git_apply(repo_dir: Path, patch_bytes: bytes, check_only: bool) -> Optional[Tuple[int, Dict[str, Any]]]:
        """Run git apply (--check or actual) in repo_dir; return error response tuple on failure."""
        cmd = ["git", "apply", "--whitespace=nowarn", "--", "-"]
        if check_only:
            cmd.insert(2, "--check")
        action_label = "checking patch" if check_only else "applying patch"
        conflict_err = "Patch does not apply cleanly to target repository" if check_only else "Failed applying patch to target repository"
        try:
            ret = subprocess.run(
                cmd,
                input=patch_bytes,
                cwd=str(repo_dir),
                env=clean_git_env(),
                capture_output=True,
                timeout=15,
            )
            if ret.returncode != 0:
                err_detail = ret.stderr.decode("utf-8", errors="replace").strip() or ret.stdout.decode("utf-8", errors="replace").strip()
                return 409, {"status": "conflict", "error": conflict_err, "details": err_detail}
            return None
        except Exception as e:
            return 500, {"error": f"Failed {action_label}: {e}"}

    def _apply_approved_patch(self, repo_dir: Path, patch_file: str, patch_sha256: str) -> Optional[Tuple[int, Dict[str, Any]]]:
        """Verify and apply an approved patch file to repo_dir under repo lock."""
        patch_bytes, err = self._verify_and_read_patch(patch_file, patch_sha256)
        if err is not None:
            return err
        assert patch_bytes is not None
        with _get_repo_lock(repo_dir):
            check_err = self._run_git_apply(repo_dir, patch_bytes, check_only=True)
            if check_err is not None:
                return check_err
            return self._run_git_apply(repo_dir, patch_bytes, check_only=False)

    def _handle_action_approve(self, body: Dict[str, Any]):
        reason = str(body.get("reason", _REASON_MOBILE_APPROVED))[:500]
        proposal_id = str(body.get("proposal_id") or body.get("proposalId") or "").strip()
        patch_file = body.get("patch_file", "")

        if proposal_id and patch_file:
            self._send_json(400, {"error": "cannot provide both proposal_id and patch_file"})
            return

        if proposal_id:
            nonce = str(body.get("nonce") or body.get("approval_nonce") or body.get("approvalNonce") or "").strip()
            if not nonce:
                self._send_json(400, {"error": "proposal approval requires nonce"})
                return
            status_code, resp_data = self._approve_proposal_flow(
                proposal_id, nonce, reason, body.get("biometric_attestation")
            )
            self._send_json(status_code, resp_data)
            return

        repo_arg = body.get("repo_path", "")
        try:
            repo_dir = _resolve_repo_path(repo_arg)
        except RepoNotAllowed as denied:
            self._send_json(403, {"error": "repo not in TRIAD_ALLOWED_REPOS", "repo_path": denied.repo_path})
            return
        if not repo_dir:
            self._send_json(400, {
                "error": "Target repository path is not a valid git repository",
                "repo_path": repo_arg or str(Path.cwd()),
            })
            return

        applied = False
        if patch_file:
            patch_err = self._apply_approved_patch(repo_dir, patch_file, str(body.get("patch_sha256", "")).strip())
            if patch_err is not None:
                self._send_json(patch_err[0], patch_err[1])
                return
            applied = True

        self._send_json(200, {
            "status": "approved",
            "action": "approve",
            "patch_applied": applied,
            "repo_path": str(repo_dir),
            "reason": reason,
            "timestamp": time.strftime(_UTC_ISO_FMT, time.gmtime())
        })

    def _handle_action_reject(self, body: Dict[str, Any]):
        reason = str(body.get("reason", _REASON_MOBILE_REJECTED))[:500]
        proposal_id = str(body.get("proposal_id") or body.get("proposalId") or "").strip()
        if proposal_id:
            status_code, resp_data = self._reject_proposal_flow(proposal_id, reason)
            self._send_json(status_code, resp_data)
            return

        self._send_json(200, {
            "status": "rejected",
            "action": "reject",
            "reason": reason,
            "timestamp": time.strftime(_UTC_ISO_FMT, time.gmtime()),
        })

    def _handle_auto(self, body: Dict[str, Any]):
        prompt = str(body.get("prompt", "")).strip()
        context = body.get("context", "")
        diff = body.get("diff", "")
        force_competition = bool(body.get("competition", False))
        use_worktree = bool(body.get("worktree", False))

        if not prompt and not diff:
            self._send_json(400, {"error": "Prompt or diff is required"})
            return

        classification = classify_intent(prompt, context=context, diff=diff)
        if force_competition:
            classification.suggested_engine = "competition"

        # os.chdir is process-global and this server is multi-threaded, so a worktree
        # cannot be entered safely here. The CLI (`triad auto --worktree`) does the
        # isolation in its own process. Pretending on HTTP ran the request in the
        # parent checkout.
        if use_worktree:
            self._send_json(501, {
                "error": "worktree isolation is not available on POST /auto. Use `triad auto --worktree` locally.",
                "intent": classification.intent,
            })
            return

        result = self._execute_remote_intent(classification, prompt, context, diff)
        if isinstance(result, dict) and result.get("_http_status") == 501:
            self._send_json(501, {
                "error": result["error"],
                "intent": classification.intent,
            })
            return

        self._send_json(200, {
            "status": "success",
            "intent": classification.intent,
            "confidence": classification.confidence,
            "reason": classification.reason,
            "suggested_mode": classification.suggested_mode,
            "suggested_engine": classification.suggested_engine,
            "high_stakes": classification.high_stakes,
            "result": result,
        })

    def _execute_advisor_query(self, engine: str, prompt: str, context: str, diff: str, mode: str, *, task: Optional[str] = None) -> Dict[str, Any]:
        """Run either competition council or single advisor query for remote intents."""
        if engine == "competition":
            session = query_competition_council(prompt, context=context, diff=diff, mode=mode, task=task)
            return {"synthesis": session["synthesis"], "advisors": session["advisors"]}
        resp = query_configured_advisor("auto", prompt, context=context, diff=diff, mode=mode, task=task)
        return {"response": resp}

    @staticmethod
    def _execute_status_intent(intent: str, prompt: str) -> Dict[str, Any]:
        """Handle DOCTOR, DEVICE, MEMORY, and unsupported HTTP intents."""
        if intent == "DOCTOR":
            status = _subsystem_status()
            status["advisors"] = _public_advisors()
            return status
        if intent == "DEVICE":
            bridge_alive = is_port_open("127.0.0.1", PORT_HERMES_RELAY, timeout=0.5)
            return {
                "bridge_online": bridge_alive,
                "port": PORT_HERMES_RELAY,
                "status": "ready" if bridge_alive else "standby",
                "message": "Android relay connected" if bridge_alive else "Dial phone app com.hermesandroid.bridge",
            }
        if intent == "MEMORY":
            return {
                "pieces_os_online": is_port_open("127.0.0.1", PORT_PIECES_OS, timeout=0.5),
                "mem0_configured": get_connector_path("MEM0_SCRIPT").exists(),
                "query": prompt,
            }
        return {
            "_http_status": 501,
            "error": f"Intent {intent} is not available over HTTP. Run it locally via the triad CLI.",
        }

    def _execute_remote_intent(self, classification, prompt: str, context: str, diff: str) -> Any:
        intent = classification.intent
        engine = classification.suggested_engine

        if intent == "REVIEW":
            return self._execute_advisor_query(engine, prompt or _DEFAULT_REVIEW_PROMPT, context, diff, "review_diff")
        if intent in ("ARCHITECT", "GENERAL", "MICRO"):
            use_local = engine != "competition" and (intent == "MICRO" or engine in ("llama", "ollama", "local"))
            if use_local and is_port_open("127.0.0.1", local_llm_port(), timeout=0.3):
                return {"response": query_configured_advisor("llama", prompt, context=context, mode="general")}
            return self._execute_advisor_query(engine, prompt, context, "", "architect")
        if intent == "REASONING":
            return self._execute_advisor_query(engine, prompt, context, "", "architect", task="reasoning")
        if intent == "SCRAPE":
            return self._execute_advisor_query(engine, prompt, context, "", "general", task="scraping")
        if intent == "DEBUG":
            return self._execute_advisor_query(engine, prompt, context, "", "debug")
        return self._execute_status_intent(intent, prompt)

    def _handle_review(self, body: Dict[str, Any]):
        prompt = str(body.get("prompt", "")).strip() or _DEFAULT_REVIEW_PROMPT
        diff = str(body.get("diff", "")).strip()
        context = str(body.get("context", "")).strip()
        competition = bool(body.get("competition", False))
        engine = str(body.get("engine", "auto"))

        if not diff:
            self._send_json(400, {"error": "Diff content is required for /review"})
            return

        if competition:
            session = query_competition_council(prompt, context=context, diff=diff, mode="review_diff")
            self._send_json(200, {
                "status": "success",
                "mode": "competition",
                "synthesis": session["synthesis"],
                "advisors": session["advisors"],
                "elapsed_seconds": session["elapsed_seconds"],
            })
        else:
            resp = query_configured_advisor(engine, prompt, context=context, diff=diff, mode="review_diff")
            self._send_json(200, {
                "status": "success",
                "mode": "single",
                "engine": engine,
                "response": resp,
            })

    def _parse_dispatch_preview_args(self, body: Dict[str, Any]) -> Optional[Tuple[str, str, Optional[str], Optional[str], int]]:
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            self._send_json(400, {"error": "Prompt is required for /dispatch/preview"})
            return None
        role = str(body.get("role") or "advisor").strip().lower()
        if role not in ("advisor", "builder", "reviewer"):
            self._send_json(400, {"error": f"Invalid role: {role!r}"})
            return None
        try:
            strike = max(0, min(2, int(body.get("strike") or 0)))
        except (TypeError, ValueError):
            self._send_json(400, {"error": "strike must be an integer"})
            return None
        explicit_lane = str(body.get("lane") or "").strip() or None
        context = str(body.get("context") or "").strip() or None
        return prompt, role, explicit_lane, context, strike

    def _handle_dispatch_preview(self, body: Dict[str, Any]):
        parsed = self._parse_dispatch_preview_args(body)
        if parsed is None:
            return
        prompt, role, explicit_lane, context, strike = parsed
        try:
            from triad.router import select_route
            from triad.blind_review import select_blind_reviewers
        except ImportError:
            from router import select_route  # type: ignore
            from blind_review import select_blind_reviewers  # type: ignore

        plan = select_route(
            prompt,
            context=context,
            role=role,
            strike=strike,
            explicit_lane=explicit_lane,
            probe_mode="cache_only",
        )
        blind_reviewers: List[Dict[str, str]] = []
        sel = plan.get("selected")
        if sel and role == "builder":
            reviewers, _ = select_blind_reviewers(sel, lane=plan.get("lane") or "coding")
            blind_reviewers = [
                {"name": str(r.get("name") or ""), "vendor": str(r.get("vendor") or "")}
                for r in reviewers
            ]
        plan["blind_reviewers"] = blind_reviewers
        self._send_json(200, plan)

    def log_message(self, format, *args):
        # Override standard logging to provide clean one-line Triad server logs
        print(f"[Triad Server] {self.address_string()} - {format % args}")


def start_server(host: str = "127.0.0.1", port: int = 8789) -> None:
    """Start Triad Ambient HTTP server listening until interrupted."""
    if not SERVER_TOKEN and os.environ.get("TRIAD_INSECURE_DEV") != "1":
        raise SystemExit("TRIAD_SERVER_TOKEN is required; TRIAD_INSECURE_DEV=1 permits explicit insecure development only")
    bind_host = "127.0.0.1" if host.lower() == "localhost" else host
    try:
        address = ip_address(bind_host)
        loopback = address.version == 4 and address.is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise SystemExit("Triad HTTP must bind to loopback. Use a TLS reverse proxy for remote access.")
    server_address = (bind_host, port)
    try:
        httpd = ThreadingHTTPServer(server_address, TriadRequestHandler)
    except OSError as e:
        print(f"[Triad Server Error] Could not bind to {host}:{port}: {e}", file=sys.stderr)
        sys.exit(1)

    print("================================================================================")
    print("           AUTONOMOUS MULTI-AGENT TRIAD: AMBIENT HTTP BRIDGE                    ")
    print("================================================================================")
    print(f"Listening on http://{host}:{port}")
    print(f"Auth: {'bearer token required (TRIAD_SERVER_TOKEN)' if SERVER_TOKEN else 'open (set TRIAD_SERVER_TOKEN to require a bearer token)'}")
    print("Endpoints:")
    print("  - GET  /app              Installable Triad PWA Control Plane")
    print("  - GET  /health           System health, subsystem connectivity, and advisor status")
    print("  - GET  /doctor           Full structured doctor report (?probe=1, ?strict=1)")
    print("  - GET  /telemetry        Council adjudication history & per-advisor call stats")
    print("  - GET  /efficiency       Labeled token/strike summary (?days=N, ?repo=..., ?format=markdown)")
    print("  - GET  /strikes          Task-level two-strike ledger")
    print("  - GET  /profiles         Triad-owned profile drift preview")
    print("  - GET  /decision-log     Recent decision log blocks (?limit=N)")
    print("  - GET  /verdicts         Recent review verdicts & coverage limits (?limit=N)")
    print("  - POST /dispatch/preview Zero-spawn canonical route & blind-reviewer preview")
    print("  - POST /auto             Sub-millisecond intent classification & autonomous execution")
    print("  - POST /review           Diff review and dual-advisor competition consensus")
    print("Press Ctrl+C to terminate.")
    print("================================================================================\n")

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[Triad Server] Shutting down...")
    finally:
        httpd.server_close()
        print("[Triad Server] Stopped.")


if __name__ == "__main__":
    start_server(port=PORT_TRIAD_SERVER)

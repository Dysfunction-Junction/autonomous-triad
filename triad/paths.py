"""
Autonomous Multi-Agent Triad: Portable Path Resolution (paths.py).

Single source of truth for every external binary, credential file, and helper
script the Triad touches. Resolution order for each path:

  1. Explicit environment override (e.g. ``TRIAD_CLAUDE_PATH``).
  2. The executable found on ``PATH`` via ``shutil.which`` (binaries only).
  3. A conventional per-user default under ``Path.home()``.

Nothing in this module may hardcode a specific user's home directory.
"""

# Tags: ops-runbook, sync
# Links: triad/sync_manager.py, AGENTS.md
# Queries: "where does triad look for its install", "how is the repo root resolved", "where does ~/.agents come from"

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Iterable, Optional

HOME: Path = Path.home()
LOCAL_APPDATA: Path = Path(os.environ.get("LOCALAPPDATA", str(HOME / "AppData" / "Local")))


def resolve_cli_path(raw: str | Path, *, kind: str = "output") -> Path:
    """Resolve an operator path, optionally scoped by the automation launcher."""
    given = Path(raw).expanduser()
    resolved = given.resolve(strict=(kind == "input"))
    root = os.environ.get("TRIAD_CLI_PATH_ROOT")
    if root and not resolved.is_relative_to(Path(root).expanduser().resolve(strict=True)):
        raise ValueError("path is outside TRIAD_CLI_PATH_ROOT")
    if kind == "input" and not resolved.is_file():
        raise ValueError("expected a regular input file")
    if kind == "output" and (given.is_symlink() or (resolved.exists() and not resolved.is_file())):
        raise ValueError("expected a regular output file")
    return resolved


def expand_path(raw: str) -> str:
    """Expand ``~``, ``{home}``, ``{localappdata}`` and ``$ENV``/``%ENV%`` tokens in a path string."""
    if not raw:
        return raw
    expanded = raw.replace("{home}", str(HOME)).replace("{localappdata}", str(LOCAL_APPDATA))
    expanded = os.path.expandvars(expanded)
    return os.path.expanduser(expanded)


def _first_existing(candidates: Iterable[Path]) -> Optional[Path]:
    for c in candidates:
        try:
            if c.exists():
                return c
        except OSError:
            continue
    return None


def resolve_binary_path(env_var: str, command: str, *defaults: Path) -> Path:
    """
    Resolve an external CLI binary.

    ``env_var`` wins if set (even if the file does not exist yet, so the user's
    intent is preserved in diagnostics). Otherwise the command on ``PATH`` is
    preferred, then the conventional defaults. If nothing is found the first
    default is returned so callers can still print a meaningful path in ``doctor``.
    """
    override = os.environ.get(env_var, "").strip()
    if override:
        return Path(expand_path(override))

    which = shutil.which(command)
    if which:
        return Path(which)

    found = _first_existing(defaults)
    if found is not None:
        return found
    return defaults[0] if defaults else Path(command)


def resolve_file_path(env_var: str, default: Path) -> Path:
    """Resolve a non-executable file (credentials, helper scripts) with env override."""
    override = os.environ.get(env_var, "").strip()
    if override:
        return Path(expand_path(override))
    return default


# --- Advisory council binaries & connector paths (lazy-loaded) ----------------
_LOCAL_BIN_DIR = HOME / ".local" / "bin"
_PATH_CACHE: dict[str, Path] = {}

_LAZY_CONNECTOR_RESOLVERS = {
    "CLAUDE_PATH": lambda: resolve_binary_path(
        "TRIAD_CLAUDE_PATH", "claude",
        _LOCAL_BIN_DIR / "claude.exe",
        _LOCAL_BIN_DIR / "claude",
    ),
    "CODEX_PATH": lambda: resolve_binary_path(
        "TRIAD_CODEX_PATH", "codex",
        LOCAL_APPDATA / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe",
        _LOCAL_BIN_DIR / "codex",
    ),
    "AGY_PATH": lambda: resolve_binary_path(
        "TRIAD_AGY_PATH", "agy",
        LOCAL_APPDATA / "agy" / "bin" / "agy.exe",
        _LOCAL_BIN_DIR / "agy",
    ),
    "HERMES_PATH": lambda: resolve_binary_path(
        "TRIAD_HERMES_PATH", "hermes",
        LOCAL_APPDATA / "hermes" / "bin" / "hermes.exe",
        _LOCAL_BIN_DIR / "hermes",
    ),
    "LLAMA_SERVER_PATH": lambda: resolve_binary_path(
        "TRIAD_LLAMA_SERVER_PATH", "llama-server",
        LOCAL_APPDATA / "llama.cpp" / "llama-server.exe",
        Path("/usr/local/bin/llama-server"),
    ),
    "OLLAMA_PATH": lambda: resolve_binary_path(
        "TRIAD_OLLAMA_PATH", "ollama",
        LOCAL_APPDATA / "Programs" / "Ollama" / "ollama.exe",
        Path("/usr/local/bin/ollama"),
    ),
    "KIMI_PATH": lambda: resolve_binary_path(
        "TRIAD_KIMI_PATH", "kimi",
        HOME / ".kimi-code" / "bin" / "kimi.exe",
        HOME / ".kimi-code" / "bin" / "kimi",
        _LOCAL_BIN_DIR / "kimi",
    ),
    "OPENCODE_PATH": lambda: resolve_binary_path(
        "TRIAD_OPENCODE_PATH", "opencode",
        HOME / ".opencode" / "bin" / "opencode.exe",
        _LOCAL_BIN_DIR / "opencode",
    ),
    "MUSE_PATH": lambda: resolve_binary_path(
        "TRIAD_MUSE_PATH", "muse",
        LOCAL_APPDATA / "Programs" / "muse" / "muse.cmd",
        _LOCAL_BIN_DIR / "muse",
    ),
    "CODEX_AUTH": lambda: resolve_file_path("TRIAD_CODEX_AUTH", HOME / ".codex" / "auth.json"),
    "MEM0_SCRIPT": lambda: resolve_file_path("TRIAD_MEM0_SCRIPT", HOME / ".agents" / "skills" / "mem0" / "mem0.js"),
    "ANDROID_RELAY_ENV": lambda: resolve_file_path("TRIAD_ANDROID_RELAY_ENV", HOME / "android-relay-env"),
    "AGENT_MESH_DIR": lambda: resolve_file_path("TRIAD_AGENT_MESH_DIR", HOME / "projects" / "agent-mesh-mcp"),
    "AGENT_MESH_SERVER": lambda: resolve_file_path(
        "TRIAD_AGENT_MESH_SERVER", get_connector_path("AGENT_MESH_DIR") / "dist" / "server.js"
    ),
}


def get_connector_path(name: str) -> Path:
    """Lazily resolve and cache a single connector binary or file path by name."""
    if name in _PATH_CACHE:
        return _PATH_CACHE[name]
    resolver = _LAZY_CONNECTOR_RESOLVERS.get(name)
    if resolver is None:
        raise KeyError(f"Unknown connector path: {name!r}")
    resolved = resolver()
    _PATH_CACHE[name] = resolved
    return resolved


def clear_path_cache() -> None:
    """Clear the lazy connector path cache (mainly for tests)."""
    _PATH_CACHE.clear()


def __getattr__(name: str) -> Path:
    if name in _LAZY_CONNECTOR_RESOLVERS:
        return get_connector_path(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_CONNECTOR_RESOLVERS))

def _safe_int_env(var: str, default: int) -> int:
    try:
        val = os.environ.get(var, "").strip()
        return int(val) if val else default
    except (ValueError, TypeError):
        return default


# --- Well-known local ports ---------------------------------------------------
PORT_HERMES_RELAY = _safe_int_env("TRIAD_PORT_HERMES_RELAY", 8766)
PORT_PIECES_PROXY = _safe_int_env("TRIAD_PORT_PIECES_PROXY", 8787)
PORT_EXOCORTEX_DAEMON = _safe_int_env("TRIAD_PORT_EXOCORTEX_DAEMON", _safe_int_env("EXOCORTEX_PORT", 8788))
PORT_TRIAD_SERVER = _safe_int_env("TRIAD_PORT", 8789)
PORT_PIECES_OS = _safe_int_env("TRIAD_PORT_PIECES_OS", 39300)
PORT_PIECES_FOR_ALL = _safe_int_env("TRIAD_PORT_PIECES_FOR_ALL", _safe_int_env("PIECES_FOR_ALL_PORT", 39400))
PORT_AGENT_MESH_MCP = _safe_int_env("TRIAD_PORT_AGENT_MESH", _safe_int_env("AGENT_MESH_PORT", 39401))
PORT_NEO4J_BOLT = _safe_int_env("TRIAD_PORT_NEO4J_BOLT", _safe_int_env("NEO4J_BOLT_PORT", 7687))
PORT_LLAMA_SERVER = _safe_int_env("TRIAD_PORT_LLAMA_SERVER", 8080)
PORT_OLLAMA = _safe_int_env("TRIAD_PORT_OLLAMA", 11434)

# Checkout that holds this module. sync_manager imports it; a missing name used to
# force the fallback branch on every call.
TRIAD_DIR: Path = Path(__file__).resolve().parent

# --- Local advisor backend ----------------------------------------------------
# Canonical local advisor is llama.cpp. TRIAD_LOCAL_BACKEND=ollama (or the
# compatibility variable EXOCORTEX_TRIAD_BACKEND) restores the subprocess override.
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
_N_CTX_CACHE: Optional[int] = None
_N_CTX_TRIED = False


def local_backend() -> str:
    """``llamacpp`` (default) or ``ollama``. Read per call so tests can flip it."""
    raw = os.environ.get("TRIAD_LOCAL_BACKEND", "").strip().lower()
    if not raw:
        raw = os.environ.get("EXOCORTEX_TRIAD_BACKEND", "").strip().lower()
    return "ollama" if raw == "ollama" else "llamacpp"
def validate_loopback_url(raw: str) -> str:
    """Return ``raw`` without a trailing slash if it is plain http on loopback, else raise ValueError."""
    from urllib.parse import urlsplit

    parts = urlsplit(raw)
    if (
        parts.scheme != "http"
        or parts.hostname not in LOOPBACK_HOSTS
        or parts.username or parts.password or parts.query or parts.fragment
    ):
        raise ValueError(f"local advisor URL must be plain http on loopback, got {raw!r}")
    return raw.rstrip("/")


def llama_cpp_url() -> str:
    """Base URL of llama-server. ``LLAMA_CPP_URL`` wins; otherwise ``http://127.0.0.1:<TRIAD_PORT_LLAMA_SERVER>``."""
    raw = os.environ.get("LLAMA_CPP_URL", "").strip()
    if not raw:
        raw = f"http://127.0.0.1:{_safe_int_env('TRIAD_PORT_LLAMA_SERVER', 8080)}"
    return validate_loopback_url(raw)


DEFAULT_LLAMA_CPP_URL = f"http://127.0.0.1:{_safe_int_env('TRIAD_PORT_LLAMA_SERVER', 8080)}"


def local_llm_port() -> int:
    """Port the local-advisor readiness probe checks (8080 by default, 11434 for the Ollama override)."""
    from urllib.parse import urlsplit

    if local_backend() == "ollama":
        return _safe_int_env("TRIAD_PORT_OLLAMA", 11434)
    try:
        return urlsplit(llama_cpp_url()).port or 80
    except ValueError:
        return _safe_int_env("TRIAD_PORT_LLAMA_SERVER", 8080)
def llama_n_ctx() -> Optional[int]:
    """Read ``n_ctx`` from llama-server ``/props`` once per process. None if the server cannot be read."""
    global _N_CTX_CACHE, _N_CTX_TRIED
    if _N_CTX_TRIED:
        return _N_CTX_CACHE
    _N_CTX_TRIED = True
    try:
        import json
        import urllib.request

        url = llama_cpp_url().rstrip("/") + "/props"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        n_ctx = None
        if isinstance(data, dict):
            n_ctx = data.get("n_ctx")
            settings = data.get("default_generation_settings")
            if n_ctx is None and isinstance(settings, dict):
                n_ctx = settings.get("n_ctx")
        if n_ctx is not None:
            _N_CTX_CACHE = int(n_ctx)
    except Exception:
        _N_CTX_CACHE = None
    return _N_CTX_CACHE


def exceeds_context_budget(prompt: str, max_tokens: int = 1024, fraction: float = 0.9) -> Optional[str]:
    """Reason string when prompt plus completion would exceed ``fraction`` of ``n_ctx``.

    Token estimate is characters divided by 3.5. Returns None when the server context
    is unknown or the prompt fits.
    """
    n_ctx = llama_n_ctx()
    if not n_ctx or n_ctx <= 0:
        return None
    estimated = len(prompt or "") / 3.5
    if estimated + max_tokens > fraction * n_ctx:
        return (
            f"context budget exceeded: ~{int(estimated)} prompt tokens + {max_tokens} completion "
            f"exceeds {int(fraction * 100)}% of n_ctx {n_ctx}"
        )
    return None


def state_dir() -> Path:
    """Root for runtime state. ``TRIAD_STATE_DIR`` or ``~/.triad``."""
    raw = os.environ.get("TRIAD_STATE_DIR", "").strip()
    if raw:
        return Path(expand_path(raw))
    return HOME / ".triad"


def read_state_file(relative: str, *legacy_paths: Path) -> Path:
    """New state path when it exists, otherwise the first legacy file that exists."""
    new = state_dir() / relative
    try:
        if new.exists():
            return new
    except OSError:
        pass
    for old in legacy_paths:
        try:
            if old.exists():
                return old
        except OSError:
            continue
    return new


def write_state_file(relative: str) -> Path:
    """Path under the state dir. Creates parent directories. Callers write only here."""
    path = state_dir() / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    return path
# --- Agent Mesh MCP (lazy-loaded above) ---------------------------------------

__all__ = [
    "HOME", "LOCAL_APPDATA", "TRIAD_DIR", "expand_path", "resolve_binary_path", "resolve_file_path",
    "get_connector_path", "clear_path_cache",
    "CLAUDE_PATH", "CODEX_PATH", "AGY_PATH", "HERMES_PATH", "LLAMA_SERVER_PATH", "OLLAMA_PATH",  # noqa: F822
    "KIMI_PATH", "OPENCODE_PATH", "MUSE_PATH",  # noqa: F822
    "CODEX_AUTH", "MEM0_SCRIPT", "ANDROID_RELAY_ENV",  # noqa: F822
    "AGENT_MESH_DIR", "AGENT_MESH_SERVER",  # noqa: F822
    "PORT_HERMES_RELAY", "PORT_PIECES_PROXY", "PORT_EXOCORTEX_DAEMON", "PORT_TRIAD_SERVER",
    "PORT_PIECES_OS", "PORT_PIECES_FOR_ALL", "PORT_AGENT_MESH_MCP", "PORT_NEO4J_BOLT",
    "PORT_LLAMA_SERVER", "PORT_OLLAMA",
    "DEFAULT_LLAMA_CPP_URL", "LOOPBACK_HOSTS",
    "local_backend", "validate_loopback_url", "llama_cpp_url", "local_llm_port", "llama_n_ctx",
    "exceeds_context_budget", "state_dir", "read_state_file", "write_state_file",
]

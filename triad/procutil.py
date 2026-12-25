"""
Autonomous Multi-Agent Triad: Process & Network Utilities (procutil.py).

Cross-platform helpers shared by the engine, advisor manager, and HTTP server.
Previously each module carried its own copy of these; this is the single
implementation.
"""

# Tags: ops-runbook, protocol-contract
# Links: triad/advisor_manager.py, triad/server.py
# Queries: "how is a subprocess timed out", "how is a port probed", "what happens when a binary is missing"

from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
from datetime import datetime, timezone
from typing import List, Optional

_DIFF_GIT_PREFIX = "diff --git "
_BINARY_FILES_PREFIX = "Binary files "
_GIT_BINARY_PATCH_PREFIX = "GIT binary patch"

try:  # psutil is optional; we degrade to OS primitives without it.
    import psutil  # type: ignore
except Exception:  # pragma: no cover - exercised only when psutil is absent
    psutil = None  # type: ignore


def clean_git_env(extra_env: Optional[dict] = None, *, base_env: Optional[dict] = None) -> dict:
    """Return an environment dictionary sanitized of local Git environment variables."""
    try:
        from triad.worktree import clean_git_env as _clean
    except ImportError:
        from worktree import clean_git_env as _clean
    return _clean(extra_env=extra_env, base_env=base_env)


def _kill_with_psutil(pid: int, timeout: float) -> bool:
    if psutil is None:
        return False
    try:
        parent = psutil.Process(pid)
        children = parent.children(recursive=True)
        for child in children:
            try:
                child.kill()
            except Exception:
                pass
        try:
            parent.kill()
        except Exception:
            pass
        try:
            psutil.wait_procs(children + [parent], timeout=timeout)
        except Exception:
            pass
        return True
    except getattr(psutil, "NoSuchProcess", Exception):
        return True
    except Exception:
        return False


def kill_process_tree(pid: int, timeout: float = 5.0) -> None:
    """
    Force-terminate ``pid`` and every descendant.

    Strategy (best-effort, never raises):
      1. psutil, if installed - walks the tree and kills children first.
      2. Windows: ``taskkill /F /T``.
      3. POSIX: SIGKILL the process group if the pid leads one, else the pid.
    """
    if pid is None or pid <= 0:
        return
    if _kill_with_psutil(pid, timeout):
        return

    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
        except Exception:
            pass
        return

    try:
        pgid = os.getpgid(pid)
        if pgid == pid:
            os.killpg(pgid, signal.SIGKILL)
            return
    except Exception:
        pass
    try:
        os.kill(pid, signal.SIGKILL)
    except Exception:
        pass


def is_port_open(host: str, port: int, timeout: float = 1.0) -> bool:
    """Quick TCP connect probe with guaranteed socket cleanup."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


_ERROR_TAG_PREFIXES = (
    "error:", "failure:", "failed:", "error from ", "error calling ",
    "error in ", "failure from ", "error -", "error \u2013", "triad error", "advisor error",
)


def _is_error_tag(tag: str) -> bool:
    if tag in ("error", "failure", "failed") or tag.startswith(_ERROR_TAG_PREFIXES):
        return True
    if tag.startswith("competition") and ("fail" in tag or "error" in tag):
        return True
    return bool(re.search(r"\b(?:error|failure|failed)\s*:", tag) or re.search(r"\b(?:error|failure|failed)$", tag))


class AdvisorResponse(str):
    """String-compatible response with transport outcome, not a guess from the prose."""

    def __new__(cls, text: str, status: str, limit_class: Optional[str] = None, reset_at: Optional[float] = None):
        obj = super().__new__(cls, text)
        obj.status = status
        obj.limit_class = limit_class
        obj.reset_at = reset_at
        return obj

    def __getnewargs__(self) -> tuple:
        return (str(self), self.status, self.limit_class, self.reset_at)


_LIMIT_TAGS = {
    "weekly_limit": ("weekly limit",),
    "session_limit": ("session limit", "usage limit"),
    "rate_limit": ("rate limit",),
}
_DEFAULT_LIMIT_RULES = [
    {"class": "weekly_limit", "contains": _LIMIT_TAGS["weekly_limit"]},
    {"class": "session_limit", "contains": (*_LIMIT_TAGS["session_limit"], "quota exceeded")},
    {"class": "rate_limit", "contains": (*_LIMIT_TAGS["rate_limit"], "429", "too many requests")},
]


def advisor_limit_class(text: Optional[str]) -> Optional[str]:
    if isinstance(text, AdvisorResponse):
        return text.limit_class
    tag = (text or "").lstrip().partition("]")
    if tag[1] and tag[0].startswith("[") and not tag[0].lower().startswith("[advisor auto-failover"):
        return next((kind for kind, markers in _LIMIT_TAGS.items() if any(m in tag[0].lower() for m in markers)), None)
    return None


_RESET_TOKEN = re.compile(
    r"^(?P<token>\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"
    r"|\d{13}|\d{10}(?:\.\d+)?)(?=$|[\s.,;!?)\]}\"])", re.IGNORECASE,
)
_NAIVE_RESET_SUFFIX = re.compile(r'\s*(?:(?:UTC|GMT|\((?:UTC|GMT)\))\s*)?(?:$|[.,;!?)\]}"])', re.IGNORECASE)


def _parse_reset_at(value: str) -> Optional[float]:
    """Parse an epoch or ISO-8601 reset; reject ambiguous naive time suffixes."""
    text = value.strip()
    match = _RESET_TOKEN.match(text)
    if not match:
        return None
    value = match["token"].upper()
    try:
        if re.fullmatch(r"\d{10}(?:\.\d+)?", value):
            return float(value)
        if re.fullmatch(r"\d{13}", value):
            return int(value) / 1000
        if not re.match(r"\d{4}-\d\d-\d\d", value):
            return None
        parsed = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
        if parsed.tzinfo is None:
            if not _NAIVE_RESET_SUFFIX.match(text, match.end()):
                return None
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def explicit_host_error(output: str, patterns: Optional[dict]) -> bool:
    """Only allow an opted-in structured host envelope to override rc=0."""
    if (patterns or {}).get("error_envelope") != "claude_json_result" or not output.lstrip().startswith("{"):
        return False
    try:
        envelope = json.loads(output)
    except ValueError:
        return False
    return isinstance(envelope, dict) and envelope.get("type") == "result" and envelope.get("is_error") is True


def scan_advisor_limit(returncode: int, stderr: str, output: str, patterns: Optional[dict] = None,
                       *, host_error: bool = False, stdout: str = "") -> tuple[Optional[str], Optional[float]]:
    if returncode == 0 and not host_error:
        return None, None
    patterns = patterns or {}
    count = patterns.get("scan_lines", 20)
    count = min(count, 20) if type(count) is int and count > 0 else 20
    # Each stream has its own line budget; a long stderr banner cannot hide stdout.
    lines = [line for stream in (stderr, output, stdout) for line in stream.split("\n", count)[:count]]
    lowered = [line.lower() for line in lines]
    rules = patterns.get("rules", _DEFAULT_LIMIT_RULES)
    if not isinstance(rules, list):
        rules = _DEFAULT_LIMIT_RULES
    for kind in _LIMIT_TAGS:  # Most severe matching class wins across both streams.
        for rule in rules:
            if not isinstance(rule, dict) or rule.get("class") != kind:
                continue
            markers = rule.get("contains") or ()
            if not isinstance(markers, (list, tuple)):
                continue
            if not any((re.search(r"\b429\b", line) if m == "429" else m.lower() in line)
                       for line in lowered for m in markers if isinstance(m, str) and m):
                continue
            reset_at = None
            default_reset = r'(?:resets|try again)\s+(?:(?:at|on)\s+)?([^\r\n"]+)' if kind != "rate_limit" else None
            regex = rule.get("reset_at_regex", default_reset)
            if isinstance(regex, str):
                try:
                    for match in re.finditer(regex, "\n".join(lines), re.IGNORECASE):
                        if match.lastindex and (reset_at := _parse_reset_at(match[1] or "")) is not None:
                            break
                except re.error:
                    pass
            return kind, reset_at
    return None, None


def classify_advisor_response(text: Optional[str]) -> str:
    """
    Classify a raw advisor response string into one of:
      ``"ok"``      - a usable answer
      ``"limit"``   - the advisor reported a session / rate / usage limit
      ``"error"``   - the advisor failed for any other reason
      ``"empty"``   - nothing came back

    Only the *leading bracketed tag* is inspected (e.g. ``[Claude Session Limit]: ...``),
    so an otherwise-valid review that merely mentions the word "limit" in its body is
    never misclassified as a failure.
    """
    if isinstance(text, AdvisorResponse):
        return text.status
    s = (text or "").strip()
    if not s:
        return "empty"
    if not s.startswith("["):
        return "ok"
    close = s.find("]")
    if close == -1:
        return "ok"
    tag = s[1:close].lower()
    if tag.startswith("advisor auto-failover"):
        return "error" if "exhausted" in tag else "ok"
    if advisor_limit_class(s):
        return "limit"
    if "triad circuit" in tag:
        return "error"  # Untyped breaker notices do not imply a quota failure.
    if "timed out" in tag:
        return "timeout"
    return "error" if _is_error_tag(tag) else "ok"


def is_failed_advisor_response(text: Optional[str]) -> bool:
    """True when ``text`` should trigger failover to the next advisor."""
    return classify_advisor_response(text) in ("limit", "error", "empty", "timeout")


LOCKFILE_NAMES = frozenset({
    "uv.lock",
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lockb",
    "bun.lock",
    "pipfile.lock",
    "poetry.lock",
    "cargo.lock",
    "go.sum",
    "composer.lock",
    "gemfile.lock",
    "mix.lock",
    "flake.lock",
    "packages.lock.json",
    "npm-shrinkwrap.json",
})

MINIFIED_EXTENSIONS = frozenset({
    ".min.js",
    ".min.css",
    ".bundle.js",
    ".bundle.css",
    ".map",
})

KEY_MATERIAL_NAMES = frozenset({
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", ".env", "credentials.json",
})

KEY_MATERIAL_EXTENSIONS = frozenset({
    ".keystore", ".jks", ".p12", ".pfx", ".pem", ".key", ".pkcs12", ".gpg",
})


def _extract_diff_file_path(lines: List[str]) -> str:
    """Robustly extract file path preferring +++ b/ over --- a/ (supports spaces & quotes)."""
    window = lines[:10]
    for prefix, strip_n in (("+++ b/", 6), ("+++ ", 4), ("--- a/", 6), ("--- ", 4)):
        for line in window:
            if line.startswith(prefix) and line not in ("+++ /dev/null", "--- /dev/null"):
                return line[strip_n:].strip().strip("\"'")
    return _path_from_diff_git_header(lines[0][:2048] if lines else "")

BINARY_ASSET_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".svg", ".bmp", ".tiff",
    ".pdf", ".woff", ".woff2", ".ttf", ".eot", ".otf",
    ".mp3", ".mp4", ".wav", ".ogg", ".webm",
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".whl", ".jar",
    ".iso", ".exe", ".dll", ".so", ".dylib", ".bin",
    ".apk", ".aab", ".dex", ".class", ".pyc", ".pyo",
})

DOC_EXTENSIONS = frozenset({
    ".md", ".markdown", ".mdown", ".mkd",
    ".rst", ".adoc",
})

ASSET_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".svg", ".bmp", ".tiff",
    ".pdf", ".drawio",
    ".woff", ".woff2", ".ttf", ".eot", ".otf",
    ".mp3", ".mp4", ".wav", ".ogg", ".webm",
})

NON_CODE_METADATA_FILES = frozenset({
    ".gitignore", ".gitattributes", ".editorconfig",
    "license", "licence", "notice", "authors", "contributors",
    "changelog", "readme",
})

CODE_OR_CONFIG_EXTENSIONS = frozenset({
    ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".sh", ".bash", ".zsh", ".bat", ".cmd", ".ps1",
    ".c", ".h", ".cpp", ".hpp", ".rs", ".go", ".java", ".kt", ".swift",
    ".html", ".css", ".scss", ".less", ".sql", ".graphql", ".proto",
})

_TRUNC_MARKER_RE = re.compile(r"^\[\.\.\. (\d+) lines? truncated to protect LLM context \.\.\.\]\r?$")


_BUILD_SPECIAL_NAMES = frozenset({"cmakelists.txt", "dockerfile", "makefile", "procfile", "gemfile", "vagrantfile"})
_DOC_TXT_PREFIXES = ("readme", "license", "notes", "changelog", "install", "authors")


def _is_doc_path_candidate(base: str, parts: List[str]) -> bool:
    if any(seg in ("tests", "test", "fixtures", "fixture", "cases") for seg in parts):
        return False
    return not ((base.startswith("requirements") and base.endswith(".txt")) or base in _BUILD_SPECIAL_NAMES)


def is_doc_or_asset_file(path_str: str) -> bool:
    """Return True if path_str is strictly a documentation or non-code asset file."""
    if not path_str:
        return False
    p = path_str.replace("\\", "/").lower().strip()
    base = os.path.basename(p)
    parts = [seg for seg in p.split("/") if seg]
    if not _is_doc_path_candidate(base, parts):
        return False
    root_name, ext = os.path.splitext(base)
    if base in NON_CODE_METADATA_FILES or (root_name in NON_CODE_METADATA_FILES and ext in (".md", ".txt", ".rst", "")):
        return True
    if ext in CODE_OR_CONFIG_EXTENSIONS:
        return False
    if ext in DOC_EXTENSIONS or ext in ASSET_EXTENSIONS:
        return True
    if parts and parts[0] in ("docs", "doc") and ext in (DOC_EXTENSIONS | ASSET_EXTENSIONS | {".txt", ""}):
        return True
    return ext == ".txt" and base.startswith(_DOC_TXT_PREFIXES)


def _path_from_diff_git_header(first_line: str) -> str:
    """Extract the file path from a ``diff --git`` header using string ops (no regex backtracking)."""
    prefix = "diff --git"
    if not first_line.startswith(prefix) or len(first_line) == len(prefix) or not first_line[len(prefix)].isspace():
        return ""
    rest = first_line[len(prefix):].strip()
    # Quoted/prefixed form: a/<old> b/<new>, optionally with each side quoted.
    unquoted = rest.lstrip('"')
    if unquoted.startswith("a/"):
        body = unquoted[2:]
        cuts = [(body.find(sep), sep) for sep in (' "b/', " b/")]
        cuts = [(i, sep) for i, sep in cuts if i >= 0]
        if cuts:
            idx, sep = min(cuts)
            old, new = body[:idx], body[idx + len(sep):]
            return new.rstrip('"') or old.rstrip('"')
    # Fallback: split on the first whitespace run, dropping optional a/ b/ prefixes.
    parts = rest.split(None, 1)
    if len(parts) < 2:
        return ""
    old, new = parts
    old = old.removeprefix("a/")
    new = new.removeprefix("b/")
    return new or old


DEFAULT_DIFF_MAX_FILE_LINES = 250
DEFAULT_DIFF_MAX_TOTAL_LINES = 800
_DELETED_SUMMARY_RE = re.compile(r"^\[\d+ lines deleted\]$")


def _env_positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if raw:
        try:
            val = int(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return default


def _classify_omitted_chunk(file_name: str, chunk_clean: str) -> tuple[Optional[str], bool]:
    is_tsbuildinfo = file_name.endswith(".tsbuildinfo")
    is_lockfile = (file_name in LOCKFILE_NAMES) or file_name.endswith(".lockfile") or is_tsbuildinfo
    is_minified = any(file_name.endswith(m_ext) for m_ext in MINIFIED_EXTENSIONS)
    is_git_binary = bool(
        re.search(r"(?m)^Binary files .* differ$", chunk_clean)
        or re.search(r"(?m)^GIT binary patch", chunk_clean)
    )
    is_key_material = (
        file_name in KEY_MATERIAL_NAMES
        or any(file_name.endswith(k_ext) for k_ext in KEY_MATERIAL_EXTENSIONS)
    )
    is_binary = any(file_name.endswith(b_ext) for b_ext in BINARY_ASSET_EXTENSIONS) or is_git_binary

    if is_key_material:
        return "key/certificate or credential file (content withheld)", is_git_binary
    if is_tsbuildinfo:
        return "generated build cache", is_git_binary
    if is_lockfile:
        return "lockfile update", is_git_binary
    if is_binary:
        return "binary / asset file", is_git_binary
    if is_minified:
        return "minified / generated asset", is_git_binary
    return None, is_git_binary


def _format_omitted_chunk(chunk_clean: str, lines: List[str], category: str, is_git_binary: bool) -> tuple[str, int]:
    header_lines = []
    for line in lines[:12]:
        header_lines.append(line)
        if line.startswith(("+++ ", _BINARY_FILES_PREFIX, _GIT_BINARY_PATCH_PREFIX)):
            break
    hunk_line_count = max(0, len(lines) - len(header_lines))
    if hunk_line_count > 0 or is_git_binary:
        header_lines.append(f"[Diff omitted: {category} ({hunk_line_count} lines omitted to preserve LLM context)]")
        return "\n".join(header_lines).rstrip("\n"), len(header_lines)
    return chunk_clean, len(lines)


def _collect_rem_pairs(remaining_chunks: List[str], sanitized_chunks: List[str]) -> List[tuple]:
    rem_pairs = []
    for rem in remaining_chunks:
        rem_clean = rem.rstrip("\n")
        if not rem_clean.strip():
            continue
        if re.search(r"(?m)^\[Diff omitted: ", rem_clean):
            sanitized_chunks.append(rem_clean)
            continue
        rem_lines = rem_clean.split("\n")
        p = _extract_diff_file_path(rem_lines)
        if p:
            rem_pairs.append((p, rem_lines))
        elif rem_clean.startswith("diff --git"):
            rem_pairs.append(("<unparsed>", rem_lines))
    return rem_pairs


def _summarize_remaining_chunks(remaining_chunks: List[str], sanitized_chunks: List[str]) -> None:
    rem_pairs = _collect_rem_pairs(remaining_chunks, sanitized_chunks)
    if not rem_pairs:
        return
    if len(rem_pairs) == 1:
        _, single_lines = rem_pairs[0]
        hdr = []
        for line in single_lines[:12]:
            hdr.append(line)
            if line.startswith(("+++ ", _BINARY_FILES_PREFIX, _GIT_BINARY_PATCH_PREFIX)):
                break
        hdr.append(f"[Diff omitted: remaining file changes truncated to protect LLM context ({len(single_lines)} lines omitted)]")
        sanitized_chunks.append("\n".join(hdr).rstrip("\n"))
        return
    omitted_paths = [p for p, _ in rem_pairs]
    total_omitted_lines = sum(len(sl) for _, sl in rem_pairs)
    path_summary = ", ".join(omitted_paths[:12])
    if len(omitted_paths) > 12:
        path_summary += f", and {len(omitted_paths) - 12} other files"
    sanitized_chunks.append(
        f"[Diff omitted: {len(omitted_paths)} remaining files ({total_omitted_lines} lines) truncated to protect LLM context: {path_summary}]"
    )


def _split_diff_header_and_hunks(lines: List[str]) -> tuple[List[str], List[str], int]:
    header_lines: List[str] = []
    hunk_lines: List[str] = []
    in_header = True
    prev_truncated = 0
    for line in lines:
        if in_header:
            header_lines.append(line)
            if line.startswith("+++ "):
                in_header = False
        else:
            m = _TRUNC_MARKER_RE.match(line)
            if m:
                prev_truncated += int(m.group(1))
                continue
            hunk_lines.append(line)
    return header_lines, hunk_lines, prev_truncated


def _format_deleted_chunk(chunk_clean: str, lines: List[str], header_lines: List[str], hunk_lines: List[str]) -> Optional[tuple[str, int]]:
    if not (any(h.strip() == "+++ /dev/null" for h in header_lines) and hunk_lines):
        return None
    if len(hunk_lines) == 1 and _DELETED_SUMMARY_RE.match(hunk_lines[0]):
        return chunk_clean, len(lines)
    deleted_count = sum(1 for hl in hunk_lines if hl.startswith("-"))
    if deleted_count > 0 and not any(hl.startswith("+") and not hl.startswith("+++ ") for hl in hunk_lines):
        emitted = header_lines + [f"[{deleted_count} lines deleted]"]
        return "\n".join(emitted).rstrip("\n"), len(emitted)
    return None


def _format_regular_diff_chunk(
    chunk_clean: str,
    lines: List[str],
    max_lines_per_file: int,
    max_total_lines: int,
    total_retained_lines: int,
) -> tuple[str, int]:
    header_lines, hunk_lines, prev_truncated = _split_diff_header_and_hunks(lines)

    if not hunk_lines and any(
        h.startswith(("rename from ", "rename to ", "old mode ", "new mode ", "similarity index 100%"))
        for h in header_lines
    ):
        return "\n".join(header_lines).rstrip("\n"), len(header_lines)

    deleted_res = _format_deleted_chunk(chunk_clean, lines, header_lines, hunk_lines)
    if deleted_res is not None:
        return deleted_res

    budget_remaining = max(0, max_total_lines - total_retained_lines - len(header_lines))
    file_keep_limit = max(0, min(max_lines_per_file, budget_remaining))

    if len(hunk_lines) > file_keep_limit:
        total_truncated = (len(hunk_lines) - file_keep_limit) + prev_truncated
        kept_hunk = hunk_lines[:file_keep_limit]
        line_str = "line" if total_truncated == 1 else "lines"
        kept_hunk.append(f"[... {total_truncated} {line_str} truncated to protect LLM context ...]")
        emitted = header_lines + kept_hunk
        return "\n".join(emitted).rstrip("\n"), len(emitted)
    if prev_truncated > 0:
        kept_hunk = list(hunk_lines)
        line_str = "line" if prev_truncated == 1 else "lines"
        kept_hunk.append(f"[... {prev_truncated} {line_str} truncated to protect LLM context ...]")
        emitted = header_lines + kept_hunk
        return "\n".join(emitted).rstrip("\n"), len(emitted)
    return chunk_clean, len(lines)


def strip_diff_bloat(
    diff_text: Optional[str],
    max_lines_per_file: Optional[int] = None,
    max_total_lines: Optional[int] = None,
) -> str:
    """
    Sanitize git diff text before passing to LLM advisors.

    Strips massive lockfiles, minified bundles, and binary assets while
    preserving the diff headers (so the LLM is aware which files changed).
    Collapses pure renames/mode-only changes to headers and pure deletions to
    `[N lines deleted]`. Truncates abnormally large single-file diffs and
    enforces a global line budget across all files.
    Guaranteed strictly idempotent across single and multi-file diffs.
    """
    if not diff_text or not diff_text.strip():
        return ""

    if max_lines_per_file is None:
        max_lines_per_file = _env_positive_int("TRIAD_DIFF_MAX_FILE_LINES", DEFAULT_DIFF_MAX_FILE_LINES)
    if max_total_lines is None:
        max_total_lines = _env_positive_int("TRIAD_DIFF_MAX_TOTAL_LINES", DEFAULT_DIFF_MAX_TOTAL_LINES)

    file_chunks = re.split(r"(?m)(?=^diff --git |^\[Diff omitted: \d+ remaining files)", diff_text)
    sanitized_chunks: List[str] = []
    total_retained_lines = 0

    for idx, chunk in enumerate(file_chunks):
        chunk_clean = chunk.rstrip("\n")
        if not chunk_clean.strip():
            continue
        if re.search(r"(?m)^\[Diff omitted: ", chunk_clean):
            sanitized_chunks.append(chunk_clean)
            total_retained_lines += len(chunk_clean.split("\n"))
            continue

        lines = chunk_clean.split("\n")
        file_name = os.path.basename(_extract_diff_file_path(lines).strip().strip("\"'")).lower()
        category, is_git_binary = _classify_omitted_chunk(file_name, chunk_clean)
        if category is not None:
            formatted, added_lines = _format_omitted_chunk(chunk_clean, lines, category, is_git_binary)
            sanitized_chunks.append(formatted)
            total_retained_lines += added_lines
            continue

        if total_retained_lines >= max_total_lines:
            _summarize_remaining_chunks(file_chunks[idx:], sanitized_chunks)
            break

        formatted, added_lines = _format_regular_diff_chunk(
            chunk_clean, lines, max_lines_per_file, max_total_lines, total_retained_lines
        )
        sanitized_chunks.append(formatted)
        total_retained_lines += added_lines

    return "\n\n".join(sanitized_chunks)


_CITE_RE = re.compile(r"([\w.\-/\\]+?\.\w+)(?::L?|#L|\s+line\s+|\s+L)(\d+)", re.IGNORECASE)
_HUNK_HDR_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_LEADING_DOT_SLASH_RE = re.compile(r"^(?:\./)+")
_VERDICT_APPROVED_RE = re.compile(r"^[\s*_`>#-]*VERDICT:\s*APPROVED[\s*_`.!]*$", re.IGNORECASE)
_VERDICT_REJECTED_RE = re.compile(r"VERDICT:\s*REJECTED", re.IGNORECASE)

SYNTH_DIFF_BUDGET_CHARS = 10_000
SYNTH_CONTEXT_BUDGET_CHARS = 2_000
CITATION_LINE_SLACK = 3


def is_approved_verdict(text: Optional[str]) -> bool:
    """True only when line 1 is `VERDICT: APPROVED` (light markdown tolerated) and no REJECTED verdict appears anywhere."""
    if not text or not text.strip():
        return False
    if _VERDICT_REJECTED_RE.search(text):
        return False
    first = text.strip().splitlines()[0]
    return bool(_VERDICT_APPROVED_RE.match(first))


def _extract_citations_from_responses(responses: List[str]) -> List[tuple]:
    citations: List[tuple] = []
    for resp in responses or []:
        if not resp:
            continue
        for m in _CITE_RE.finditer(resp):
            cite_path = _LEADING_DOT_SLASH_RE.sub("", m.group(1).replace("\\", "/"))
            try:
                cite_line = int(m.group(2))
            except ValueError:
                continue
            citations.append((cite_path, cite_line))
    return citations


def _parse_hunk_range(raw_line: str) -> tuple[int, int]:
    hm = _HUNK_HDR_RE.match(raw_line)
    start = int(hm.group(1)) if hm else 1
    count = int(hm.group(2)) if (hm and hm.group(2) is not None) else 1
    return start, start + max(count, 1) - 1


def _collect_block_hunks(hunk_lines: List[str]) -> List[tuple]:
    hunks: List[tuple] = []
    active_hunk_lines: Optional[List[str]] = None
    active_hunk_range = (0, 0)
    for raw_line in hunk_lines:
        if raw_line.startswith("@@ "):
            if active_hunk_lines is not None:
                hunks.append((active_hunk_range[0], active_hunk_range[1], active_hunk_lines))
            active_hunk_range = _parse_hunk_range(raw_line)
            active_hunk_lines = [raw_line]
        elif active_hunk_lines is not None:
            active_hunk_lines.append(raw_line)
    if active_hunk_lines is not None:
        hunks.append((active_hunk_range[0], active_hunk_range[1], active_hunk_lines))
    return hunks


def _parse_single_file_block(chunk: str) -> Optional[tuple]:
    lines = chunk.splitlines()
    if not lines or not lines[0].startswith(_DIFF_GIT_PREFIX):
        return None
    parts = lines[0].split()
    current_path = (parts[-1] if parts else "").removeprefix("b/").replace("\\", "/")
    first_hunk = next((i for i, ln in enumerate(lines[1:], 1) if ln.startswith("@@ ")), len(lines))
    headers = lines[:first_hunk]
    for hline in headers[1:]:
        if hline.startswith("+++ b/"):
            current_path = hline[6:].strip().replace("\\", "/")
    return (current_path, headers, _collect_block_hunks(lines[first_hunk:]))


def _parse_diff_file_blocks(diff: str) -> List[tuple]:
    file_blocks: List[tuple] = []
    for chunk in re.split(rf"(?m)(?=^{_DIFF_GIT_PREFIX})", diff):
        block = _parse_single_file_block(chunk)
        if block is not None:
            file_blocks.append(block)
    return file_blocks


def _citation_path_matches(diff_path: str, cite_path: str) -> bool:
    return diff_path == cite_path or diff_path.endswith("/" + cite_path) or cite_path.endswith("/" + diff_path)


def _match_cited_sections(file_blocks: List[tuple], citations: List[tuple], slack: int) -> List[str]:
    kept_sections: List[str] = []
    for fp, headers, hunks in file_blocks:
        matched_hunks = [
            "\n".join(h_lines)
            for h_start, h_end, h_lines in hunks
            if any(_citation_path_matches(fp, cp) and (h_start - slack) <= cl <= (h_end + slack) for cp, cl in citations)
        ]
        if matched_hunks:
            kept_sections.append("\n".join(headers + matched_hunks))
    return kept_sections


def extract_cited_hunks(
    diff: str,
    responses: List[str],
    *,
    slack: int = CITATION_LINE_SLACK,
    plain_cap: int = SYNTH_DIFF_BUDGET_CHARS,
) -> str:
    """Return CHANGED FILES list plus only unified-diff hunks cited as path:line in responses.

    A citation matches a hunk when its line falls within `slack` lines of the hunk's new-file range.
    Diffs without `diff --git` markers cannot be split per file, so they are returned whole up to `plain_cap`.
    """
    if not diff:
        return ""
    if _DIFF_GIT_PREFIX not in diff:
        return diff if len(diff) <= plain_cap else (diff[:plain_cap] + f"\n[... diff truncated, {len(diff) - plain_cap} chars omitted ...]")

    citations = _extract_citations_from_responses(responses)
    file_blocks = _parse_diff_file_blocks(diff)

    if not file_blocks:
        return diff if len(diff) <= plain_cap else (diff[:plain_cap] + f"\n[... diff truncated, {len(diff) - plain_cap} chars omitted ...]")

    files_section = "CHANGED FILES:\n" + "\n".join(f"- {fp}" for fp, _, _ in file_blocks)
    if not citations:
        return files_section

    kept_sections = _match_cited_sections(file_blocks, citations, slack)
    return files_section if not kept_sections else (files_section + "\n\n" + "\n\n".join(kept_sections))


def prepare_synthesis_evidence(
    diff: Optional[str],
    context: Optional[str],
    responses: List[str],
    *,
    diff_budget: int = SYNTH_DIFF_BUDGET_CHARS,
    context_budget: int = SYNTH_CONTEXT_BUDGET_CHARS,
) -> tuple:
    """Return (diff_text, context_text) for a synthesis prompt without silently losing evidence.

    - A diff delivered as `context` (callers sometimes do this) is treated as the diff.
    - Diffs within budget go in whole; larger ones are trimmed to cited hunks.
    - Long context is truncated with an explicit note instead of being dropped.
    """
    if not diff and context and _DIFF_GIT_PREFIX in context:
        diff, context = context, None
    diff_text = ""
    if diff:
        if len(diff) <= diff_budget:
            diff_text = diff
        else:
            diff_text = extract_cited_hunks(diff, responses, plain_cap=diff_budget)
            if len(diff_text) > diff_budget:
                omitted = len(diff_text) - diff_budget
                diff_text = diff_text[:diff_budget] + f"\n[... diff truncated, {omitted} chars omitted ...]"
    ctx_text = None
    if context:
        if len(context) <= context_budget:
            ctx_text = context
        else:
            ctx_text = context[:context_budget] + f"\n(context truncated, {len(context) - context_budget} chars omitted)"
    return diff_text, ctx_text


def extract_diff_file_paths(diff_text: Optional[str]) -> List[str]:
    """Return unique file paths touched by `diff --git` chunks in `diff_text`."""
    if not diff_text:
        return []
    paths: List[str] = []
    seen = set()
    for chunk in re.split(r"(?m)(?=^diff --git )", diff_text):
        if not chunk.startswith(_DIFF_GIT_PREFIX):
            continue
        fp = _extract_diff_file_path(chunk.splitlines())
        if fp and fp not in seen:
            seen.add(fp)
            paths.append(fp)
    return paths


_AGENT_INSTRUCTION_FILES = frozenset({
    "claude.md", "claude.local.md", "agents.md", "agent.md", "gemini.md",
    "skill.md", "soul.md", "tools.md", "memory.md", "copilot-instructions.md",
    "hermes.md", ".hermes.md", "conventions.md", "identity.md", "user.md",
    ".cursorrules", ".windsurfrules", "llms.txt",
})
_AGENT_INSTRUCTION_SUFFIXES = (".prompt.md", ".instructions.md")
_PROTECTED_DIR_PREFIXES = (
    ".claude/", ".agents/", ".github/", ".gemini/", ".codex/", ".cursor/",
    ".clinerules/", ".roo/", ".kiro/", ".windsurf/", ".continue/",
)
_TRIVIAL_DOC_EXTENSIONS = frozenset({".md", ".rst"})
_INDEX_SPECIAL_MODE_RE = re.compile(r"^index [0-9a-f]+\.\.[0-9a-f]+ (?:120000|100755)$")
TRIVIAL_DIFF_MAX_CHARS = 20_000
_TRIVIAL_SECRET_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}"
    r"|gh[pousr]_[A-Za-z0-9_]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{30,}"
    r"|xox[baprs]-[0-9A-Za-z-]{10,}"
    r"|-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----"
    r"|Bearer\s+[A-Za-z0-9._\-]{24,})"
)


_TRIVIAL_DISALLOWED_PREFIXES = (
    "old mode ", "new mode ", "rename from ", "rename to ",
    "copy from ", "copy to ",
    "new file mode 120", "new file mode 100755", "deleted file mode ",
    _BINARY_FILES_PREFIX, _GIT_BINARY_PATCH_PREFIX,
)


def _is_trivial_doc_chunk(chunk: str) -> bool:
    lines = chunk.splitlines()
    fp = _extract_diff_file_path(lines)
    if not fp:
        return False
    header_end = next((i for i, ln in enumerate(lines[1:], 1) if ln.startswith("@@ ")), len(lines))
    if any(
        line.startswith(_TRIVIAL_DISALLOWED_PREFIXES) or _INDEX_SPECIAL_MODE_RE.match(line)
        for line in lines[1:header_end]
    ):
        return False
    norm = _LEADING_DOT_SLASH_RE.sub("", fp.replace("\\", "/")).lower()
    base = os.path.basename(norm)
    if (
        base in _AGENT_INSTRUCTION_FILES
        or base.endswith(_AGENT_INSTRUCTION_SUFFIXES)
        or any(f"/{p}" in f"/{norm}" for p in _PROTECTED_DIR_PREFIXES)
    ):
        return False
    _, ext = os.path.splitext(base)
    if ext not in _TRIVIAL_DOC_EXTENSIONS or not is_doc_or_asset_file(fp):
        return False
    return not any(
        ln.startswith("+") and not ln.startswith("+++ ") and _TRIVIAL_SECRET_RE.search(ln)
        for ln in lines[header_end:]
    )


def is_trivial_diff(diff_text: Optional[str], *, max_chars: int = TRIVIAL_DIFF_MAX_CHARS) -> bool:
    """Return True only when every `diff --git` chunk touches non-instruction .md/.rst docs within budget and without secrets or metadata changes."""
    if not diff_text or not diff_text.strip() or len(diff_text) > max_chars:
        return False
    if re.search(r"(?m)^diff --(?:cc|combined) ", diff_text):
        return False

    parts = re.split(rf"(?m)(?=^{_DIFF_GIT_PREFIX})", diff_text)
    if parts and not parts[0].startswith(_DIFF_GIT_PREFIX) and re.search(r"(?m)^(?:---|\+\+\+|@@) ", parts[0]):
        return False
    chunks = [c for c in parts if c.startswith(_DIFF_GIT_PREFIX)]
    return bool(chunks) and all(_is_trivial_doc_chunk(chunk) for chunk in chunks)


__all__ = [
    "clean_git_env",
    "kill_process_tree",
    "is_port_open",
    "classify_advisor_response",
    "is_failed_advisor_response",
    "LOCKFILE_NAMES",
    "MINIFIED_EXTENSIONS",
    "KEY_MATERIAL_NAMES",
    "KEY_MATERIAL_EXTENSIONS",
    "BINARY_ASSET_EXTENSIONS",
    "DOC_EXTENSIONS",
    "ASSET_EXTENSIONS",
    "NON_CODE_METADATA_FILES",
    "CODE_OR_CONFIG_EXTENSIONS",
    "is_doc_or_asset_file",
    "strip_diff_bloat",
    "extract_cited_hunks",
    "prepare_synthesis_evidence",
    "is_approved_verdict",
    "extract_diff_file_paths",
    "is_trivial_diff",
]

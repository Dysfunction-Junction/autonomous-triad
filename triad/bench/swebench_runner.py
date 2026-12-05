#!/usr/bin/env python3
"""
SWE-bench Verified Runner for Autonomous Multi-Agent Triad.
Evaluates the Triad Advisory Council (Antigravity <-> Claude Code <-> OpenAI Codex)
against public SWE-bench Verified instances with $0 incremental API cost.

Key Capabilities:
- Loads curated SWE-bench Verified instances (astropy, django, pytest, etc.).
- Multi-engine support: auto (Claude -> Codex failover), claude, codex, bare_single (single baseline).
- Mode selection: 'debug' (surgical error diagnosis) or 'architect' (system design & refactoring).
- Extract unified diff patches and code solutions from model responses.
- Worktree Isolation (Phase C): Every patch application runs inside an isolated git worktree
  via triad.worktree.isolated_worktree, automatically pruned on exit. Untrusted tests run only
  in a restricted Docker sandbox and never fall back to host execution.
- Real Git Patch Application:
    1. Downloads & caches target base files from repo at base_commit.
    2. Initializes base git state inside the isolated worktree.
    3. Runs 'git apply --check' and 'git apply' to verify syntactic & context alignment.
    4. Applies instance's real test_patch via 'git apply'.
- Real Test Execution & Multi-Metric Evaluation:
    Runs the instance's real FAIL_TO_PASS tests in the restricted Docker sandbox.
    Strictly scores 'Real Test-Verified' based on actual passing tests (code 0).
    Separately tracks 'Git Apply Succeeded' and 'Semantic Judge Match' diagnostic metrics.
- Zero Lingering Worktrees: Guarantees 'git worktree list' is clean after execution.
- Logs per-instance outcomes and outputs the verified benchmark score.
"""

# Tags: bench, docker, verification
# Links: triad/bench/docker_harness.py, triad/bench/swebench_instances.json
# Queries: "how is a SWE-bench instance checked out", "which instances are verified"

_DIFF_GIT_PREFIX = "diff --git "
_RENAME_FROM_PREFIX = "rename from "
_DEV_NULL_SUFFIX = "dev/null"
_GIT_AUTOCRLF_FALSE = "core.autocrlf=false"
_INFRA_ERROR_PREFIX = "Infrastructure error"
_BANNER_LINE = "=" * 80


import sys
import os
import re
import json
import argparse
import tempfile
import subprocess
import urllib.request
import urllib.error
from urllib.parse import quote
import threading
import concurrent.futures
from contextlib import nullcontext
from pathlib import Path
from typing import Dict, Any, List, Tuple, Optional

# Ensure repo root and triad directory are importable
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
TRIAD_DIR = Path(__file__).resolve().parent.parent
for p in [str(REPO_ROOT), str(TRIAD_DIR)]:
    if p not in sys.path:
        sys.path.insert(0, p)

# Ensure UTF-8 output on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from triad_engine import query_advisory_council, query_claude, query_codex
from triad.bench.run_bench import _codex_may_grade, _judge_response_failed, _keep_claude_as_judge
from triad.patching import fenced_blocks
from triad.paths import resolve_cli_path
from triad.worktree import isolated_worktree, list_worktrees, get_repo_root, WarmWorktreePool

DEFAULT_INSTANCES_FILE = Path(__file__).resolve().parent / "swebench_instances.json"
CACHE_DIR = Path(__file__).resolve().parent / ".cache"


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Blocks automatic redirects so a scheme/host check on the original URL can't be bypassed."""
    def redirect_request(self, *args, **kwargs):
        return None


urllib.request.install_opener(urllib.request.build_opener(_NoRedirectHandler))


def load_instances(file_path: Path) -> List[Dict[str, Any]]:
    """Loads SWE-bench instances from JSON file."""
    with resolve_cli_path(file_path, kind="input").open(encoding="utf-8") as f:
        return json.load(f)


_GIT_SIMPLE_ESCAPES = {"n": 10, "t": 9, "b": 8, "r": 13, "a": 7, "v": 11, "f": 12}


def _decode_git_escape(inner: str, i: int, out: bytearray) -> int:
    """Decode one backslash escape starting at inner[i]; return next index."""
    n = len(inner)
    nxt = inner[i + 1]
    if nxt in _GIT_SIMPLE_ESCAPES:
        out.append(_GIT_SIMPLE_ESCAPES[nxt])
        return i + 2
    if nxt in ('"', "\\"):
        out.append(ord(nxt))
        return i + 2
    if nxt in "01234567":
        octal = nxt
        j = i + 2
        while j < n and len(octal) < 3 and inner[j] in "01234567":
            octal += inner[j]
            j += 1
        out.append(int(octal, 8) & 0xFF)
        return j
    out.extend(nxt.encode("utf-8", errors="surrogateescape"))
    return i + 2


def _unquote_git_path(p: str) -> str:
    """Decode a Git C-quoted path (core.quotePath).

    Git quotes bytes, not Unicode code points: ``\\303\\251`` is the UTF-8
    sequence for é, and ``\\"`` is a literal quote. ``unicode_escape`` treats
    those octals as code points and would turn café into cafÃ©.
    """
    p = p.strip()
    if len(p) < 2 or not (p.startswith('"') and p.endswith('"')):
        return p
    inner = p[1:-1]
    out = bytearray()
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch != "\\" or i + 1 >= n:
            out.extend(ch.encode("utf-8", errors="surrogateescape"))
            i += 1
        else:
            i = _decode_git_escape(inner, i, out)
    return out.decode("utf-8", errors="surrogateescape")


def _clean_git_diff_path(raw: str) -> Optional[str]:
    """Cleans a raw file path from a diff header, stripping prefixes, tabs/timestamps, and quotes."""
    if not raw:
        return None
    raw = raw.split("\t")[0].strip()
    unquoted = _unquote_git_path(raw)
    if unquoted in ("/dev/null", _DEV_NULL_SUFFIX):
        return None
    if unquoted.startswith(("a/", "b/", "./")):
        unquoted = unquoted[2:]
    unquoted = unquoted.strip()
    return unquoted if unquoted else None


def _tokenize_quoted_diff_args(rest: str) -> List[str]:
    """Split git diff header arguments respecting double quotes and backslash escapes."""
    parts: List[str] = []
    current: List[str] = []
    in_quote = False
    escape = False
    for ch in rest:
        if escape:
            current.append(ch)
            escape = False
        elif ch == "\\":
            current.append(ch)
            escape = True
        elif ch == '"':
            in_quote = not in_quote
            current.append(ch)
        elif ch.isspace() and not in_quote:
            if current:
                parts.append("".join(current))
                current = []
        else:
            current.append(ch)
    if current:
        parts.append("".join(current))
    return parts


def _split_git_diff_header(header_line: str) -> List[str]:
    """
    Parses 'diff --git <src> <dst>' supporting paths with spaces and C-quotes.
    e.g. 'diff --git "a/path with space/f.py" "b/path with space/f.py"'
    or 'diff --git a/src.py b/src.py'
    """
    raw = header_line.strip()
    if not raw.startswith(_DIFF_GIT_PREFIX):
        return []
    rest = raw[len(_DIFF_GIT_PREFIX):].strip()
    parts = _tokenize_quoted_diff_args(rest)
    if len(parts) == 2:
        return parts
    if rest.startswith("a/"):
        for index in range(2, len(rest)):
            if rest[index - 1].isspace() and rest.startswith("b/", index):
                return [rest[:index].rstrip(), rest[index:]]
    return parts


def _hunk_span(line: str) -> Optional[Tuple[int, int]]:
    """Return (old_lines, new_lines) for a @@ hunk header, or None."""
    m = re.match(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)
    if not m:
        return None
    old_n = int(m.group(1)) if m.group(1) is not None else 1
    new_n = int(m.group(2)) if m.group(2) is not None else 1
    return old_n, new_n


def _looks_like_file_header(lines: List[str], index: int) -> bool:
    """True when index starts a ---/+++/@@ file preamble, even if hunk counts ran long."""
    return (
        index + 2 < len(lines)
        and lines[index].startswith("--- ")
        and lines[index + 1].startswith("+++ ")
        and lines[index + 2].startswith("@@")
    )


def _consume_hunk_line(line: str, old_left: int, new_left: int) -> Tuple[int, int, bool]:
    """Apply one hunk body line. The bool is False when the line is not body text."""
    if line == "":
        return old_left - 1, new_left - 1, True
    if line.startswith("\\"):
        return old_left, new_left, True
    if line.startswith("-"):
        return old_left - 1, new_left, True
    if line.startswith("+"):
        return old_left, new_left - 1, True
    if line.startswith(" "):
        return old_left - 1, new_left - 1, True
    return old_left, new_left, False


def _step_hunk_state(lines: List[str], i: int, in_hunk: bool, old_left: int, new_left: int) -> Tuple[bool, int, int, bool]:
    """Advance hunk state at lines[i]. Returns (in_hunk, old_left, new_left, should_continue)."""
    line = lines[i]
    if in_hunk:
        if _looks_like_file_header(lines, i):
            return False, old_left, new_left, False
        old_left, new_left, consumed = _consume_hunk_line(line, old_left, new_left)
        if not consumed:
            return False, old_left, new_left, False
        return (old_left > 0 or new_left > 0), old_left, new_left, True
    if line.startswith("@@"):
        span = _hunk_span(line)
        if span:
            old_left, new_left = span
            return (old_left > 0 or new_left > 0), old_left, new_left, True
        return False, old_left, new_left, True
    return False, old_left, new_left, False


def _iter_non_hunk_diff_headers(diff_text: str):
    """Yield (index, lines) for header lines outside hunk bodies, skipping hunk lines cleanly."""
    lines = diff_text.splitlines()
    i = 0
    in_hunk = False
    old_left = 0
    new_left = 0
    while i < len(lines):
        was_in_hunk = in_hunk
        in_hunk, old_left, new_left, advance_one = _step_hunk_state(lines, i, in_hunk, old_left, new_left)
        if advance_one:
            i += 1
            continue
        if was_in_hunk and not in_hunk:
            continue
        advance = yield i, lines
        i += advance if advance else 1


def _rename_prefix_for_line(line: str, base_only: bool) -> str:
    """Return matching rename prefix if line is a rename header, else empty string."""
    if line.startswith(_RENAME_FROM_PREFIX):
        return _RENAME_FROM_PREFIX
    if not base_only and line.startswith("rename to "):
        return "rename to "
    return ""


def _collect_diff_header_paths(lines: List[str], i: int, *, base_only: bool) -> Tuple[List[str], int]:
    """Extract cleaned file path(s) from header at lines[i] and return (paths, line_advance)."""
    line = lines[i]
    if not base_only and line.startswith(_DIFF_GIT_PREFIX):
        return [c for c in (_clean_git_diff_path(p) for p in _split_git_diff_header(line)) if c], 1
    if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
        found = [_clean_git_diff_path(line[4:])]
        if not base_only:
            found.append(_clean_git_diff_path(lines[i + 1][4:]))
        return [c for c in found if c], 2
    prefix = _rename_prefix_for_line(line, base_only)
    if prefix:
        c = _clean_git_diff_path(line[len(prefix):])
        return ([c] if c else []), 1
    return [], 1


def _extract_diff_paths(diff_text: str, *, base_only: bool) -> List[str]:
    """Shared extractor for extract_files_from_diff and extract_base_files_needed."""
    if not diff_text:
        return []
    found = set()
    gen = _iter_non_hunk_diff_headers(diff_text)
    try:
        idx, lines = next(gen)
        while True:
            paths, advance = _collect_diff_header_paths(lines, idx, base_only=base_only)
            found.update(paths)
            idx, lines = gen.send(advance)
    except StopIteration:
        pass
    return sorted(found)


def extract_files_from_diff(diff_text: str) -> List[str]:
    """Extracts target file paths mentioned in a unified diff or patch, handling spaces and quotes."""
    return _extract_diff_paths(diff_text, base_only=False)


def extract_base_files_needed(diff_text: str) -> List[str]:
    """
    Extracts only pre-existing source files that must be present at base_commit.
    Handles filenames with spaces, tabs, and git C-style quoting.
    Matches paired '---' lines directly followed by '+++' lines, plus 'rename from' headers.
    Ignores newly created files (/dev/null).
    """
    return _extract_diff_paths(diff_text, base_only=True)


def _normalize_hunk_body_line(line: str) -> str:
    """Ensure unchanged/empty hunk lines carry the required leading space."""
    if line == "":
        return " "
    if not line.startswith(("+", "-", " ", "\\")):
        return " " + line
    return line


def normalize_unified_diff(patch_text: str) -> str:
    """
    Normalizes LLM-generated unified diffs for git apply compatibility:
    1. Ensures empty context lines inside hunks have the mandatory leading space.
    2. Converts CRLF to LF.
    3. Preserves exact line contents (including code indentation and trailing spaces).
    """
    if not patch_text:
        return ""

    raw_lines = patch_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    start = 0
    while start < len(raw_lines) and raw_lines[start] == "":
        start += 1
    end = len(raw_lines)
    while end > start and raw_lines[end - 1] == "":
        end -= 1

    fixed = []
    in_hunk = False
    for line in raw_lines[start:end]:
        if line.startswith("@@") and "@@" in line[2:]:
            in_hunk = True
            fixed.append(line)
        elif line.startswith(("diff ", "--- ", "+++ ", "index ")):
            in_hunk = False
            fixed.append(line)
        else:
            fixed.append(_normalize_hunk_body_line(line) if in_hunk else line)
    return "\n".join(fixed) + "\n"


def _extract_raw_patch_text(response: str) -> str:
    """Extract fenced or unfenced unified diff text from an advisor response."""
    diff_blocks = list(fenced_blocks(response, "diff", "patch"))
    if diff_blocks:
        return "\n\n".join(b.strip() for b in diff_blocks)
    raw_diff_start = re.search(r"(?:diff\s+--git|---\s+[ab]/)", response)
    if not raw_diff_start:
        return ""
    end_idx = response.find("\n\n\n", raw_diff_start.start())
    raw_slice = response[raw_diff_start.start():] if end_idx == -1 else response[raw_diff_start.start():end_idx]
    return raw_slice.strip()


def extract_proposed_patch(response: str, expected_files: Optional[List[str]] = None) -> Dict[str, Any]:
    """
    Extracts the proposed unified diff patch or code replacement from model output.
    Returns dictionary with raw patch, parsed files, hunks, and validity status.
    """
    patch_text = _extract_raw_patch_text(response)
    code_snippets = [b.strip() for b in fenced_blocks(response, "", "python", "py")]
    if patch_text:
        patch_text = normalize_unified_diff(patch_text)

    target_files = extract_files_from_diff(patch_text) if patch_text else []
    if not target_files and expected_files:
        target_files = [f for f in expected_files if f in response]

    added_lines = [
        line[1:].strip() for line in patch_text.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]
    deleted_lines = [
        line[1:].strip() for line in patch_text.splitlines()
        if line.startswith("-") and not line.startswith("---")
    ]

    return {
        "patch_text": patch_text,
        "code_snippets": code_snippets,
        "target_files": target_files,
        "added_lines": added_lines,
        "deleted_lines": deleted_lines,
        "has_diff": bool(patch_text),
    }


def _git_apply_stat_ok(patch_text: str) -> bool:
    """Run `git apply --recount --stat` on patch_text; return True if git parsed it cleanly."""
    temp_patch = None
    try:
        temp_fd, temp_patch = tempfile.mkstemp(suffix=".patch", prefix="swebench_")
        with os.fdopen(temp_fd, "w", encoding="utf-8", errors="replace") as f:
            f.write(patch_text + "\n")
        proc = subprocess.run(
            ["git", "apply", "--recount", "--stat", temp_patch],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5,
        )
        return proc.returncode == 0
    except Exception:
        return False
    finally:
        if temp_patch and os.path.exists(temp_patch):
            try:
                os.remove(temp_patch)
            except Exception:
                pass


def verify_git_patch_syntax(patch_text: str) -> Tuple[bool, str]:
    """
    Dry-run git patch syntax verification.
    Verifies that the extracted patch is a syntactically coherent unified diff.
    """
    if not patch_text.strip():
        return False, "No unified diff found"

    lines = [l for l in patch_text.splitlines() if l.strip()]
    has_header = any(l.startswith(("---", "diff --git")) for l in lines)
    has_hunk = any(_hunk_span(line) is not None for line in lines)
    has_diff_op = any(l.startswith(("+", "-")) for l in lines)

    if not has_header:
        return False, "Missing diff headers ('---' or 'diff --git')"
    if not has_hunk and not has_diff_op:
        return False, "Missing hunk header or +/- changes"
    if _git_apply_stat_ok(patch_text):
        return True, "Valid unified diff (git apply parsed successfully)"
    return True, "Valid unified diff format (headers and hunks present)"


def _atomic_write_cached_bytes(cache_path: Path, content: bytes) -> Path:
    """Atomically write normalized bytes to cache_path and return cache_path."""
    fd, tmp_path = tempfile.mkstemp(dir=str(cache_path.parent), prefix="tmp_cache_")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        os.replace(tmp_path, str(cache_path))
        return cache_path
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _fetch_from_bare_repo(bare_repo: Path, base_commit: str, clean_rel: Path, cache_path: Path, repos_dir: Path) -> Tuple[Optional[Path], Optional[str]]:
    """Extract base file from a local bare git clone."""
    bare_repo = bare_repo.resolve()
    if not bare_repo.is_relative_to(repos_dir):
        return None, "Bare repository is outside the cache"
    cmd = ["git", f"--git-dir={bare_repo}", "show", f"{base_commit}:{clean_rel.as_posix()}"]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=15)
        if res.returncode == 0:
            return _atomic_write_cached_bytes(cache_path, res.stdout.replace(b"\r\n", b"\n")), None
    except subprocess.TimeoutExpired as exc:
        return None, f"Local bare-repository lookup timed out: {exc}"
    except OSError as exc:
        return None, f"Local bare-repository lookup failed: {exc}"
    return None, f"File or commit is unavailable in local bare repository {bare_repo}"


def ensure_base_file(repo: str, base_commit: str, rel_path: str) -> Tuple[Optional[Path], Optional[str]]:
    """
    Fetches base file from GitHub at base_commit and caches locally.
    Enforces path containment and atomic write.
    Returns (cached_path, error_description).
    """
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/\w[\w.-]*", repo, re.ASCII):
        return None, "Invalid GitHub repository"
    if not re.fullmatch(r"[0-9A-Fa-f]{7,64}", base_commit):
        return None, "Invalid Git commit ID"
    clean_rel = Path(rel_path)
    if clean_rel.is_absolute() or clean_rel.drive or not clean_rel.parts or ".." in clean_rel.parts:
        return None, "Invalid path or traversal"

    cache_path = (CACHE_DIR / repo / base_commit / clean_rel).resolve()
    if not cache_path.is_relative_to(CACHE_DIR.resolve()):
        return None, "Path traversal attempt"
    if cache_path.exists():
        return cache_path, None

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    from triad.bench.docker_harness import resolve_bare_repo
    repos_dir = (CACHE_DIR / "repos").resolve()
    bare_repo = resolve_bare_repo(repos_dir, repo)
    if bare_repo is not None:
        return _fetch_from_bare_repo(bare_repo, base_commit, clean_rel, cache_path, repos_dir)

    url = f"https://raw.githubusercontent.com/{repo}/{base_commit}/{quote(clean_rel.as_posix())}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "TriadBench/1.0"})
        if req.type != "https":
            return None, f"Refusing non-HTTP(S) URL scheme: {req.type}"
        with urllib.request.urlopen(req, timeout=15) as resp:  # nosec B310
            return _atomic_write_cached_bytes(cache_path, resp.read().replace(b"\r\n", b"\n")), None
    except urllib.error.HTTPError as e:
        return None, f"HTTP_{e.code}"
    except Exception as e:
        return None, f"Network_error_{e}"


def _fast_gold_patch_match(proposed_patch: str, full_response: str, gold_patch: str) -> Optional[str]:
    """Return match reason if proposed_patch/response trivially matches gold_patch, else None."""
    if proposed_patch and gold_patch:
        norm_proposed = normalize_unified_diff(proposed_patch).strip()
        norm_gold = normalize_unified_diff(gold_patch).strip()
        if norm_proposed and norm_proposed == norm_gold:
            return "Exact gold-patch match (normalized diff identical)"
    gold_additions = [l[1:].strip() for l in gold_patch.splitlines() if l.startswith("+") and not l.startswith("+++") and l.strip()[1:].strip()]
    if gold_additions:
        solution_blob = (proposed_patch + "\n" + full_response).lower()
        matched_additions = sum(1 for add in gold_additions if add.lower() in solution_blob)
        if matched_additions == len(gold_additions):
            return f"Exact gold-patch match ({matched_additions}/{len(gold_additions)} key changes verified)"
    return None


def _run_semantic_judge_with_failover(judge_prompt: str, active_judge: str, author_engine: str) -> Tuple[str, str]:
    """Query primary semantic judge and fail over if allowed."""
    primary = "codex" if active_judge in ("asymmetric", "codex") else "claude"
    ask = query_codex if primary == "codex" else query_claude
    fallback_name = "claude" if primary == "codex" else "codex"
    fallback = query_claude if primary == "codex" else query_codex
    judge_verdict = ask(judge_prompt, mode="general", timeout=40)
    if not _judge_response_failed(judge_verdict):
        return judge_verdict, primary
    if not _codex_may_grade(author_engine, fallback_name):
        print("[Triad] Claude could not judge this Codex-authored patch. Codex will not grade it.", file=sys.stderr)
        return judge_verdict, primary
    judge_verdict = fallback(judge_prompt, mode="general", timeout=40)
    print(f"[Triad] Judge failover: {primary} could not answer; {fallback_name} judged this instance.", file=sys.stderr)
    return judge_verdict, fallback_name


def verify_semantic_resolution(
    instance: Dict[str, Any],
    proposed_patch: str,
    full_response: str,
    engine: str = "auto",
    *,
    judge_engine: Optional[str] = None,
    author_engine: str = "",
) -> Tuple[bool, str]:
    """
    Semantic resolution check using Model-as-a-Judge against gold patch and SWE-bench test criteria.

    ``engine`` is the legacy judge selector. Claude is the primary judge.
    Codex answers only when Claude cannot. ``"asymmetric"`` and ``"codex"``
    are explicit Codex-first overrides.
    """
    active_judge = judge_engine if judge_engine is not None else engine
    gold_patch = instance.get("patch", "")
    fail_to_pass = instance.get("FAIL_TO_PASS", [])
    problem = instance.get("problem_statement", "")[:1200]

    fast_reason = _fast_gold_patch_match(proposed_patch, full_response, gold_patch)
    if fast_reason is not None:
        return True, fast_reason

    fail_tests_str = "\n".join(f"- {t}" for t in fail_to_pass[:6])
    judge_prompt = (
        "You are an automated SWE-bench test harness simulation evaluator.\n"
        "Determine if the proposed code patch or solution resolves the issue and satisfies the test criteria.\n\n"
        f"ISSUE:\n{problem}\n\n"
        f"FAILING TESTS THAT MUST PASS:\n{fail_tests_str}\n\n"
        f"REFERENCE GOLD PATCH:\n```diff\n{gold_patch[:1500]}\n```\n\n"
        f"PROPOSED SOLUTION TO EVALUATE:\n```\n{proposed_patch or full_response[:2000]}\n```\n\n"
        "CRITERIA:\n"
        "1. Does the proposed patch directly target the root cause of the issue?\n"
        "2. Does it apply the correct functional fix matching or equivalent to the reference gold patch?\n"
        "3. Would this fix make the specified failing tests pass without introducing syntax errors or regressions?\n"
        "Score the reviewer's final verdict and proposed code, not exploratory or retracted hypotheses.\n\n"
        "Answer with exactly 'VERDICT: RESOLVED' or 'VERDICT: UNRESOLVED' on the first line, "
        "followed by a 1-sentence rationale on the second line."
    )

    try:
        judge_verdict, judged_by = _run_semantic_judge_with_failover(judge_prompt, active_judge, author_engine)
        raw_verdict = (judge_verdict or "").strip()
        if not raw_verdict or _judge_response_failed(raw_verdict) or "timeout" in raw_verdict.lower():
            return False, f"Judge error: {raw_verdict or 'No response'}"

        lines = raw_verdict.splitlines()
        first_line = lines[0].strip() if lines else ""
        rationale = lines[1].strip() if len(lines) > 1 else raw_verdict[:120]
        is_resolved = bool(re.search(r"\bVERDICT:\s*RESOLVED\b", first_line, re.IGNORECASE))
        is_unresolved = bool(re.search(r"\bVERDICT:\s*UNRESOLVED\b", first_line, re.IGNORECASE))
        if is_resolved and not is_unresolved:
            return True, f"Verified by {judged_by}: {rationale}"
        return False, f"Unresolved by {judged_by}: {rationale}"
    except Exception as e:
        return False, f"Judge exception ({e})"


def _parse_fail_to_pass(raw_fail_to_pass: Any) -> List[str]:
    """Parse FAIL_TO_PASS field from string or list into a list of test names."""
    if isinstance(raw_fail_to_pass, str):
        try:
            return json.loads(raw_fail_to_pass)
        except Exception:
            return [t.strip().strip("'\"") for t in raw_fail_to_pass.strip("[]").split(",") if t.strip()]
    if isinstance(raw_fail_to_pass, list):
        return raw_fail_to_pass
    return []


def _is_newly_created_patch_file(rel: str, test_patch: str, candidate_patch_text: str) -> bool:
    """Return True if rel is created from /dev/null in either test_patch or candidate_patch_text."""
    for patch_src in (test_patch, candidate_patch_text):
        if (
            f"--- /dev/null\n+++ b/{rel}" in patch_src
            or f"--- /dev/null\n+++ {rel}" in patch_src
            or f"--- a/dev/null\n+++ b/{rel}" in patch_src
        ):
            return True
    return False


def _stage_cached_base_file(wt: Path, rel: str, cached_file: Path) -> Tuple[bool, Optional[str]]:
    """Copy cached_file into wt/rel (if contained) and `git add -f`. Returns (added, err_msg)."""
    dest = (wt / rel).resolve()
    if not dest.is_relative_to(wt.resolve()):
        return False, None
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(cached_file.read_bytes())
    staged = subprocess.run(["git", "-C", str(wt), "-c", _GIT_AUTOCRLF_FALSE, "add", "-f", rel], capture_output=True, text=True)
    if staged.returncode != 0:
        detail = (staged.stderr or staged.stdout or "git add failed").strip().splitlines()[0]
        return False, f"git add {rel}: {detail}"
    return True, None


def _commit_materialized_base_files(wt: Path) -> Optional[str]:
    """Commit staged base files in wt; return error string on failure or None."""
    committed = subprocess.run([
        "git", "-C", str(wt), "-c", _GIT_AUTOCRLF_FALSE,
        "-c", "user.name=TriadBench", "-c", "user.email=bench@triad.local",
        "commit", "-m", "Initialize base files at base_commit",
    ], capture_output=True, text=True)
    if committed.returncode != 0:
        detail = (committed.stderr or committed.stdout or "git commit failed").strip().splitlines()[0]
        return f"git commit base files: {detail}"
    return None


def _materialize_base_files_in_wt(
    wt: Path,
    repo: str,
    base_commit: str,
    all_needed_files: List[str],
    test_patch: str,
    candidate_patch_text: str,
) -> Tuple[int, List[str]]:
    """Fetch, stage, and commit needed base files into wt. Returns (files_added, infra_errors)."""
    infra_errors: List[str] = []
    files_added = 0
    for rel in all_needed_files:
        cached_file, err = ensure_base_file(repo, base_commit, rel)
        if cached_file and cached_file.exists():
            added, stage_err = _stage_cached_base_file(wt, rel, cached_file)
            if stage_err:
                infra_errors.append(stage_err)
            elif added:
                files_added += 1
        elif err and not rel.endswith(_DEV_NULL_SUFFIX) and not _is_newly_created_patch_file(rel, test_patch, candidate_patch_text):
            infra_errors.append(f"{rel} ({err})")

    if files_added > 0 and not infra_errors:
        commit_err = _commit_materialized_base_files(wt)
        if commit_err:
            infra_errors.append(commit_err)
    return files_added, infra_errors


def _reset_worktree_for_retry(wt: Path, err_label: str) -> Optional[subprocess.CompletedProcess]:
    """Reset worktree between apply retries; return error CompletedProcess on infra failure."""
    reset = subprocess.run(["git", "-C", str(wt), "reset", "--hard", "-q"], capture_output=True, text=True)
    clean = subprocess.run(["git", "-C", str(wt), "clean", "-fd"], capture_output=True, text=True)
    if reset.returncode == 0 and clean.returncode == 0:
        return None
    failed = reset if reset.returncode != 0 else clean
    detail = (failed.stderr or failed.stdout or "git retry cleanup failed").strip().splitlines()[0]
    return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr=f"Infrastructure error resetting {err_label}: {detail}")


def _try_fuzzy_patch_apply(wt: Path, candidate_patch_text: str) -> bool:
    """Attempt fuzzy patch fallback via apply_patch_text."""
    try:
        try:
            from triad_engine import apply_patch_text
        except ImportError:
            from triad.triad_engine import apply_patch_text
        return bool(apply_patch_text(candidate_patch_text, cwd=wt, allow_3way=True))
    except Exception:
        return False


def _apply_candidate_patch_cascading(wt: Path, cand_patch_file: Path, candidate_patch_text: str) -> Tuple[subprocess.CompletedProcess, str]:
    """Try strict, 3-way, and fuzzy git apply in wt. Returns (CompletedProcess, apply_method)."""
    res_apply = subprocess.run([
        "git", "-C", str(wt), "-c", _GIT_AUTOCRLF_FALSE,
        "apply", "--recount", "--ignore-space-change", "--ignore-whitespace", str(cand_patch_file),
    ], capture_output=True, text=True)
    if res_apply.returncode == 0:
        return res_apply, "strict"

    if (res_apply.stderr or "").startswith(_INFRA_ERROR_PREFIX):
        return res_apply, "strict"

    retry_err = _reset_worktree_for_retry(wt, "retry state")
    if retry_err is not None:
        return retry_err, "strict"
    res_apply = subprocess.run([
        "git", "-C", str(wt), "-c", _GIT_AUTOCRLF_FALSE,
        "apply", "--3way", "--recount", "--ignore-space-change", "--ignore-whitespace", str(cand_patch_file),
    ], capture_output=True, text=True)
    if res_apply.returncode == 0:
        return res_apply, "3way"

    if (res_apply.stderr or "").startswith(_INFRA_ERROR_PREFIX):
        return res_apply, "strict"

    retry_err = _reset_worktree_for_retry(wt, "fuzzy retry state")
    if retry_err is not None:
        return retry_err, "strict"
    if _try_fuzzy_patch_apply(wt, candidate_patch_text):
        return subprocess.CompletedProcess(args=[], returncode=0, stdout="applied via fuzzy fallback", stderr=""), "fuzzy"
    return res_apply, "strict"


def _apply_test_patch_file(wt: Path, patch_dir: Path, test_patch: str) -> bool:
    """Apply authoritative test_patch in wt (strict then 3-way)."""
    if not test_patch:
        return True
    tpatch_file = patch_dir / "test.patch"
    tpatch_file.write_bytes(normalize_unified_diff(test_patch).encode("utf-8"))
    res_t = subprocess.run([
        "git", "-C", str(wt), "-c", _GIT_AUTOCRLF_FALSE,
        "apply", "--recount", "--ignore-space-change", "--ignore-whitespace", str(tpatch_file),
    ], capture_output=True, text=True)
    if res_t.returncode != 0:
        res_t = subprocess.run([
            "git", "-C", str(wt), "-c", _GIT_AUTOCRLF_FALSE,
            "apply", "--3way", "--recount", "--ignore-space-change", "--ignore-whitespace", str(tpatch_file),
        ], capture_output=True, text=True)
    return res_t.returncode == 0


def _evaluate_applied_patch_in_wt(
    instance: Dict[str, Any],
    candidate_patch_text: str,
    full_response: str,
    repo: str,
    base_commit: str,
    test_patch: str,
    fail_to_pass: List[str],
    test_patch_applied: bool,
    apply_method: str,
    engine: str,
    judge_engine: str,
    use_docker: bool,
) -> Dict[str, Any]:
    """Run Docker tests (if enabled) and diagnostic semantic evaluation after patch apply."""
    tests_executed = False
    tests_passed = False
    semantic_resolved = False
    resolution_method = "UNKNOWN"
    exec_msg = f"Git apply succeeded in isolated worktree ({apply_method})"

    if fail_to_pass and test_patch_applied and use_docker:
        from triad.bench.docker_harness import try_native_docker_tests
        docker_result = try_native_docker_tests(
            repo, base_commit, candidate_patch_text, test_patch, list(fail_to_pass), repos_dir=CACHE_DIR / "repos",
        )
        tests_executed = bool(docker_result.get("executed"))
        tests_passed = bool(docker_result.get("passed"))
        resolution_method = str(docker_result.get("method") or "DOCKER_UNAVAILABLE")
        exec_msg = str(docker_result.get("message") or "Docker tests unavailable; host execution is disabled")
    elif fail_to_pass and test_patch_applied:
        resolution_method = "DOCKER_DISABLED"
        exec_msg = "Docker sandbox is disabled; host execution of candidate patches is disabled"
    elif test_patch and not test_patch_applied:
        resolution_method = "TEST_PATCH_FAILED"
        exec_msg = "Authoritative test patch failed to apply in worktree"

    if not tests_executed and not tests_passed:
        is_sem_res, sem_msg = verify_semantic_resolution(
            instance=instance, proposed_patch=candidate_patch_text, full_response=full_response,
            engine=engine, judge_engine=judge_engine, author_engine=engine,
        )
        semantic_resolved = is_sem_res
        exec_msg = f"{exec_msg} (Diagnostic semantic: {sem_msg})" if exec_msg else f"Diagnostic semantic evaluation: {sem_msg}"

    return {
        "tests_executed": tests_executed,
        "tests_passed": tests_passed,
        "semantic_resolved": semantic_resolved,
        "resolution_method": resolution_method,
        "exec_msg": exec_msg,
    }


def _record_apply_failure(state: Dict[str, Any], res_apply: subprocess.CompletedProcess) -> None:
    """Populate state with git apply failure message and resolution method."""
    err_clean = (res_apply.stderr or res_apply.stdout or "patch does not apply").strip().splitlines()
    first_err = err_clean[0] if err_clean else "git apply failed"
    is_inf = first_err.startswith(_INFRA_ERROR_PREFIX)
    state["exec_msg"] = first_err if is_inf else f"Git apply failed: {first_err}"
    state["resolution_method"] = "INFRA_GIT_ERROR" if is_inf else "GIT_APPLY_FAILED"


def _run_patch_lifecycle_in_wt(
    wt: Path,
    state: Dict[str, Any],
    instance: Dict[str, Any],
    candidate_patch_text: str,
    full_response: str,
    repo: str,
    base_commit: str,
    test_patch: str,
    all_needed_files: List[str],
    fail_to_pass: List[str],
    engine: str,
    judge_engine: str,
    use_docker: bool,
) -> None:
    """Materialize base files, apply candidate + test patches, and evaluate inside wt."""
    files_added, infra_errors = _materialize_base_files_in_wt(wt, repo, base_commit, all_needed_files, test_patch, candidate_patch_text)
    if infra_errors:
        is_git_err = any(item.startswith("git ") for item in infra_errors)
        state["exec_msg"] = f"Infrastructure error {'preparing baseline' if is_git_err else 'fetching base files'}: {', '.join(infra_errors[:3])}"
        state["resolution_method"] = "INFRA_GIT_ERROR" if is_git_err else "INFRA_NETWORK_ERROR"
        return
    if files_added == 0 and any(not f.endswith(_DEV_NULL_SUFFIX) for f in all_needed_files):
        state["exec_msg"] = "No base files materialized in worktree"
        state["resolution_method"] = "INFRA_BASE_FILES_MISSING"
        return

    with tempfile.TemporaryDirectory(prefix="triad-patch-") as patch_dir_str:
        patch_dir = Path(patch_dir_str)
        cand_patch_file = patch_dir / "candidate.patch"
        cand_patch_file.write_bytes(normalize_unified_diff(candidate_patch_text).encode("utf-8"))
        res_apply, apply_method = _apply_candidate_patch_cascading(wt, cand_patch_file, candidate_patch_text)
        state["apply_method"] = apply_method
        if res_apply.returncode != 0:
            _record_apply_failure(state, res_apply)
            return
        state["patch_applied"] = True
        state["test_patch_applied"] = _apply_test_patch_file(wt, patch_dir, test_patch)
        state.update(_evaluate_applied_patch_in_wt(
            instance, candidate_patch_text, full_response, repo, base_commit,
            test_patch, fail_to_pass, state["test_patch_applied"],
            apply_method, engine, judge_engine, use_docker,
        ))


def evaluate_in_worktree(
    instance: Dict[str, Any],
    extracted_patch: Dict[str, Any],
    full_response: str,
    repo_root: Path,
    engine: str = "auto",
    *,
    judge_engine: str = "claude",
    existing_worktree: Optional[Path] = None,
    use_docker: bool = False,
) -> Dict[str, Any]:
    """
    Evaluates instance patch inside an isolated git worktree via triad.worktree.isolated_worktree
    or a recycled warm worktree from WarmWorktreePool.
    Applies the actual patch and test_patch in an isolated worktree. Real tests run only in
    the restricted Docker sandbox; host execution is never used for candidate patches.
    """
    cid = instance.get("instance_id", "instance")
    repo = instance.get("repo", "unknown")
    base_commit = instance.get("base_commit", "HEAD")
    gold_patch = instance.get("patch", "")
    test_patch = instance.get("test_patch", "")
    fail_to_pass = _parse_fail_to_pass(instance.get("FAIL_TO_PASS", []))

    gold_files = extract_files_from_diff(gold_patch)
    candidate_patch_text = extracted_patch.get("patch_text", "").strip()
    all_needed_files = sorted(set(extract_base_files_needed(gold_patch) + extract_base_files_needed(test_patch) + extract_base_files_needed(candidate_patch_text)))

    is_valid_syntax, syntax_msg = verify_git_patch_syntax(candidate_patch_text)
    if not is_valid_syntax:
        return {
            "resolved": False, "test_verified": False, "semantic_resolved": False,
            "worktree_isolated": False, "patch_applied": False, "test_patch_applied": False,
            "tests_executed": False, "tests_passed": False,
            "resolution_method": "SYNTAX_INVALID", "message": syntax_msg,
            "dry_run_valid": False, "target_files_match": False,
        }

    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "_", cid)[:16]
    state: Dict[str, Any] = {
        "worktree_isolated": False, "patch_applied": False, "apply_method": "none",
        "test_patch_applied": False, "tests_executed": False, "tests_passed": False,
        "semantic_resolved": False, "resolution_method": "UNKNOWN", "exec_msg": "",
    }
    wt_ctx = nullcontext(existing_worktree) if existing_worktree is not None else isolated_worktree(repo_root, prefix=f"triad-wt-{safe_id}")
    try:
        with wt_ctx as wt:
            state["worktree_isolated"] = True
            _run_patch_lifecycle_in_wt(
                wt, state, instance, candidate_patch_text, full_response, repo, base_commit,
                test_patch, all_needed_files, fail_to_pass, engine, judge_engine, use_docker,
            )
    except Exception as e:
        state["exec_msg"] = f"Worktree execution exception: {e}"
        state["resolution_method"] = "WORKTREE_ERROR"

    test_verified = bool(state["tests_executed"] and state["tests_passed"])
    proposed_files = extracted_patch.get("target_files", [])
    target_match = any(gf in proposed_files for gf in gold_files) if gold_files else bool(proposed_files)

    return {
        "resolved": test_verified,
        "test_verified": test_verified,
        "semantic_resolved": state["semantic_resolved"],
        "worktree_isolated": state["worktree_isolated"],
        "patch_applied": state["patch_applied"],
        "apply_method": state["apply_method"] if state["patch_applied"] else None,
        "test_patch_applied": state["test_patch_applied"],
        "tests_executed": state["tests_executed"],
        "tests_passed": state["tests_passed"],
        "resolution_method": state["resolution_method"],
        "message": state["exec_msg"],
        "dry_run_valid": is_valid_syntax,
        "target_files_match": target_match,
    }


def build_swebench_prompt(instance: Dict[str, Any], mode: str = "debug") -> str:
    """Builds a structured prompt for the advisory council for a SWE-bench instance."""
    inst_id = instance.get("instance_id", "Unknown")
    repo = instance.get("repo", "Unknown")
    problem = instance.get("problem_statement", "").strip()
    fail_to_pass = instance.get("FAIL_TO_PASS", [])

    failing_tests_str = ""
    if fail_to_pass:
        failing_tests_str = "TARGET FAILING TESTS TO FIX:\n" + "\n".join(f"- {t}" for t in fail_to_pass[:10]) + "\n\n"

    if mode == "architect":
        task_instructions = (
            "TASK: Analyze the architectural design flaw causing this issue in the repository.\n"
            "Provide the optimal surgical fix in unified diff format (```diff ... ```) "
            "that resolves the root cause and passes all tests without introducing regressions."
        )
    else:
        task_instructions = (
            "TASK: Diagnose the persistent bug causing this issue in the repository.\n"
            "Identify the exact root cause and provide the cleanest surgical fix in unified diff format (```diff ... ```) "
            "so that the target failing tests pass and existing behavior is preserved."
        )

    diff_format_rules = (
        "UNIFIED DIFF FORMAT (required, strictly enforced):\n"
        "- Each hunk header MUST be exactly '@@ -<start>,<count> +<start>,<count> @@' "
        "(real line numbers from the original file, not '@@ def foo(...):').\n"
        "- Every hunk line must start with '+', '-', or a single space for unchanged context — "
        "never omit the leading space on context lines.\n"
        "- Include '--- a/<path>' and '+++ b/<path>' headers before each hunk.\n"
        "- Do not truncate, abbreviate, or elide any part of the diff (no '...' placeholders).\n"
        "- Output nothing after the closing ``` — no explanation, no trailing commentary.\n"
    )

    return (
        f"SWE-bench Verified Issue: {inst_id}\n"
        f"Repository: {repo}\n\n"
        f"PROBLEM STATEMENT:\n{problem}\n\n"
        f"{failing_tests_str}"
        f"{task_instructions}\n\n"
        f"{diff_format_rules}\n"
        "Output the complete unified diff patch within a single ```diff ... ``` code block."
    )


def build_retry_prompt(instance: Dict[str, Any], mode: str, prior_error: str) -> str:
    """Builds a corrective retry prompt after a malformed/unparseable diff."""
    base_prompt = build_swebench_prompt(instance, mode=mode)
    return (
        f"{base_prompt}\n\n"
        "---\n"
        "NOTE: Your previous attempt produced a patch that failed to apply with git.\n"
        f"Error: {prior_error}\n"
        "Common causes: fabricated/approximate hunk headers instead of real line numbers, "
        "missing context lines, or omitted/abbreviated code. "
        "Re-read the problem statement and produce a corrected, complete, exact unified diff."
    )


def _resolve_docker_flag(docker_mode: str) -> bool:
    """Determine whether Docker-backed test execution is active."""
    from triad.bench.docker_harness import docker_is_running
    docker_choice = (docker_mode or "auto").strip().lower()
    if docker_choice == "on":
        return True
    if docker_choice == "off":
        return False
    return docker_is_running()


def _query_swebench_advisor(prompt: str, mode: str, engine: str) -> str:
    """Query single or council advisor for a SWE-bench instance."""
    if engine == "bare_single":
        return query_claude(prompt, mode=mode, timeout=300)
    return query_advisory_council(prompt, mode=mode, engine=engine, timeout=300)


def _format_instance_tags(retried: bool, eval_result: Dict[str, Any]) -> str:
    """Build compact summary tag string for one evaluated instance."""
    details: List[str] = []
    if retried:
        details.append("retried: yes")
    if eval_result.get("worktree_isolated"):
        details.append("worktree: isolated")
    if eval_result.get("patch_applied"):
        meth = eval_result.get("apply_method")
        details.append(f"patch: applied ({meth})" if meth else "patch: applied")
    if eval_result.get("tests_passed"):
        details.append("tests: pass")
    elif eval_result.get("semantic_resolved"):
        details.append("semantic: match")
    return f" ({', '.join(details)})" if details else ""


def _log_instance_result(
    ctx: Dict[str, Any],
    idx: int,
    cid: str,
    repo: str,
    prob_first_line: str,
    suffix: str,
    eval_result: Optional[Dict[str, Any]] = None,
    extracted: Optional[Dict[str, Any]] = None,
) -> None:
    """Print single- or multi-worker progress line for one instance."""
    with ctx["print_lock"]:
        if ctx["effective_workers"] > 1:
            print(f"[{idx:02d}/{ctx['total']:02d}] {cid} ({repo}): {prob_first_line}... {suffix}")
        else:
            print(suffix)
        if ctx["verbose"] and eval_result is not None and extracted is not None:
            print(f"    - Method: {eval_result.get('resolution_method')}")
            print(f"    - Message: {eval_result.get('message')}")
            if extracted.get("target_files"):
                print(f"    - Target Files: {', '.join(extracted['target_files'])}")
            print(f"    - Patch Preview: {extracted.get('patch_text', '')[:120] or 'No diff block'}...")


def _retry_syntax_if_needed(
    inst: Dict[str, Any],
    mode: str,
    engine: str,
    gold_files: List[str],
    raw_response: str,
    extracted: Dict[str, Any],
    abort_event: threading.Event,
) -> Tuple[str, Dict[str, Any], bool]:
    """Retry advisor once when extracted patch fails git syntax check."""
    syntax_ok, syntax_err = verify_git_patch_syntax(extracted.get("patch_text", ""))
    if syntax_ok or abort_event.is_set():
        return raw_response, extracted, False
    retry_response = _query_swebench_advisor(build_retry_prompt(inst, mode=mode, prior_error=syntax_err), mode, engine)
    if retry_response and not retry_response.startswith("[Error"):
        retry_extracted = extract_proposed_patch(retry_response, expected_files=gold_files)
        retry_ok, _ = verify_git_patch_syntax(retry_extracted.get("patch_text", ""))
        if retry_ok:
            return retry_response, retry_extracted, True
    return raw_response, extracted, True


def _process_swebench_instance(idx: int, inst: Dict[str, Any], ctx: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Run prompt -> extract -> syntax retry -> worktree eval for one SWE-bench instance."""
    abort_event: threading.Event = ctx["abort_event"]
    if abort_event.is_set():
        return None
    cid = inst.get("instance_id", f"case_{idx}")
    repo = inst.get("repo", "unknown")
    prob_first_line = (inst.get("problem_statement", "").strip().splitlines() or [""])[0][:55]
    gold_files = extract_files_from_diff(inst.get("patch", ""))
    if ctx["effective_workers"] == 1:
        with ctx["print_lock"]:
            print(f"[{idx:02d}/{ctx['total']:02d}] {cid} ({repo}): {prob_first_line}...", end=" ", flush=True)

    engine, mode = ctx["engine"], ctx["mode"]
    try:
        raw_response = _query_swebench_advisor(build_swebench_prompt(inst, mode=mode), mode, engine)
        if not raw_response or raw_response.startswith("[Error"):
            if raw_response and ("session limit" in raw_response.lower() or "rate limit" in raw_response.lower()):
                ctx["limit_hit"] = True
                abort_event.set()
            _log_instance_result(ctx, idx, cid, repo, prob_first_line, f"✗ ERROR ({raw_response[:60]})")
            return {"_idx": idx, "instance_id": cid, "repo": repo, "resolved": False, "error": raw_response}

        extracted = extract_proposed_patch(raw_response, expected_files=gold_files)
        raw_response, extracted, retried = _retry_syntax_if_needed(inst, mode, engine, gold_files, raw_response, extracted, abort_event)

        with ctx["warm_pool"].acquire() as wt:
            eval_result = evaluate_in_worktree(
                instance=inst, extracted_patch=extracted, full_response=raw_response,
                repo_root=ctx["repo_root"], engine=engine, judge_engine=ctx["judge_engine"],
                existing_worktree=wt, use_docker=ctx["use_docker"],
            )
        is_res = eval_result["resolved"]
        status_str = "✓ RESOLVED" if is_res else "✗ UNRESOLVED"
        _log_instance_result(ctx, idx, cid, repo, prob_first_line, f"{status_str}{_format_instance_tags(retried, eval_result)}", eval_result, extracted)
        return {
            "_idx": idx, "instance_id": cid, "repo": repo, "resolved": is_res,
            "evaluation": eval_result, "extracted_patch": extracted.get("patch_text", "")[:500],
            "sample_response": raw_response[:300],
        }
    except Exception as e:
        _log_instance_result(ctx, idx, cid, repo, prob_first_line, f"✗ EXCEPTION ({e})")
        return {"_idx": idx, "instance_id": cid, "repo": repo, "resolved": False, "error": str(e)}


def _run_sequential_sweep(instances: List[Dict[str, Any]], ctx: Dict[str, Any], engine: str, total: int) -> Tuple[List[Dict[str, Any]], int]:
    """Run SWE-bench instances sequentially."""
    results: List[Dict[str, Any]] = []
    resolved_count = 0
    for idx, inst in enumerate(instances, 1):
        res = _process_swebench_instance(idx, inst, ctx)
        if res:
            results.append(res)
            if res.get("resolved"):
                resolved_count += 1
        if ctx["limit_hit"]:
            print(
                f"\n[Aborting] {engine} hit a session/rate limit at instance {idx}/{total}. "
                f"Stopping sweep early — {total - idx} remaining instance(s) were not evaluated "
                "(not counted as failures)."
            )
            break
    return results, resolved_count


def _execute_swebench_sweep(instances: List[Dict[str, Any]], ctx: Dict[str, Any], engine: str, total: int, effective_workers: int) -> Tuple[List[Dict[str, Any]], int]:
    """Execute SWE-bench instances sequentially or in ThreadPoolExecutor and return (results, resolved_count)."""
    if effective_workers == 1:
        return _run_sequential_sweep(instances, ctx, engine, total)

    results: List[Dict[str, Any]] = []
    resolved_count = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=effective_workers) as executor:
        future_map = {executor.submit(_process_swebench_instance, idx, inst, ctx): idx for idx, inst in enumerate(instances, 1)}
        for fut in concurrent.futures.as_completed(future_map):
            res = fut.result()
            if res:
                results.append(res)
                if res.get("resolved"):
                    resolved_count += 1
            if ctx["limit_hit"]:
                break
    results.sort(key=lambda r: r.get("_idx", 0))
    return results, resolved_count


def _print_swebench_summary(
    results: List[Dict[str, Any]],
    total: int,
    resolved_count: int,
    engine: str,
    judge_engine: str,
    effective_workers: int,
    limit_hit: bool,
) -> int:
    """Print final SWE-bench summary banner and return attempted count."""
    attempted = len(results)
    pct_res = (resolved_count / attempted * 100) if attempted > 0 else 0.0
    git_apply_count = sum(1 for r in results if r.get("evaluation", {}).get("patch_applied", False))
    pct_git = (git_apply_count / attempted * 100) if attempted > 0 else 0.0
    sem_count = sum(1 for r in results if r.get("evaluation", {}).get("semantic_resolved", False))
    pct_sem = (sem_count / attempted * 100) if attempted > 0 else 0.0

    print(_BANNER_LINE)
    print("SWE-BENCH VERIFIED RESULT:")
    if judge_engine in ("asymmetric", "codex"):
        print("  - Judge:                  Codex first (explicit override)")
    else:
        print("  - Judge:                  Claude primary, Codex failover")
        print("  - Judge baseline:         Claude primary, same family as the 2026-10-04 scores")
    if limit_hit:
        print(f"  - Sweep aborted early:    {attempted}/{total} instances attempted (session/rate limit hit)")
    print(f"  - Real Test-Verified:     {resolved_count}/{attempted} ({pct_res:.1f}%)")
    print(f"  - Git Apply Succeeded:    {git_apply_count}/{attempted} ({pct_git:.1f}%)")
    print(f"  - Semantic Match (Diag):  {sem_count}/{attempted} ({pct_sem:.1f}%)")
    print(f"  - Advisory Engine:        {engine}")
    print(f"  - Judge Engine:           {judge_engine}")
    print(f"  - Concurrency Workers:    {effective_workers}")
    print(f"{_BANNER_LINE}\n")
    return attempted


def run_swebench(
    instances_file: Path = DEFAULT_INSTANCES_FILE,
    engine: str = "auto",
    limit: int = 5,
    instance_id: str = "",
    mode: str = "debug",
    *,
    judge_engine: str = "claude",
    workers: int = 2,
    verbose: bool = False,
    docker_mode: str = "auto",
) -> Tuple[int, int, List[Dict[str, Any]]]:
    """
    Executes the SWE-bench runner across instances.
    Returns (resolved_count, total_count, detailed_results).
    """
    instances = load_instances(instances_file)
    repo_root = get_repo_root(REPO_ROOT)

    if instance_id:
        instances = [inst for inst in instances if instance_id.lower() in inst.get("instance_id", "").lower()]
        if not instances:
            print(f"[SWE-bench Runner] No instances found matching ID '{instance_id}'")
            return 0, 0, []
    if limit > 0:
        instances = instances[:limit]

    total = len(instances)
    effective_workers = 1 if total <= 1 else max(1, min(int(workers), 2))
    judge_engine = _keep_claude_as_judge(engine, judge_engine)
    use_docker = _resolve_docker_flag(docker_mode)

    print(_BANNER_LINE)
    print("TRIAD SWE-BENCH VERIFIED RUNNER (Warm Worktree Pool & Controlled Concurrency)")
    print(
        f"Engine: {engine} | Judge: {judge_engine} | Workers: {effective_workers} | "
        f"Mode: {mode} | Docker native: {'on' if use_docker else 'off'} | Instances: {total}"
    )
    print(f"Dataset: {instances_file.resolve()}")
    print("Zero-Incremental-Cost Policy: Active ($0 token billing)")
    print("Worktree Isolation: Enabled (WarmWorktreePool)")
    print(_BANNER_LINE)

    initial_wts = len(list_worktrees(repo_root))
    warm_pool = WarmWorktreePool(repo_root=repo_root, max_workers=effective_workers)
    ctx: Dict[str, Any] = {
        "repo_root": repo_root, "engine": engine, "judge_engine": judge_engine,
        "mode": mode, "use_docker": use_docker, "effective_workers": effective_workers,
        "total": total, "verbose": verbose, "warm_pool": warm_pool,
        "abort_event": threading.Event(), "print_lock": threading.Lock(), "limit_hit": False,
    }
    try:
        results, resolved_count = _execute_swebench_sweep(instances, ctx, engine, total, effective_workers)
    finally:
        warm_pool.close()

    for r in results:
        r.pop("_idx", None)

    final_wts = len(list_worktrees(repo_root))
    if final_wts > initial_wts:
        print(f"\n[Warning] {final_wts - initial_wts} lingering worktree(s) detected. Pruning...")
        from triad.worktree import prune_worktrees
        prune_worktrees(repo_root)

    attempted = _print_swebench_summary(results, total, resolved_count, engine, judge_engine, effective_workers, ctx["limit_hit"])
    return resolved_count, attempted, results


def main():
    parser = argparse.ArgumentParser(description="Triad SWE-bench Verified Runner")
    parser.add_argument(
        "--dataset", "--cases-file",
        dest="dataset",
        default=str(DEFAULT_INSTANCES_FILE),
        help="Path to swebench_instances.json"
    )
    parser.add_argument(
        "--engine",
        choices=["auto", "claude", "codex", "bare_single"],
        default="auto",
        help="Advisory engine (auto, claude, codex, bare_single)"
    )
    parser.add_argument(
        "--judge-engine",
        choices=["claude", "auto", "codex", "asymmetric"],
        default="claude",
        help="Engine to use for judging (default: claude, then Codex if Claude cannot answer)"
    )
    parser.add_argument(
        "--docker",
        choices=["auto", "on", "off"],
        default="auto",
        help="Use the restricted Docker sandbox for tests (default: auto; off disables test execution)"
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        choices=[1, 2],
        help="Number of concurrent evaluation workers (1 or 2, default: 2)"
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=5,
        help="Number of instances to evaluate (default 5, up to 30)"
    )
    parser.add_argument(
        "--instance",
        default="",
        help="Filter by single instance ID (e.g. astropy__astropy-12907)"
    )
    parser.add_argument(
        "--mode",
        choices=["debug", "architect"],
        default="debug",
        help="Advisor operation mode (debug or architect)"
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Print verbose evaluation details"
    )
    parser.add_argument(
        "--output",
        default="",
        help="Save evaluation report to JSON file"
    )

    args = parser.parse_args()
    try:
        instances_file = resolve_cli_path(args.dataset, kind="input")
        out_path = resolve_cli_path(args.output) if args.output else None
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    resolved, total, results = run_swebench(
        instances_file=instances_file,
        engine=args.engine,
        limit=args.limit,
        instance_id=args.instance,
        mode=args.mode,
        judge_engine=args.judge_engine,
        workers=args.workers,
        verbose=args.verbose,
        docker_mode=args.docker,
    )

    if out_path is not None:
        with out_path.open("w", encoding="utf-8") as f:
            json.dump({
                "resolved": resolved,
                "total": total,
                "percentage": (resolved / total * 100) if total > 0 else 0,
                "engine": args.engine,
                "judge_engine": args.judge_engine,
                "workers": args.workers,
                "mode": args.mode,
                "results": results
            }, f, indent=2)
        print(f"Report saved to {out_path}")

    sys.exit(0)


if __name__ == "__main__":
    main()

"""Deterministic high-risk classification, coverage manifests, and explicit verdicts (`triad/verdicts.py`)."""

# Tags: review, verification, routing, protocol-contract
# Links: docs/adr/0002-deterministic-risk-and-coverage-verdicts.md, triad/procutil.py, triad/blind_review.py, triad/protected_paths.txt
# Queries: "how are high-risk paths classified", "how is a coverage limit manifest built", "how are review verdicts resolved and persisted"

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

try:
    from triad.diff_paths import parse_diff_git_header
    from triad.paths import state_dir, write_state_file
except ImportError:
    from diff_paths import parse_diff_git_header  # type: ignore
    from paths import state_dir, write_state_file  # type: ignore

VERDICT_APPROVED = "APPROVED"
VERDICT_APPROVED_WITH_LIMITS = "APPROVED_WITH_LIMITS"
VERDICT_INCONCLUSIVE = "INCONCLUSIVE"
VERDICT_REJECTED = "REJECTED"
VALID_VERDICTS = frozenset({
    VERDICT_APPROVED,
    VERDICT_APPROVED_WITH_LIMITS,
    VERDICT_INCONCLUSIVE,
    VERDICT_REJECTED,
})

_PROTECTED_PATHS_FILE = Path(__file__).resolve().parent / "protected_paths.txt"
_UNPARSED_PREFIX = "<unparsed diff header> "
_SUBMODULE_MODE_RE = re.compile(
    r"^(?:index \S+|new file mode|deleted file mode|old mode|new mode) 160000[ \t\r]*$", re.MULTILINE
)
_TRUNC_RE = re.compile(r"^\[\.\.\. (\d+) lines? truncated to protect LLM context \.\.\.\]$", re.MULTILINE)
_DELETED_RE = re.compile(r"^\[(\d+) lines deleted\]$", re.MULTILINE)

_AUTH_SECURITY_TOKENS = (
    "auth", "oauth", "jwt", "session", "permission", "rls",
    "secret", "crypto", "token", "guard", "egress",
)
_BILLING_TOKENS = ("billing", "stripe", "payment")
# Words that contain a token by accident. Anything not listed here stays high-risk (fail closed).
_BENIGN_WORDS = frozenset({
    "urls", "curl", "curls", "author", "authors", "authored", "authorship",
    "tokenize", "tokenizer", "tokenizers", "safeguard", "safeguards",
})
_BENIGN_WORD_RE = re.compile(rf"(?<![a-z])(?:{'|'.join(sorted(_BENIGN_WORDS))})(?![a-z])")
_CONFIG_FILENAMES = frozenset({"advisors.json", "protected_paths.txt", "empty-mcp.json"})


def normalize_repo_path(path: str) -> str:
    """Normalize a repository-relative path to POSIX forward slashes."""
    norm = str(path or "").strip().strip("\"'").replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    if norm.startswith(("a/", "b/")):
        norm = norm[2:]
    return norm.lstrip("/")


def _path_from_header(line: str) -> str:
    """Path for a ``diff --git`` line. A header we cannot parse still counts as a changed file."""
    parsed = parse_diff_git_header(line)
    path = parsed[1].replace("\\", "/").lstrip("/") if parsed else ""
    return path or f"{_UNPARSED_PREFIX}{line[len('diff --git '):].strip()[:200]}"


def extract_diff_paths(diff_text: str) -> List[str]:
    """Return deduplicated normalized paths from ``diff --git`` headers in order."""
    seen: set[str] = set()
    ordered: List[str] = []
    for line in (diff_text or "").splitlines():
        if not line.startswith("diff --git "):
            continue
        cand = _path_from_header(line)
        if cand not in seen:
            seen.add(cand)
            ordered.append(cand)
    return ordered


def _load_protected_entries(protected_paths: Optional[Sequence[str]] = None) -> List[str]:
    if protected_paths is not None:
        return [normalize_repo_path(p) for p in protected_paths if str(p or "").strip()]
    if not _PROTECTED_PATHS_FILE.is_file():
        return []
    entries: List[str] = []
    try:
        for raw in _PROTECTED_PATHS_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            entries.append(line.replace("\\", "/").lstrip("/"))
    except OSError:
        return []
    return entries


def _matches_protected_entry(norm_lower: str, entry_lower: str) -> bool:
    if not entry_lower:
        return False
    if entry_lower.endswith("/"):
        prefix = entry_lower
        if "/" not in prefix[:-1]:
            return f"/{prefix}" in f"/{norm_lower}"
        return norm_lower.startswith(prefix)
    return norm_lower == entry_lower


def _classify_single_path(norm_path: str, protected_entries: Sequence[str]) -> Optional[str]:
    if norm_path.startswith(_UNPARSED_PREFIX):
        return "unparsed_diff_header"
    low = norm_path.lower()
    for entry in protected_entries:
        if _matches_protected_entry(low, entry.lower()):
            return f"protected_path:{entry}"
    name = low.rsplit("/", 1)[-1]
    if name in _CONFIG_FILENAMES:
        return f"triad_security_config:{name}"
    if low.startswith((".github/workflows/", ".git/hooks/", "hooks/")) or "pre-commit" in name:
        return "ci_hooks"
    if "/migrations/" in f"/{low}" or low.endswith(".sql"):
        return "migration_schema"
    scan = _BENIGN_WORD_RE.sub(" ", low)
    if any(tok in scan for tok in _AUTH_SECURITY_TOKENS):
        return "auth_security"
    if any(tok in scan for tok in _BILLING_TOKENS):
        return "billing_payments"
    return None


def classify_diff_risk(
    paths: Sequence[str],
    *,
    protected_paths: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Deterministically classify whether changed paths touch high-risk surfaces."""
    protected_entries = _load_protected_entries(protected_paths)
    matched: List[str] = []
    reasons: List[str] = []
    seen_reasons: set[str] = set()
    for raw in paths:
        norm = normalize_repo_path(raw)
        if not norm:
            continue
        reason = _classify_single_path(norm, protected_entries)
        if reason is not None:
            matched.append(norm)
            if reason not in seen_reasons:
                seen_reasons.add(reason)
                reasons.append(reason)
    return {
        "high_risk": bool(matched),
        "matched_paths": matched,
        "reasons": reasons,
    }


def _split_diff_chunks(diff_text: str) -> Dict[str, str]:
    chunks: Dict[str, str] = {}
    for chunk in re.split(r"(?m)(?=^diff --git )", diff_text or ""):
        clean = chunk.strip()
        if not clean.startswith("diff --git "):
            continue
        first_line = clean.splitlines()[0]
        path = _path_from_header(first_line)
        # Git writes two sections for one path when a file changes type; keep both.
        chunks[path] = f"{chunks[path]}\n{clean}" if path in chunks else clean
    return chunks


def _extract_omitted_reason(chunk: str) -> Optional[str]:
    for line in chunk.splitlines():
        if line.startswith("[Diff omitted:"):
            body = line[len("[Diff omitted:"):]
            if "(" in body:
                body = body.split("(", 1)[0]
            return body.strip()
    return None


def _is_mode_or_rename_only(chunk: str) -> bool:
    if "@@" in chunk:
        return False
    return any(
        marker in chunk
        for marker in ("rename from ", "rename to ", "old mode ", "new mode ", "similarity index 100%")
    )


def _is_submodule_chunk(chunk: str) -> bool:
    # Git always records the gitlink mode in the header; hunk content must not match.
    header = re.split(r"(?m)^@@ ", chunk, maxsplit=1)[0]
    return _SUBMODULE_MODE_RE.search(header) is not None


def _classify_sanitized_chunk(
    path: str,
    raw_chunk: str,
    san_chunk: Optional[str],
    state: Dict[str, Any],
) -> None:
    if _is_submodule_chunk(raw_chunk) and path not in state["submodule_set"]:
        state["submodule_set"].add(path)
        state["submodule_changes"].append(path)
    if san_chunk is None:
        state["omitted_files"].append({"path": path, "reason": "truncated_global_budget"})
        return
    if path.startswith(_UNPARSED_PREFIX):
        state["omitted_files"].append({"path": path, "reason": "unparsed_diff_header"})
        return
    omitted_reason = _extract_omitted_reason(san_chunk)
    if omitted_reason is not None:
        state["omitted_files"].append({"path": path, "reason": omitted_reason})
        return
    trunc_m = _TRUNC_RE.search(san_chunk)
    if trunc_m:
        state["truncated_files"].append({"path": path, "omitted_lines": int(trunc_m.group(1))})
        return
    del_m = _DELETED_RE.search(san_chunk)
    if del_m:
        state["deleted_files"].append({"path": path, "lines_deleted": int(del_m.group(1))})
        return
    if _is_mode_or_rename_only(san_chunk):
        state["mode_or_rename_only"].append(path)
        state["inspected_files"].append(path)
        return
    state["inspected_files"].append(path)


def build_coverage_manifest(
    raw_diff: str,
    sanitized_diff: str,
    *,
    uninitialized_submodules: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Build a deterministic Coverage Limit manifest comparing raw and sanitized diffs."""
    raw_chunks = _split_diff_chunks(raw_diff)
    san_chunks = _split_diff_chunks(sanitized_diff)
    state: Dict[str, Any] = {
        "inspected_files": [],
        "truncated_files": [],
        "omitted_files": [],
        "deleted_files": [],
        "mode_or_rename_only": [],
        "submodule_changes": [],
        "submodule_set": set(),
    }
    for path, raw_chunk in raw_chunks.items():
        _classify_sanitized_chunk(path, raw_chunk, san_chunks.get(path), state)

    for sub in uninitialized_submodules or ():
        norm_sub = normalize_repo_path(sub)
        if norm_sub and norm_sub not in state["submodule_set"]:
            state["submodule_set"].add(norm_sub)
            state["submodule_changes"].append(norm_sub)

    complete = not (
        state["truncated_files"]
        or state["omitted_files"]
        or state["deleted_files"]
        or state["submodule_changes"]
    )
    return {
        "total_files": len(raw_chunks),
        "inspected_files": state["inspected_files"],
        "truncated_files": state["truncated_files"],
        "omitted_files": state["omitted_files"],
        "deleted_files": state["deleted_files"],
        "mode_or_rename_only": state["mode_or_rename_only"],
        "submodule_changes": sorted(state["submodule_changes"]),
        "complete": complete,
    }


def _coverage_limit_summary(coverage: Dict[str, Any]) -> str:
    parts: List[str] = []
    for key, label in (
        ("omitted_files", "omitted"),
        ("truncated_files", "truncated"),
        ("deleted_files", "deleted-collapsed"),
        ("submodule_changes", "submodule"),
    ):
        count = len(coverage.get(key) or [])
        if count:
            parts.append(f"{count} {label}")
    return f"Approved with coverage limits ({', '.join(parts)})" if parts else "Approved with coverage limits"


def resolve_review_verdict(
    *,
    reviewers_approved: bool,
    reviewer_error: bool,
    risk: Dict[str, Any],
    coverage: Dict[str, Any],
) -> Dict[str, Any]:
    """Resolve an explicit Verdict from reviewer outcome, risk, and coverage completeness."""
    if reviewer_error:
        return {
            "verdict": VERDICT_INCONCLUSIVE,
            "approved": False,
            "status": "advisor_error",
            "warning": "Reviewer failed or unavailable",
        }
    if not reviewers_approved:
        return {
            "verdict": VERDICT_REJECTED,
            "approved": False,
            "status": "rejected",
            "warning": None,
        }
    complete = bool(coverage.get("complete", True))
    if risk.get("high_risk") and not complete:
        return {
            "verdict": VERDICT_INCONCLUSIVE,
            "approved": False,
            "status": "inconclusive",
            "warning": "High-risk change has incomplete diff coverage; full inspection required before approval.",
        }
    if not complete:
        return {
            "verdict": VERDICT_APPROVED_WITH_LIMITS,
            "approved": True,
            "status": "approved_with_limits",
            "warning": _coverage_limit_summary(coverage),
        }
    return {
        "verdict": VERDICT_APPROVED,
        "approved": True,
        "status": "approved",
        "warning": None,
    }


def default_verdicts_log_path() -> Path:
    """Return the active ``logs/verdicts.jsonl`` path under ``TRIAD_STATE_DIR``."""
    return state_dir() / "logs" / "verdicts.jsonl"


def record_verdict(
    entry: Dict[str, Any],
    *,
    log_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Append one Verdict record to ``logs/verdicts.jsonl`` (best-effort)."""
    record: Dict[str, Any] = {
        "verdict_id": str(entry.get("verdict_id") or uuid.uuid4().hex[:12]),
        "timestamp": str(entry.get("timestamp") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
        **entry,
    }
    try:
        target = Path(log_path) if log_path is not None else write_state_file("logs/verdicts.jsonl")
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except Exception:
        pass
    return record


def _parse_verdict_line(raw: str, repo_norm: str) -> Optional[Dict[str, Any]]:
    line = raw.strip()
    if not line:
        return None
    try:
        item = json.loads(line)
    except ValueError:
        return None
    if not isinstance(item, dict):
        return None
    if repo_norm and str(item.get("repo") or "").strip().lower() != repo_norm:
        return None
    return item


def load_verdicts(
    *,
    log_path: Optional[Union[str, Path]] = None,
    limit: int = 50,
    repo: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Load recent persisted Verdict records from ``logs/verdicts.jsonl``."""
    target = Path(log_path) if log_path is not None else default_verdicts_log_path()
    if not target.is_file():
        return []
    repo_norm = str(repo or "").strip().lower()
    rows: List[Dict[str, Any]] = []
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                item = _parse_verdict_line(raw, repo_norm)
                if item is not None:
                    rows.append(item)
    except OSError:
        return []
    if limit > 0:
        return rows[-int(limit):]
    return rows


__all__ = [
    "VERDICT_APPROVED",
    "VERDICT_APPROVED_WITH_LIMITS",
    "VERDICT_INCONCLUSIVE",
    "VERDICT_REJECTED",
    "VALID_VERDICTS",
    "normalize_repo_path",
    "extract_diff_paths",
    "classify_diff_risk",
    "build_coverage_manifest",
    "resolve_review_verdict",
    "default_verdicts_log_path",
    "record_verdict",
    "load_verdicts",
]

"""Triad-owned advisor profiles with sync lifecycle (`triad/profiles.py`).

Manages isolated profile artifacts under ``$TRIAD_STATE_DIR/profiles/<advisor>/``
(default ``~/.triad/profiles/<advisor>/``) without touching external CLI global
configs (``~/.kimi-code/``, ``~/.config/opencode/``, ``~/.claude/settings.json``).
Supports preview-by-default, ``--check`` drift detection (exit 2), and
``--apply`` atomic writes with rotated backups.
"""

# Tags: sync, advisor, cost, ops-runbook
# Links: triad/paths.py, triad/sync_manager.py, triad/cli/profiles.py
# Queries: "where do Triad-owned profiles live", "how are profile drift and backups handled", "which advisor profiles does Triad manage"

from __future__ import annotations

import hashlib
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from triad.paths import state_dir
except ImportError:
    from paths import state_dir

DEFAULT_BACKUP_KEEP = 5
_BACKUP_DIRNAME = "profiles_backups"
_BACKUP_PREFIX = "profiles_backup_"
_SAFE_ADVISOR_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

MANAGED_PROFILES: Dict[str, Dict[str, Any]] = {
    "claude": {
        "files": {
            "empty-mcp.json": '{\n  "mcpServers": {}\n}\n',
        },
        "empty_dirs": [],
    },
    "kimi": {
        "files": {
            "kimi-fast.yaml": (
                "# Triad-owned Kimi fast profile (applied only after capability probe confirms --agent-file).\n"
                "# Never edits ~/.kimi-code/ global config.\n"
                "version: 1\n"
                "name: triad-kimi-fast\n"
                "role: advisor\n"
                "thinking: false\n"
                "skills_dir: empty-skills\n"
            ),
            "kimi-1m-builder.yaml": (
                "# Triad-owned Kimi builder profile (applied only after capability probe confirms --agent-file).\n"
                "# Never edits ~/.kimi-code/ global config.\n"
                "version: 1\n"
                "name: triad-kimi-1m-builder\n"
                "role: builder\n"
                "context_window: 1000000\n"
                "skills_dir: empty-skills\n"
            ),
            "kimi-reviewer.yaml": (
                "# Triad-owned Kimi read-only reviewer profile (applied only after capability probe confirms --agent-file).\n"
                "# Never edits ~/.kimi-code/ global config.\n"
                "version: 1\n"
                "name: triad-kimi-reviewer\n"
                "role: reviewer\n"
                "read_only: true\n"
                "skills_dir: empty-skills\n"
            ),
        },
        "empty_dirs": ["empty-skills"],
    },
}


def profiles_root() -> Path:
    """Return the root directory for Triad-owned profiles."""
    return state_dir() / "profiles"


def list_managed_advisors() -> Tuple[str, ...]:
    """Return sorted tuple of advisor names managed by Triad profiles."""
    return tuple(sorted(MANAGED_PROFILES.keys()))


def _validate_advisor_name(advisor: str) -> str:
    norm = str(advisor or "").strip().lower()
    if not norm or not _SAFE_ADVISOR_RE.match(norm):
        raise ValueError(f"Invalid profile advisor name: {advisor!r}")
    return norm


def _resolve_contained(root: Path, relative: str) -> Path:
    """Resolve *relative* strictly inside *root*, rejecting traversal and symlinks."""
    rel_str = str(relative or "").replace("\\", "/").strip()
    if not rel_str:
        return root
    if rel_str.startswith("/") or (len(rel_str) >= 2 and rel_str[1] == ":"):
        raise ValueError(f"Absolute profile path is not allowed: {relative!r}")
    parts = [p for p in rel_str.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"Path traversal is not allowed in profile path: {relative!r}")
    root_resolved = root.resolve()
    cur = root
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"Symlink not allowed inside profile tree: {cur}")
    resolved = cur.resolve()
    if resolved != root_resolved and not resolved.is_relative_to(root_resolved):
        raise ValueError(f"Profile path escapes root: {relative!r}")
    return cur


def profile_path(advisor: str, relative: str = "", *, root: Optional[Path] = None) -> Path:
    """Return a validated path under ``$TRIAD_STATE_DIR/profiles/<advisor>/``."""
    base = root if root is not None else profiles_root()
    norm_adv = _validate_advisor_name(advisor)
    adv_root = _resolve_contained(base, norm_adv)
    return _resolve_contained(adv_root, relative) if relative else adv_root


def _lf_sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def _lf_sha256_file(path: Path) -> Optional[str]:
    try:
        return _lf_sha256_bytes(path.read_bytes())
    except OSError:
        return None


def _atomic_write_lf(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    data = content.replace("\r\n", "\n").encode("utf-8")
    tmp = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    try:
        tmp.write_bytes(data)
        os.replace(str(tmp), str(target))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _prune_profile_backups(backup_root: Path, keep: int = DEFAULT_BACKUP_KEEP, protect: Optional[Path] = None) -> None:
    try:
        if not backup_root.exists():
            return
        protect_res = protect.resolve() if protect and protect.exists() else None
        backups = sorted(
            [
                d for d in backup_root.glob(f"{_BACKUP_PREFIX}*")
                if d.is_dir() and (protect_res is None or d.resolve() != protect_res)
            ],
            key=lambda d: d.name,
        )
        max_others = max(0, keep - 1) if protect_res is not None else max(0, keep)
        while len(backups) > max_others:
            old = backups.pop(0)
            shutil.rmtree(str(old), ignore_errors=True)
    except OSError:
        pass


def _backup_existing_path(src: Path, target_root: Path, backup_dir: Path) -> None:
    if not os.path.lexists(str(src)):
        return
    rel = src.relative_to(target_root)
    dst = backup_dir / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir() and not src.is_symlink():
        shutil.copytree(str(src), str(dst), dirs_exist_ok=True)
    else:
        shutil.copy2(str(src), str(dst))


def _resolve_selected_advisors(
    advisors: Optional[Iterable[str]],
    specs: Dict[str, Dict[str, Any]],
) -> Tuple[List[str], List[str]]:
    if advisors is None:
        return sorted(specs.keys()), []
    if isinstance(advisors, str):
        raw_list = [advisors]
    else:
        raw_list = list(advisors)
    selected: List[str] = []
    unknown: List[str] = []
    for item in raw_list:
        norm = str(item or "").strip().lower()
        if not norm:
            continue
        if norm not in specs:
            unknown.append(norm)
        elif norm not in selected:
            selected.append(norm)
    return selected, unknown


def _inspect_profile_file(
    adv: str, rel: str, expected_text: str, target_root: Path,
    drifted: List[Dict[str, str]], conflicts: List[str], backup_sources: List[Path],
) -> None:
    try:
        target_file = profile_path(adv, rel, root=target_root)
    except ValueError as exc:
        conflicts.append(str(exc))
        return
    if target_file.is_dir():
        conflicts.append(f"Expected file but found directory: {target_file}")
        return
    expected_hash = _lf_sha256_bytes(expected_text.encode("utf-8"))
    actual_hash = _lf_sha256_file(target_file) if target_file.exists() else None
    if actual_hash is None:
        drifted.append({"advisor": adv, "path": str(target_file), "reason": "missing"})
    elif actual_hash != expected_hash:
        drifted.append({"advisor": adv, "path": str(target_file), "reason": "modified"})
        backup_sources.append(target_file)


def _inspect_profile_empty_dir(
    adv: str, rel_dir: str, target_root: Path,
    drifted: List[Dict[str, str]], conflicts: List[str], backup_sources: List[Path],
) -> None:
    try:
        target_dir = profile_path(adv, rel_dir, root=target_root)
    except ValueError as exc:
        conflicts.append(str(exc))
        return
    if target_dir.exists() and not target_dir.is_dir():
        conflicts.append(f"Expected directory but found file: {target_dir}")
        return
    if not target_dir.exists():
        drifted.append({"advisor": adv, "path": str(target_dir), "reason": "missing_dir"})
        return
    stray = list(target_dir.iterdir())
    if stray:
        drifted.append({"advisor": adv, "path": str(target_dir), "reason": "non_empty_dir"})
        backup_sources.extend(stray)


def _inspect_advisor_profile(
    adv: str,
    spec: Dict[str, Any],
    target_root: Path,
) -> Dict[str, Any]:
    try:
        adv_dir = profile_path(adv, root=target_root)
    except ValueError as exc:
        return {
            "advisor": adv,
            "dir": str(target_root / adv),
            "drifted": [],
            "conflicts": [str(exc)],
            "backup_sources": [],
        }
    drifted: List[Dict[str, str]] = []
    conflicts: List[str] = []
    backup_sources: List[Path] = []

    for rel, expected_text in (spec.get("files") or {}).items():
        _inspect_profile_file(adv, rel, expected_text, target_root, drifted, conflicts, backup_sources)
    for rel_dir in (spec.get("empty_dirs") or []):
        _inspect_profile_empty_dir(adv, rel_dir, target_root, drifted, conflicts, backup_sources)

    return {
        "advisor": adv,
        "dir": str(adv_dir),
        "drifted": drifted,
        "conflicts": conflicts,
        "backup_sources": backup_sources,
    }


def _apply_advisor_profile(adv: str, spec: Dict[str, Any], target_root: Path) -> List[str]:
    errors: List[str] = []
    for rel, expected_text in (spec.get("files") or {}).items():
        try:
            target_file = profile_path(adv, rel, root=target_root)
            _atomic_write_lf(target_file, expected_text)
        except Exception as exc:
            errors.append(f"{adv}/{rel}: {exc}")

    for rel_dir in (spec.get("empty_dirs") or []):
        try:
            target_dir = profile_path(adv, rel_dir, root=target_root)
            target_dir.mkdir(parents=True, exist_ok=True)
            for child in sorted(target_dir.iterdir()):
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(str(child))
                else:
                    child.unlink()
        except Exception as exc:
            errors.append(f"{adv}/{rel_dir}: {exc}")
    return errors


def _build_error_report(target_root: Path, dry_run: bool, detail: str) -> Dict[str, Any]:
    return {
        "component": "profiles",
        "root": str(target_root),
        "dry_run": dry_run,
        "status": "error",
        "has_drift": False,
        "has_error": True,
        "backup_path": None,
        "advisors": {},
        "drifted_items": [],
        "detail": detail,
    }


def _apply_profile_backups_and_writes(
    selected: List[str],
    specs: Dict[str, Dict[str, Any]],
    inspections: Dict[str, Dict[str, Any]],
    backup_sources: List[Path],
    target_root: Path,
    keep_backups: int,
) -> Tuple[Optional[str], List[str]]:
    backup_path: Optional[str] = None
    apply_errors: List[str] = []
    if backup_sources:
        backup_root = target_root.parent / _BACKUP_DIRNAME
        backup_dir = backup_root / f"{_BACKUP_PREFIX}{int(time.time())}_{uuid.uuid4().hex[:8]}"
        backup_dir.mkdir(parents=True, exist_ok=True)
        for src in backup_sources:
            _backup_existing_path(src, target_root, backup_dir)
        _prune_profile_backups(backup_root, keep=keep_backups, protect=backup_dir)
        backup_path = str(backup_dir)
    for adv in selected:
        if inspections[adv]["drifted"]:
            apply_errors.extend(_apply_advisor_profile(adv, specs[adv], target_root))
    return backup_path, apply_errors


def _profiles_status_detail(
    apply_errors: List[str], has_drift: bool, dry_run: bool, drifted_count: int
) -> Tuple[str, str]:
    if apply_errors:
        return "error", "; ".join(apply_errors)
    if not has_drift:
        return "up_to_date", "All Triad-owned profiles are up to date."
    if dry_run:
        return "drift_detected", f"Detected {drifted_count} drifted profile item(s) (run with --apply to synchronize)."
    return "synchronized", f"Synchronized {drifted_count} profile item(s)."


def sync_profiles(
    dry_run: bool = True,
    *,
    advisors: Optional[Iterable[str]] = None,
    root: Optional[Path] = None,
    profile_specs: Optional[Dict[str, Dict[str, Any]]] = None,
    keep_backups: int = DEFAULT_BACKUP_KEEP,
) -> Dict[str, Any]:
    """Preview or synchronize Triad-owned profiles under ``$TRIAD_STATE_DIR/profiles/``."""
    specs = MANAGED_PROFILES if profile_specs is None else profile_specs
    target_root = root if root is not None else profiles_root()
    selected, unknown = _resolve_selected_advisors(advisors, specs)
    if unknown:
        return _build_error_report(target_root, dry_run, f"Unknown profile advisor(s): {', '.join(unknown)}")

    inspections: Dict[str, Dict[str, Any]] = {}
    all_drifted: List[Dict[str, str]] = []
    all_conflicts: List[str] = []
    backup_sources: List[Path] = []
    for adv in selected:
        info = _inspect_advisor_profile(adv, specs[adv], target_root)
        inspections[adv] = info
        all_drifted.extend(info["drifted"])
        all_conflicts.extend(info["conflicts"])
        backup_sources.extend(info["backup_sources"])

    if all_conflicts:
        return _build_error_report(target_root, dry_run, "; ".join(all_conflicts))

    has_drift = len(all_drifted) > 0
    backup_path: Optional[str] = None
    apply_errors: List[str] = []
    if not dry_run and has_drift:
        backup_path, apply_errors = _apply_profile_backups_and_writes(
            selected, specs, inspections, backup_sources, target_root, keep_backups
        )

    status, detail = _profiles_status_detail(apply_errors, has_drift, dry_run, len(all_drifted))

    advisor_summary = {
        adv: {
            "dir": inspections[adv]["dir"],
            "status": "up_to_date" if not inspections[adv]["drifted"] else ("drift_detected" if dry_run else "synchronized"),
            "drifted_count": len(inspections[adv]["drifted"]),
        }
        for adv in selected
    }
    return {
        "component": "profiles",
        "root": str(target_root),
        "dry_run": dry_run,
        "status": status,
        "has_drift": has_drift,
        "has_error": bool(apply_errors),
        "backup_path": backup_path,
        "advisors": advisor_summary,
        "drifted_items": all_drifted,
        "detail": detail,
    }


__all__ = [
    "DEFAULT_BACKUP_KEEP",
    "MANAGED_PROFILES",
    "profiles_root",
    "list_managed_advisors",
    "profile_path",
    "sync_profiles",
]

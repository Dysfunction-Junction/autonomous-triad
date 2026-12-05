"""Patch application, rollback, tree-snapshot, and working-tree fingerprinting."""

# Tags: patching, worktree, verification
# Links: triad/worktree.py, triad/triad_engine.py
# Queries: "how is a patch applied and rolled back", "what is a tree snapshot", "how is the working tree fingerprinted"

import contextlib
import hashlib
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

_WRITE_ZERO_PROGRESS_ERR = "os.write made zero progress during restoration"
_WHITESPACE_NOWARN = "--whitespace=nowarn"


def _te():
    mod = sys.modules.get("triad.triad_engine") or sys.modules.get("triad_engine")
    if mod is None:
        try:
            from triad import triad_engine as mod
        except ImportError:
            import triad_engine as mod
    return mod


def _eng(name: str, fallback: Any) -> Any:
    mod = sys.modules.get("triad.triad_engine") or sys.modules.get("triad_engine")
    if mod is not None and hasattr(mod, name):
        return getattr(mod, name)
    return fallback


def _eng_call(name: str):
    return lambda *a, **kw: getattr(_te(), name)(*a, **kw)


clean_git_env = _eng_call("clean_git_env")
get_provisioned_manifest_entries = _eng_call("get_provisioned_manifest_entries")
is_reparse_or_link = _eng_call("is_reparse_or_link")
kill_process_tree = _eng_call("kill_process_tree")
query_advisory_council = _eng_call("query_advisory_council")
query_competition_council = _eng_call("query_competition_council")


def fenced_blocks(text: str, *languages: str):
    """Yield fenced bodies with one of the requested language tags."""
    sections = text.split("```")
    for section in sections[1:-1:2]:
        header, newline, body = section.partition("\n")
        if newline and header.rstrip() in languages:
            yield body.strip()


def _lock_fd_nb(fd: int) -> None:
    """Acquire non-blocking exclusive advisory lock on open file descriptor fd."""
    if os.name == "nt":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd_quiet(fd: int) -> None:
    """Release advisory lock on open file descriptor fd, ignoring errors."""
    if os.name == "nt":
        import msvcrt
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except Exception:
            pass
    else:
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except Exception:
            pass


def _read_all_fd(fd: int) -> bytes:
    """Read all bytes from open file descriptor fd starting at current offset."""
    chunks: List[bytes] = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
    return b"".join(chunks)


def _write_all_fd(fd: int, data: bytes) -> None:
    """Write all bytes in data to open file descriptor fd."""
    total_written = 0
    while total_written < len(data):
        n = os.write(fd, data[total_written:])
        if n <= 0:
            raise OSError(_WRITE_ZERO_PROGRESS_ERR)
        total_written += n


def _fchmod_and_verify(fd: int, p: Path, target_mode: Optional[int]) -> bool:
    """Restore target_mode on fd (non-Windows) and verify mode bits match."""
    if target_mode is None or os.name == "nt":
        return True
    if hasattr(os, "fchmod"):
        os.fchmod(fd, target_mode)
    else:
        os.chmod(str(p), target_mode)
    return (os.fstat(fd).st_mode & 0o777) == (target_mode & 0o777)


def _write_new_fd_bytes(p: Path, data: bytes, target_mode: Optional[int]) -> bool:
    """Atomically create regular file p with O_EXCL|O_NOFOLLOW, write data, and apply target_mode."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(p), flags, target_mode or 0o666)
    except OSError:
        return False
    try:
        _write_all_fd(fd, data)
        return _fchmod_and_verify(fd, p, target_mode)
    finally:
        os.close(fd)


def _select_patch_apply_cmd(temp_patch_path: str, target_dir: Path, exec_env: Dict[str, str], allow_3way: bool) -> Optional[List[str]]:
    """Run git apply --check (with optional --3way fallback) and return the apply command or None."""
    check_cmd = ["git", "apply", "--check", "--whitespace=fix", "--ignore-whitespace", "--", temp_patch_path]
    check_res = subprocess.run(check_cmd, cwd=str(target_dir), env=exec_env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check_res.returncode == 0:
        return ["git", "apply", "--whitespace=fix", "--ignore-whitespace", "--", temp_patch_path]
    if not allow_3way:
        return None
    check_3way = ["git", "apply", "--check", "--3way", "--", temp_patch_path]
    if subprocess.run(check_3way, cwd=str(target_dir), env=exec_env, capture_output=True, text=True, encoding="utf-8", errors="replace").returncode != 0:
        return None
    return ["git", "apply", "--3way", "--", temp_patch_path]


def apply_patch_text(patch_text: str, cwd: Optional[Path] = None, env: Optional[Dict[str, str]] = None, allow_3way: bool = False) -> bool:
    """Extracts unified diff from model response, validates with git apply --check, and applies it."""
    raw_diff = next(fenced_blocks(patch_text, "", "diff", "patch"), patch_text.strip())
    has_diff_headers = ("diff --git " in raw_diff or ("--- " in raw_diff and "+++" in raw_diff)) and "@@ " in raw_diff
    if not has_diff_headers:
        return False

    target_dir = cwd or Path.cwd()
    exec_env = env if env is not None else clean_git_env()
    fd, temp_patch_path = tempfile.mkstemp(suffix=".patch", prefix="triad_heal_")
    try:
        with open(fd, "w", encoding="utf-8") as f:
            f.write(raw_diff + "\n")
        apply_cmd = _select_patch_apply_cmd(temp_patch_path, target_dir, exec_env, allow_3way)
        if apply_cmd is None:
            return False
        apply_res = subprocess.run(apply_cmd, cwd=str(target_dir), env=exec_env, capture_output=True, text=True, encoding="utf-8", errors="replace")
        return apply_res.returncode == 0
    except Exception:
        return False
    finally:
        if os.path.exists(temp_patch_path):
            try:
                os.remove(temp_patch_path)
            except Exception:
                pass

def _modes_match(mode1: Optional[int], mode2: Optional[int], is_git_comparison: bool = False) -> bool:
    """
    Compare file permission modes, normalizing for OS differences and Git executable bit semantics.
    On Unix:
    - If is_git_comparison is False (default): Compares exact 0o777 bits between filesystem states.
    - If is_git_comparison is True: Normalizes git tree modes (0o644 / 0o755) against filesystem modes
      (e.g. 0o664 / 0o775) by checking executable bit parity (0o111).
    On Windows (nt):
    - Windows does not track POSIX group/other or execute bits; stat() only reflects read-only flag.
      Checks read-only bit parity (0o200 / stat.S_IWRITE). If is_git_comparison is True and executable
      bits are present, also rejects executable status mismatch.
    """
    if mode1 is None or mode2 is None:
        return mode1 == mode2
    m1 = mode1 & 0o777
    m2 = mode2 & 0o777
    if m1 == m2:
        return True
    if is_git_comparison:
        if bool(m1 & 0o111) != bool(m2 & 0o111):
            return False
        if os.name == "nt":
            return bool(m1 & 0o200) == bool(m2 & 0o200)
        is_m1_git = (m1 in (0o644, 0o755))
        is_m2_git = (m2 in (0o644, 0o755))
        if is_m1_git or is_m2_git:
            return True
        return False
    if os.name == "nt":
        return bool(m1 & 0o200) == bool(m2 & 0o200)
    return False


def _resolve_mutation_lock_file(repo_path: Path) -> Path:
    """Resolve lockfile path inside git metadata or hashed temp directory."""
    lock_name = "triad_mutation.lock"
    try:
        ret, out, _ = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "rev-parse", "--git-path", lock_name], cwd=repo_path)
        if ret == 0 and out.strip():
            p = Path(out.strip())
            return p if p.is_absolute() else (repo_path / p).resolve()
    except Exception:
        pass
    git_dir = repo_path / ".git"
    if git_dir.is_dir():
        return git_dir / lock_name
    if git_dir.is_file():
        try:
            content = git_dir.read_text(encoding="utf-8", errors="replace").strip()
            if content.startswith("gitdir:"):
                return Path(content[len("gitdir:"):].strip()).resolve() / lock_name
        except Exception:
            pass
    h = hashlib.sha256(str(repo_path).encode("utf-8")).hexdigest()[:12]
    if not re.fullmatch(r"[0-9a-f]{12}", h):
        raise ValueError("Computed mutation-lock hash was not a well-formed hex digest")
    return Path(tempfile.gettempdir()) / f"triad_mutation_{h}.lock"


@contextlib.contextmanager
def acquire_repo_mutation_lock(repo_root: Union[str, Path]):
    """
    Acquire an exclusive cooperative lock across patch application and rollback phases.
    Prevents concurrent writers from interleaving mutations in the same repository.
    Ensures lockfile always resides in git metadata or system temp, never in the working tree.
    """
    lock_file = _resolve_mutation_lock_file(Path(repo_root).resolve())
    lock_file.parent.mkdir(parents=True, exist_ok=True)

    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(lock_file), flags, 0o600)
    except OSError as e:
        raise RuntimeError(f"Could not open repository mutation lockfile {lock_file}: {e}")

    try:
        try:
            _lock_fd_nb(fd)
        except (OSError, IOError) as e:
            raise RuntimeError(f"Could not acquire repository mutation lock on {lock_file}: {e}")
        yield lock_file
    finally:
        try:
            _unlock_fd_quiet(fd)
        finally:
            try:
                os.close(fd)
            except Exception:
                pass


def _is_symlink_or_reparse(p: Union[str, Path]) -> bool:
    """Check if path is a symlink or a Windows reparse point / junction."""
    try:
        st = os.lstat(p)
        if stat.S_ISLNK(st.st_mode):
            return True
        if hasattr(st, "st_file_attributes"):
            reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            if bool(st.st_file_attributes & reparse_flag):
                return True
    except (FileNotFoundError, OSError):
        pass
    return False


def _validate_and_resolve_contained_path(target_dir: Path, rel_p: str) -> Optional[Path]:
    """
    Validates that rel_p is strictly contained within target_dir without resolving
    symlinks at the leaf path. Rejects traversal through symlink or Windows reparse/junction
    parent components outright.
    Enforces component-aware relative_to(target_dir) containment rather than string prefix.
    Returns lexical Path(target_dir / norm_rel) or None if traversal/escape detected.
    """
    norm_rel = os.path.normpath(rel_p)
    if os.path.isabs(norm_rel) or norm_rel.startswith("..") or norm_rel == ".":
        return None

    target_dir_real = target_dir.resolve()
    file_p = target_dir / norm_rel
    try:
        file_p.relative_to(target_dir)
    except ValueError:
        return None

    # Reject symlink and Windows reparse/junction parent components outright
    curr = target_dir
    parent_parts = Path(norm_rel).parent.parts
    for part in parent_parts:
        curr = curr / part
        if _is_symlink_or_reparse(curr):
            return None

    # Ensure parent directory (if it exists) is strictly contained in target_dir_real
    parent_dir = target_dir / Path(norm_rel).parent
    try:
        if parent_dir.exists():
            parent_dir.resolve().relative_to(target_dir_real)
    except (ValueError, OSError):
        return None

    return file_p


def _parse_diff_tree_meta(meta_bytes: bytes) -> Tuple[str, str, str, str, str]:
    """Decode and validate one metadata token from `git diff-tree -r -z`."""
    if not meta_bytes.startswith(b":"):
        raise ValueError(f"Malformed diff-tree record: {meta_bytes!r}")
    parts = meta_bytes[1:].split()
    if len(parts) < 5:
        raise ValueError(f"Incomplete diff-tree metadata: {meta_bytes!r}")
    return (
        parts[0].decode("ascii", errors="strict"),
        parts[1].decode("ascii", errors="strict"),
        parts[2].decode("ascii", errors="strict"),
        parts[3].decode("ascii", errors="strict"),
        parts[4].decode("ascii", errors="strict"),
    )


def parse_diff_tree_records(raw_bytes: bytes) -> List[Dict[str, Any]]:
    """
    Parse git diff-tree -r -z output into structured change records.
    Uses os.fsdecode for lossless round-trip path decoding.
    Rejects malformed or truncated records (fail-closed).
    """
    records = []
    tokens = raw_bytes.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens.pop()
    i = 0
    while i < len(tokens):
        meta_bytes = tokens[i].strip()
        if not meta_bytes:
            i += 1
            continue
        src_mode, dst_mode, src_sha, dst_sha, status = _parse_diff_tree_meta(meta_bytes)
        i += 1
        if i >= len(tokens):
            raise ValueError("Truncated diff-tree stream: missing path")
        path1 = os.fsdecode(tokens[i])
        i += 1
        path2 = None
        if status.startswith(("R", "C")):
            if i >= len(tokens):
                raise ValueError("Truncated diff-tree stream: missing rename/copy destination path")
            path2 = os.fsdecode(tokens[i])
            i += 1
        records.append({
            "src_mode": src_mode, "dst_mode": dst_mode,
            "src_sha": src_sha, "dst_sha": dst_sha, "status": status,
            "src_path": path1, "dst_path": path2 or path1, "is_rename_or_copy": bool(path2),
        })
    return records


def get_tree_entries(tree_oid: str, repo_dir: Path, env: Optional[Dict[str, str]] = None) -> Dict[str, Tuple[str, str, str]]:
    """
    Returns a dict mapping rel_path -> (mode, type, sha) for all entries in tree_oid.
    Uses git ls-tree -r -z.
    Raises RuntimeError on command failure or malformed records so enumeration failures cannot masquerade as empty trees.
    """
    ret, out, err = _eng("run_subprocess_tree_safe_bytes", run_subprocess_tree_safe_bytes)(["git", "ls-tree", "-r", "-z", tree_oid], cwd=repo_dir, env=env)
    if ret != 0:
        err_msg = err.decode("utf-8", errors="replace") if isinstance(err, bytes) else str(err)
        raise RuntimeError(f"git ls-tree failed for tree {tree_oid}: {err_msg.strip()}")
    res = {}
    tokens = out.split(b"\x00")
    for tok in tokens:
        if not tok:
            continue
        parts = tok.split(b"\t", 1)
        if len(parts) != 2:
            raise RuntimeError(f"Malformed git ls-tree record in tree {tree_oid}: {repr(tok)}")
        meta, path_bytes = parts
        rel_p = os.fsdecode(path_bytes)
        meta_parts = meta.split()
        if len(meta_parts) < 3:
            raise RuntimeError(f"Malformed git ls-tree metadata in tree {tree_oid}: {repr(meta)}")
        mode = meta_parts[0].decode("ascii", errors="replace")
        obj_type = meta_parts[1].decode("ascii", errors="replace")
        sha = meta_parts[2].decode("ascii", errors="replace")
        res[rel_p] = (mode, obj_type, sha)
    return res


def _content_matches(cur: Optional[bytes], expected: Optional[bytes]) -> bool:
    """Compare byte contents with CRLF/LF normalization to account for Git smudge/clean filters."""
    if cur == expected:
        return True
    if cur is None or expected is None:
        return False
    return cur.replace(b"\r\n", b"\n") == expected.replace(b"\r\n", b"\n")


def _verify_existing_for_symlink_restore(p: Path, info: Dict[str, Any], is_link: bool) -> bool:
    """Verify and unlink an existing symlink or regular file before restoring a baseline symlink."""
    if is_link:
        expected_link = info.get("expected_target_link")
        if expected_link is None:
            print(f"⚠️ [Triad Conflict] Symlink on {p} was not expected by mutation during rollback. Refusing destructive removal.", file=sys.stderr)
            return False
        try:
            if os.readlink(p) != expected_link:
                print(f"⚠️ [Triad Conflict] Symlink target on {p} modified concurrently during rollback. Preserving symlink.", file=sys.stderr)
                return False
        except OSError:
            return False
        p.unlink()
        return True
    if p.exists():
        expected_bytes = info.get("expected_target_bytes")
        if expected_bytes is None:
            print(f"⚠️ [Triad Conflict] Path {p} was replaced with a non-symlink concurrently during rollback. Preserving user path.", file=sys.stderr)
            return False
        try:
            if p.read_bytes() != expected_bytes:
                print(f"⚠️ [Triad Conflict] File content on {p} modified concurrently during rollback. Preserving user path.", file=sys.stderr)
                return False
        except OSError:
            return False
        p.unlink()
    return True


def _restore_symlink_entry(p: Path, info: Dict[str, Any]) -> bool:
    """Restore a baseline symlink at p after verifying no concurrent replacement occurred."""
    try:
        st = os.lstat(p)
        is_link = stat.S_ISLNK(st.st_mode)
        is_real_dir = stat.S_ISDIR(st.st_mode)
    except (FileNotFoundError, OSError):
        is_link = False
        is_real_dir = False

    if is_real_dir:
        print(f"⚠️ [Triad Conflict] Path {p} is a real directory; refusing destructive removal during symlink rollback.", file=sys.stderr)
        return False
    if not _verify_existing_for_symlink_restore(p, info, is_link):
        return False
    os.symlink(info["link_target"], p)
    return True


def _restore_existing_regular_fd(p: Path, info: Dict[str, Any], target_mode: Optional[int]) -> bool:
    """Lock existing regular file p with O_NOFOLLOW, verify baseline/target bytes, and restore."""
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(p), flags)
    except OSError:
        return False
    try:
        try:
            _lock_fd_nb(fd)
        except (OSError, IOError) as e:
            print(f"⚠️ [Triad Conflict] Could not acquire lock on {p} during rollback: {e}. Preserving user path.", file=sys.stderr)
            return False
        fd_st = os.fstat(fd)
        if not stat.S_ISREG(fd_st.st_mode):
            return False
        cur_fd_bytes = _read_all_fd(fd)
        if cur_fd_bytes == info["bytes"]:
            try:
                return _fchmod_and_verify(fd, p, target_mode)
            except Exception as e:
                print(f"⚠️ [Triad Rollback Error] Failed restoring mode on {p}: {e}", file=sys.stderr)
                return False
        expected_target = info.get("expected_target_bytes")
        if expected_target is not None and cur_fd_bytes != expected_target:
            return False
        if os.fstat(fd).st_size != len(cur_fd_bytes):
            return False
        os.lseek(fd, 0, os.SEEK_SET)
        if _read_all_fd(fd) != cur_fd_bytes:
            return False
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        _write_all_fd(fd, info["bytes"])
        try:
            return _fchmod_and_verify(fd, p, target_mode)
        except Exception as e:
            print(f"⚠️ [Triad Rollback Error] Failed restoring mode on {p}: {e}", file=sys.stderr)
            return False
    finally:
        _unlock_fd_quiet(fd)
        os.close(fd)


def _unlink_symlink_before_regular_restore(p: Path, info: Dict[str, Any]) -> bool:
    """Verify expected symlink target and unlink it before restoring regular file p."""
    expected_link = info.get("expected_target_link")
    if not info.get("expected_target_is_link") or expected_link is None:
        print(f"⚠️ [Triad Conflict] Path {p} has unexpected symlink during regular file rollback. Preserving user path.", file=sys.stderr)
        return False
    try:
        if os.readlink(p) != expected_link:
            print(f"⚠️ [Triad Conflict] Symlink target on {p} modified concurrently during regular file rollback. Preserving symlink.", file=sys.stderr)
            return False
    except OSError:
        return False
    p.unlink()
    return True


def _write_or_restore_regular_target(p: Path, info: Dict[str, Any], target_mode: Optional[int]) -> bool:
    """Dispatch regular file restoration across symlink-in-place, existing file, or absent path."""
    if p.is_symlink():
        return _unlink_symlink_before_regular_restore(p, info) and _write_new_fd_bytes(p, info["bytes"], target_mode)
    if p.exists():
        return _restore_existing_regular_fd(p, info, target_mode)
    return _write_new_fd_bytes(p, info["bytes"], target_mode)


def _restore_regular_entry(p: Path, info: Dict[str, Any]) -> bool:
    """Restore a baseline regular file at p."""
    p.parent.mkdir(parents=True, exist_ok=True)
    try:
        if stat.S_ISDIR(os.lstat(p).st_mode):
            print(f"⚠️ [Triad Conflict] Path {p} is a real directory; refusing destructive removal during regular file rollback.", file=sys.stderr)
            return False
    except (FileNotFoundError, OSError):
        pass

    if info.get("expected_target_exists") is False and (p.is_symlink() or p.exists()):
        print(f"⚠️ [Triad Conflict] Path {p} was recreated concurrently during rollback. Preserving user path.", file=sys.stderr)
        return False

    target_mode = info.get("mode")
    if not _write_or_restore_regular_target(p, info, target_mode):
        return False
    if p.read_bytes() != info["bytes"]:
        return False
    if target_mode is not None and os.name != "nt" and (os.lstat(p).st_mode & 0o777) != (target_mode & 0o777):
        return False
    return True


def _restore_absent_entry(p: Path, info: Dict[str, Any]) -> bool:
    """Remove a newly created symlink or regular file at p if unmodified."""
    if p.is_dir():
        print(f"⚠️ [Triad Conflict] Path {p} is a directory; refusing destructive removal during rollback.", file=sys.stderr)
        return False
    if p.is_symlink():
        try:
            cur_link = os.readlink(p)
            if info.get("expected_target_link") is not None and cur_link != info.get("expected_target_link"):
                print(f"⚠️ [Triad Conflict] Symlink target on {p} modified concurrently during rollback. Preserving symlink.", file=sys.stderr)
                return False
        except OSError:
            return False
        p.unlink()
        return True
    if not p.is_file():
        return True

    flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(p), flags)
    except OSError:
        return False
    try:
        try:
            _lock_fd_nb(fd)
        except (OSError, IOError) as e:
            print(f"⚠️ [Triad Conflict] Could not acquire lock on {p} during rollback: {e}. Preserving file.", file=sys.stderr)
            return False
        cur_bytes = _read_all_fd(fd)
        if info.get("expected_target_bytes") is not None and cur_bytes != info.get("expected_target_bytes"):
            print(f"⚠️ [Triad Conflict] Concurrent write detected on newly created file {p} before unlink. Preserving file.", file=sys.stderr)
            return False
    finally:
        _unlock_fd_quiet(fd)
        os.close(fd)
    p.unlink()
    return True


def _restore_entry(p: Path, info: Dict[str, Any], target_dir: Path) -> bool:
    """
    Restore a single path to its original baseline state, returning True on success.
    Strict non-destructive best-effort rollback: opens regular files with O_NOFOLLOW | O_RDWR (or O_CREAT | O_EXCL),
    re-verifies exact bytes and permissions directly from the open descriptor before any mutation to eliminate
    TOCTOU windows, refuses destructive deletion of directories, and aborts if concurrent edits or ownership
    mismatches are detected. Rollback is strictly cooperative single-writer; on any conflict, user workspace
    state is preserved intact and the unmerged recovery patch (get_recovery_patch_path) serves as the safety net.
    """
    try:
        try:
            rel_p = str(p.relative_to(target_dir))
        except ValueError:
            return False
        if _validate_and_resolve_contained_path(target_dir, rel_p) is None:
            return False
        if info["is_symlink"]:
            return _restore_symlink_entry(p, info)
        if info["is_regular"]:
            return _restore_regular_entry(p, info)
        if not info["existed"]:
            return _restore_absent_entry(p, info)
        return True
    except Exception as e:
        print(f"⚠️ [Triad Rollback Error] Failed restoring {p}: {e}", file=sys.stderr)
        return False


def _resolve_rollback_target_mode(info: Dict[str, Any]) -> Optional[int]:
    """Resolve expected target permission mode from rollback entry metadata."""
    target_mode = info.get("target_mode")
    if target_mode is None and isinstance(info.get("record"), dict) and "dst_mode" in info["record"]:
        try:
            target_mode = int(info["record"]["dst_mode"], 8)
        except Exception:
            pass
    if target_mode is None and info.get("mode") is not None:
        target_mode = info.get("mode")
    return target_mode


def _lstat_snapshot(p: Path) -> Tuple[bool, Any, bool, bool, Optional[str], Optional[bytes]]:
    """Safely lstat p and read symlink target or regular file bytes."""
    try:
        cur_st = os.lstat(p)
        cur_is_link = stat.S_ISLNK(cur_st.st_mode)
        cur_is_dir = stat.S_ISDIR(cur_st.st_mode)
        cur_link = os.readlink(p) if cur_is_link else None
        cur_bytes = p.read_bytes() if stat.S_ISREG(cur_st.st_mode) else None
        return True, cur_st, cur_is_link, cur_is_dir, cur_link, cur_bytes
    except (FileNotFoundError, OSError):
        return False, None, False, False, None, None


def _matches_baseline_state(info: Dict[str, Any], cur_st: Any, cur_is_link: bool, cur_link: Optional[str], cur_bytes: Optional[bytes]) -> bool:
    """Return True if current path state matches pre-mutation baseline."""
    if info["is_symlink"]:
        return cur_is_link and (cur_link == info["link_target"])
    if info["is_regular"]:
        return not cur_is_link and (cur_bytes == info["bytes"]) and (
            info.get("mode") is None or _modes_match(cur_st.st_mode, info["mode"], is_git_comparison=False)
        )
    return False


def _matches_written_state(info: Dict[str, Any], target_mode: Optional[int], cur_st: Any, cur_is_link: bool, cur_link: Optional[str], cur_bytes: Optional[bytes]) -> bool:
    """Return True if current path state matches expected post-patch written state."""
    if info.get("expected_target_is_link"):
        return cur_is_link and (cur_link == info.get("expected_target_link"))
    return not cur_is_link and (cur_bytes == info.get("expected_target_bytes")) and (
        target_mode is None or _modes_match(cur_st.st_mode, target_mode, is_git_comparison=True)
    )


def _verify_phase1_existing_match(p: Path, info: Dict[str, Any], target_mode: Optional[int], snap: Tuple[bool, Any, bool, bool, Optional[str], Optional[bytes]]) -> bool:
    """Phase 1 state verification for paths that existed or were deleted."""
    cur_exists, cur_st, cur_is_link, _, cur_link, cur_bytes = snap
    if not info.get("expected_target_exists", True):
        if cur_exists and not _matches_baseline_state(info, cur_st, cur_is_link, cur_link, cur_bytes):
            print(f"⚠️ [Triad Conflict] Concurrent modification detected on deletion candidate: {p}", file=sys.stderr)
            return False
        return True
    if not cur_exists:
        print(f"⚠️ [Triad Conflict] Path unexpectedly deleted concurrently: {p}", file=sys.stderr)
        return False
    if _matches_baseline_state(info, cur_st, cur_is_link, cur_link, cur_bytes):
        return True
    if not _matches_written_state(info, target_mode, cur_st, cur_is_link, cur_link, cur_bytes):
        print(f"⚠️ [Triad Conflict] Concurrent user edits detected on {p}. Automatic rollback aborted to preserve concurrent edits.", file=sys.stderr)
        return False
    return True


def _verify_rollback_phase1_entry(p: Path, info: Dict[str, Any], target_dir: Path) -> bool:
    """Phase 1 validation for a single rollback entry; returns False on conflict or escape."""
    try:
        rel_p = str(p.relative_to(target_dir))
    except ValueError:
        print(f"⚠️ [Triad Rollback Error] Path {p} escapes target directory {target_dir}", file=sys.stderr)
        return False
    if _validate_and_resolve_contained_path(target_dir, rel_p) is None:
        print(f"⚠️ [Triad Rollback Error] Path {p} parent directory symlink/reparse traversal detected", file=sys.stderr)
        return False

    snap = _lstat_snapshot(p)
    cur_exists, cur_st, cur_is_link, cur_is_dir, cur_link, cur_bytes = snap
    if cur_exists and cur_is_dir and not info.get("is_dir", False):
        print(f"⚠️ [Triad Conflict] Path {p} is a directory; refusing automatic rollback to prevent destructive removal.", file=sys.stderr)
        return False

    target_mode = _resolve_rollback_target_mode(info)
    if not info["existed"]:
        if cur_exists and not _matches_written_state(info, target_mode, cur_st, cur_is_link, cur_link, cur_bytes):
            print(f"⚠️ [Triad Conflict] Concurrent modification detected on newly created path: {p}", file=sys.stderr)
            return False
        return True
    return _verify_phase1_existing_match(p, info, target_mode, snap)


def _unlink_created_symlink_for_rollback(p: Path, info: Dict[str, Any], cur_link: Optional[str]) -> bool:
    """Verify and unlink a newly created symlink during rollback Phase 2."""
    expected_link = info.get("expected_target_link")
    if not info.get("expected_target_is_link") or expected_link is None or cur_link != expected_link:
        print(f"⚠️ [Triad Conflict] Concurrent modification detected on newly created symlink during rollback: {p}. Preserving path.", file=sys.stderr)
        return False
    try:
        post_st = os.lstat(p)
        if not stat.S_ISLNK(post_st.st_mode) or os.readlink(p) != expected_link:
            print(f"⚠️ [Triad Conflict] Symlink target on {p} modified concurrently immediately prior to unlink. Preserving path.", file=sys.stderr)
            return False
    except Exception:
        return False
    p.unlink()
    return True


def _lock_and_verify_created_fd(p: Path, expected_bytes: bytes, target_mode: Optional[int]) -> Optional[os.stat_result]:
    """Open, lock, read, and verify newly created file p before unlink. Returns fd_st or None."""
    flags = os.O_RDWR | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(p), flags)
    except OSError:
        return None
    try:
        try:
            _lock_fd_nb(fd)
        except (OSError, IOError):
            return None
        fd_st = os.fstat(fd)
        if not stat.S_ISREG(fd_st.st_mode) or fd_st.st_size != len(expected_bytes):
            return None
        os.lseek(fd, 0, os.SEEK_SET)
        if _read_all_fd(fd) != expected_bytes or (target_mode is not None and not _modes_match(fd_st.st_mode, target_mode, is_git_comparison=True)):
            print(f"⚠️ [Triad Conflict] Concurrent modification detected on newly created file during rollback: {p}. Preserving path.", file=sys.stderr)
            return None
        return fd_st
    finally:
        _unlock_fd_quiet(fd)
        os.close(fd)


def _unlink_created_file_for_rollback(p: Path, info: Dict[str, Any], target_mode: Optional[int]) -> bool:
    """Verify inode/ctime/bytes and unlink a newly created regular file during rollback Phase 2."""
    expected_bytes = info.get("expected_target_bytes")
    if expected_bytes is None:
        print(f"⚠️ [Triad Conflict] Path {p} was not expected to be a regular file during rollback. Preserving path.", file=sys.stderr)
        return False
    fd_st = _lock_and_verify_created_fd(p, expected_bytes, target_mode)
    if fd_st is None:
        return False
    try:
        post_close_st = os.lstat(p)
        if not stat.S_ISREG(post_close_st.st_mode) or post_close_st.st_size != len(expected_bytes):
            print(f"⚠️ [Triad Conflict] File {p} modified concurrently immediately prior to unlink. Preserving file.", file=sys.stderr)
            return False
        if hasattr(fd_st, "st_ino") and hasattr(post_close_st, "st_ino") and fd_st.st_ino and post_close_st.st_ino:
            if post_close_st.st_ino != fd_st.st_ino or getattr(post_close_st, "st_dev", 0) != getattr(fd_st, "st_dev", 0):
                print(f"⚠️ [Triad Conflict] File {p} replaced by new inode prior to unlink. Preserving file.", file=sys.stderr)
                return False
        fd_ctime = getattr(fd_st, "st_ctime_ns", None)
        post_ctime = getattr(post_close_st, "st_ctime_ns", None)
        if fd_ctime is not None and post_ctime is not None and post_ctime != fd_ctime:
            print(f"⚠️ [Triad Conflict] File {p} recreated prior to unlink (ctime changed). Preserving file.", file=sys.stderr)
            return False
        if p.read_bytes() != expected_bytes:
            print(f"⚠️ [Triad Conflict] File {p} content mutated immediately prior to unlink. Preserving file.", file=sys.stderr)
            return False
    except Exception:
        return False
    p.unlink()
    return True


def _rollback_phase2_created_entry(p: Path, info: Dict[str, Any], target_mode: Optional[int]) -> bool:
    """Phase 2 rollback for a path that did not exist before mutation."""
    if not (p.is_symlink() or p.exists()):
        return True
    try:
        cur_st = os.lstat(p)
        cur_is_link = stat.S_ISLNK(cur_st.st_mode)
        cur_link = os.readlink(p) if cur_is_link else None
    except (FileNotFoundError, OSError):
        return True
    if cur_is_link:
        return _unlink_created_symlink_for_rollback(p, info, cur_link)
    if stat.S_ISREG(cur_st.st_mode):
        return _unlink_created_file_for_rollback(p, info, target_mode)
    print(f"⚠️ [Triad Conflict] Path {p} is a directory or special file; refusing destructive removal during rollback. Preserving path.", file=sys.stderr)
    return False


def _rollback_phase2_deleted_entry(p: Path, info: Dict[str, Any], target_dir: Path) -> bool:
    """Phase 2 rollback for a path that was deleted by the mutation."""
    if not (p.is_symlink() or p.exists()):
        return _restore_entry(p, info, target_dir)
    _, cur_st, cur_is_link, _, cur_link, cur_bytes = _lstat_snapshot(p)
    if not _matches_baseline_state(info, cur_st, cur_is_link, cur_link, cur_bytes):
        print(f"⚠️ [Triad Conflict] Concurrent modification detected on deletion candidate during rollback: {p}. Preserving path.", file=sys.stderr)
        return False
    return True


def _rollback_phase2_entry(p: Path, info: Dict[str, Any], target_dir: Path) -> bool:
    """Phase 2 pre-mutation re-verification and restoration for one rollback entry."""
    try:
        rel_p = str(p.relative_to(target_dir))
    except ValueError:
        return False
    if _validate_and_resolve_contained_path(target_dir, rel_p) is None:
        return False
    target_mode = _resolve_rollback_target_mode(info)

    if not info["existed"]:
        return _rollback_phase2_created_entry(p, info, target_mode)
    if not info.get("expected_target_exists", True):
        return _rollback_phase2_deleted_entry(p, info, target_dir)
    if not (p.is_symlink() or p.exists()):
        print(f"⚠️ [Triad Conflict] Path unexpectedly deleted concurrently during rollback: {p}.", file=sys.stderr)
        return False
    cur_exists, cur_st, cur_is_link, _, cur_link, cur_bytes = _lstat_snapshot(p)
    if not cur_exists:
        return False
    if _matches_baseline_state(info, cur_st, cur_is_link, cur_link, cur_bytes):
        return True
    if not _matches_written_state(info, target_mode, cur_st, cur_is_link, cur_link, cur_bytes):
        print(f"⚠️ [Triad Conflict] Concurrent user edits detected on {p} during rollback. Automatic rollback aborted for this path to preserve edits.", file=sys.stderr)
        return False
    return _restore_entry(p, info, target_dir)


def _rollback(entries: Dict[Path, Dict[str, Any]], target_dir: Path) -> bool:
    """
    Safely roll back applied changes using descriptor-based no-follow writes and pre-mutation re-verification.
    Operating Contract:
    - Assumes a cooperative single-writer model within the repository workspace (coordinated via
      acquire_repo_mutation_lock and file-level advisory locks).
    - Uncoordinated external writers (such as background tools or editors that bypass locks) cannot be
      atomically excluded across multi-step OS primitives (e.g. readlink-unlink or fstat-ftruncate).
    - Under this contract, rollback is strictly non-destructive and fail-safe: any detected state
      divergence, unexpected inode, or concurrent mutation immediately aborts rollback mutations
      to avoid clobbering user files, preserving the complete unmerged recovery patch artifact on disk.
    - Re-validates parent containment against symlink/reparse point redirection.
    - Returns True if all paths were cleanly rolled back or confirmed untouched, False on conflicts.
    """
    for p, info in entries.items():
        try:
            if not _verify_rollback_phase1_entry(p, info, target_dir):
                return False
        except Exception as e:
            print(f"⚠️ [Triad Conflict] Error checking concurrent state for {p}: {e}", file=sys.stderr)
            return False

    all_clean = True
    for p, info in entries.items():
        try:
            if not _rollback_phase2_entry(p, info, target_dir):
                all_clean = False
        except Exception as e:
            print(f"⚠️ [Triad Rollback Error] Failed restoring {p}: {e}", file=sys.stderr)
            all_clean = False
    return all_clean


def _get_ancestor_dirs(path_set: Set[str]) -> Set[str]:
    """Return all proper ancestor directory paths for a set of POSIX relative paths."""
    ancestors: Set[str] = set()
    for p in path_set:
        parts = p.split("/")
        for i in range(1, len(parts)):
            ancestors.add("/".join(parts[:i]))
    return ancestors


def _preserve_recovery_patch_notice(target_dir: Path, raw_bytes: bytes, prefix: str = "") -> None:
    """Persist verified recovery patch under .git and log a notice."""
    rec_path = _eng("get_recovery_patch_path", get_recovery_patch_path)(target_dir, unique=True)
    try:
        write_atomic_patch(rec_path, raw_bytes if raw_bytes.endswith(b"\n") else raw_bytes + b"\n")
        msg = f"{prefix}; preserved recovery patch at {rec_path}" if prefix else f"Preserved verified recovery patch at {rec_path}"
        print(f"[Triad Notice] {msg}", file=sys.stderr)
    except Exception:
        pass


def _compute_expected_target_tree(target_dir: Path, baseline_tree: str, temp_patch_path: str, exec_env: Dict[str, str]) -> Optional[str]:
    """Apply patch in an isolated temporary index seeded from baseline_tree and return resulting tree OID."""
    temp_target_index = Path(tempfile.gettempdir()) / f"triad-target-{uuid.uuid4().hex[:8]}"
    temp_target_env = clean_git_env({"GIT_INDEX_FILE": str(temp_target_index)}, base_env=exec_env)
    try:
        r1, _, _ = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "read-tree", baseline_tree], cwd=target_dir, env=temp_target_env)
        if r1 != 0:
            return None
        r2, _, _ = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "apply", "--cached", _WHITESPACE_NOWARN, "--", temp_patch_path], cwd=target_dir, env=temp_target_env)
        if r2 != 0:
            return None
        r3, out_tree, _ = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "write-tree"], cwd=target_dir, env=temp_target_env)
        if r3 != 0 or not out_tree.strip():
            return None
        return out_tree.strip()
    finally:
        if temp_target_index.exists():
            try:
                temp_target_index.unlink()
            except Exception:
                pass


def _has_file_dir_transition(baseline_paths: Set[str], target_paths: Set[str]) -> bool:
    """Detect unsupported file<->directory transitions between baseline and target trees."""
    file_to_dir = baseline_paths.intersection(_get_ancestor_dirs(target_paths))
    if file_to_dir:
        first_col = sorted(file_to_dir)[0]
        print(f"⚠️ [Triad Notice] Unsupported file-to-directory transition detected ({first_col} -> {first_col}/...). Preserving recovery patch for manual merge.", file=sys.stderr)
        return True
    dir_to_file = target_paths.intersection(_get_ancestor_dirs(baseline_paths))
    if dir_to_file:
        first_col = sorted(dir_to_file)[0]
        print(f"⚠️ [Triad Notice] Unsupported directory-to-file transition detected ({first_col}/... -> {first_col}). Preserving recovery patch for manual merge.", file=sys.stderr)
        return True
    return False


def _read_baseline_backup_entry(file_p: Path, rel_p: str, baseline_tree_entries: Dict[str, Tuple[str, str, str]]) -> Optional[Dict[str, Any]]:
    """Build initial backup metadata dict for rel_p from disk and baseline tree."""
    if rel_p not in baseline_tree_entries:
        if file_p.is_symlink() or file_p.exists():
            return None
        return {
            "existed": False, "is_symlink": False, "is_regular": False, "is_dir": False,
            "link_target": None, "mode": None, "size": None, "mtime_ns": None,
            "bytes": None, "baseline_sha": None, "baseline_mode": None,
        }
    b_mode_str, _, b_sha = baseline_tree_entries[rel_p]
    try:
        st = os.lstat(file_p)
        is_link = stat.S_ISLNK(st.st_mode)
        is_reg = stat.S_ISREG(st.st_mode)
        return {
            "existed": True, "is_symlink": is_link, "is_regular": is_reg, "is_dir": stat.S_ISDIR(st.st_mode),
            "link_target": os.readlink(file_p) if is_link else None,
            "mode": st.st_mode, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
            "bytes": file_p.read_bytes() if is_reg else None,
            "baseline_sha": b_sha, "baseline_mode": int(b_mode_str, 8),
        }
    except Exception:
        return None


def _resolve_target_perm_mode(entry: Dict[str, Any], t_mode_int: int) -> int:
    """Compute target permission mode preserving baseline non-exec bits when git flips +x/-x."""
    if not (entry["existed"] and entry.get("mode") is not None):
        return t_mode_int
    b_git_mode = entry.get("baseline_mode", 0o100644)
    if bool(t_mode_int & 0o111) == bool(b_git_mode & 0o111):
        return entry["mode"]
    return (entry["mode"] | 0o111) if bool(t_mode_int & 0o111) else (entry["mode"] & ~0o111)


def _cat_expected_target_blob(rel_p: str, t_sha: str, is_target_link: bool, target_dir: Path, exec_env: Dict[str, str]) -> Optional[bytes]:
    """Read expected target blob bytes (raw for symlinks, filtered for regular files)."""
    runner = _eng("run_subprocess_tree_safe_bytes", run_subprocess_tree_safe_bytes)
    if is_target_link:
        r_cat, blob_bytes, _ = runner(["git", "cat-file", "blob", t_sha], cwd=target_dir, env=exec_env)
        return blob_bytes if r_cat == 0 else None
    r_cat, blob_bytes, _ = runner(["git", "cat-file", "--filters", f"--path={rel_p}", t_sha], cwd=target_dir, env=exec_env)
    if r_cat != 0:
        r_cat, blob_bytes, _ = runner(["git", "cat-file", "-p", t_sha], cwd=target_dir, env=exec_env)
    return blob_bytes if r_cat == 0 else None


def _populate_target_backup_entry(entry: Dict[str, Any], rel_p: str, target_tree_entries: Dict[str, Tuple[str, str, str]], target_dir: Path, exec_env: Dict[str, str]) -> bool:
    """Populate expected post-patch target fields on entry from target_tree_entries."""
    if rel_p not in target_tree_entries:
        entry.update({
            "expected_target_exists": False, "expected_target_bytes": None,
            "expected_target_link": None, "expected_target_is_link": False, "target_mode": None,
        })
        return True
    t_mode_str, _, t_sha = target_tree_entries[rel_p]
    entry["expected_target_exists"] = True
    entry["target_mode"] = _resolve_target_perm_mode(entry, int(t_mode_str, 8))
    is_target_link = (t_mode_str == "120000")
    entry["expected_target_is_link"] = is_target_link
    blob_bytes = _cat_expected_target_blob(rel_p, t_sha, is_target_link, target_dir, exec_env)
    if blob_bytes is None:
        return False
    entry["expected_target_link"] = os.fsdecode(blob_bytes) if is_target_link else None
    entry["expected_target_bytes"] = None if is_target_link else blob_bytes
    return True


def _build_backup_entries(
    target_dir: Path,
    baseline_tree: str,
    target_tree_to_verify: str,
    affected_rel_paths: Set[str],
    exec_env: Dict[str, str],
) -> Optional[Dict[Path, Dict[str, Any]]]:
    """Validate path containment, check collisions, and build backup_entries for affected paths."""
    try:
        baseline_tree_entries = get_tree_entries(baseline_tree, target_dir, exec_env)
        target_tree_entries = get_tree_entries(target_tree_to_verify, target_dir, exec_env)
    except RuntimeError as e:
        print(f"⚠️ [Triad Worktree Error] Tree entry enumeration failed: {e}", file=sys.stderr)
        return None
    if _has_file_dir_transition(set(baseline_tree_entries.keys()), set(target_tree_entries.keys())):
        return None
    backup_entries: Dict[Path, Dict[str, Any]] = {}
    for rel_p in sorted(affected_rel_paths):
        file_p = _validate_and_resolve_contained_path(target_dir, rel_p)
        if file_p is None:
            return None
        entry = _read_baseline_backup_entry(file_p, rel_p, baseline_tree_entries)
        if entry is None or not _populate_target_backup_entry(entry, rel_p, target_tree_entries, target_dir, exec_env):
            return None
        backup_entries[file_p] = entry
    return backup_entries


def _has_pre_apply_modification(backup_entries: Dict[Path, Dict[str, Any]]) -> bool:
    """Return True if any baseline-existing touched file mutated before git apply."""
    for file_p, info in backup_entries.items():
        if not info["existed"]:
            continue
        try:
            cur_st = os.lstat(file_p)
            if cur_st.st_mtime_ns != info["mtime_ns"] or cur_st.st_size != info["size"]:
                return True
        except Exception:
            return True
    return False


def _resolve_verified_baseline_tree(target_dir: Path, expected_baseline_tree: Optional[str], exec_env: Dict[str, str]) -> Optional[str]:
    """Verify expected baseline tree parity or capture current working tree snapshot."""
    snap_fn = _eng("snapshot_worktree_tree", snapshot_worktree_tree)
    if expected_baseline_tree:
        if snap_fn(target_dir, head_tree=expected_baseline_tree, env=exec_env) != expected_baseline_tree:
            return None
        return expected_baseline_tree
    baseline_tree = snap_fn(target_dir, env=exec_env)
    return baseline_tree or None


def _prepare_and_verify_patch_apply(
    target_dir: Path,
    temp_patch_path: str,
    raw_bytes: bytes,
    exec_env: Dict[str, str],
    expected_baseline_tree: Optional[str],
    expected_target_tree: Optional[str],
) -> Optional[Tuple[str, str]]:
    """Verify baseline parity, target tree, diff records, containment, and git apply --check."""
    baseline_tree = _resolve_verified_baseline_tree(target_dir, expected_baseline_tree, exec_env)
    if not baseline_tree:
        return None
    computed_target_tree = _compute_expected_target_tree(target_dir, baseline_tree, temp_patch_path, exec_env)
    if not computed_target_tree or computed_target_tree == baseline_tree:
        return None
    if expected_target_tree and computed_target_tree != expected_target_tree:
        return None
    target_tree_to_verify = expected_target_tree or computed_target_tree

    r_diff, diff_out, _ = _eng("run_subprocess_tree_safe_bytes", run_subprocess_tree_safe_bytes)(
        ["git", "diff-tree", "-r", "-z", "-M", baseline_tree, target_tree_to_verify],
        cwd=target_dir, env=exec_env,
    )
    if r_diff != 0 or not diff_out:
        return None
    records = parse_diff_tree_records(diff_out)
    if not records:
        return None
    affected_rel_paths = {rec["src_path"] for rec in records} | {rec["dst_path"] for rec in records}
    backup_entries = _build_backup_entries(target_dir, baseline_tree, target_tree_to_verify, affected_rel_paths, exec_env)
    if backup_entries is None:
        return None
    if subprocess.run(["git", "apply", "--check", _WHITESPACE_NOWARN, "--", temp_patch_path], cwd=str(target_dir), env=exec_env, capture_output=True).returncode != 0:
        return None
    if _has_pre_apply_modification(backup_entries):
        _preserve_recovery_patch_notice(target_dir, raw_bytes, "Concurrent modification detected before apply")
        return None
    return baseline_tree, target_tree_to_verify


def _run_verified_apply_steps(
    target_dir: Path,
    temp_patch_path: str,
    raw_bytes: bytes,
    exec_env: Dict[str, str],
    baseline_tree: str,
    target_tree_to_verify: str,
) -> bool:
    """Execute git apply and verify post-application tree parity."""
    if subprocess.run(["git", "apply", _WHITESPACE_NOWARN, "--", temp_patch_path], cwd=str(target_dir), env=exec_env, capture_output=True).returncode != 0:
        _preserve_recovery_patch_notice(target_dir, raw_bytes)
        return False
    post_wt = _eng("snapshot_worktree_tree", snapshot_worktree_tree)(target_dir, head_tree=target_tree_to_verify, env=exec_env)
    if post_wt == baseline_tree or (target_tree_to_verify and post_wt != target_tree_to_verify):
        _preserve_recovery_patch_notice(target_dir, raw_bytes)
        return False
    return True


def apply_verified_patch_to_workspace(
    patch_data: Union[str, bytes],
    cwd: Optional[Path] = None,
    env: Optional[Dict[str, str]] = None,
    expected_baseline_tree: Optional[str] = None,
    expected_target_tree: Optional[str] = None
) -> bool:
    """
    Applies a verified self-healing patch to the main working tree using a two-stage
    pre-verification (git apply --check) followed by application.
    Strict byte-preserving mode (--whitespace=nowarn, no --whitespace=fix, no --ignore-whitespace, no --3way).
    When expected_baseline_tree is provided:
    1. Verifies working tree parity immediately before applying (fail-closed concurrency check).
       Uses head_tree=expected_baseline_tree so tracked ignored files are properly preserved.
    2. Computes the exact expected post-application tree by applying the patch to an isolated
       temporary index seeded with expected_baseline_tree (and validates against expected_target_tree if provided).
    3. Enumerates all changes using git diff-tree -r -z -M to capture both rename endpoints and
       preserves filesystem type, link target, and mode via os.lstat(). Aborts before mutation if backup fails.
    4. Safe application protocol: operates under a cooperative single-writer model.
       Because uncoordinated external writers (such as IDE auto-savers) cannot be atomically
       excluded across multi-step Git OS invocations without kernel-level mandatory locking,
       application is strictly non-destructive fail-safe: when git apply fails, unexpected exceptions occur,
       or concurrent modification is detected, the verified recovery patch artifact is preserved on disk
       for manual inspection/application, leaving the workspace intact.
    5. Verifies post-application working tree exactly matches expected_target_tree.
    """
    target_dir = (cwd or Path.cwd()).resolve()
    exec_env = env if env is not None else clean_git_env()

    try:
        lock_ctx = acquire_repo_mutation_lock(target_dir)
        lock_ctx.__enter__()
    except Exception:
        return False

    fd, temp_patch_path = tempfile.mkstemp(suffix=".patch", prefix="triad_verified_")
    raw_bytes = patch_data.encode("utf-8") if isinstance(patch_data, str) else patch_data
    application_started = False

    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw_bytes)
            if not raw_bytes.endswith(b"\n"):
                f.write(b"\n")

        prep = _prepare_and_verify_patch_apply(
            target_dir, temp_patch_path, raw_bytes, exec_env, expected_baseline_tree, expected_target_tree,
        )
        if prep is None:
            return False
        application_started = True
        return _run_verified_apply_steps(target_dir, temp_patch_path, raw_bytes, exec_env, prep[0], prep[1])
    except Exception:
        if application_started:
            _preserve_recovery_patch_notice(target_dir, raw_bytes)
        return False
    finally:
        try:
            lock_ctx.__exit__(None, None, None)
        except Exception:
            pass
        if os.path.exists(temp_patch_path):
            try:
                os.remove(temp_patch_path)
            except Exception:
                pass

def _exec_subprocess_tree_safe(cmd: List[str], cwd: Path, env: Optional[Dict[str, str]] = None, timeout: int = 90, input_data: Optional[bytes] = None) -> Tuple[int, bytes, bytes]:
    """Execute command returning raw bytes, killing the entire process tree on timeout."""
    proc = None
    exec_env = env if env is not None else clean_git_env()
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=exec_env,
            stdin=subprocess.PIPE if input_data is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        stdout, stderr = proc.communicate(input=input_data, timeout=timeout)
        return proc.returncode, stdout, stderr
    except subprocess.TimeoutExpired:
        if proc:
            kill_process_tree(proc.pid)
        return 1, b"", f"Command timed out after {timeout}s (entire process tree killed)".encode("utf-8")
    except Exception as e:
        if proc:
            kill_process_tree(proc.pid)
        return 1, b"", f"Execution error: {e}".encode("utf-8")

def run_subprocess_tree_safe_bytes(cmd: List[str], cwd: Path, env: Optional[Dict[str, str]] = None, timeout: int = 90, input_data: Optional[bytes] = None) -> Tuple[int, bytes, bytes]:
    """Execute command returning raw bytes, killing the entire process tree on timeout."""
    return _exec_subprocess_tree_safe(cmd, cwd=cwd, env=env, timeout=timeout, input_data=input_data)

def run_subprocess_tree_safe(cmd: List[str], cwd: Path, env: Optional[Dict[str, str]] = None, timeout: int = 90, input_data: Optional[bytes] = None) -> Tuple[int, str, str]:
    """Execute command returning strings, killing the entire process tree on timeout."""
    ret, out_b, err_b = _exec_subprocess_tree_safe(cmd, cwd=cwd, env=env, timeout=timeout, input_data=input_data)
    out_str = out_b.decode("utf-8", errors="replace") if isinstance(out_b, bytes) else str(out_b)
    err_str = err_b.decode("utf-8", errors="replace") if isinstance(err_b, bytes) else str(err_b)
    return ret, out_str, err_str

def get_empty_tree_oid(repo_root: Path = Path(".")) -> str:
    """Dynamically determine the empty tree object ID for the repo's object format (SHA-1 or SHA-256)."""
    ret, out, _ = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "hash-object", "-t", "tree", "--stdin"], cwd=repo_root, input_data=b"")
    if ret == 0 and out.strip():
        return out.strip()
    return "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

def query_gate_fix(diag_output: str, args) -> str:
    """
    Query Advisory Council or Competition Council for a surgical fix to a test/build failure.
    """
    fix_prompt = (
        f"The test/build suite failed with this output:\n{diag_output}\n\n"
        "Diagnose the failure and provide the minimal unified diff to fix it."
    )
    competition = getattr(args, "competition", False)
    timeout = getattr(args, "timeout", 240)
    engine = getattr(args, "engine", "auto")
    if engine == "auto" and os.environ.get("TRIAD_GATE_ENGINE"):
        engine = os.environ["TRIAD_GATE_ENGINE"].strip() or "auto"

    if competition:
        try:
            from triad.competition import query_competition_council
        except ImportError:
            from competition import query_competition_council
        adv_pair = ("mock", "mock") if engine == "mock" else ("claude", "codex")
        session = query_competition_council(
            fix_prompt,
            mode="debug",
            timeout=timeout,
            advisor_names=adv_pair
        )
        return session.get("synthesis", "")

    return query_advisory_council(fix_prompt, mode="debug", engine=engine, timeout=timeout)

def _collect_tracked_set_for_snapshot(repo_root: Path, head_tree: str, base_env: Dict[str, str], temp_env: Dict[str, str]) -> Set[str]:
    """Seed temp index from head_tree (or write-tree) and return set of tracked POSIX paths."""
    seed_tree = head_tree
    if not seed_tree:
        ret_w, out_w, _ = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "write-tree"], cwd=repo_root, env=base_env)
        if ret_w == 0 and out_w.strip():
            seed_tree = out_w.strip()
    if seed_tree:
        ret, _, err = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "read-tree", seed_tree], cwd=repo_root, env=temp_env)
        if ret != 0:
            raise RuntimeError(f"Failed to initialize snapshot index from {seed_tree}: {err}")
        try:
            return set(get_tree_entries(seed_tree, repo_root, temp_env).keys())
        except Exception:
            return set()
    ret_ls, out_ls, err_ls = _eng("run_subprocess_tree_safe_bytes", run_subprocess_tree_safe_bytes)(["git", "ls-files", "-z"], cwd=repo_root, env=base_env)
    if ret_ls != 0:
        raise RuntimeError(f"Failed to query tracked files for snapshot: {err_ls}")
    return {os.fsdecode(p).replace("\\", "/") for p in out_ls.split(b"\0") if p}


def _unstage_single_stage_item(repo_root: Path, index_env: Dict[str, str], item: bytes, norm_entry: str, tracked_set: Set[str], strict_item_errors: bool) -> None:
    """Unstage one untracked index item returned by `git ls-files -z --stage`."""
    try:
        _, path_b = item.split(b"\t", 1)
        p_str = os.fsdecode(path_b).replace("\\", "/")
        if p_str not in tracked_set:
            ret_rm, _, err_rm = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "rm", "--cached", "-f", p_str], cwd=repo_root, env=index_env)
            if ret_rm != 0:
                raise RuntimeError(f"Failed to unstage untracked entry {p_str}: {err_rm}")
    except Exception as e:
        if strict_item_errors:
            raise RuntimeError(f"Failed parsing temporary index entry for {norm_entry}: {e}")


def _unstage_untracked_subentries(repo_root: Path, index_env: Dict[str, str], norm_entry: str, tracked_set: Set[str], strict_item_errors: bool) -> None:
    """Unstage individual untracked entries under norm_entry when some subentries are tracked."""
    ret_ls, out_ls, err_ls = _eng("run_subprocess_tree_safe_bytes", run_subprocess_tree_safe_bytes)(
        ["git", "ls-files", "-z", "--stage", norm_entry], cwd=repo_root, env=index_env,
    )
    if ret_ls != 0:
        if strict_item_errors:
            raise RuntimeError(f"Failed to enumerate temporary index entries under {norm_entry}: {err_ls}")
        return
    for item in out_ls.split(b"\x00"):
        if item:
            _unstage_single_stage_item(repo_root, index_env, item, norm_entry, tracked_set, strict_item_errors)


def _unstage_untracked_provisioned(repo_root: Path, index_env: Dict[str, str], tracked_set: Set[str], *, strict_item_errors: bool) -> None:
    """Remove untracked provisioned dependency entries (e.g. node_modules) from an index."""
    prov_entries = get_provisioned_manifest_entries(repo_root)
    nm_path = Path(repo_root) / "node_modules"
    paths_to_check: List[str] = list(prov_entries)
    if (nm_path.exists() or is_reparse_or_link(nm_path)) and "node_modules" not in paths_to_check:
        paths_to_check.append("node_modules")

    for entry in paths_to_check:
        norm_entry = entry.replace("\\", "/").rstrip("/")
        if any(t == norm_entry or t.startswith(norm_entry + "/") for t in tracked_set):
            _unstage_untracked_subentries(repo_root, index_env, norm_entry, tracked_set, strict_item_errors)
            continue
        ret_rm, _, err_rm = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "rm", "--cached", "-r", "-f", "--ignore-unmatch", norm_entry], cwd=repo_root, env=index_env)
        if ret_rm != 0:
            raise RuntimeError(f"Failed to unstage untracked provisioned entry {norm_entry}: {err_rm.strip()}")


def snapshot_worktree_tree(repo_root: Path, head_tree: str = "", env: Optional[Dict[str, str]] = None) -> str:
    """
    Captures a full git tree snapshot of the working tree (including unstaged and untracked files).
    Uses an isolated temporary index file so the main git index is NEVER modified.
    Snapshots are strictly read-only with respect to checkout files (never invokes git checkout).
    Excludes only provisioned, untracked dependency paths (e.g. untracked node_modules or manifest links)
    while strictly preserving actual working-tree contents of any tracked paths.
    """
    temp_index = Path(tempfile.gettempdir()) / f"triad-wt-{uuid.uuid4().hex[:8]}"
    base_env = env if env is not None else clean_git_env()
    temp_env = clean_git_env({"GIT_INDEX_FILE": str(temp_index)}, base_env=base_env)
    try:
        tracked_set = _collect_tracked_set_for_snapshot(repo_root, head_tree, base_env, temp_env)
        ret, _, err = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "add", "-A"], cwd=repo_root, env=temp_env)
        if ret != 0:
            raise RuntimeError(f"Failed to stage working tree to temporary index: {err}")
        _unstage_untracked_provisioned(repo_root, temp_env, tracked_set, strict_item_errors=True)
        ret, wt_tree, err = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "write-tree"], cwd=repo_root, env=temp_env)
        if ret != 0 or not wt_tree.strip():
            raise RuntimeError(f"Failed to write working tree snapshot: {err}")
        return wt_tree.strip()
    finally:
        if temp_index.exists():
            try:
                temp_index.unlink()
            except Exception:
                pass


def _stage_candidate_worktree_changes(cwd: Path, exec_env: dict, head_tree: str = "") -> None:
    """
    Stage candidate changes in worktree while strictly excluding untracked provisioned
    dependencies (such as node_modules) when .gitignore is absent.
    Preserves tracked files and unstaged edits to tracked files.
    """
    ret, _, err = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "add", "-A"], cwd=cwd, env=exec_env)
    if ret != 0:
        raise RuntimeError(f"Failed to stage healed changes: {err.strip()}")
    tracked_set: Set[str] = set()
    if head_tree:
        try:
            tracked_set = set(get_tree_entries(head_tree, cwd, env=exec_env).keys())
        except Exception:
            pass
    _unstage_untracked_provisioned(cwd, exec_env, tracked_set, strict_item_errors=False)


def _query_fingerprint_stage_modes(cwd: Path, exec_env: Dict[str, str]) -> Dict[str, str]:
    """Query git index stage modes for all tracked paths."""
    stage_modes: Dict[str, str] = {}
    ret_s, out_s, _ = _eng("run_subprocess_tree_safe_bytes", run_subprocess_tree_safe_bytes)(["git", "ls-files", "-z", "--stage"], cwd=cwd, env=exec_env)
    if ret_s != 0 or not out_s:
        return stage_modes
    for entry in out_s.split(b"\x00"):
        if not entry:
            continue
        try:
            meta, path_b = entry.split(b"\t", 1)
            stage_modes[os.fsdecode(path_b)] = meta.split(b" ")[0].decode("ascii", errors="replace")
        except Exception:
            pass
    return stage_modes


def _fingerprint_mode_str(st: os.stat_result, abs_p: Path, rel_p: str, stage_modes: Dict[str, str]) -> str:
    """Resolve normalized 6-digit git mode string for a working-tree path."""
    if os.name != "nt":
        if stat.S_ISLNK(st.st_mode):
            return "120000"
        return "100755" if (st.st_mode & 0o111) != 0 else "100644"
    if stat.S_ISLNK(st.st_mode) or (hasattr(os.path, "isjunction") and os.path.isjunction(str(abs_p))):
        return "120000"
    return stage_modes.get(rel_p, "100644")


def _fingerprint_entry(cwd: Path, abs_p: Path, rel_p: str, stage_modes: Dict[str, str], exec_env: Dict[str, str]) -> Tuple[int, int, str, str]:
    """Compute fingerprint tuple (st_size, st_mtime_ns, hash_or_tag, mode_str) for one path."""
    try:
        st = os.lstat(abs_p)
        if stage_modes.get(rel_p) == "160000" or (stat.S_ISDIR(st.st_mode) and (abs_p / ".git").exists()):
            ret_sub, sub_head, err_sub = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "-C", str(abs_p), "rev-parse", "HEAD"], cwd=cwd, env=exec_env)
            if ret_sub != 0 or not sub_head.strip():
                raise RuntimeError(f"Submodule {rel_p} rev-parse failed: {err_sub.strip()}")
            ret_stat, sub_stat, err_stat = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "-C", str(abs_p), "status", "--porcelain"], cwd=cwd, env=exec_env)
            if ret_stat != 0:
                raise RuntimeError(f"Submodule {rel_p} status inspection failed: {err_stat.strip()}")
            return (0, st.st_mtime_ns, f"submodule:{sub_head.strip()}:{sub_stat.strip()}", "160000")

        mode_str = _fingerprint_mode_str(st, abs_p, rel_p, stage_modes)
        if stat.S_ISREG(st.st_mode):
            return (st.st_size, st.st_mtime_ns, hashlib.sha256(abs_p.read_bytes()).hexdigest(), mode_str)
        if stat.S_ISLNK(st.st_mode):
            return (0, st.st_mtime_ns, f"link:{os.readlink(abs_p)}", mode_str)
        return (st.st_size, st.st_mtime_ns, "other", mode_str)
    except FileNotFoundError:
        return (0, 0, "missing", "000000")
    except Exception as e:
        raise RuntimeError(f"Failed to inspect working-tree file {rel_p}: {e}")


def compute_working_tree_fingerprint(cwd: Path, env: Optional[Dict[str, str]] = None) -> Dict[str, Tuple[int, int, str, str]]:
    """
    Capture byte-for-byte filesystem fingerprint (st_size, st_mtime_ns, sha256, mode) of all tracked
    and working tree files to detect raw mutations and mode changes that Git clean/smudge filters might normalize away.
    Returns rel_path -> (st_size, st_mtime_ns, content_hash, mode_str).
    Raises RuntimeError on git enumeration failure or unexpected file access/read errors (fail-closed).
    """
    exec_env = env if env is not None else clean_git_env()
    stage_modes = _query_fingerprint_stage_modes(cwd, exec_env)
    prov_set = set(get_provisioned_manifest_entries(cwd))

    ret, out, err = _eng("run_subprocess_tree_safe_bytes", run_subprocess_tree_safe_bytes)(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=cwd, env=exec_env)
    if ret != 0:
        err_msg = err.decode("utf-8", errors="replace") if isinstance(err, bytes) else str(err)
        raise RuntimeError(f"git ls-files failed during fingerprint computation: {err_msg.strip()}")
    fingerprint: Dict[str, Tuple[int, int, str, str]] = {}
    for p_bytes in out.split(b"\x00"):
        if not p_bytes:
            continue
        rel_p = os.fsdecode(p_bytes).replace("\\", "/")
        if rel_p not in stage_modes and (rel_p == "node_modules" or rel_p.startswith("node_modules/") or rel_p in prov_set):
            continue
        fingerprint[rel_p] = _fingerprint_entry(cwd, cwd / rel_p, rel_p, stage_modes, exec_env)
    return fingerprint


def _diff_fingerprint_entry(rel_p: str, v1: Tuple[Any, ...], v2: Tuple[Any, ...]) -> Optional[str]:
    """Compare two fingerprint tuples for rel_p; return mismatch string or None."""
    s1, _, h1 = v1[0], v1[1], v1[2]
    mode1 = v1[3] if len(v1) > 3 else None
    s2, _, h2 = v2[0], v2[1], v2[2]
    mode2 = v2[3] if len(v2) > 3 else None
    mode_changed = mode1 is not None and mode2 is not None and mode1 != mode2
    if s1 == s2 and h1 == h2 and not mode_changed:
        return None
    desc = f"M\t{rel_p}"
    if mode_changed:
        desc += f" (mode changed: {mode1} -> {mode2})"
    return desc


def fingerprints_match(f1: Dict[str, Any], f2: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """Compare two working tree fingerprints, returning (matches, list_of_differences)."""
    mutated = []
    for rel_p, v1 in f1.items():
        if rel_p not in f2:
            mutated.append(f"D\t{rel_p}")
        else:
            diff = _diff_fingerprint_entry(rel_p, v1, f2[rel_p])
            if diff is not None:
                mutated.append(diff)
    for rel_p in f2:
        if rel_p not in f1:
            mutated.append(f"A\t{rel_p}")
    return len(mutated) == 0, mutated


def capture_parent_state(repo_root: Path, env: Optional[Dict[str, str]] = None, require_index: bool = False) -> Dict[str, Any]:
    """
    Captures the complete state of parent repository:
    - candidate_tree: tree object representing the commit candidate
    - index_tree: current index tree (preserving GIT_INDEX_FILE if in env)
    - wt_tree: full working-tree snapshot (unstaged + untracked)
    - has_changes: bool
    - is_unborn: bool
    """
    exec_env = env if env is not None else os.environ

    # 1. Attempt writing current index tree (preserving alternate GIT_INDEX_FILE if provided)
    ret, index_tree, err = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "write-tree"], cwd=repo_root, env=exec_env)
    if ret != 0:
        raise RuntimeError(f"Failed to capture parent index tree: {err}")
    index_tree = index_tree.strip()

    # Get HEAD commit OID and tree sha
    ret_commit, head_commit, _ = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "rev-parse", "--verify", "HEAD"], cwd=repo_root, env=exec_env)
    head_commit = head_commit.strip() if ret_commit == 0 else "UNBORN"

    ret, head_tree, err = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "rev-parse", "HEAD^{tree}"], cwd=repo_root, env=exec_env)
    if ret != 0:
        head_tree = ""
    else:
        head_tree = head_tree.strip()

    empty_tree_oid = get_empty_tree_oid(repo_root)
    is_unborn = not bool(head_tree)

    # 2. Snapshot working tree contents seeded from index_tree so newly staged ignored files are tracked
    wt_tree = _eng("snapshot_worktree_tree", snapshot_worktree_tree)(repo_root, head_tree=index_tree, env=exec_env)

    # Staged changes exist if index differs from HEAD (or unborn index is non-empty)
    has_staged = (bool(head_tree) and index_tree != head_tree) or (is_unborn and index_tree != empty_tree_oid)
    has_unstaged = (wt_tree != index_tree)
    has_changes = has_staged or has_unstaged

    # Commit gating strictly commits index_tree when require_index is True.
    # Working-tree candidate selection is used for non-commit commands (e.g. triad auto intent execution).
    candidate_tree = index_tree if require_index else wt_tree

    return {
        "candidate_tree": candidate_tree,
        "index_tree": index_tree,
        "wt_tree": wt_tree,
        "head_tree": head_tree,
        "head_commit": head_commit,
        "has_changes": has_changes,
        "is_unborn": is_unborn,
        "has_staged": has_staged,
        "has_unstaged": has_unstaged
    }

def capture_candidate_tree(repo_root: Path, env: Optional[Dict[str, str]] = None, require_index: bool = False) -> Tuple[str, bool]:
    """
    Captures the exact candidate git tree object for verification.
    Preserves GIT_INDEX_FILE when present in env (e.g. from git pre-commit hook).
    Returns (candidate_tree, has_changes).
    Raises RuntimeError on git failures (fail-closed).
    """
    state = _eng("capture_parent_state", capture_parent_state)(repo_root, env=env, require_index=require_index)
    return state["candidate_tree"], state["has_changes"]

def get_recovery_patch_path(repo_root: Path, unique: bool = False) -> Path:
    """Resolve recovery patch path inside git directory so working directory is never polluted."""
    filename = f"triad_recovery_{int(time.time())}_{uuid.uuid4().hex[:8]}.patch" if unique else "triad_recovery.patch"
    ret, out, _ = _eng("run_subprocess_tree_safe", run_subprocess_tree_safe)(["git", "rev-parse", "--git-path", filename], cwd=repo_root)
    if ret == 0 and out.strip():
        p = Path(out.strip())
        if not p.is_absolute():
            p = (Path(repo_root) / p).resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    git_dir = Path(repo_root) / ".git"
    if git_dir.is_dir():
        return git_dir / filename
    return Path(repo_root) / f".{filename}"

def write_atomic_patch(target_path: Path, data: bytes):
    """Write patch bytes atomically to target path; raises on error."""
    tmp_path = target_path.with_suffix(f".tmp.{uuid.uuid4().hex[:8]}")
    tmp_path.write_bytes(data)
    os.replace(str(tmp_path), str(target_path))


def _filter_pythonpath_part(part: str, clean_repo: Path, clean_wt: Optional[Path]) -> Optional[str]:
    """Return resolved path if safe for isolated worktree PYTHONPATH, else None."""
    try:
        p = Path(part).resolve()
        is_venv = any(seg.lower() in ("site-packages", "dist-packages") for seg in p.parts)
        is_parent = (p == clean_repo or clean_repo in p.parents)
        is_in_wt = clean_wt is not None and (p == clean_wt or clean_wt in p.parents)
        if is_parent and not is_in_wt and not is_venv:
            return None
        return str(p)
    except Exception:
        return None


def sanitize_worktree_env(
    env: Dict[str, str],
    repo_root: Union[str, Path],
    worktree_path: Optional[Union[str, Path]] = None,
) -> Dict[str, str]:
    """
    Establish strict worktree environment isolation:
    - Sets TRIAD_ISOLATED_WORKTREE="1"
    - Sets NODE_PRESERVE_SYMLINKS="1"
    - Strips parent repo_root (and uncontained descendants) from PYTHONPATH
    - Prepends worktree_path to PYTHONPATH if provided
    """
    iso_env = dict(env)
    iso_env["TRIAD_ISOLATED_WORKTREE"] = "1"
    iso_env["NODE_PRESERVE_SYMLINKS"] = "1"

    orig_node_opts = iso_env.get("NODE_OPTIONS", "")
    if "--preserve-symlinks" not in orig_node_opts:
        iso_env["NODE_OPTIONS"] = (orig_node_opts + " --preserve-symlinks").strip()

    clean_repo = Path(repo_root).resolve()
    clean_wt = Path(worktree_path).resolve() if worktree_path is not None else None
    sanitized_parts: List[str] = [str(clean_wt)] if clean_wt is not None else []

    for part in iso_env.get("PYTHONPATH", "").split(os.pathsep):
        if not part:
            continue
        kept = _filter_pythonpath_part(part, clean_repo, clean_wt)
        if kept and kept not in sanitized_parts:
            sanitized_parts.append(kept)

    iso_env["PYTHONPATH"] = os.pathsep.join(sanitized_parts)
    return iso_env


def _notice_recovery_patch(recovery_path: Optional[Path]) -> None:
    if recovery_path and recovery_path.exists():
        print(f"[Triad Notice] Preserved verified self-healing patch at {recovery_path}")



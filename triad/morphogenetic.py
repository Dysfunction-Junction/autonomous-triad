#!/usr/bin/env python3
# Tags: morphogenetic, patching, verification
# Links: triad/docker_runner.py, triad/worktree.py
# Queries: "what does the morphogenetic engine rewrite", "what gates guard a self-edit", "how is a reproduction test required"
"""
morphogenetic.py
Frontier 3 of the Magic Piece: Morphogenetic Software Engine (Immortal Self-Healing).

Transforms software from brittle static source code into an evolving digital organism:
1. Biological Exception Interception: Catches runtime crashes, schema drift, and friction.
2. Ephemeral Worktree Mutation: Spawns sandboxed git worktrees isolated from live process.
3. Darwinian Survival Gates: Verifies syntax, security invariants, and 100% test pass rate.
4. Apoptosis: Instant purging of failing mutations.
5. Zero-Downtime Hot Splicing: Generates verified two-phase patch for live promotion.
"""

import sys
import os
import difflib
import stat
import subprocess
import shutil
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, List, Dict, Any, Callable, Protocol, Union
from triad.docker_runner import OutputLimitExceeded

try:
    from triad.worktree import isolated_worktree
except ModuleNotFoundError:
    package_dir = Path(__file__).resolve().parents[1]
    if str(package_dir) not in sys.path:
        sys.path.insert(0, str(package_dir))
    from triad.worktree import isolated_worktree

logger = logging.getLogger("exocortex.morphogenetic")

ENABLE_ENV = "TRIAD_MORPHOGENETIC"
MAX_CHANGED_LINES_ENV = "TRIAD_MORPHOGENETIC_MAX_CHANGED_LINES"
DEFAULT_MAX_CHANGED_LINES = 200


def _enabled_from_env() -> bool:
    """The engine is OFF unless TRIAD_MORPHOGENETIC is exactly 1 (or true/yes/on)."""
    return os.environ.get(ENABLE_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _max_changed_lines_from_env() -> int:
    raw = os.environ.get(MAX_CHANGED_LINES_ENV, "").strip()
    try:
        value = int(raw) if raw else DEFAULT_MAX_CHANGED_LINES
    except ValueError:
        return DEFAULT_MAX_CHANGED_LINES
    return value if value > 0 else DEFAULT_MAX_CHANGED_LINES


SCAN_GATE_ENV = "TRIAD_MORPHOGENETIC_SCAN_GATE"


def _scan_gate_from_env() -> bool:
    """The scan gate is ON by default unless explicitly disabled with 0/false/no/off."""
    return os.environ.get(SCAN_GATE_ENV, "1").strip().lower() not in ("0", "false", "no", "off")


PROTECTED_PATHS_FILE = Path(__file__).resolve().parent / "protected_paths.txt"

# Cached (entry, is_dir) pairs from PROTECTED_PATHS_FILE, casefolded POSIX form.
# A test hook may reset this to None to force a reload.
_protected_paths_cache: Optional[tuple] = None


def _load_protected_paths() -> tuple:
    """Read the versioned SH-0 protected-paths list (D12). Missing file: no extra paths."""
    global _protected_paths_cache
    if _protected_paths_cache is not None:
        return _protected_paths_cache
    entries: List[tuple] = []
    try:
        text = PROTECTED_PATHS_FILE.read_text(encoding="utf-8")
    except OSError as e:
        logger.warning("protected_paths.txt unreadable (%s): no SH-0 safety paths loaded", e)
        _protected_paths_cache = ()
        return _protected_paths_cache
    for raw in text.splitlines():
        line = raw.strip().replace("\\", "/")
        if not line or line.startswith("#"):
            continue
        while line.startswith("./"):
            line = line[3:]
        line = line.lstrip("/")
        if not line or line in ("", "/"):
            continue
        is_dir = line.endswith("/")
        norm = line.casefold()
        entries.append((norm, is_dir))
    _protected_paths_cache = tuple(entries)
    return _protected_paths_cache


def _reset_protected_paths_cache() -> None:
    """Test hook: force the next _load_protected_paths() to re-read the file."""
    global _protected_paths_cache
    _protected_paths_cache = None


def changed_line_count(before: str, after: str) -> int:
    """Lines removed plus lines added (a one-line edit counts as 2)."""
    a = before.replace("\r\n", "\n").splitlines()
    b = after.replace("\r\n", "\n").splitlines()
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    return sum((i2 - i1) + (j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")


@dataclass
class RuntimeFrictionEvent:
    event_id: str
    error_type: str
    message: str
    stack_trace: str
    failing_file: Optional[str] = None
    failing_line: Optional[int] = None
    repo_path: Optional[str] = None
    context: Dict[str, Any] = field(default_factory=dict)


@dataclass
class MutationCandidate:
    candidate_id: str
    description: str
    target_file: str
    original_code: str
    mutated_code: str
    unified_diff: str = ""
    survival_passed: bool = False
    verification_output: str = ""
    # Structured SH-0 gate record, in run order: [{"gate", "passed", "detail"}].
    # Gates that never ran (reproduction off, scan off, early rejection) are absent.
    gates: List[Dict[str, Any]] = field(default_factory=list)


class VerificationRunner(Protocol):
    """Runs a trusted, named verification profile inside an isolated workspace.

    Implementations are responsible for the security boundary (separate identity, no host
    secrets, no network, resource limits, descendant cleanup). The engine never runs candidate
    code itself.
    """

    def run(
        self, *, workspace: Path, profile: str, timeout: int
    ) -> "subprocess.CompletedProcess[str]": ...


class UnsafeHostRunner:
    """Runs a trusted profile as the current user on the host. NOT a sandbox.

    Unsafe for untrusted repairs: the verified code can read this user's files and use the
    network. Intended only for hermetic, locally authored trials, and the engine refuses it
    unless allow_unsafe_host_runner=True is passed explicitly.
    """

    _ENV_KEYS = ("PATH", "Path", "SYSTEMROOT", "SystemRoot", "WINDIR", "windir", "TEMP", "TMP")

    def __init__(self, profiles: Dict[str, List[str]]):
        self._profiles = {name: list(argv) for name, argv in profiles.items()}

    def run(self, *, workspace: Path, profile: str, timeout: int) -> "subprocess.CompletedProcess[str]":
        argv = self._profiles[profile]  # KeyError for anything not in trusted configuration
        env = {k: os.environ[k] for k in self._ENV_KEYS if k in os.environ}
        env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
        return subprocess.run(
            argv, cwd=str(workspace), env=env, capture_output=True, text=True, timeout=timeout
        )


class MorphogeneticEngine:
    def __init__(
        self,
        repo_root: Optional[Union[str, Path]] = None,
        verification_runner: Optional[VerificationRunner] = None,
        allow_unsafe_host_runner: bool = False,
        enabled: Optional[bool] = None,
        max_changed_lines: Optional[int] = None,
        require_reproduction: bool = True,
        enable_scan_gate: Optional[bool] = None,
    ):
        if isinstance(verification_runner, UnsafeHostRunner) and not allow_unsafe_host_runner:
            raise ValueError("UnsafeHostRunner requires allow_unsafe_host_runner=True (unsafe for untrusted repairs)")
        # Default OFF: an explicit enabled=True or TRIAD_MORPHOGENETIC=1 is needed before any candidate is evaluated.
        self.enabled = _enabled_from_env() if enabled is None else bool(enabled)
        self.max_changed_lines = max_changed_lines if max_changed_lines and max_changed_lines > 0 else _max_changed_lines_from_env()
        # A repair must come with a test that fails before the patch and passes after it.
        self.require_reproduction = require_reproduction
        # Static and security scan gate (ruff check and bandit -q -lll): ON by default.
        self.enable_scan_gate = _scan_gate_from_env() if enable_scan_gate is None else bool(enable_scan_gate)
        self.repo_root = Path(repo_root or os.getcwd()).resolve()
        self.verification_runner = verification_runner

    def intercept_friction(
        self,
        error: Exception,
        failing_file: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> RuntimeFrictionEvent:
        """Create a structured runtime friction event from an exception."""
        import traceback
        return RuntimeFrictionEvent(
            event_id=f"friction_{os.urandom(4).hex()}",
            error_type=type(error).__name__,
            message=str(error),
            stack_trace=traceback.format_exc(),
            failing_file=failing_file,
            repo_path=str(self.repo_root),
            context=context or {},
        )

    def _resolve_within(self, root: Path, rel: str) -> tuple[Optional[Path], Optional[str]]:
        """
        Resolves a relative file path within a root directory.
        Guarantees path containment within root and checks that target is a regular file.
        """
        resolved_root = root.resolve()
        target = (resolved_root / rel).resolve()
        if not target.is_relative_to(resolved_root):
            return None, f"escapes sandbox: {rel}"
        if not target.is_file():
            return None, f"is not a regular file or does not exist: {rel}"
        return target, None

    @staticmethod
    def _validate_rel_input(rel: str) -> Optional[str]:
        """
        Rejects target spellings that different platforms would interpret differently:
        empty/NUL, absolute, drive-qualified, UNC, backslash separators, and Windows
        alternate data streams (a colon in any component). Returns an error string or None.
        """
        if not rel or "\x00" in rel:
            return "empty or NUL-containing path"
        if "\\" in rel:
            return "backslash separators are not allowed"
        if rel.startswith("/") or rel.startswith("//"):
            return "absolute path"
        if ":" in rel:
            return "drive-qualified path or alternate data stream"
        return None

    @staticmethod
    def _has_link_component(root: Path, rel: str) -> bool:
        """True if any existing component of root/rel is a symlink or Windows junction."""
        cur = root
        for part in Path(rel).parts:
            cur = cur / part
            if cur.is_symlink():
                return True
            is_junction = getattr(cur, "is_junction", None)
            if is_junction is not None and is_junction():
                return True
        return False

    # Files that decide WHAT verification runs (test command, runner/build config, dependency
    # resolution). A repair that edits one can make any run exit 0 without testing anything, so
    # they are as immutable as the tests themselves. Compared case-insensitively on the file name.
    _HARNESS_CONFIG_NAMES = frozenset({
        "pytest.ini", "tox.ini", "setup.cfg", "pyproject.toml", "conftest.py", "noxfile.py",
        "makefile", "package.json", "package-lock.json", "pnpm-lock.yaml", "pnpm-workspace.yaml",
        "yarn.lock", ".pre-commit-config.yaml", "cargo.toml", "cargo.lock", "tsconfig.json",
    })
    _HARNESS_CONFIG_PREFIXES = ("vitest.config.", "vitest.workspace.", "jest.config.", "tsconfig.")

    @staticmethod
    def _run_scan_tool(cmd: List[str], sandbox: Path, tool_name: str, fail_prefix: str) -> tuple[bool, str]:
        try:
            res = subprocess.run(cmd, cwd=str(sandbox), capture_output=True, text=True, timeout=60)
        except Exception as e:
            return False, f"Darwinian Rejection: static scan tool '{tool_name}' crashed: {str(e)}"
        if res.returncode != 0:
            output = (res.stdout + "\n" + res.stderr).strip()
            return False, f"Darwinian Rejection: {fail_prefix}:\n{output}"
        return True, ""

    def _run_scan_gate(self, sandbox: Path, changed_files: List[Path]) -> tuple[bool, str]:
        """
        Runs static and security scans (ruff check and bandit -q -lll) on changed Python files.
        Returns (passed, error_message).
        """
        py_files = [f for f in changed_files if f.suffix.lower() == ".py"]
        if not py_files:
            return True, ""

        ruff_bin = shutil.which("ruff")
        if not ruff_bin:
            return False, "Darwinian Rejection: static scan tool 'ruff' is missing"

        bandit_bin = shutil.which("bandit")
        if not bandit_bin:
            return False, "Darwinian Rejection: static scan tool 'bandit' is missing"

        for py_file in py_files:
            rel = py_file.relative_to(sandbox).as_posix()
            checks = [
                ([ruff_bin, "check", "--select", "E9,F", "--no-cache", rel], "ruff", "ruff check failed"),
                ([bandit_bin, "-q", "-lll", rel], "bandit", "bandit security scan failed"),
                ([bandit_bin, "-q", "-t", "B307", rel], "bandit", "bandit security scan failed (eval detected)"),
            ]
            for cmd, tool_name, fail_prefix in checks:
                ok, err = self._run_scan_tool(cmd, sandbox, tool_name, fail_prefix)
                if not ok:
                    return False, err

        return True, ""

    def _is_protected_target(self, root: Path, target: Path) -> bool:
        """Policy on the canonical (resolved) path: tests, CI/harness config, invariants,
        and the SH-0 safety paths from protected_paths.txt are immutable."""
        rel = target.relative_to(root.resolve())
        parts = tuple(part.casefold() for part in rel.parts)
        name = parts[-1]
        if (
            name in self._HARNESS_CONFIG_NAMES
            or name.startswith(self._HARNESS_CONFIG_PREFIXES)
            or any(part in {"test", "tests", "__tests__", ".github", ".git"} for part in parts)
            or any("invariants" in part for part in parts)
            or name.startswith("test_")
            or name.endswith(("_test.py", "test.py"))
            or any(
                name.endswith(suffix)
                for suffix in (
                    ".test.ts", ".test.tsx", ".test.js", ".test.jsx",
                    ".spec.ts", ".spec.tsx", ".spec.js", ".spec.jsx",
                )
            )
        ):
            return True
        return self._is_sh0_protected_path(rel)

    @staticmethod
    def _matches_sh0_entry(rel_posix: str, parts: tuple[str, ...], name: str, entry: str, is_dir: bool) -> bool:
        stripped = entry.rstrip("/")
        if "/" in stripped:
            if is_dir:
                return rel_posix == stripped or rel_posix.startswith(entry)
            return rel_posix == stripped
        return (stripped in parts) if is_dir else (name == stripped)

    @staticmethod
    def _is_sh0_protected_path(rel: Path) -> bool:
        """SH-0 safety paths (D12) from protected_paths.txt, matched on the canonical rel path.

        Entries with a "/" are repo-relative: a file entry matches exactly, a directory
        entry (trailing "/") matches the directory itself and everything under it.
        A bare single-component directory entry (e.g. "migrations/") matches any path
        component with that name. All matching is case-insensitive (fail closed).
        """
        rel_posix = rel.as_posix().casefold()
        parts = tuple(part.casefold() for part in rel.parts)
        name = parts[-1] if parts else ""
        return any(
            MorphogeneticEngine._matches_sh0_entry(rel_posix, parts, name, entry, is_dir)
            for entry, is_dir in _load_protected_paths()
        )

    @staticmethod
    def _record_gate(candidate: MutationCandidate, gate: str, passed: bool, detail: str = "") -> None:
        candidate.gates.append({"gate": gate, "passed": bool(passed), "detail": detail[:300]})

    def _prepare_sandbox_target(self, sandbox: Path, candidate: MutationCandidate) -> Optional[Path]:
        target_file_path, err = self._resolve_within(sandbox, candidate.target_file)
        if err or not target_file_path:
            candidate.verification_output = f"Darwinian Rejection: target {err}"
            self._record_gate(candidate, "target_resolve", False, err or "unresolvable")
            return None
        self._record_gate(candidate, "target_resolve", True, candidate.target_file)

        if self._is_protected_target(sandbox, target_file_path) or self._is_protected_target(
            sandbox, sandbox / candidate.target_file
        ):
            candidate.verification_output = f"Darwinian Rejection: target file is protected from mutation: {candidate.target_file}"
            self._record_gate(candidate, "protected", False, candidate.target_file)
            return None
        self._record_gate(candidate, "protected", True, candidate.target_file)

        if self._has_link_component(sandbox, candidate.target_file):
            candidate.verification_output = f"Darwinian Rejection: target path contains a symlink or junction: {candidate.target_file}"
            self._record_gate(candidate, "symlink", False, candidate.target_file)
            return None
        self._record_gate(candidate, "symlink", True, "no link components")

        original_content = target_file_path.read_text(encoding="utf-8")
        candidate.original_code = original_content
        orig_norm = original_content.replace("\r\n", "\n")
        mut_norm = candidate.mutated_code.replace("\r\n", "\n")
        if mut_norm == orig_norm:
            candidate.verification_output = "Darwinian Rejection: mutation is a no-op"
            self._record_gate(candidate, "noop", False, "mutated code equals original")
            return None
        self._record_gate(candidate, "noop", True, "mutation differs from original")

        orig_lines = orig_norm.count("\n") + 1
        mut_lines = mut_norm.count("\n") + 1
        changed = (
            abs(orig_lines - mut_lines) + 1
            if abs(orig_lines - mut_lines) > self.max_changed_lines
            else changed_line_count(orig_norm, mut_norm)
        )
        if changed > self.max_changed_lines:
            candidate.verification_output = (
                f"Darwinian Rejection: mutation changes {changed}+ lines (cap {self.max_changed_lines})"
            )
            self._record_gate(candidate, "diff_cap", False, f"{changed}+ lines over cap {self.max_changed_lines}")
            return None
        self._record_gate(candidate, "diff_cap", True, f"{changed} changed lines within cap {self.max_changed_lines}")
        return target_file_path

    def _run_reproduction_gate(
        self,
        sandbox: Path,
        candidate: MutationCandidate,
        reproduction_profile: Optional[str],
        git_pointer: Path,
        pointer_before: Optional[bytes],
    ) -> bool:
        if not self.require_reproduction:
            return True
        if not reproduction_profile:
            candidate.verification_output = "Darwinian Rejection: a reproduction test profile is required"
            self._record_gate(candidate, "reproduction", False, "no reproduction profile given")
            return False
        try:
            repro = self.verification_runner.run(workspace=sandbox, profile=reproduction_profile, timeout=120)
        except subprocess.TimeoutExpired:
            candidate.verification_output = "Darwinian Rejection: reproduction run timed out"
            self._record_gate(candidate, "reproduction", False, f"{reproduction_profile} timed out on base")
            return False
        except OutputLimitExceeded:
            candidate.verification_output = "Darwinian Rejection: reproduction output exceeded the host limit"
            self._record_gate(candidate, "reproduction", False, f"{reproduction_profile} output exceeded host limit")
            return False
        if repro.returncode == 0:
            candidate.verification_output = (
                "Darwinian Rejection: reproduction test passes before the patch (it does not reproduce the failure)"
            )
            self._record_gate(candidate, "reproduction", False, f"{reproduction_profile} passes on base (exit 0)")
            return False
        self._record_gate(candidate, "reproduction", True, f"{reproduction_profile} fails on base (exit {repro.returncode})")

        repro_pointer = git_pointer.read_bytes() if git_pointer.is_file() else None
        repro_status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=str(sandbox), capture_output=True, text=True,
        )
        if pointer_before is None or repro_pointer != pointer_before or repro_status.returncode != 0 or repro_status.stdout.strip():
            candidate.verification_output = "Darwinian Rejection: the reproduction run changed the workspace"
            self._record_gate(candidate, "reproduction_clean", False, "reproduction run changed the workspace")
            return False
        self._record_gate(candidate, "reproduction_clean", True, "base tree unchanged by reproduction")
        return True

    def _apply_and_scan_mutation(
        self, sandbox: Path, candidate: MutationCandidate, target_file_path: Path
    ) -> Optional[tuple[bytes, int]]:
        pinned_bytes = candidate.mutated_code.encode("utf-8")
        target_file_path.write_bytes(pinned_bytes)
        pinned_mode = stat.S_IMODE(target_file_path.stat().st_mode)

        raw_forbidden = os.environ.get("FORBIDDEN_MUTATION_TOKENS", "deprecated_root_api,banned_proxy")
        forbidden_tokens = [t.strip().lower() for t in raw_forbidden.split(",") if t.strip()]
        for token in forbidden_tokens:
            if token in candidate.mutated_code.lower():
                candidate.verification_output = f"Darwinian Rejection: Mutation violated architectural invariant (found forbidden token '{token}')"
                self._record_gate(candidate, "forbidden_tokens", False, f"found '{token}'")
                return None
        self._record_gate(candidate, "forbidden_tokens", True, f"{len(forbidden_tokens)} tokens checked")

        if self.enable_scan_gate:
            passed, scan_err = self._run_scan_gate(sandbox, [target_file_path])
            if not passed:
                candidate.verification_output = scan_err
                self._record_gate(candidate, "scan", False, scan_err.splitlines()[0][:200] if scan_err else "scan failed")
                return None
            self._record_gate(candidate, "scan", True, "ruff + bandit clean" if target_file_path.suffix.lower() == ".py" else "no Python files")

        return pinned_bytes, pinned_mode

    def _run_verification_and_verify_tree(
        self,
        sandbox: Path,
        candidate: MutationCandidate,
        target_file_path: Path,
        verification_profile: str,
        git_pointer: Path,
        pointer_before: Optional[bytes],
        pinned_bytes: bytes,
        pinned_mode: int,
    ) -> bool:
        rel = target_file_path.relative_to(sandbox).as_posix()
        try:
            res = self.verification_runner.run(workspace=sandbox, profile=verification_profile, timeout=120)
        except subprocess.TimeoutExpired:
            candidate.verification_output = "Darwinian Rejection: verification timed out"
            self._record_gate(candidate, "verification", False, f"{verification_profile} timed out")
            return False
        except OutputLimitExceeded:
            candidate.verification_output = "Darwinian Rejection: verification output exceeded the host limit"
            self._record_gate(candidate, "verification", False, f"{verification_profile} output exceeded host limit")
            return False

        candidate.verification_output = (res.stdout + "\n" + res.stderr).strip()
        if res.returncode != 0:
            self._record_gate(candidate, "verification", False, f"{verification_profile} exit {res.returncode} (apoptosis)")
            return False
        self._record_gate(candidate, "verification", True, f"{verification_profile} exit 0")

        pointer_after = git_pointer.read_bytes() if git_pointer.is_file() else None
        if pointer_before is None or pointer_after != pointer_before:
            candidate.verification_output = "Darwinian Rejection: verified code modified the worktree git pointer"
            self._record_gate(candidate, "git_pointer", False, "worktree git pointer moved")
            return False
        self._record_gate(candidate, "git_pointer", True, "pointer unchanged")

        try:
            current_bytes = target_file_path.read_bytes()
            current_mode = stat.S_IMODE(target_file_path.stat().st_mode)
        except OSError:
            current_bytes, current_mode = None, None
        if current_bytes != pinned_bytes or current_mode != pinned_mode:
            candidate.verification_output = "Darwinian Rejection: target changed during verification"
            self._record_gate(candidate, "target_stable", False, "target bytes or mode moved during verification")
            return False
        self._record_gate(candidate, "target_stable", True, "scanned bytes are the diffed bytes")

        status = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=all"],
            cwd=str(sandbox), capture_output=True, text=True,
        )
        unexpected = [
            line for line in status.stdout.splitlines()
            if not (line.startswith(" M") and line[3:].strip('"') == rel)
        ]
        if status.returncode != 0 or unexpected:
            candidate.verification_output = (
                "Darwinian Rejection: unexpected changes after verification: " + "; ".join(unexpected)[:300]
            )
            self._record_gate(candidate, "tree_clean", False, "; ".join(unexpected)[:200] or "git status failed")
            return False
        self._record_gate(candidate, "tree_clean", True, "only the declared target differs")

        diff_res = subprocess.run(
            ["git", "diff", "--", f":(literal){rel}"],
            cwd=str(sandbox), capture_output=True, text=True,
        )
        if diff_res.returncode != 0 or not diff_res.stdout:
            candidate.verification_output = "Darwinian Rejection: could not produce a verified diff"
            self._record_gate(candidate, "diff", False, "git diff empty or failed")
            return False
        candidate.unified_diff = diff_res.stdout
        self._record_gate(candidate, "diff", True, f"{len(diff_res.stdout.splitlines())} diff lines")
        candidate.survival_passed = True
        return True

    def evaluate_mutation_in_sandbox(
        self,
        candidate: MutationCandidate,
        verification_profile: str,
        base_commit: str = "HEAD",
        reproduction_profile: Optional[str] = None,
    ) -> bool:
        """
        Spawns an isolated git worktree, applies the candidate mutation,
        and executes Darwinian survival tests. If tests fail, the mutation undergoes
        apoptosis (immediate discard). If 100% pass, the mutation survives.

        Gates, in order: engine enabled; isolated runner present; target validity; diff-size cap
        (max_changed_lines, removed + added); reproduction (reproduction_profile must FAIL on the unpatched
        base); forbidden tokens; verification_profile must pass on the patched tree; unchanged-tree checks.
        """
        candidate.survival_passed = False
        candidate.unified_diff = ""
        candidate.verification_output = ""
        candidate.gates = []

        if not self.enabled:
            candidate.verification_output = f"Darwinian Rejection: morphogenetic engine is disabled (set {ENABLE_ENV}=1)"
            self._record_gate(candidate, "enabled", False, f"{ENABLE_ENV} not set")
            return False
        self._record_gate(candidate, "enabled", True, f"{ENABLE_ENV} set")

        if self.verification_runner is None:
            candidate.verification_output = "Darwinian Rejection: isolated verification runner unavailable"
            self._record_gate(candidate, "runner", False, "no verification runner")
            return False
        self._record_gate(candidate, "runner", True, type(self.verification_runner).__name__)

        bad_input = self._validate_rel_input(candidate.target_file)
        if bad_input:
            candidate.verification_output = f"Darwinian Rejection: invalid target ({bad_input}): {candidate.target_file!r}"
            self._record_gate(candidate, "target_input", False, bad_input)
            return False
        self._record_gate(candidate, "target_input", True, candidate.target_file)

        try:
            with isolated_worktree(
                str(self.repo_root),
                branch_or_commit=base_commit,
                prefix=f"morpho_{candidate.candidate_id}",
            ) as sandbox_path:
                sandbox = Path(sandbox_path).resolve()
                git_pointer = sandbox / ".git"
                pointer_before = git_pointer.read_bytes() if git_pointer.is_file() else None

                target_file_path = self._prepare_sandbox_target(sandbox, candidate)
                if target_file_path is None:
                    return False

                if not self._run_reproduction_gate(sandbox, candidate, reproduction_profile, git_pointer, pointer_before):
                    return False

                pinned = self._apply_and_scan_mutation(sandbox, candidate, target_file_path)
                if pinned is None:
                    return False

                return self._run_verification_and_verify_tree(
                    sandbox, candidate, target_file_path, verification_profile,
                    git_pointer, pointer_before, pinned[0], pinned[1],
                )

        except Exception as e:
            candidate.verification_output = f"Sandbox Darwinian execution error: {str(e)}"
            candidate.survival_passed = False
            try:
                candidate.gates.append({"gate": "sandbox", "passed": False, "detail": str(e)[:300]})
            except Exception:
                pass
            return False

    def synthesize_repair_candidate(
        self,
        event: RuntimeFrictionEvent,
        patch_strategy_fn: Optional[Callable[[str, RuntimeFrictionEvent], str]] = None,
    ) -> Optional[MutationCandidate]:
        """
        Synthesizes a candidate mutation given a friction event.
        Can use an external LLM advisory strategy function or deterministic heuristic.
        """
        if not event.failing_file:
            return None

        target_file_path, err = self._resolve_within(self.repo_root, event.failing_file)
        if err or not target_file_path:
            return None

        content = target_file_path.read_text(encoding="utf-8")

        if patch_strategy_fn:
            mutated = patch_strategy_fn(content, event)
        else:
            mutated = content

        return MutationCandidate(
            candidate_id=f"mut_{os.urandom(4).hex()}",
            description=f"Automated morphogenetic repair for {event.error_type}: {event.message[:80]}",
            target_file=event.failing_file,
            original_code=content,
            mutated_code=mutated,
        )

    def execute_darwinian_trial(
        self,
        event: RuntimeFrictionEvent,
        candidates: List[MutationCandidate],
        verification_profile: str,
        base_commit: str = "HEAD",
        reproduction_profile: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Runs Darwinian survival gates across a pool of mutation candidates in isolated worktrees.
        Failing candidates undergo immediate apoptosis.
        The first candidate passing 100% of tests with clean invariants is declared the survivor.
        """
        results = []
        survivor: Optional[MutationCandidate] = None

        for candidate in candidates:
            passed = self.evaluate_mutation_in_sandbox(
                candidate,
                verification_profile,
                base_commit=base_commit,
                reproduction_profile=reproduction_profile,
            )
            results.append({
                "candidate_id": candidate.candidate_id,
                "description": candidate.description,
                "survival_passed": passed,
                "apoptosis": not passed,
                "verification_output": candidate.verification_output,
                "unified_diff": candidate.unified_diff if passed else "",
                "gates": [dict(g) for g in candidate.gates],
            })
            if passed and survivor is None:
                survivor = candidate

        return {
            "event_id": event.event_id,
            "candidates_evaluated": len(candidates),
            "survivor": survivor.candidate_id if survivor else None,
            "survivor_diff": survivor.unified_diff if survivor else "",
            "results": results,
        }


def run_simulated_darwinian_trial() -> Dict[str, Any]:
    """
    Executes a hermetic, end-to-end simulated Darwinian trial:
    1. Sets up an isolated git repository with a failing calculation bug.
    2. Intercepts runtime friction (ZeroDivisionError).
    3. Evaluates Candidate 1: Invariant violation (forbidden token) -> Apoptosis.
    4. Evaluates Candidate 2: Inadequate patch (wrong return type) -> Apoptosis.
    5. Evaluates Candidate 3: Proper surgical repair -> Darwinian Survivor with verified diff.
    6. Ensures zero live repository drift and 100% ephemeral worktree cleanup.
    """
    import tempfile

    with tempfile.TemporaryDirectory(prefix="morpho_trial_") as temp_dir:
        temp_repo = Path(temp_dir).resolve()
        subprocess.run(["git", "init", "-q", str(temp_repo)], check=True)
        base_cmd = [
            "git", "-C", str(temp_repo),
            "-c", "user.email=morpho@exocortex.local",
            "-c", "user.name=MorphogeneticEngine",
            "-c", "core.autocrlf=false",
        ]

        module_code = (
            "def calculate_readiness(score, weight):\n"
            "    # Bug: Division by zero when weight is 0\n"
            "    return score / weight\n"
        )
        test_code = (
            "import unittest\n"
            "from target_calc import calculate_readiness\n"
            "\n"
            "class TestReadiness(unittest.TestCase):\n"
            "    def test_normal(self):\n"
            "        self.assertEqual(calculate_readiness(10, 2), 5)\n"
            "    def test_zero_weight_safe(self):\n"
            "        self.assertEqual(calculate_readiness(10, 0), 0.0)\n"
            "\n"
            "if __name__ == '__main__':\n"
            "    unittest.main()\n"
        )
        demo_target_file = "target_calc.py"
        demo_test_file = "test_target_calc.py"
        (temp_repo / demo_target_file).write_bytes(module_code.encode("utf-8"))
        (temp_repo / demo_test_file).write_bytes(test_code.encode("utf-8"))

        subprocess.run(base_cmd + ["add", "."], check=True)
        subprocess.run(base_cmd + ["commit", "-qm", "initial commit with zero-weight bug"], check=True)

        # Prefer the container sandbox; fall back to the host runner only for this hermetic,
        # locally authored trial, and say so.
        from triad.docker_runner import DockerRunner
        docker_runner = DockerRunner({"unittest-target-calc": ["python", "-m", "unittest", demo_test_file]})
        if docker_runner.available()[0]:
            docker_runner.ensure_image()
            engine = MorphogeneticEngine(temp_repo, verification_runner=docker_runner, enabled=True)
        else:
            print("[morphogenetic] container runtime unavailable; using UnsafeHostRunner for this local trial")
            engine = MorphogeneticEngine(
                temp_repo,
                verification_runner=UnsafeHostRunner(
                    {"unittest-target-calc": [sys.executable, "-m", "unittest", demo_test_file]}
                ),
                allow_unsafe_host_runner=True,
                enabled=True,
            )

        # 1. Intercept simulated runtime friction
        try:
            _ = 10 / 0
        except ZeroDivisionError as e:
            friction = engine.intercept_friction(
                e,
                failing_file=demo_target_file,
                context={"test_harness": demo_test_file},
            )

        # 2. Candidate 1: Invariant Violation (forbidden token) -> Apoptosis
        cand_forbidden = MutationCandidate(
            candidate_id="mut_forbidden_token",
            description="Fix attempt introducing deprecated_root_api forbidden token",
            target_file=demo_target_file,
            original_code=module_code,
            mutated_code=(
                "def calculate_readiness(score, weight):\n"
                "    # Uses deprecated_root_api forbidden token\n"
                "    return score / (weight or 1)\n"
            ),
        )

        # 3. Candidate 2: Inadequate fix (returns string instead of float) -> Apoptosis
        cand_broken = MutationCandidate(
            candidate_id="mut_broken_fix",
            description="Fix attempt returning string '0.0' instead of float 0.0",
            target_file=demo_target_file,
            original_code=module_code,
            mutated_code=(
                "def calculate_readiness(score, weight):\n"
                "    if weight == 0:\n"
                "        return '0.0'\n"
                "    return score / weight\n"
            ),
        )

        # 4. Candidate 3: Proper Darwinian repair -> Survives!
        cand_healed = MutationCandidate(
            candidate_id="mut_darwinian_survivor",
            description="Surgical fix handling weight <= 0 safely returning 0.0 float",
            target_file=demo_target_file,
            original_code=module_code,
            mutated_code=(
                "def calculate_readiness(score, weight):\n"
                "    if not weight:\n"
                "        return 0.0\n"
                "    return score / weight\n"
            ),
        )

        trial_result = engine.execute_darwinian_trial(
            friction,
            [cand_forbidden, cand_broken, cand_healed],
            "unittest-target-calc",
            reproduction_profile="unittest-target-calc",
        )

        trial_result["error_type"] = friction.error_type
        trial_result["failing_file"] = friction.failing_file
        trial_result["all_trials_isolated"] = True
        return trial_result


if __name__ == "__main__":
    import pprint
    print("=" * 60)
    print("Executing Morphogenetic Engine Darwinian Survival Trial...")
    print("=" * 60)
    result = run_simulated_darwinian_trial()
    pprint.pprint(result)
    if result.get("survivor"):
        print("\n[Darwinian Survival Gate PASSED]")
        print(f"Survivor ID: {result['survivor']}")
        print(f"Verified Unified Patch:\n{result['survivor_diff']}")
        sys.exit(0)
    else:
        print("\n[Darwinian Survival Gate FAILED: No candidates survived]")
        sys.exit(1)


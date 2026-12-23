"""Keep the suite away from the developer's real Triad state and paid or subscription CLIs."""

# Tags: test-fixture
# Links: triad/paths.py, triad/advisor_manager.py, triad/circuit.py
# Queries: "why do tests not write to ~/.triad", "what stops a test from calling a real advisor CLI"

import atexit
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

# Set before any triad import: some modules resolve their state paths at import time.
_STATE = tempfile.mkdtemp(prefix="triad-tests-")
atexit.register(shutil.rmtree, _STATE, ignore_errors=True)
os.environ["TRIAD_STATE_DIR"] = _STATE
os.environ.pop("TRIAD_CIRCUIT_PATH", None)

_ADVISOR_CLIS = frozenset({"claude", "codex", "agy", "hermes", "kimi", "opencode", "muse"})
_TEMP_ROOT = Path(tempfile.gettempdir()).resolve()
_real_popen_init = subprocess.Popen.__init__


def _is_real_advisor_cli(args) -> bool:
    first = args if isinstance(args, (str, os.PathLike)) else next(iter(args), "")
    program = Path(os.fspath(first))
    if program.stem.lower() not in _ADVISOR_CLIS:
        return False
    # Tests may create their own fake CLI in a temporary directory.
    return not (program.is_absolute() and program.resolve().is_relative_to(_TEMP_ROOT))


def _guarded_popen_init(self, args, *rest, **kwargs):
    if _is_real_advisor_cli(args):
        self._child_created = False  # Popen.__del__ reads this.
        raise FileNotFoundError(f"test tried to start a real advisor CLI: {args!r}")
    _real_popen_init(self, args, *rest, **kwargs)


@pytest.fixture(autouse=True)
def _isolate_developer_machine(monkeypatch):
    from triad import advisor_manager

    if os.environ.get("TRIAD_LIVE_TESTS") != "1":
        monkeypatch.setattr(subprocess.Popen, "__init__", _guarded_popen_init)
    monkeypatch.setattr(advisor_manager, "_LEGACY_CALL_LOGS", ())

"""Tests for lazy connector loading, mtime-cached config, zero-PAYG doctor, and version consistency."""

# Tags: advisor, routing, cost, verification
# Links: triad/paths.py, triad/advisor_manager.py, triad/triad_engine.py, triad/cli/doctor.py
# Queries: "are connectors lazy loaded", "does load_config cache by mtime", "does doctor warn on OPENAI_API_KEY"

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class TestLazyConnectorPaths(unittest.TestCase):
    def test_importing_paths_does_not_probe_binaries(self):
        code = (
            "import shutil, json\n"
            "calls = []\n"
            "orig_which = shutil.which\n"
            "shutil.which = lambda *a, **k: (calls.append(a[0]), orig_which(*a, **k))[1]\n"
            "import triad.paths as p\n"
            "before = (len(calls), len(p._PATH_CACHE))\n"
            "_ = p.CLAUDE_PATH\n"
            "after = (len(calls), sorted(p._PATH_CACHE.keys()))\n"
            "print(json.dumps({'before': before, 'after': after}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, check=True,
        )
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["before"], [0, 0])
        self.assertEqual(data["after"][1], ["CLAUDE_PATH"])

    def test_importing_triad_engine_does_not_load_subcommands(self):
        code = (
            "import sys, json\n"
            "import triad.triad_engine as te\n"
            "heavy = ['triad.cli.gate', 'triad.cli.doctor', 'triad.cli.hook', 'triad.cli.mesh', 'triad.cli.profiles', 'triad.cli.dispatch', 'triad.cli.efficiency', 'triad.cli.ledger', 'triad.profiles', 'triad.router', 'triad.capability_probe', 'triad.patching', 'triad.dispatcher', 'triad.strikes', 'triad.blind_review', 'triad.efficiency', 'triad.pwa']\n"
            "loaded_before = [m for m in heavy if m in sys.modules]\n"
            "_ = te._decode_codex_auth\n"
            "loaded_after = [m for m in heavy if m in sys.modules]\n"
            "print(json.dumps({'before': loaded_before, 'after': loaded_after}))\n"
        )
        res = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, check=True,
        )
        data = json.loads(res.stdout.strip())
        self.assertEqual(data["before"], [])
        self.assertIn("triad.cli.doctor", data["after"])
        self.assertNotIn("triad.cli.gate", data["after"])


class TestLazyConfigAndReadiness(unittest.TestCase):
    def test_load_config_caches_by_mtime_and_returns_isolated_copies(self):
        from triad.advisor_manager import load_config, save_config, clear_config_cache
        clear_config_cache()
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "advisors.json"
            cfg_path.write_text(json.dumps({"advisors": [{"name": "a1", "enabled": True}]}), encoding="utf-8")
            with patch.dict(os.environ, {"TRIAD_NO_OVERLAY": "1"}):
                first = load_config(cfg_path)
                first["advisors"][0]["name"] = "mutated"
                second = load_config(cfg_path)
                self.assertEqual(second["advisors"][0]["name"], "a1")

                save_config({"advisors": [{"name": "a2", "enabled": True}]}, cfg_path)
                third = load_config(cfg_path)
                self.assertEqual(third["advisors"][0]["name"], "a2")

    def test_disabled_advisor_short_circuits_without_probing(self):
        from triad.advisor_manager import advisor_is_ready
        with patch("triad.advisor_manager.is_port_open", side_effect=AssertionError("should not probe port")), \
             patch("triad.advisor_manager.resolve_binary", side_effect=AssertionError("should not resolve binary")):
            ready, reason = advisor_is_ready({"name": "oz", "enabled": False, "readiness_port": "8080"})
        self.assertFalse(ready)
        self.assertEqual(reason, "disabled")


class TestZeroPaygDoctorAndVersion(unittest.TestCase):
    def test_doctor_warns_on_api_key_and_never_marks_missing_codex_usable(self):
        from triad.cli.doctor import _advisor_is_usable, _collect_codex_warnings, _render_codex_section
        import io
        from contextlib import redirect_stdout

        codex_info = {
            "binary": "codex",
            "present": True,
            "enabled": True,
            "auth_file": "~/.codex/auth.json",
            "status": "missing",
            "plan": None,
            "active_until": None,
            "has_api_key": True,
        }
        with patch("triad.cli.doctor.is_circuit_open", return_value=False), \
             patch("triad.cli.doctor.advisor_is_ready", return_value=(True, "")):
            self.assertFalse(_advisor_is_usable({"name": "codex"}, set(), {"probe": "online"}, codex_info, {"nous_authed": False}))

        warnings = _collect_codex_warnings(codex_info)
        joined = "\n".join(warnings)
        self.assertIn("OPENAI_API_KEY", joined)
        self.assertIn("codex login", joined)
        self.assertNotIn("set OPENAI_API_KEY", joined)

        buf = io.StringIO()
        with redirect_stdout(buf):
            _render_codex_section(codex_info)
        self.assertNotIn("$0 extra", buf.getvalue())

    def test_version_matches_pyproject(self):
        import triad
        self.assertEqual(triad.__version__, "3.3.0")


if __name__ == "__main__":
    unittest.main()

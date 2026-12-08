"""Unit tests for Phase 2: canonical lanes, specialist preservation, capability probe cache, disabled CLIs, and triad dispatch --dry-run."""

# Tags: routing, advisor, cache, verification, test-fixture
# Links: triad/router.py, triad/capability_probe.py, triad/cli/dispatch.py, triad/advisors.json
# Queries: "do the §5.4 prompts land in canonical lanes", "does probe failure fall back to CLI default", "are disabled CLIs never selected"

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from triad.advisor_manager import clear_config_cache, load_config, rank_advisors_for_task
from triad.capability_probe import (
    probe_advisor_capabilities,
    probe_cache_dir,
    read_cached_probe,
    resolve_lane_model_and_effort,
)
from triad.cli.dispatch import cmd_dispatch
from triad.paths import clear_path_cache, get_connector_path
from triad.router import classify_lane, normalize_lane, select_route


class TestCanonicalLanesAndAliases(unittest.TestCase):
    def test_proposal_section_5_4_prompts_land_in_expected_canonical_lanes(self):
        cases = [
            ("rename variable foo to bar in utils.ts", "mechanical", False),
            ("fix race condition deadlock in sqlite claims lock", "reasoning", True),
            ("refactor across all 6 packages in monorepo", "long_context", False),
            ("update Supabase RLS policy and Stripe webhook HMAC", "deep_risky", True),
            ("generate docstring for parse_config", "micro", False),
            ("add pagination endpoint with repro test", "coding", False),
        ]
        for prompt, expected_lane, expected_stakes in cases:
            with self.subTest(prompt=prompt):
                res = classify_lane(prompt)
                self.assertEqual(res["lane"], expected_lane)
                self.assertEqual(res["high_stakes"], expected_stakes)

    def test_lane_aliases_normalize_across_router_and_advisor_manager(self):
        self.assertEqual(normalize_lane("standard"), "coding")
        self.assertEqual(normalize_lane("hard_reasoning"), "reasoning")
        self.assertEqual(normalize_lane("large_context"), "long_context")
        self.assertEqual(normalize_lane("deep/risky"), "deep_risky")

        sample = [
            {"name": "a", "priority": 1, "strengths": {"coding": 0.4, "long_context": 0.3}},
            {"name": "b", "priority": 2, "strengths": {"coding": 0.9, "long_context": 0.95}},
        ]
        self.assertEqual([x["name"] for x in rank_advisors_for_task(sample, "standard")], ["b", "a"])
        self.assertEqual([x["name"] for x in rank_advisors_for_task(sample, "large_context")], ["b", "a"])


class TestSpecialistPreservationAndRouting(unittest.TestCase):
    def _sample_cfg(self, td: Path) -> Path:
        cfg_path = td / "advisors.json"
        cfg_path.write_text(
            json.dumps({
                "schema_version": 3,
                "advisors": [
                    {
                        "name": "claude",
                        "vendor": "anthropic",
                        "billing": "subscription",
                        "roles": ["advisor", "reviewer"],
                        "priority": 1,
                        "enabled": True,
                        "binary_path": sys.executable,
                        "strengths": {"micro": 0.2, "mechanical": 0.3, "coding": 0.95, "long_context": 0.6, "deep_risky": 0.98},
                    },
                    {
                        "name": "codex",
                        "vendor": "openai",
                        "billing": "subscription",
                        "roles": ["advisor", "reviewer"],
                        "priority": 2,
                        "enabled": True,
                        "binary_path": sys.executable,
                        "strengths": {"micro": 0.2, "mechanical": 0.85, "coding": 0.9, "long_context": 0.55, "deep_risky": 0.9},
                        "lanes": {"coding": {"model": None, "effort": "medium"}},
                    },
                    {
                        "name": "antigravity",
                        "vendor": "google",
                        "billing": "subscription",
                        "roles": ["advisor", "reviewer"],
                        "priority": 3,
                        "enabled": True,
                        "binary_path": sys.executable,
                        "input_mode": "arg",
                        "strengths": {"micro": 0.3, "mechanical": 0.8, "coding": 0.75, "long_context": 1.0, "deep_risky": 0.75},
                    },
                    {
                        "name": "llama",
                        "vendor": "local",
                        "billing": "local",
                        "roles": ["advisor"],
                        "priority": 5,
                        "enabled": True,
                        "transport": "openai_http",
                        "model": "qwen3:1.7b",
                        "strengths": {"micro": 0.95, "mechanical": 0.5, "coding": 0.15, "long_context": 0, "deep_risky": 0},
                    },
                    {
                        "name": "kimi",
                        "vendor": "moonshot",
                        "billing": "subscription",
                        "roles": ["reviewer"],
                        "priority": 8,
                        "enabled": False,
                        "binary_path": "kimi",
                        "strengths": {"coding": 0.99, "long_context": 0.99},
                    },
                ],
            }),
            encoding="utf-8",
        )
        return cfg_path

    def test_claude_quota_preserved_on_routine_lanes_and_used_on_deep_risky(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = self._sample_cfg(root)
            with patch.dict(os.environ, {"TRIAD_NO_OVERLAY": "1", "TRIAD_STATE_DIR": str(root / "state")}), \
                 patch("triad.router.advisor_is_ready", return_value=(True, "")), \
                 patch("triad.router.is_circuit_open", return_value=False):
                clear_config_cache()

                for prompt in (
                    "generate docstring for parse_config",
                    "rename variable foo to bar in utils.ts",
                    "add pagination endpoint with repro test",
                ):
                    plan = select_route(prompt, config_path=cfg_path, probe_mode="skip")
                    self.assertIsNotNone(plan["selected"])
                    self.assertNotEqual(plan["selected"]["name"], "claude", prompt)
                    self.assertIn("claude", plan["fallback_chain"], prompt)
                    self.assertTrue(plan["policy_notes"], prompt)

                deep_plan = select_route("update Supabase RLS policy and Stripe webhook HMAC", config_path=cfg_path, probe_mode="skip")
                self.assertEqual(deep_plan["lane"], "deep_risky")
                self.assertTrue(deep_plan["requires_dual_review"])
                self.assertEqual(deep_plan["selected"]["name"], "claude")

    def test_windows_argv_limit_skips_arg_transport_for_large_context(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = self._sample_cfg(root)
            with patch.dict(os.environ, {"TRIAD_NO_OVERLAY": "1", "TRIAD_STATE_DIR": str(root / "state")}), \
                 patch("triad.router._is_windows", return_value=True), \
                 patch("triad.router.advisor_is_ready", return_value=(True, "")), \
                 patch("triad.router.is_circuit_open", return_value=False):
                clear_config_cache()
                plan = select_route("refactor across all 6 packages in monorepo", estimated_tokens=50000, config_path=cfg_path, probe_mode="skip")
            self.assertEqual(plan["lane"], "long_context")
            self.assertEqual(plan["selected"]["name"], "codex")
            skipped_map = {s["advisor"]: s["reason"] for s in plan["skipped"]}
            self.assertIn("antigravity", skipped_map)
            self.assertIn("30000", skipped_map["antigravity"])

    def test_strike_escalation_and_two_strike_stop(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = self._sample_cfg(root)
            with patch.dict(os.environ, {"TRIAD_NO_OVERLAY": "1", "TRIAD_STATE_DIR": str(root / "state")}), \
                 patch("triad.router.advisor_is_ready", return_value=(True, "")), \
                 patch("triad.router.is_circuit_open", return_value=False):
                clear_config_cache()
                s1 = select_route("add pagination endpoint", strike=1, config_path=cfg_path, probe_mode="skip")
                self.assertEqual(s1["lane"], "reasoning")
                self.assertFalse(s1["stopped_by_strikes"])
                self.assertIsNotNone(s1["selected"])

                s2 = select_route("add pagination endpoint", strike=2, config_path=cfg_path, probe_mode="skip")
                self.assertTrue(s2["stopped_by_strikes"])
                self.assertIsNone(s2["selected"])


class TestCapabilityProbeAndDisabledCLIs(unittest.TestCase):
    def test_live_probe_caches_with_ttl_and_falls_back_on_failure(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache_dir = root / "probes"
            adv = {
                "name": "fakecli",
                "enabled": True,
                "billing": "subscription",
                "binary_path": sys.executable,
                "capability_probe": {
                    "args": ["-c", "print('usage: fakecli [--effort LEVEL] [--model NAME]')"],
                    "ttl_hours": 24,
                    "effort_flag": "--effort",
                    "model_flag": "--model",
                },
                "lanes": {"coding": {"model": None, "effort": "medium"}},
            }
            with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-secret", "TRIAD_STATE_DIR": str(root)}):
                first = probe_advisor_capabilities(adv, base_dir=cache_dir)
                self.assertTrue(first["ok"])
                self.assertFalse(first["from_cache"])
                self.assertIn("--effort", first["supported_flags"])
                self.assertTrue((probe_cache_dir(cache_dir) / "fakecli.json").is_file())

                with patch("triad.capability_probe.subprocess.run", side_effect=AssertionError("should hit cache")):
                    second = probe_advisor_capabilities(adv, base_dir=cache_dir)
                self.assertTrue(second["ok"])
                self.assertTrue(second["from_cache"])

                resolved_ok = resolve_lane_model_and_effort(adv, "coding", second)
                self.assertEqual(resolved_ok["effort"], "medium")
                self.assertFalse(resolved_ok["used_default"])

                # Expire TTL -> cache miss
                cache_file = cache_dir / "fakecli.json"
                data = json.loads(cache_file.read_text(encoding="utf-8"))
                data["probed_at"] = time.time() - (25 * 3600)
                cache_file.write_text(json.dumps(data), encoding="utf-8")
                self.assertIsNone(read_cached_probe(adv, base_dir=cache_dir))

            # Probe failure -> falls back to CLI default and logs it
            bad_adv = {
                "name": "badcli",
                "enabled": True,
                "billing": "subscription",
                "binary_path": sys.executable,
                "capability_probe": {"args": ["-c", "import sys; sys.exit(2)"]},
                "lanes": {"coding": {"model": None, "effort": "high"}},
            }
            fail_probe = probe_advisor_capabilities(bad_adv, force_refresh=True, base_dir=cache_dir)
            self.assertFalse(fail_probe["ok"])
            self.assertEqual(fail_probe["status"], "probe_failed")
            log_buf = io.StringIO()
            resolved_fb = resolve_lane_model_and_effort(bad_adv, "coding", fail_probe, log_stream=log_buf)
            self.assertIsNone(resolved_fb["model"])
            self.assertEqual(resolved_fb["effort"], "default")
            self.assertTrue(resolved_fb["used_default"])
            self.assertIn("using CLI default", log_buf.getvalue())

    def test_disabled_clis_registered_and_never_probed_or_selected(self):
        with patch.dict(os.environ, {"TRIAD_NO_OVERLAY": "1"}):
            clear_config_cache()
            cfg = load_config()
        by_name = {a["name"]: a for a in cfg["advisors"]}
        self.assertNotIn("copilot", by_name)
        for cli_name in ("kimi", "opencode", "muse"):
            self.assertIn(cli_name, by_name)
            self.assertFalse(by_name[cli_name]["enabled"])
            self.assertEqual(by_name[cli_name]["roles"], ["reviewer"])
            self.assertTrue(by_name[cli_name]["lazy_load"])

        with patch("triad.capability_probe.resolve_binary", side_effect=AssertionError("disabled CLI must not resolve binary")), \
             patch("triad.capability_probe.subprocess.run", side_effect=AssertionError("disabled CLI must not spawn")):
            res = probe_advisor_capabilities(by_name["kimi"])
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "disabled")

        with patch.dict(os.environ, {
            "TRIAD_KIMI_PATH": "/custom/kimi",
            "TRIAD_OPENCODE_PATH": "/custom/opencode",
            "TRIAD_MUSE_PATH": "/custom/muse",
        }):
            clear_path_cache()
            self.assertTrue(str(get_connector_path("KIMI_PATH")).endswith("kimi"))
            self.assertTrue(str(get_connector_path("OPENCODE_PATH")).endswith("opencode"))
            self.assertTrue(str(get_connector_path("MUSE_PATH")).endswith("muse"))
            clear_path_cache()


class TestDispatchCli(unittest.TestCase):
    def test_dispatch_dry_run_json_and_execute_guard(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            env = os.environ.copy()
            env["TRIAD_STATE_DIR"] = str(root / "state")
            env["TRIAD_NO_OVERLAY"] = "1"
            res = subprocess.run(
                [sys.executable, "-m", "triad", "dispatch", "--dry-run", "--json", "rename variable foo to bar in utils.ts"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            payload = json.loads(res.stdout)
            self.assertEqual(payload["lane"], "mechanical")
            self.assertTrue(payload["dry_run"])

            buf = io.StringIO()
            with patch("triad.cli.dispatch.select_route", return_value=payload), \
                 redirect_stdout(buf):
                cmd_dispatch(SimpleNamespace(
                    prompt=["rename", "variable"],
                    dry_run=True,
                    execute=True,
                    json=True,
                    lane=None,
                    role="advisor",
                    strike=0,
                    context="",
                    context_file="",
                    files=None,
                    tokens=None,
                    probe=False,
                    config=None,
                ))
            dry_out = json.loads(buf.getvalue())
            self.assertEqual(dry_out["lane"], "mechanical")

            exec_buf = io.StringIO()
            exec_result = {"ok": False, "status": "stopped_by_strikes", "strikes": 2, "applied": False, "summary": "Stopped"}
            with patch("triad.dispatcher.run_builder_dispatch", return_value=exec_result), \
                 redirect_stdout(exec_buf), \
                 self.assertRaises(SystemExit) as ctx:
                cmd_dispatch(SimpleNamespace(
                    prompt=["rename", "variable"],
                    dry_run=False,
                    execute=True,
                    json=True,
                    lane=None,
                    role="builder",
                    strike=0,
                    context="",
                    context_file="",
                    files=None,
                    tokens=None,
                    probe=False,
                    config=None,
                    apply_verified=False,
                    containment="auto",
                    ref="HEAD",
                    max_gate_retries=1,
                    log_path=None,
                ))
            self.assertEqual(ctx.exception.code, 1)
            self.assertEqual(json.loads(exec_buf.getvalue())["status"], "stopped_by_strikes")


if __name__ == "__main__":
    unittest.main()

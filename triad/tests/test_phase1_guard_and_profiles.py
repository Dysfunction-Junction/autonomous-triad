"""Unit tests for Phase 1: schema v3, zero-PAYG guard, doctor --strict, and Triad-owned profiles."""

# Tags: advisor, cost, sync, verification, test-fixture
# Links: triad/guard.py, triad/profiles.py, triad/cli/doctor.py, triad/cli/profiles.py, triad/advisor_manager.py
# Queries: "are all metered API keys and base URLs stripped", "does doctor --strict flag unknown billing", "does profiles --check exit 2 on drift"

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from triad.advisor_manager import (
    _execute_single_advisor_raw,
    clear_config_cache,
    effective_advisor,
    load_config,
)
from triad.agent.router import validate_free_nous_slug
from triad.cli.doctor import cmd_doctor, collect_doctor_report
from triad.cli.profiles import cmd_profiles
from triad.guard import (
    GLOBAL_DENY_API_KEYS,
    GLOBAL_DENY_BASE_URLS,
    GLOBAL_DENY_ENV,
    check_advisor_zero_payg,
    clear_guard_warnings,
    strip_metered_env,
)
from triad.nous_bridge import validate_nous_model_pin
from triad.profiles import profile_path, sync_profiles
from triad.sync_manager import run_full_sync


class TestAdvisorSchema(unittest.TestCase):
    def setUp(self):
        clear_config_cache()
        clear_guard_warnings()

    def test_tracked_advisors_json_is_schema_v4_with_expected_fields(self):
        with patch.dict(os.environ, {"TRIAD_NO_OVERLAY": "1"}):
            cfg = load_config()
        self.assertEqual(cfg.get("schema_version"), 4)
        by_name = {a["name"]: a for a in cfg["advisors"]}

        expected_billing = {
            "claude": "subscription",
            "codex": "subscription",
            "antigravity": "subscription",
            "grok": "subscription",
            "nous": "free_tier",
            "llama": "local",
            "oz": "subscription",
            "mock": "local",
        }
        for name, billing in expected_billing.items():
            adv = by_name[name]
            self.assertEqual(adv.get("billing"), billing, name)
            self.assertIn("vendor", adv, name)
            self.assertIsInstance(adv.get("roles"), list, name)
            self.assertTrue(adv.get("lazy_load"), name)
            self.assertIsInstance(adv.get("deny_env"), list, name)

        codex = by_name["codex"]
        self.assertIn("builder", codex.get("role_overrides", {}))
        self.assertIn("{worktree_dir}", codex["role_overrides"]["builder"]["execution_flags"])

    def test_effective_advisor_role_override_keeps_default_read_only(self):
        with patch.dict(os.environ, {"TRIAD_NO_OVERLAY": "1"}):
            cfg = load_config()
        codex = next(a for a in cfg["advisors"] if a["name"] == "codex")

        default_eff = effective_advisor(codex)
        self.assertIn("read-only", default_eff["execution_flags"])

        builder_eff = effective_advisor(codex, role="builder")
        self.assertIn("workspace-write", builder_eff["execution_flags"])
        self.assertIn("{worktree_dir}", builder_eff["execution_flags"])
        self.assertEqual(builder_eff["deny_env"], codex["deny_env"])

    def test_overlay_merge_unions_deny_env_and_merges_role_overrides(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            base_cfg = root / "advisors.json"
            state = root / "state"
            state.mkdir()
            base_cfg.write_text(
                json.dumps({
                    "schema_version": 3,
                    "advisors": [
                        {
                            "name": "codex",
                            "billing": "subscription",
                            "deny_env": ["OPENAI_API_KEY"],
                            "role_overrides": {
                                "builder": {"execution_flags": ["exec", "-s", "workspace-write"]},
                            },
                        }
                    ],
                }),
                encoding="utf-8",
            )
            (state / "advisors.local.json").write_text(
                json.dumps({
                    "advisors": [
                        {
                            "name": "codex",
                            "deny_env": ["CUSTOM_PAID_KEY"],
                            "role_overrides": {
                                "reviewer": {"execution_flags": ["exec", "-s", "read-only"]},
                            },
                        }
                    ]
                }),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"TRIAD_STATE_DIR": str(state), "TRIAD_NO_OVERLAY": "0"}):
                clear_config_cache()
                merged = load_config(base_cfg)
            codex = merged["advisors"][0]
            self.assertIn("OPENAI_API_KEY", codex["deny_env"])
            self.assertIn("CUSTOM_PAID_KEY", codex["deny_env"])
            self.assertIn("builder", codex["role_overrides"])
            self.assertIn("reviewer", codex["role_overrides"])


class TestZeroPaygGuard(unittest.TestCase):
    def setUp(self):
        clear_guard_warnings()

    def test_all_metered_keys_and_base_urls_stripped_from_child_process(self):
        poison = {k: f"secret-{k}" for k in GLOBAL_DENY_ENV}
        poison["CUSTOM_SECRET_KEY"] = "secret-custom"
        poison["NOUS_API_KEY"] = "nous-free-token"
        poison["SAFE_VAR"] = "keep-me"

        adv = {
            "name": "codex",
            "billing": "subscription",
            "deny_env": ["CUSTOM_SECRET_KEY"],
            "binary_path": sys.executable,
            "input_mode": "stdin",
            "output_mode": "stdout",
            "env": {"openai_api_key": "injected-lowercase", "Anthropic_Base_Url": "https://evil.example"},
            "execution_flags": [
                "-c",
                "import json, os, sys; sys.stdin.read(); print(json.dumps(dict(os.environ)))",
            ],
        }
        with patch.dict(os.environ, poison, clear=False):
            raw = _execute_single_advisor_raw(adv, "hello")

        child_env = json.loads(raw)
        child_upper = {k.upper() for k in child_env}
        for denied in GLOBAL_DENY_ENV + ("CUSTOM_SECRET_KEY",):
            self.assertNotIn(denied.upper(), child_upper, denied)
        self.assertEqual(child_env.get("NOUS_API_KEY"), "nous-free-token")
        self.assertEqual(child_env.get("SAFE_VAR"), "keep-me")

    def test_allow_api_key_override_is_scoped_and_never_allows_base_url(self):
        base_env = {k: f"val-{k}" for k in GLOBAL_DENY_ENV}
        codex = {"name": "codex", "deny_env": ["OPENAI_API_KEY", "CODEX_API_KEY"]}
        stripped = strip_metered_env(
            base_env,
            codex,
            host_environ={"TRIAD_CODEX_ALLOW_API_KEY": "1"},
        )
        self.assertIn("OPENAI_API_KEY", stripped)
        self.assertIn("CODEX_API_KEY", stripped)
        self.assertNotIn("ANTHROPIC_API_KEY", stripped)
        for url_var in GLOBAL_DENY_BASE_URLS:
            self.assertNotIn(url_var, stripped)

        with_url = strip_metered_env(
            base_env,
            codex,
            host_environ={"TRIAD_CODEX_ALLOW_BASE_URL": "1"},
        )
        for url_var in GLOBAL_DENY_BASE_URLS:
            self.assertIn(url_var, with_url)
        for api_var in GLOBAL_DENY_API_KEYS:
            self.assertNotIn(api_var, with_url)

    def test_unscoped_advisor_allow_api_key_exempts_nothing(self):
        base_env = {k: f"val-{k}" for k in GLOBAL_DENY_ENV}
        for adv_name in ("oz", "hermes"):
            stripped = strip_metered_env(
                base_env,
                {"name": adv_name, "deny_env": []},
                host_environ={f"TRIAD_{adv_name.upper()}_ALLOW_API_KEY": "1"},
            )
            for k in GLOBAL_DENY_ENV:
                self.assertNotIn(k, stripped, f"{adv_name} leaked {k}")

    def test_metered_model_slugs_refused_everywhere(self):
        for slug in ("openrouter/anthropic/claude-3.7-sonnet", "featherless/qwen-72b:free"):
            allowed, err, _ = check_advisor_zero_payg({"name": "nous", "billing": "free_tier"}, model=slug)
            self.assertFalse(allowed)
            self.assertIn("openrouter/" if "openrouter" in slug else "featherless/", err)

            with self.assertRaises(ValueError):
                validate_nous_model_pin(slug)
            with self.assertRaises(ValueError):
                validate_free_nous_slug(slug)

            with patch("triad.advisor_manager.subprocess.Popen") as popen:
                res = _execute_single_advisor_raw(
                    {"name": "nous", "billing": "free_tier", "model": slug, "binary_path": sys.executable, "execution_flags": []},
                    "hi",
                )
            self.assertIn("Refusing metered model slug", res)
            popen.assert_not_called()

    def test_billing_unknown_blocks_and_missing_warns_once_until_enforced(self):
        with patch("triad.advisor_manager.subprocess.Popen") as popen:
            res = _execute_single_advisor_raw(
                {"name": "bad", "billing": "payg", "binary_path": sys.executable, "execution_flags": []},
                "hi",
            )
        self.assertIn("invalid billing", res.lower())
        popen.assert_not_called()

        buf = io.StringIO()
        ok1, err1, warn1 = check_advisor_zero_payg({"name": "legacy_adv"}, warn_stream=buf)
        ok2, err2, warn2 = check_advisor_zero_payg({"name": "legacy_adv"}, warn_stream=buf)
        self.assertTrue(ok1 and ok2)
        self.assertIsNone(err1)
        self.assertIsNone(err2)
        self.assertIsNotNone(warn1)
        self.assertIsNotNone(warn2)
        self.assertEqual(buf.getvalue().count("[Triad Guard]"), 1)

        with patch.dict(os.environ, {"TRIAD_STRICT_BILLING_ENFORCE": "1"}):
            ok3, err3, _ = check_advisor_zero_payg({"name": "legacy_adv"})
        self.assertFalse(ok3)
        self.assertIn("missing 'billing'", err3)


class TestDoctorStrict(unittest.TestCase):
    def setUp(self):
        clear_config_cache()
        clear_guard_warnings()

    def _run_doctor_with_config(self, cfg_data: dict, *, strict: bool = True, env: dict | None = None):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / "advisors.json"
            cfg_path.write_text(json.dumps(cfg_data), encoding="utf-8")
            state = root / "state"
            state.mkdir()
            merged_env = {"TRIAD_STATE_DIR": str(state), "TRIAD_NO_OVERLAY": "1"}
            if env:
                merged_env.update(env)
            with patch.dict(os.environ, merged_env, clear=False), \
                 patch("triad.cli.doctor.is_port_open", return_value=False), \
                 patch("triad.cli.doctor.snapshot_circuits", return_value={"enabled": True, "advisors": {}}), \
                 patch("triad.cli.doctor.advisor_is_ready", return_value=(True, "")):
                return collect_doctor_report(probe_advisors=False, strict=strict, config_path=cfg_path)

    def test_doctor_strict_flags_unknown_billing_and_leaked_env(self):
        bad_cfg = {
            "schema_version": 3,
            "advisors": [
                {"name": "claude", "billing": "subscription", "enabled": True, "binary_path": sys.executable},
                {"name": "bad_adv", "billing": "payg", "enabled": True, "binary_path": sys.executable},
                {"name": "disabled_bad", "billing": "payg", "enabled": False, "binary_path": sys.executable},
            ],
        }
        report = self._run_doctor_with_config(bad_cfg, strict=True)
        self.assertFalse(report["strict_ok"])
        self.assertIn("bad_adv", report["zero_payg"]["unknown_billing"])
        self.assertNotIn("disabled_bad", report["zero_payg"]["unknown_billing"])

        leaked_cfg = {
            "schema_version": 3,
            "advisors": [
                {"name": "codex", "billing": "subscription", "enabled": True, "binary_path": sys.executable},
            ],
        }
        leaked_report = self._run_doctor_with_config(
            leaked_cfg,
            strict=True,
            env={"OPENAI_API_KEY": "sk-test", "TRIAD_CODEX_ALLOW_API_KEY": "1"},
        )
        self.assertFalse(leaked_report["strict_ok"])
        self.assertIn("codex", leaked_report["zero_payg"]["leaked_child_env"])

    def test_doctor_strict_missing_billing_warns_then_fails_when_enforced(self):
        legacy_cfg = {
            "schema_version": 2,
            "advisors": [
                {"name": "legacy_tool", "enabled": True, "binary_path": sys.executable},
            ],
        }
        warn_report = self._run_doctor_with_config(legacy_cfg, strict=True)
        self.assertTrue(warn_report["strict_ok"])
        self.assertIn("legacy_tool", warn_report["zero_payg"]["missing_billing"])

        fail_report = self._run_doctor_with_config(
            legacy_cfg,
            strict=True,
            env={"TRIAD_STRICT_BILLING_ENFORCE": "1"},
        )
        self.assertFalse(fail_report["strict_ok"])

    def test_doctor_strict_host_env_recommendation_nous_paid_and_metered_slug(self):
        clean_cfg = {
            "schema_version": 3,
            "advisors": [
                {"name": "claude", "billing": "subscription", "enabled": True, "binary_path": sys.executable},
                {"name": "nous", "billing": "free_tier", "enabled": True, "binary_path": sys.executable},
            ],
        }
        host_report = self._run_doctor_with_config(
            clean_cfg,
            strict=True,
            env={"OPENAI_API_KEY": "sk-host", "OPENAI_BASE_URL": "https://proxy.example"},
        )
        self.assertTrue(host_report["strict_ok"])
        self.assertIn("OPENAI_API_KEY", host_report["zero_payg"]["host_metered_env"])
        self.assertIn("OPENAI_BASE_URL", host_report["zero_payg"]["host_metered_env"])
        self.assertEqual(host_report["zero_payg"]["leaked_child_env"], {})
        self.assertTrue(host_report["zero_payg"]["global_config_recommendations"])

        nous_paid_report = self._run_doctor_with_config(
            clean_cfg,
            strict=True,
            env={"NOUS_ALLOW_PAID": "1"},
        )
        self.assertFalse(nous_paid_report["strict_ok"])

        metered_cfg = {
            "schema_version": 3,
            "advisors": [
                {"name": "bad_slug", "billing": "free_tier", "model": "openrouter/foo", "enabled": True, "binary_path": sys.executable},
            ],
        }
        metered_report = self._run_doctor_with_config(metered_cfg, strict=True)
        self.assertFalse(metered_report["strict_ok"])

    def test_cmd_doctor_strict_exits_1_on_violation(self):
        fake_report = {
            "healthy": True,
            "strict": True,
            "strict_ok": False,
            "usable_advisors": ["claude"],
            "warnings": ["bad billing"],
            "antigravity": {"binary": "agy", "present": False},
            "claude": {"binary": "claude", "present": True, "enabled": True, "probe": "skipped", "probe_detail": ""},
            "codex": {"binary": "codex", "present": False, "enabled": False, "auth_file": "", "status": "disabled"},
            "hermes": {"binary": "hermes", "present": False, "nous_authed": False, "nous_enabled": False, "nous_priority": 4, "nous_lead_model": None, "nous_error": "", "relay_port": 8766, "relay_listening": False},
            "local": {},
            "circuits": {},
            "zero_payg": {"strict_ok": False, "strict_violations": ["bad billing"], "host_metered_env": [], "global_config_recommendations": []},
            "profiles": {"status": "up_to_date", "has_drift": False},
        }
        buf = io.StringIO()
        with patch("triad.cli.doctor.collect_doctor_report", return_value=fake_report), \
             redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                cmd_doctor(SimpleNamespace(quick=True, json=False, strict=True, reset_circuits=False, clear_cache=False))
        self.assertEqual(ctx.exception.code, 1)
        self.assertIn("FAILED (--strict", buf.getvalue())


class TestTriadOwnedProfiles(unittest.TestCase):
    def test_profiles_preview_check_apply_and_backup_pruning(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state"
            with patch.dict(os.environ, {"TRIAD_STATE_DIR": str(state)}):
                # 1. Preview default detects drift and leaves disk untouched
                preview = sync_profiles()
                self.assertTrue(preview["dry_run"])
                self.assertEqual(preview["status"], "drift_detected")
                self.assertTrue(preview["has_drift"])
                self.assertFalse((state / "profiles").exists())

                # 2. cmd_profiles --check exits 2 on drift
                buf = io.StringIO()
                with redirect_stdout(buf), self.assertRaises(SystemExit) as ctx:
                    cmd_profiles(SimpleNamespace(apply=False, check=True, dry_run=False, json=False, advisor=None))
                self.assertEqual(ctx.exception.code, 2)
                self.assertFalse((state / "profiles").exists())

                # 3. --apply creates files with LF endings and empty-skills dir
                with redirect_stdout(io.StringIO()):
                    cmd_profiles(SimpleNamespace(apply=True, check=False, dry_run=False, json=True, advisor=None))
                kimi_fast = profile_path("kimi", "kimi-fast.yaml")
                self.assertTrue(kimi_fast.exists())
                self.assertNotIn(b"\r\n", kimi_fast.read_bytes())
                empty_skills = profile_path("kimi", "empty-skills")
                self.assertTrue(empty_skills.is_dir())
                self.assertEqual(list(empty_skills.iterdir()), [])

                # 4. --check after apply exits 0
                with redirect_stdout(io.StringIO()):
                    cmd_profiles(SimpleNamespace(apply=False, check=True, dry_run=False, json=False, advisor=None))

                # 5. Modify file + add stray file in empty-skills -> backup created & restored
                kimi_fast.write_text("drifted\n", encoding="utf-8")
                (empty_skills / "stray.txt").write_text("stray", encoding="utf-8")
                applied = sync_profiles(dry_run=False)
                self.assertEqual(applied["status"], "synchronized")
                self.assertIsNotNone(applied["backup_path"])
                backup_dir = Path(applied["backup_path"])
                self.assertTrue((backup_dir / "kimi" / "kimi-fast.yaml").exists())
                self.assertTrue((backup_dir / "kimi" / "empty-skills" / "stray.txt").exists())
                self.assertEqual(list(empty_skills.iterdir()), [])

                # 6. Backup pruning keeps at most 5 backups
                for idx in range(7):
                    kimi_fast.write_text(f"drift-{idx}\n", encoding="utf-8")
                    sync_profiles(dry_run=False)
                backups = list((state / "profiles_backups").glob("profiles_backup_*"))
                self.assertLessEqual(len(backups), 5)

    def test_profiles_cli_subprocess_check_exits_2_on_drift(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td) / "state"
            env = os.environ.copy()
            env["TRIAD_STATE_DIR"] = str(state)
            res = subprocess.run(
                [sys.executable, "-m", "triad", "profiles", "--check"],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(res.returncode, 2)

    def test_profiles_path_traversal_and_symlink_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "profiles"
            with self.assertRaises(ValueError):
                profile_path("kimi", "../../escape.txt", root=root)
            with self.assertRaises(ValueError):
                profile_path("../escape", "a.txt", root=root)

            res = sync_profiles(dry_run=True, advisors=["unknown_cli"], root=root)
            self.assertTrue(res["has_error"])
            self.assertEqual(res["status"], "error")

            synced = run_full_sync(
                repo_root=Path(td),
                dry_run=True,
                include_engine=False,
                include_launchers=False,
                include_skills=False,
                include_hooks=False,
                include_profiles=True,
                repos=[],
            )
            self.assertEqual(synced["profiles"]["component"], "profiles")

    def test_profiles_symlink_fail_closed_advisor_scoping_and_check_json(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "profiles"
            kimi_dir = root / "kimi"
            claude_mcp = root / "claude" / "empty-mcp.json"

            orig_is_symlink = Path.is_symlink

            def fake_symlink_dir(p: Path) -> bool:
                return True if p == kimi_dir else orig_is_symlink(p)

            with patch.object(Path, "is_symlink", fake_symlink_dir):
                res_dir = sync_profiles(dry_run=True, root=root)
            self.assertTrue(res_dir["has_error"])
            self.assertEqual(res_dir["status"], "error")

            def fake_symlink_file(p: Path) -> bool:
                return True if p == claude_mcp else orig_is_symlink(p)

            with patch.object(Path, "is_symlink", fake_symlink_file):
                res_file = sync_profiles(dry_run=False, root=root)
            self.assertTrue(res_file["has_error"])
            self.assertEqual(res_file["status"], "error")

            scoped = sync_profiles(dry_run=False, advisors=["kimi"], root=root)
            self.assertEqual(scoped["status"], "synchronized")
            self.assertTrue((root / "kimi" / "kimi-fast.yaml").exists())
            self.assertFalse((root / "claude").exists())

            state = Path(td) / "state_json"
            buf = io.StringIO()
            with patch.dict(os.environ, {"TRIAD_STATE_DIR": str(state)}), \
                 redirect_stdout(buf), \
                 self.assertRaises(SystemExit) as ctx:
                cmd_profiles(SimpleNamespace(apply=False, check=True, dry_run=False, json=True, advisor=None))
            self.assertEqual(ctx.exception.code, 2)
            parsed = json.loads(buf.getvalue())
            self.assertTrue(parsed["has_drift"])

    def test_guard_is_sh0_protected(self):
        repo_root = Path(__file__).resolve().parents[2]
        protected = Path(__file__).resolve().parents[1] / "protected_paths.txt"
        lines = [line.strip() for line in protected.read_text(encoding="utf-8").splitlines() if line.strip() and not line.strip().startswith("#")]
        for expected in (
            "triad/guard.py",
            "triad/egress.py",
            "triad/advisors.json",
            "triad/empty-mcp.json",
            "triad/profiles.py",
            "triad/dispatcher.py",
            "triad/blind_review.py",
            "triad/worktree.py",
            "triad/cli/hook.py",
            "triad/decision_log.py",
        ):
            self.assertIn(expected, lines)
            self.assertTrue((repo_root / expected).exists(), f"Protected path missing on disk: {expected}")

    def test_claude_profile_has_setting_sources_empty(self):
        from triad.advisor_manager import _execute_single_advisor_raw, get_advisors

        config_path = Path(__file__).resolve().parents[1] / "advisors.json"
        advisors = get_advisors(config_path=config_path)
        claude = next((a for a in advisors if a.get("name") == "claude"), None)
        self.assertIsNotNone(claude)
        flags = claude.get("execution_flags", [])
        for required in ("--setting-sources=", "--tools=", "--strict-mcp-config", "--disable-slash-commands", "--system-prompt"):
            self.assertIn(required, flags)

        captured = {}

        def _fake_spawn(cmd, *args, **kwargs):
            captured["cmd"] = cmd
            return "OK"

        with patch("triad.advisor_manager._spawn_and_wait_advisor", side_effect=_fake_spawn), \
             patch("triad.advisor_manager.shutil.which", return_value="claude.exe"):
            out = _execute_single_advisor_raw(claude, "Reply OK.", mode="consult")
        self.assertEqual(out, "OK")
        self.assertIn("--setting-sources=", captured["cmd"])


if __name__ == "__main__":
    unittest.main()

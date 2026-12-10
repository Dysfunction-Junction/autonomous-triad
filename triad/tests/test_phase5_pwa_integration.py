"""Phase 5 tests: Installable Triad PWA Control Plane & server API integration."""

# Tags: server, routing, ledger, verification
# Links: triad/server.py, triad/pwa/__init__.py, triad/pwa/index.html, triad/pwa/manifest.json
# Queries: "does the Triad server serve the installable PWA shell with strict CSP"

import json
import os
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from triad.advisor_manager import clear_config_cache, record_advisor_call
from triad.decision_log import add_block
from triad.pwa import PWA_ASSETS, read_pwa_asset
from triad.server import TriadRequestHandler
from triad.strikes import record_task_strike


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestPwaAssetsAndServerIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = _find_free_port()
        cls.server = ThreadingHTTPServer(("127.0.0.1", cls.port), TriadRequestHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2.0)

    def _raw_get(self, path: str, headers: dict = None):
        req = urllib.request.Request(f"{self.base_url}{path}", headers=headers or {}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def _json_post(self, path: str, payload: dict, headers: dict = None):
        merged = {"Content-Type": "application/json", **(headers or {})}
        body = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(f"{self.base_url}{path}", data=body, headers=merged, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                return resp.status, resp.headers, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            return exc.code, exc.headers, json.loads(raw) if raw else {}

    def test_pwa_asset_allowlist_and_csp_headers(self):
        self.assertIsNone(read_pwa_asset("/../advisors.json"))
        self.assertIsNone(read_pwa_asset("/app/nonexistent.js"))

        for route in PWA_ASSETS:
            with self.subTest(route=route):
                status, headers, raw = self._raw_get(route)
                self.assertEqual(status, 200)
                self.assertTrue(len(raw) > 0)
                self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
                self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
                csp = headers.get("Content-Security-Policy") or ""
                self.assertIn("default-src 'self'", csp)
                self.assertNotIn("unsafe-inline", csp)

        # Manifest JSON validity & PNG icon signatures
        st_m, _, raw_m = self._raw_get("/manifest.webmanifest")
        self.assertEqual(st_m, 200)
        manifest = json.loads(raw_m.decode("utf-8"))
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["start_url"], "/app")
        self.assertGreaterEqual(len(manifest["icons"]), 3)

        st_sw, hdr_sw, raw_sw = self._raw_get("/sw.js")
        self.assertEqual(st_sw, 200)
        self.assertEqual(hdr_sw.get("Service-Worker-Allowed"), "/")
        sw_text = raw_sw.decode("utf-8")
        self.assertIn("fetch(event.request)", sw_text)
        self.assertIn(".catch(() => caches.match(event.request))", sw_text)

        for icon_route in ("/app/icons/icon-192.png", "/app/icons/icon-512.png"):
            st_i, _, raw_i = self._raw_get(icon_route)
            self.assertEqual(st_i, 200)
            self.assertTrue(raw_i.startswith(b"\x89PNG\r\n\x1a\n"))

        # Path traversal stays blocked
        st_bad, _, _ = self._raw_get("/app/../advisors.json")
        self.assertEqual(st_bad, 404)

    def test_root_and_health_preserve_json_contract_with_schema_v3_fields(self):
        for route in ("/", "/health"):
            st, _, raw = self._raw_get(route)
            self.assertEqual(st, 200)
            data = json.loads(raw.decode("utf-8"))
            self.assertEqual(data["status"], "ok")
            self.assertTrue(data["advisors"])
            first = data["advisors"][0]
            self.assertIn("vendor", first)
            self.assertIn("billing", first)
            self.assertIn("roles", first)

    def test_authenticated_phase5_endpoints_and_dispatch_preview(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state_dir = root / "state"
            log_path = root / "ACTIVITY_LOG.jsonl"
            circuit_path = root / "circuit.json"

            # Unauthenticated sensitive endpoints fail closed
            with patch("triad.server.SERVER_TOKEN", ""):
                for ep in ("/efficiency", "/strikes", "/profiles", "/decision-log", "/verdicts", "/doctor?strict=1"):
                    st, _, _ = self._raw_get(ep)
                    self.assertEqual(st, 401, ep)

            env_patch = {
                "TRIAD_STATE_DIR": str(state_dir),
                "TRIAD_LOG_PATH": str(log_path),
                "TRIAD_CIRCUIT_PATH": str(circuit_path),
                "TRIAD_NO_OVERLAY": "1",
                "TRIAD_TELEMETRY": "1",
            }
            with patch.dict(os.environ, env_patch), \
                 patch("triad.server.SERVER_TOKEN", "test-pwa-token"), \
                 patch("triad.advisor_manager._LEGACY_CALL_LOGS", ()):
                clear_config_cache()
                record_advisor_call(
                    "codex",
                    "coding",
                    0.9,
                    "ok",
                    prompt_chars=280,
                    lane="coding",
                    role="builder",
                    vendor="openai",
                    billing="subscription",
                    input_tokens=100,
                    output_tokens=40,
                    repo="pwa-test-repo",
                )
                repo_dir = root / "pwa-test-repo"
                repo_dir.mkdir()
                record_task_strike(repo_dir, "Test strike", kind="gate_failed", summary="boom", state_dir_override=state_dir)
                add_block("Test block", "Recorded from test", project="pwa-test-repo", status="done", log_path=log_path)

                auth = {"Authorization": "Bearer test-pwa-token"}

                st_eff, _, raw_eff = self._raw_get("/efficiency?format=markdown", headers=auth)
                self.assertEqual(st_eff, 200)
                eff_payload = json.loads(raw_eff.decode("utf-8"))
                self.assertEqual(eff_payload["report"]["totals"]["calls"], 1)
                self.assertIn("Triad Execution Ledger", eff_payload["markdown"])

                st_str, _, raw_str = self._raw_get("/strikes", headers=auth)
                self.assertEqual(st_str, 200)
                self.assertEqual(len(json.loads(raw_str.decode("utf-8"))["strikes"]), 1)

                st_prof, _, raw_prof = self._raw_get("/profiles", headers=auth)
                self.assertEqual(st_prof, 200)
                prof_data = json.loads(raw_prof.decode("utf-8"))
                self.assertEqual(prof_data["component"], "profiles")
                self.assertIn("advisors", prof_data)

                st_dec, _, raw_dec = self._raw_get("/decision-log?limit=5", headers=auth)
                self.assertEqual(st_dec, 200)
                self.assertGreaterEqual(len(json.loads(raw_dec.decode("utf-8"))["entries"]), 1)

                st_ver, _, raw_ver = self._raw_get("/verdicts?limit=5", headers=auth)
                self.assertEqual(st_ver, 200)
                self.assertIn("verdicts", json.loads(raw_ver.decode("utf-8")))

                st_doc, _, raw_doc = self._raw_get("/doctor?probe=0&strict=1", headers=auth)
                self.assertEqual(st_doc, 200)
                self.assertTrue(json.loads(raw_doc.decode("utf-8"))["strict"])

                # Preview dispatch without auth fails when SERVER_TOKEN is configured
                st_unauth, _, _ = self._json_post("/dispatch/preview", {"prompt": "fix deadlock"})
                self.assertEqual(st_unauth, 401)

                # Invalid inputs return 400
                st_bad, _, _ = self._json_post("/dispatch/preview", {"prompt": ""}, headers=auth)
                self.assertEqual(st_bad, 400)
                st_role, _, _ = self._json_post("/dispatch/preview", {"prompt": "hi", "role": "root"}, headers=auth)
                self.assertEqual(st_role, 400)

                # Valid advisor preview and builder preview with distinct blind reviewer vendors
                fake_advisors = [
                    {"name": "codex", "vendor": "openai", "billing": "subscription", "roles": ["advisor", "builder", "reviewer"], "enabled": True, "priority": 1, "strengths": {"deep_risky": 0.9, "coding": 0.9, "judge": 0.9}},
                    {"name": "claude", "vendor": "anthropic", "billing": "subscription", "roles": ["advisor", "reviewer"], "enabled": True, "priority": 2, "strengths": {"deep_risky": 0.98, "judge": 0.98, "red_team": 0.95}},
                    {"name": "grok", "vendor": "xai", "billing": "subscription", "roles": ["advisor", "reviewer"], "enabled": True, "priority": 3, "strengths": {"deep_risky": 0.85, "judge": 0.92, "red_team": 0.92}},
                ]
                with patch("triad.router.advisor_is_ready", return_value=(True, "")), \
                     patch("triad.blind_review.advisor_is_ready", return_value=(True, "")), \
                     patch("triad.router.get_advisors", return_value=fake_advisors), \
                     patch("triad.blind_review.get_advisors", return_value=fake_advisors):
                    st_adv, _, prev_adv = self._json_post(
                        "/dispatch/preview",
                        {"prompt": "rename variable foo to bar in utils.ts", "role": "advisor"},
                        headers=auth,
                    )
                    self.assertEqual(st_adv, 200, prev_adv)
                    self.assertEqual(prev_adv["lane"], "mechanical")

                    st_prev2, _, prev2 = self._json_post(
                        "/dispatch/preview",
                        {"prompt": "update Supabase RLS policy and Stripe webhook HMAC", "role": "builder"},
                        headers=auth,
                    )
                    self.assertEqual(st_prev2, 200, prev2)
                    self.assertEqual(prev2["lane"], "deep_risky")
                    self.assertEqual(prev2["selected"]["name"], "codex")
                    rev_vendors = [r["vendor"] for r in prev2["blind_reviewers"]]
                    self.assertEqual(len(rev_vendors), 2)
                    self.assertNotIn("openai", rev_vendors)
                    self.assertEqual(len(set(rev_vendors)), 2)


if __name__ == "__main__":
    _ = datetime.now(timezone.utc)
    unittest.main()

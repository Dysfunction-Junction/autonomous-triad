"""Phase 4 tests: compact repo-aware prompt briefs, extended telemetry ledger, efficiency, and ledger export."""

# Tags: ledger, cost, intent, routing, verification
# Links: triad/efficiency.py, triad/cli/efficiency.py, triad/cli/ledger.py, triad/prompt_rewriter.py, triad/advisor_manager.py
# Queries: "how do efficiency totals match the ledger", "how are token sources labeled"

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from triad.advisor_manager import (
    _extract_cli_reported_usage,
    _extract_reported_usage_from_dict,
    record_advisor_call,
)
from triad.cli.efficiency import cmd_efficiency
from triad.cli.ledger import cmd_ledger
from triad.decision_log import add_block
from triad.efficiency import compute_efficiency_report, export_ledger_markdown, load_advisor_calls
from triad.prompt_rewriter import RepoContextOptions, rewrite_prompt
from triad.repo_index import RepoIndex
from triad.strikes import record_task_strike

pytestmark = pytest.mark.xdist_group("triad-git-worktree")


def _init_git_repo(root: Path) -> Path:
    repo = root.resolve()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "core.autocrlf", "false"], check=True)
    cfg = ["git", "-C", str(repo), "-c", "user.email=test@example.com", "-c", "user.name=TriadTest"]
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "auth_handler.py").write_text(
        "def verify_hmac_signature(payload, sig):\n    return bool(payload and sig)\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "AGENTS.md").write_text(
        "# Repo Rules\nAlways keep tests hermetic.\n" + ("Rule detail padding. " * 20),
        encoding="utf-8",
        newline="\n",
    )
    subprocess.run(cfg + ["add", "-A"], check=True)
    subprocess.run(cfg + ["commit", "-qm", "init"], check=True)
    return repo


class TestCompactRepoBrief(unittest.TestCase):
    def test_compact_brief_truncates_agents_reads_decision_log_index_and_redacts_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _init_git_repo(root / "sample-repo")
            log_path = root / "ACTIVITY_LOG.jsonl"
            index_state = root / "repo-knowledge"

            # Add an AGENTS.md secret literal to confirm egress redaction strips it.
            (repo / "AGENTS.md").write_text(
                "# Project Standards\n"
                "Rule 1: Use isolated worktrees.\n"
                "Leaked token: OPENAI_API_KEY=sk-proj-secretvalue1234567890abcdef\n"
                + ("Extra rule detail. " * 40),
                encoding="utf-8",
                newline="\n",
            )
            add_block(
                intent="Fix verify_hmac_signature edge case",
                reasoning="Guard empty signature cleanly",
                project=repo.name,
                status="done",
                log_path=log_path,
            )

            # Index the repo offline (no live embedding server required).
            idx = RepoIndex(repo, state_dir=index_state, embedder=lambda _t: None)
            idx.sync()

            # Baseline rewrite remains unchanged by default
            baseline = rewrite_prompt("Fix verify_hmac_signature", cwd=str(repo))
            self.assertIn("size_metrics", baseline.metadata)
            self.assertIsNone(baseline.metadata["size_metrics"]["repo_context"])

            # With repo context enabled
            opts = RepoContextOptions(
                max_agents_chars=180,
                decision_log_limit=5,
                index_limit=3,
                decision_log_path=log_path,
                index_state_dir=index_state,
            )
            enriched = rewrite_prompt(
                "Fix verify_hmac_signature in auth_handler",
                style="brief",
                include_repo_context=True,
                repo_root=repo,
                repo_context_opts=opts,
            )
            self.assertIn("AGENTS.md (excerpt)", enriched.rewritten)
            self.assertIn("[truncated]", enriched.rewritten)
            self.assertIn("Fix verify_hmac_signature edge case", enriched.rewritten)
            self.assertIn("src/auth_handler.py", enriched.rewritten)
            self.assertNotIn("sk-proj-secretvalue", enriched.rewritten)

            metrics = enriched.metadata["size_metrics"]
            self.assertGreater(metrics["input_chars"], 0)
            self.assertGreater(metrics["output_chars"], 0)
            self.assertGreater(metrics["repo_context"]["sanitized_chars"], 0)

    def test_unregistered_repo_creates_no_index_db_and_fails_open(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _init_git_repo(root / "unregistered-repo")
            index_state = root / "empty-index"
            opts = RepoContextOptions(index_state_dir=index_state, decision_log_path=root / "none.jsonl")
            brief = rewrite_prompt(
                "Refactor handlers",
                include_repo_context=True,
                repo_root=repo,
                repo_context_opts=opts,
            )
            self.assertEqual(brief.metadata["size_metrics"]["repo_context"]["index_hits"], 0)
            self.assertFalse(index_state.exists())


class TestExtendedLedgerAndEfficiency(unittest.TestCase):
    def test_record_advisor_call_labels_token_sources_and_respects_telemetry_off(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state_dir = root / "state"
            calls_log = state_dir / "logs" / "advisor_calls.jsonl"
            with patch.dict(os.environ, {"TRIAD_STATE_DIR": str(state_dir), "TRIAD_TELEMETRY": "1"}), \
                 patch("triad.advisor_manager._LEGACY_CALL_LOGS", ()):
                # 1. Reported usage
                record_advisor_call(
                    "codex",
                    "coding",
                    1.25,
                    "ok",
                    prompt_chars=350,
                    lane="coding",
                    role="builder",
                    model="gpt-6.2-sol",
                    effort="medium",
                    vendor="openai",
                    billing="subscription",
                    input_tokens=120,
                    output_tokens=45,
                    cached_tokens=80,
                    cache_hit=True,
                    repo="sample-repo",
                )
                # 2. Estimated usage (characters / 3.5)
                record_advisor_call(
                    "claude",
                    "architecture",
                    2.0,
                    "ok",
                    prompt_chars=700,
                    output_chars=350,
                    lane="deep_risky",
                    role="reviewer",
                    vendor="anthropic",
                    billing="subscription",
                    repo="sample-repo",
                )
                # 3. Local not_metered
                record_advisor_call(
                    "llama",
                    "micro",
                    0.3,
                    "ok",
                    prompt_chars=140,
                    output_chars=70,
                    lane="micro",
                    role="advisor",
                    vendor="local",
                    billing="local",
                    repo="sample-repo",
                )
                # Telemetry off must write nothing
                with patch.dict(os.environ, {"TRIAD_TELEMETRY": "0"}):
                    record_advisor_call("grok", "coding", 0.5, "ok", prompt_chars=100)

            rows = load_advisor_calls(calls_log)
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["token_source"], "reported")
            self.assertEqual(rows[0]["cached_tokens"], 80)
            self.assertEqual(rows[1]["token_source"], "estimated")
            self.assertEqual(rows[1]["input_tokens"], 200)
            self.assertEqual(rows[1]["output_tokens"], 100)
            self.assertEqual(rows[2]["token_source"], "not_metered")
            self.assertEqual(rows[2]["input_tokens"], 0)
            self.assertEqual(rows[2]["output_tokens"], 0)

    def test_extract_reported_usage_parses_cli_and_http_shapes(self):
        self.assertEqual(
            _extract_reported_usage_from_dict({
                "prompt_tokens": 500,
                "completion_tokens": 90,
                "prompt_tokens_details": {"cached_tokens": 400},
            }),
            {"input_tokens": 500, "output_tokens": 90, "cached_tokens": 400},
        )
        cli_out = 'done\n{"usage": {"input_tokens": 220, "output_tokens": 64, "cache_read_input_tokens": 110}}'
        self.assertEqual(
            _extract_cli_reported_usage(cli_out),
            {"input_tokens": 220, "output_tokens": 64, "cached_tokens": 110},
        )

    def test_efficiency_totals_match_ledger_and_cost_only_for_reported_known_rates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state_dir = root / "state"
            calls_log = state_dir / "logs" / "advisor_calls.jsonl"
            calls_log.parent.mkdir(parents=True, exist_ok=True)
            now_str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            records = [
                {
                    "timestamp": now_str,
                    "advisor": "codex",
                    "lane": "coding",
                    "role": "builder",
                    "model": "gpt-test",
                    "status": "ok",
                    "elapsed_seconds": 1.2,
                    "input_tokens": 1000,
                    "output_tokens": 500,
                    "cached_tokens": 200,
                    "token_source": "reported",
                    "cache_hit": True,
                    "repo": "alpha",
                },
                {
                    "timestamp": now_str,
                    "advisor": "claude",
                    "lane": "coding",
                    "role": "reviewer",
                    "status": "error",
                    "elapsed_seconds": 0.8,
                    "input_tokens": 400,
                    "output_tokens": 0,
                    "cached_tokens": 0,
                    "token_source": "estimated",
                    "repo": "alpha",
                },
                {
                    "timestamp": now_str,
                    "advisor": "llama",
                    "lane": "micro",
                    "status": "ok",
                    "elapsed_seconds": 0.2,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cached_tokens": 0,
                    "token_source": "not_metered",
                    "repo": "beta",
                },
            ]
            calls_log.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

            repo_alpha = root / "alpha"
            repo_alpha.mkdir()
            record_task_strike(
                repo_alpha,
                "Fix bug",
                kind="gate_failed",
                summary="unit test failed",
                advisor="codex",
                lane="coding",
                state_dir_override=state_dir,
            )

            report_no_rates = compute_efficiency_report(
                log_path=calls_log,
                strikes_path=state_dir / "strikes.json",
            )
            tot = report_no_rates["totals"]
            self.assertEqual(tot["calls"], 3)
            self.assertEqual(tot["ok"], 2)
            self.assertEqual(tot["failures"], 1)
            self.assertEqual(tot["cache_hits"], 1)
            self.assertEqual(tot["strikes"], 1)
            self.assertEqual(tot["tokens"]["reported"]["input"], 1000)
            self.assertEqual(tot["tokens"]["estimated"]["input"], 400)
            self.assertEqual(tot["tokens"]["not_metered"]["calls"], 1)
            self.assertEqual(tot["tokens"]["total"], 1900)
            self.assertIsNone(tot["estimated_cost_usd"])
            self.assertEqual(
                sum(v["calls"] for v in report_no_rates["by_advisor"].values()),
                tot["calls"],
            )
            self.assertEqual(
                sum(v["tokens"]["total"] for v in report_no_rates["by_lane"].values()),
                tot["tokens"]["total"],
            )

            # With rate_table: cost computed ONLY on reported tokens (not estimated claude)
            rates = {"gpt-test": {"input_per_1m": 2.0, "output_per_1m": 10.0, "cached_per_1m": 0.5}}
            report_with_rates = compute_efficiency_report(
                log_path=calls_log,
                strikes_path=state_dir / "strikes.json",
                repo="alpha",
                rate_table=rates,
            )
            self.assertEqual(report_with_rates["totals"]["calls"], 2)
            self.assertAlmostEqual(report_with_rates["totals"]["estimated_cost_usd"], 0.0071, places=6)
            self.assertIsNone(report_with_rates["by_advisor"]["claude"]["estimated_cost_usd"])

            # CLI efficiency + CLI ledger export
            eff_buf = io.StringIO()
            with redirect_stdout(eff_buf):
                cmd_efficiency(SimpleNamespace(
                    days=None, repo="alpha", log_path=str(calls_log), strikes_path=str(state_dir / "strikes.json"), json=True,
                ))
            cli_rep = json.loads(eff_buf.getvalue())
            self.assertEqual(cli_rep["totals"]["calls"], 2)

            md = export_ledger_markdown(records, limit=2)
            self.assertIn("Triad Execution Ledger", md)
            self.assertIn("(estimated)", md)
            self.assertIn("(not_metered)", md)

            ledger_out = root / "LEDGER.md"
            with redirect_stdout(io.StringIO()):
                cmd_ledger(SimpleNamespace(
                    ledger_action="export",
                    limit=10,
                    days=None,
                    repo="alpha",
                    log_path=str(calls_log),
                    output=str(ledger_out),
                    append=False,
                    json=False,
                ))
            written = ledger_out.read_text(encoding="utf-8")
            self.assertIn("codex", written)
            self.assertIn("(reported)", written)
            self.assertNotIn("llama", written)


if __name__ == "__main__":
    unittest.main()

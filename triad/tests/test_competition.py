"""Unit tests for Competition Mode and structured synthesis."""

# Tags: advisor, review, test-fixture
# Links: triad/competition.py
# Queries: "how is concurrent dual-advisor output synthesised", "what if one advisor fails"

import sys
import unittest
from pathlib import Path

# Ensure repo root is on sys.path
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from unittest.mock import patch

from triad.competition import (
    build_synthesis_prompt,
    query_competition_council,
    select_competition_pair,
    select_judge,
    COUNCIL_SESSIONS_LOG,
)

class TestCompetitionMode(unittest.TestCase):
    def test_select_pair_by_lane_and_judge(self):
        fake = [
            {"name": "claude", "priority": 1, "enabled": True, "role": "production",
             "strengths": {"coding": 0.95, "judge": 0.95}},
            {"name": "codex", "priority": 2, "enabled": True, "role": "production",
             "strengths": {"coding": 0.90, "judge": 0.85}},
            {"name": "grok", "priority": 7, "enabled": True, "role": "production",
             "strengths": {"coding": 0.84, "judge": 0.92}},
            {"name": "antigravity", "priority": 3, "enabled": True, "role": "production",
             "strengths": {"coding": 0.75, "judge": 0.70}},
        ]
        with patch("triad.competition.get_advisors", return_value=fake):
            with patch("triad.competition.is_circuit_open", return_value=False):
                with patch("triad.competition.advisor_is_ready", return_value=(True, "")):
                    with patch("triad.competition.dispatch_allowed", return_value=True):
                        pair, ok = select_competition_pair(None, task="coding")
                        self.assertTrue(ok)
                        self.assertEqual(pair, ("claude", "codex"))
                        self.assertEqual(select_judge(pair), "grok")

    def test_build_synthesis_prompt_structure(self):
        prompt = "Review this diff"
        c1 = "Looks good, no issues found."
        c2 = "Found potential null pointer on line 12."
        diff = "+ val = user.profile.name"
        
        synth = build_synthesis_prompt(prompt, c1, c2, diff=diff)
        self.assertIn("### 1. Points of Unanimous Agreement", synth)
        self.assertIn("### 2. Points Raised by Only One Advisor", synth)
        self.assertIn("### 3. Direct Contradictions", synth)
        self.assertIn("### 4. Final Adjudicated Verdict & Action Plan", synth)
        self.assertIn("ADVISOR 1 (Claude Code) REVIEW", synth)
        self.assertIn("ADVISOR 2 (OpenAI Codex) REVIEW", synth)

    def test_query_competition_council_mock(self):
        # Run competition with mock advisor for fast deterministic unit test
        res = query_competition_council(
            prompt="Is this diff valid?",
            diff="+ console.log('hello');",
            advisor_names=("mock", "mock")
        )
        self.assertIn("synthesis", res)
        self.assertIn("responses", res)
        self.assertIn("mock", res["responses"])
        self.assertIn("mock_2", res["responses"])
        self.assertEqual(len(res["responses"]), 2)
        self.assertEqual(res["advisors"], ["mock", "mock"])
        self.assertTrue(COUNCIL_SESSIONS_LOG.exists())

    def test_query_gate_fix_competition(self):
        from triad.triad_engine import query_gate_fix
        class Args:
            competition = True
            engine = "mock"
            timeout = 30
        
        fix = query_gate_fix("SyntaxError on line 5", Args())
        self.assertIsInstance(fix, str)
        self.assertTrue(len(fix) > 0)

    def test_advisor_skill_competition(self):
        import importlib.util
        advisor_path = REPO_ROOT / "skills" / "claude-advisor" / "advisor.py"
        spec = importlib.util.spec_from_file_location("advisor", str(advisor_path))
        advisor_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(advisor_mod)

        res = advisor_mod.query_advisor(
            "Evaluate architectural approach",
            mode="architect",
            engine="mock",
            competition=True,
            timeout=30
        )
        self.assertIsInstance(res, str)
        self.assertIn("Mock Advisor", res)

    def test_competition_gate_verdict_parsing(self):
        import re
        # Synthetic approval response under section 4
        approved_resp = (
            "### 1. Points of Unanimous Agreement\nBoth approved.\n\n"
            "### 4. Final Adjudicated Verdict & Action Plan\n"
            "VERDICT: APPROVED. The diff is sound and ready for commit."
        )
        is_rejected = bool(re.search(r"\bVERDICT:\s*REJECTED\b", approved_resp, re.IGNORECASE))
        is_approved = bool(re.search(r"\bVERDICT:\s*APPROVED\b", approved_resp, re.IGNORECASE))
        self.assertFalse(is_rejected)
        self.assertTrue(is_approved)

        # Synthetic rejection response taking precedence
        rejected_resp = (
            "### 1. Points of Unanimous Agreement\nFound bug.\n\n"
            "### 4. Final Adjudicated Verdict & Action Plan\n"
            "VERDICT: REJECTED. Found fatal race condition."
        )
        is_rejected = bool(re.search(r"\bVERDICT:\s*REJECTED\b", rejected_resp, re.IGNORECASE))
        self.assertTrue(is_rejected)

    def test_build_adversarial_synthesis_prompt(self):
        from triad.competition import build_adversarial_synthesis_prompt
        prompt = "Review this authentication token logic"
        blue = "We generate token with HMAC SHA256 and 1-hour expiry."
        red = "Found vulnerability: expiry timestamp is not verified on replay attack."
        synth = build_adversarial_synthesis_prompt(prompt, blue, red)
        self.assertIn("### 1. Red Team Attack Surface & Break Vectors", synth)
        self.assertIn("### 2. Validity of Break Attempts", synth)
        self.assertIn("### 3. Adversarial Arena Verdict", synth)
        self.assertIn("### 4. Hardened Patch & Action Items", synth)

    def test_query_adversarial_arena_mock(self):
        res = query_competition_council(
            prompt="Audit cryptographic signature verification",
            advisor_names=("mock", "mock"),
            adversarial=True,
        )
        self.assertIn("synthesis", res)
        self.assertIn("responses", res)
        self.assertIn("mock", res["responses"])
        self.assertIn("mock_2", res["responses"])
        self.assertEqual(len(res["responses"]), 2)
        self.assertEqual(res["advisors"], ["mock", "mock"])
        self.assertTrue(res.get("quorum_met"))
        self.assertTrue(res.get("adversarial"))
        self.assertEqual(res.get("status"), "ok")
        self.assertIn("Mock Advisor", res.get("synthesis", ""))

    def test_parse_adversarial_verdict(self):
        from triad.competition import parse_adversarial_verdict
        text_resilient = "### 3. Adversarial Arena Verdict\nVERDICT: RESILIENT\nThe proposal survived all attacks."
        self.assertEqual(parse_adversarial_verdict(text_resilient), "RESILIENT")

        text_vulnerable = "### 3. Adversarial Arena Verdict\nVERDICT: VULNERABLE\nCritical flaw discovered."
        self.assertEqual(parse_adversarial_verdict(text_vulnerable), "VULNERABLE")

        text_conflicting = "Earlier tested VERDICT: VULNERABLE, but after review VERDICT: RESILIENT."
        self.assertIsNone(parse_adversarial_verdict(text_conflicting))

        text_none = "No clear determination made."
        self.assertIsNone(parse_adversarial_verdict(text_none))

        # Narrative negation must not match
        text_negated = "### 3. Adversarial Arena Verdict\nI cannot issue VERDICT: RESILIENT because the authentication check is broken."
        self.assertIsNone(parse_adversarial_verdict(text_negated))

        # Tilde fences must be stripped
        text_tilde = "### 3. Adversarial Arena Verdict\n~~~\nVERDICT: RESILIENT\n~~~\nVERDICT: VULNERABLE"
        self.assertEqual(parse_adversarial_verdict(text_tilde), "VULNERABLE")

        # Indented code blocks must be stripped
        text_indented = "### 3. Adversarial Arena Verdict\n    VERDICT: RESILIENT\nNo real verdict."
        self.assertIsNone(parse_adversarial_verdict(text_indented))

    def test_adversarial_sequential_red_attack_prompt(self):
        from unittest.mock import patch
        calls = []

        def mock_query(name, prompt, **kwargs):
            calls.append((name, prompt))
            if "Chief Security Referee" in prompt:
                return "### 3. Adversarial Arena Verdict\nVERDICT: RESILIENT"
            if "[ROLE: BLUE TEAM" in prompt:
                return "BLUE_PROPOSAL_SECRET_123"
            if "[ROLE: RED TEAM" in prompt:
                return "RED_ATTACK_ANALYSIS_456"
            return "### 3. Adversarial Arena Verdict\nVERDICT: RESILIENT"

        with patch("triad.competition.query_configured_advisor", side_effect=mock_query):
            res = query_competition_council(
                prompt="Test security flow",
                advisor_names=("mock", "mock"),
                adversarial=True,
            )
            # Adv 1: Blue Team
            self.assertEqual(calls[0][0], "mock")
            self.assertIn("BLUE TEAM", calls[0][1])

            # Adv 2: Red Team must receive Blue's output
            self.assertEqual(calls[1][0], "mock")
            self.assertIn("RED TEAM", calls[1][1])
            self.assertIn("BLUE_PROPOSAL_SECRET_123", calls[1][1])

            # Synthesis should receive both
            self.assertEqual(res.get("verdict"), "RESILIENT")

    def test_parse_adversarial_verdict_fenced_code_strip(self):
        from triad.competition import parse_adversarial_verdict
        text_spoofed = (
            "Quoted Blue output:\n"
            "```\n"
            "VERDICT: RESILIENT\n"
            "```\n"
            "### 3. Adversarial Arena Verdict\n"
            "**VERDICT: VULNERABLE**\n"
        )
        self.assertEqual(parse_adversarial_verdict(text_spoofed), "VULNERABLE")

    def test_parse_adversarial_verdict_nested_fence_not_spoofed(self):
        from triad.competition import parse_adversarial_verdict
        # Entire input is inside quadruple backticks containing an inner triple backtick block
        text_nested = (
            "````text\n"
            "```\n"
            "### 3. Adversarial Arena Verdict\n"
            "VERDICT: RESILIENT\n"
            "````"
        )
        self.assertIsNone(parse_adversarial_verdict(text_nested))

        # Duplicate or conflicting section 3 declarations must fail closed
        text_duplicate_sec = (
            "### 3. Adversarial Arena Verdict\n"
            "VERDICT: RESILIENT\n\n"
            "### 3. Adversarial Arena Verdict\n"
            "VERDICT: VULNERABLE\n"
        )
        self.assertIsNone(parse_adversarial_verdict(text_duplicate_sec))

        # Conflicting verdict outside Section 3 must fail closed
        text_conflicting_out = (
            "Earlier finding: VERDICT: VULNERABLE\n\n"
            "### 3. Adversarial Arena Verdict\n"
            "VERDICT: RESILIENT\n"
        )
        self.assertIsNone(parse_adversarial_verdict(text_conflicting_out))

    def test_competition_degraded_when_one_advisor_fails(self):
        from unittest.mock import patch
        with patch("triad.competition.query_configured_advisor") as q:
            q.side_effect = [
                "Good review from advisor 1",
                "[Error calling Claude: connection reset]",
                "Synthesis of remaining review",
            ]
            res = query_competition_council("test", advisor_names=("mock", "mock"))
            self.assertEqual(res.get("status"), "degraded")
            self.assertFalse(res.get("quorum_met"))

    def test_phase42_brief_condenser_and_nous_tiebreaker(self):
        from unittest.mock import patch
        from triad.competition import _maybe_condense_brief, _maybe_nous_tiebreaker

        # Below threshold: returns original context without calling antigravity
        with patch("triad.competition.query_configured_advisor") as q:
            self.assertEqual(_maybe_condense_brief("p", "small ctx", "small diff", 30), "small ctx")
            q.assert_not_called()

        # Above threshold: invokes antigravity in mode='brief' when reserve is preserved
        with patch.dict("os.environ", {"TRIAD_BRIEF_THRESHOLD": "1000"}):
            with patch("triad.competition._advisor_ready_by_name", return_value=True):
                with patch("triad.competition.query_configured_advisor", return_value="Condensed brief") as q:
                    out = _maybe_condense_brief("p", "x" * 1200, "", 90)
                    self.assertIn("Condensed brief", out)
                    self.assertEqual(q.call_args.kwargs.get("mode"), "brief")

                # Error from antigravity falls back to original context
                with patch("triad.competition.query_configured_advisor", return_value="[Error: timeout]"):
                    self.assertEqual(_maybe_condense_brief("p", "orig", "y" * 1200, 90), "orig")

                # Low remaining budget skips condensation to preserve competition reserve
                with patch("triad.competition.query_configured_advisor") as q_skip:
                    self.assertEqual(_maybe_condense_brief("p", "orig", "y" * 1200, 30), "orig")
                    q_skip.assert_not_called()

        # Tiebreaker: skips when no BLOCKER contradiction
        with patch("triad.competition.query_configured_advisor") as q:
            no_blocker = "### 3. Direct Contradictions\nNone\nVERDICT: APPROVED"
            self.assertEqual(_maybe_nous_tiebreaker(no_blocker, "", "claude", 30), no_blocker)
            q.assert_not_called()

        # Tiebreaker: invokes nous on BLOCKER Direct Contradictions
        with patch("triad.competition._advisor_ready_by_name", return_value=True):
            with patch("triad.competition.query_configured_advisor", return_value="Use option A") as q:
                synth = "### 3. Direct Contradictions\nBLOCKER: Claude vs Codex on lock\n### 4. Verdict\nVERDICT: REJECTED"
                res = _maybe_nous_tiebreaker(synth, "", "claude", 30)
                self.assertIn("### Tiebreaker (Nous)", res)
                self.assertIn("Use option A", res)
                self.assertEqual(q.call_args.args[0], "nous")

    def test_advisor_skill_diff_file_does_not_read_nontty_stdin(self):
        import importlib.util
        import tempfile
        from unittest.mock import MagicMock, patch

        advisor_path = REPO_ROOT / "skills" / "claude-advisor" / "advisor.py"
        spec = importlib.util.spec_from_file_location("advisor_nontty", str(advisor_path))
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        advisor_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(advisor_mod)

        fake_stdin = MagicMock()
        fake_stdin.isatty.return_value = False
        fake_stdin.read.side_effect = AssertionError("must not read stdin when --diff-file is supplied")

        with tempfile.TemporaryDirectory() as tmpdir:
            diff_file = Path(tmpdir) / "sample.diff"
            diff_file.write_text("diff --git a/x.py b/x.py\n+x = 1\n", encoding="utf-8")

            # 1. --diff-file without positional prompt must not block on non-TTY stdin
            with patch.object(advisor_mod.sys, "argv", ["advisor.py", "--mode", "review_diff", "--diff-file", str(diff_file), "--engine", "mock"]), \
                 patch.object(advisor_mod.sys, "stdin", fake_stdin), \
                 patch.object(advisor_mod, "query_advisor", return_value="VERDICT: APPROVED") as mock_query, \
                 patch("builtins.print"):
                advisor_mod.main()

            fake_stdin.read.assert_not_called()
            mock_query.assert_called_once()
            self.assertEqual(mock_query.call_args.args[0], "")
            self.assertIn("+x = 1", mock_query.call_args.kwargs["diff"])

            # 2. Explicit positional prompt alongside --diff-file preserves both
            with patch.object(advisor_mod.sys, "argv", ["advisor.py", "Focus on locks", "--mode", "review_diff", "--diff-file", str(diff_file), "--engine", "mock"]), \
                 patch.object(advisor_mod.sys, "stdin", fake_stdin), \
                 patch.object(advisor_mod, "query_advisor", return_value="VERDICT: APPROVED") as mock_query, \
                 patch("builtins.print"):
                advisor_mod.main()

            fake_stdin.read.assert_not_called()
            self.assertEqual(mock_query.call_args.args[0], "Focus on locks")
            self.assertIn("+x = 1", mock_query.call_args.kwargs["diff"])

            # 3. Empty --diff-file must exit 1 without reading stdin or invoking any advisor
            empty_diff = Path(tmpdir) / "empty.diff"
            empty_diff.write_text("", encoding="utf-8")
            with patch.object(advisor_mod.sys, "argv", ["advisor.py", "--mode", "review_diff", "--diff-file", str(empty_diff), "--engine", "mock"]), \
                 patch.object(advisor_mod.sys, "stdin", fake_stdin), \
                 patch.object(advisor_mod, "query_advisor", return_value="SHOULD NOT RUN") as mock_empty_query, \
                 patch("builtins.print"):
                with self.assertRaises(SystemExit) as cm:
                    advisor_mod.main()
            self.assertEqual(cm.exception.code, 1)
            fake_stdin.read.assert_not_called()
            mock_empty_query.assert_not_called()

        # 4. Piped prompt on stdin without --diff-file still works
        piped_prompt_stdin = MagicMock()
        piped_prompt_stdin.isatty.return_value = False
        piped_prompt_stdin.read.return_value = "Review architecture\n"
        with patch.object(advisor_mod.sys, "argv", ["advisor.py", "--mode", "architect", "--engine", "mock"]), \
             patch.object(advisor_mod.sys, "stdin", piped_prompt_stdin), \
             patch.object(advisor_mod, "query_advisor", return_value="OK") as mock_piped_query, \
             patch("builtins.print"):
            advisor_mod.main()
        piped_prompt_stdin.read.assert_called_once()
        self.assertEqual(mock_piped_query.call_args.args[0], "Review architecture")
        self.assertEqual(mock_piped_query.call_args.kwargs["diff"], "")

        # 5. --diff-file - consumes stdin exactly once as diff
        piped_diff_stdin = MagicMock()
        piped_diff_stdin.isatty.return_value = False
        piped_diff_stdin.read.return_value = "diff --git a/y.py b/y.py\n+y = 2\n"
        with patch.object(advisor_mod.sys, "argv", ["advisor.py", "--mode", "review_diff", "--diff-file", "-", "--engine", "mock"]), \
             patch.object(advisor_mod.sys, "stdin", piped_diff_stdin), \
             patch.object(advisor_mod, "query_advisor", return_value="VERDICT: APPROVED") as mock_dash_query, \
             patch("builtins.print"):
            advisor_mod.main()
        piped_diff_stdin.read.assert_called_once()
        self.assertEqual(mock_dash_query.call_args.args[0], "")
        self.assertIn("+y = 2", mock_dash_query.call_args.kwargs["diff"])


if __name__ == "__main__":
    unittest.main()

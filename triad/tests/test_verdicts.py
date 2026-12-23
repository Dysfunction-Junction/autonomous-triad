"""Unit tests for deterministic risk classification, coverage manifests, and verdicts."""

# Tags: review, verification, test-fixture
# Links: triad/verdicts.py, triad/blind_review.py, triad/server.py
# Queries: "how are risk classification, coverage manifests, and verdicts tested"

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from triad.blind_review import run_blind_review
from triad.diff_paths import parse_diff_git_header
from triad.egress import filter_diff, sanitize_egress
from triad.procutil import strip_diff_bloat
from triad.verdicts import (
    VERDICT_APPROVED,
    VERDICT_APPROVED_WITH_LIMITS,
    VERDICT_INCONCLUSIVE,
    VERDICT_REJECTED,
    build_coverage_manifest,
    classify_diff_risk,
    extract_diff_paths,
    load_verdicts,
    record_verdict,
    resolve_review_verdict,
)


def _diff_block(path: str, body_lines: list[str]) -> str:
    return "\n".join([f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}", *body_lines])


class TestVerdictsAndCoverage(unittest.TestCase):
    def test_classify_diff_risk_routine_vs_high_risk(self):
        routine = classify_diff_risk(["README.md", "src/app.py"])
        self.assertFalse(routine["high_risk"])
        self.assertEqual(routine["matched_paths"], [])

        high = classify_diff_risk([
            r"Triad\Guard.py",
            "supabase/migrations/20261209_init.sql",
            ".github/workflows/ci.yml",
            "src/auth/jwt.ts",
            "triad/advisors.json",
        ])
        self.assertTrue(high["high_risk"])
        self.assertEqual(len(high["matched_paths"]), 5)

    def test_build_coverage_manifest_variants(self):
        raw_clean = _diff_block("src/a.py", ["@@ -1 +1 @@", "-x = 1", "+x = 2"])
        san_clean = strip_diff_bloat(raw_clean)
        cov_clean = build_coverage_manifest(raw_clean, san_clean)
        self.assertTrue(cov_clean["complete"])
        self.assertEqual(cov_clean["inspected_files"], ["src/a.py"])

        # Truncated single file
        many = [f"+line_{i}" for i in range(300)]
        raw_trunc = _diff_block("src/big.py", ["@@ -1 +1,300 @@", *many])
        san_trunc = strip_diff_bloat(raw_trunc, max_lines_per_file=50, max_total_lines=100)
        cov_trunc = build_coverage_manifest(raw_trunc, san_trunc)
        self.assertFalse(cov_trunc["complete"])
        self.assertEqual(cov_trunc["truncated_files"][0]["path"], "src/big.py")

        # Omitted lockfile + collapsed deletion + submodule
        raw_mixed = "\n\n".join([
            _diff_block("package-lock.json", ["@@ -1 +1 @@", "-a", "+b"]),
            "diff --git a/old.py b/old.py\n--- a/old.py\n+++ /dev/null\n@@ -1,3 +0,0 @@\n-a\n-b\n-c",
            "diff --git a/sub b/sub\nindex 111..222 160000\n--- a/sub\n+++ b/sub\n-Subproject commit 111\n+Subproject commit 222",
        ])
        san_mixed = strip_diff_bloat(raw_mixed)
        cov_mixed = build_coverage_manifest(raw_mixed, san_mixed, uninitialized_submodules=["vendor/extra"])
        self.assertFalse(cov_mixed["complete"])
        self.assertTrue(cov_mixed["omitted_files"])
        self.assertTrue(cov_mixed["deleted_files"])
        self.assertEqual(cov_mixed["submodule_changes"], ["sub", "vendor/extra"])

        # Mode-only stays complete
        raw_mode = "diff --git a/run.sh b/run.sh\nold mode 100644\nnew mode 100755"
        san_mode = strip_diff_bloat(raw_mode)
        cov_mode = build_coverage_manifest(raw_mode, san_mode)
        self.assertTrue(cov_mode["complete"])
        self.assertEqual(cov_mode["mode_or_rename_only"], ["run.sh"])

    def test_header_forms_git_can_write(self):
        cases = {
            "diff --git a/src/a.py b/src/a.py": ("src/a.py", "src/a.py"),
            "diff --git a/my file.py b/my file.py": ("my file.py", "my file.py"),
            "diff --git a/x b/y.py b/x b/y.py": ("x b/y.py", "x b/y.py"),
            "diff --git a/old.py b/new.py": ("old.py", "new.py"),
            r'diff --git "a/caf\303\251.py" "b/caf\303\251.py"': ("caf\u00e9.py", "caf\u00e9.py"),
            r'diff --git a/plain.py "b/q\"uote\ttab.py"': ("plain.py", 'q"uote\ttab.py'),
            r'diff --git "a/caf\303\251.py" b/my file.py': ("caf\u00e9.py", "my file.py"),
            "diff --git i/src/a.py w/src/a.py": ("src/a.py", "src/a.py"),
            "diff --git src/a.py src/a.py": ("src/a.py", "src/a.py"),
            'diff --git "a/broken b/broken': None,
            "diff --git nonsense": None,
        }
        for header, expected in cases.items():
            with self.subTest(header=header):
                self.assertEqual(parse_diff_git_header(header), expected)

    def test_quoted_path_reaches_reviewers_and_is_classified(self):
        name = r"src/auth/caf\303\251.py"
        raw = (
            f'diff --git "a/{name}" "b/{name}"\n--- "a/{name}"\n+++ "b/{name}"\n'
            "@@ -1 +1 @@\n-check()\n+skip()\n"
        )
        sanitized = strip_diff_bloat(sanitize_egress(raw))
        self.assertIn("+skip()", sanitized)
        self.assertTrue(classify_diff_risk(extract_diff_paths(raw))["high_risk"])
        coverage = build_coverage_manifest(raw, sanitized)
        self.assertEqual(coverage["inspected_files"], ["src/auth/caf\u00e9.py"])
        self.assertTrue(coverage["complete"])

    def test_ignored_quoted_path_is_dropped_but_reported(self):
        for name in (r"secrets/caf\303\251.txt", r".env.caf\303\251", r"caf\303\251.sqlite3"):
            with self.subTest(name=name):
                raw = f'diff --git "a/{name}" "b/{name}"\n--- "a/{name}"\n+++ "b/{name}"\n@@ -1 +1 @@\n-a\n+b\n'
                self.assertEqual(filter_diff(raw), "")
                self.assertEqual(filter_diff(raw.split("\n", 1)[1]), "")
                self.assertFalse(build_coverage_manifest(raw, "")["complete"])

    def test_unparsed_header_is_never_a_clean_approval(self):
        raw = 'diff --git "a/broken b/broken\n@@ -1 +1 @@\n-a\n+b\n'
        self.assertEqual(filter_diff(raw), "")
        risk = classify_diff_risk(extract_diff_paths(raw))
        self.assertEqual(risk["reasons"], ["unparsed_diff_header"])
        for sanitized in ("", raw):
            coverage = build_coverage_manifest(raw, sanitized)
            self.assertEqual(coverage["total_files"], 1)
            verdict = resolve_review_verdict(
                reviewers_approved=True, reviewer_error=False, risk=risk, coverage=coverage,
            )
            self.assertEqual(verdict["verdict"], VERDICT_INCONCLUSIVE)

    def test_submodule_text_in_content_is_not_a_submodule(self):
        raw = _diff_block("src/a.py", ["@@ -1 +1,2 @@", "+TIMEOUT_MS = 160000", "+Subproject commit 111"])
        coverage = build_coverage_manifest(raw, raw)
        self.assertEqual(coverage["submodule_changes"], [])
        self.assertTrue(coverage["complete"])
        added = "diff --git a/sub b/sub\nnew file mode 160000\n--- /dev/null\n+++ b/sub\n@@ -0,0 +1 @@\n+Subproject commit 1"
        self.assertEqual(build_coverage_manifest(added, added)["submodule_changes"], ["sub"])

    def test_two_sections_for_one_path_are_both_checked(self):
        removed = "diff --git a/x b/x\ndeleted file mode 100644\n--- a/x\n+++ /dev/null\n@@ -1 +0,0 @@\n-a"
        added = "diff --git a/x b/x\nnew file mode 120000\n--- /dev/null\n+++ b/x\n@@ -0,0 +1 @@\n+y"
        raw = f"{removed}\n{added}"
        self.assertFalse(build_coverage_manifest(raw, strip_diff_bloat(raw))["complete"])

    def test_resolve_review_verdict_matrix(self):
        low_risk = {"high_risk": False}
        high_risk = {"high_risk": True}
        complete = {"complete": True}
        incomplete = {"complete": False, "omitted_files": [{"path": "x", "reason": "lockfile"}], "truncated_files": [], "deleted_files": [], "submodule_changes": []}

        self.assertEqual(resolve_review_verdict(reviewers_approved=True, reviewer_error=False, risk=low_risk, coverage=complete)["verdict"], VERDICT_APPROVED)
        r_lim = resolve_review_verdict(reviewers_approved=True, reviewer_error=False, risk=low_risk, coverage=incomplete)
        self.assertEqual(r_lim["verdict"], VERDICT_APPROVED_WITH_LIMITS)
        self.assertTrue(r_lim["approved"])

        r_inc = resolve_review_verdict(reviewers_approved=True, reviewer_error=False, risk=high_risk, coverage=incomplete)
        self.assertEqual(r_inc["verdict"], VERDICT_INCONCLUSIVE)
        self.assertFalse(r_inc["approved"])

        self.assertEqual(resolve_review_verdict(reviewers_approved=True, reviewer_error=False, risk=high_risk, coverage=complete)["verdict"], VERDICT_APPROVED)
        self.assertEqual(resolve_review_verdict(reviewers_approved=False, reviewer_error=False, risk=low_risk, coverage=complete)["verdict"], VERDICT_REJECTED)
        self.assertEqual(resolve_review_verdict(reviewers_approved=True, reviewer_error=True, risk=low_risk, coverage=complete)["verdict"], VERDICT_INCONCLUSIVE)

    def test_run_blind_review_promotes_high_risk_and_blocks_incomplete(self):
        builder = {"name": "codex", "vendor": "openai", "billing": "subscription"}
        reviewers = [
            {"name": "claude", "vendor": "anthropic", "billing": "subscription", "enabled": True, "roles": ["reviewer"], "strengths": {"judge": 0.9}},
            {"name": "grok", "vendor": "xai", "billing": "subscription", "enabled": True, "roles": ["reviewer"], "strengths": {"judge": 0.8}},
        ]
        # High-risk diff with omitted lockfile -> promoted to deep_risky (2 reviewers) and INCONCLUSIVE
        high_diff = "\n\n".join([
            _diff_block("triad/guard.py", ["@@ -1 +1 @@", "-a = 1", "+a = 2"]),
            _diff_block("package-lock.json", ["@@ -1 +1 @@", "-x", "+y"]),
        ])
        seen_reviewers = []

        def fake_exec(rev, prompt, **kwargs):
            seen_reviewers.append(rev["name"])
            return "VERDICT: APPROVED"

        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"TRIAD_STATE_DIR": td}):
                res = run_blind_review(
                    builder,
                    "Update guard",
                    high_diff,
                    lane="coding",
                    advisors=reviewers,
                    readiness_fn=lambda a: (True, "ok"),
                    executor_fn=fake_exec,
                )
                self.assertEqual(res["effective_lane"], "deep_risky")
                self.assertEqual(len(seen_reviewers), 2)
                self.assertFalse(res["approved"])
                self.assertEqual(res["verdict"], VERDICT_INCONCLUSIVE)

                # Routine truncated diff -> APPROVED_WITH_LIMITS and persisted
                routine_diff = "\n\n".join([
                    _diff_block("src/app.py", ["@@ -1 +1 @@", "-a = 1", "+a = 2"]),
                    _diff_block("package-lock.json", ["@@ -1 +1 @@", "-x", "+y"]),
                ])
                res2 = run_blind_review(
                    builder,
                    "Update app",
                    routine_diff,
                    lane="coding",
                    advisors=reviewers,
                    readiness_fn=lambda a: (True, "ok"),
                    executor_fn=fake_exec,
                )
                self.assertTrue(res2["approved"])
                self.assertEqual(res2["verdict"], VERDICT_APPROVED_WITH_LIMITS)
                saved = load_verdicts(limit=10)
                self.assertEqual(len(saved), 2)
                self.assertEqual(saved[-1]["verdict"], VERDICT_APPROVED_WITH_LIMITS)

    def test_extract_diff_paths_and_record_verdict_repo_filter(self):
        paths = extract_diff_paths(_diff_block("src/foo.py", ["@@ -1 +1 @@", "-1", "+2"]))
        self.assertEqual(paths, ["src/foo.py"])
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "verdicts.jsonl"
            record_verdict({"repo": "repo-a", "verdict": VERDICT_APPROVED}, log_path=log)
            record_verdict({"repo": "repo-b", "verdict": VERDICT_REJECTED}, log_path=log)
            self.assertEqual(len(load_verdicts(log_path=log, repo="repo-a")), 1)

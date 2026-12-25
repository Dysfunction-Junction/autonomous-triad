"""Phase 3 tests: isolated worktree builder dispatch, containment, blind review, and two-strike rule."""

# Tags: routing, worktree, review, verification, ledger
# Links: triad/dispatcher.py, triad/blind_review.py, triad/strikes.py, triad/cli/dispatch.py
# Queries: "how does builder containment ban --yolo", "when does strike 2 stop tasks and log to decision_log"

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import nullcontext, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from triad.advisor_manager import clear_config_cache
from triad.blind_review import build_blind_review_prompt, run_blind_review, select_blind_reviewers
from triad.cli.dispatch import cmd_dispatch
from triad.decision_log import query_blocks
from triad.dispatcher import (
    DispatchHooks,
    DispatchOptions,
    _run_docker_builder,
    _run_worktree_gate,
    extract_worktree_diff,
    run_builder_dispatch,
    validate_builder_containment,
)
from triad.docker_runner import IsolationUnavailable
from triad.strikes import (
    MAX_FAILURE_SUMMARY_LINES,
    get_task_strike,
    list_task_strikes,
    record_task_strike,
    truncate_failure_summary,
)

pytestmark = pytest.mark.xdist_group("triad-git-worktree")


def _init_temp_git_repo(root: Path) -> Path:
    repo = root.resolve()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "core.autocrlf", "false"], check=True)
    cfg = ["git", "-C", str(repo), "-c", "user.email=test@example.com", "-c", "user.name=TriadTest"]
    (repo / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8", newline="\n")
    subprocess.run(cfg + ["add", "-A"], check=True)
    subprocess.run(cfg + ["commit", "-qm", "initial commit"], check=True)
    return repo


def _write_test_advisors_config(path: Path, *, deep_risky: bool = False) -> Path:
    advisors = [
        {
            "name": "codex",
            "vendor": "openai",
            "billing": "subscription",
            "roles": ["advisor", "builder", "reviewer"],
            "lazy_load": True,
            "role_overrides": {
                "builder": {
                    "execution_flags": ["exec", "--ephemeral", "-s", "workspace-write", "-C", "{worktree_dir}"],
                }
            },
            "binary_path": "python",
            "priority": 1,
            "enabled": True,
            "strengths": {"coding": 0.92, "reasoning": 0.94, "judge": 0.90, "deep_risky": 0.88 if deep_risky else 0.7},
        },
        {
            "name": "claude",
            "vendor": "anthropic",
            "billing": "subscription",
            "roles": ["advisor", "reviewer"],
            "lazy_load": True,
            "binary_path": "python",
            "priority": 2,
            "enabled": True,
            "strengths": {"coding": 0.95, "reasoning": 0.95, "judge": 0.98, "deep_risky": 0.98, "red_team": 0.95},
        },
        {
            "name": "grok",
            "vendor": "xai",
            "billing": "subscription",
            "roles": ["advisor", "reviewer"],
            "lazy_load": True,
            "binary_path": "python",
            "priority": 3,
            "enabled": True,
            "strengths": {"coding": 0.84, "reasoning": 0.80, "judge": 0.92, "deep_risky": 0.85, "red_team": 0.92},
        },
        {
            "name": "openai_clone",
            "vendor": "openai",
            "billing": "subscription",
            "roles": ["reviewer"],
            "lazy_load": True,
            "binary_path": "python",
            "priority": 4,
            "enabled": True,
            "strengths": {"judge": 0.99, "red_team": 0.99},
        },
    ]
    path.write_text(json.dumps({"schema_version": 3, "advisors": advisors}, indent=2), encoding="utf-8")
    return path


class _FakeDockerRunner:
    def __init__(self, ok: bool = False, reason: str = "docker disabled in test", *, fail_run: bool = False):
        self._ok = ok
        self._reason = reason
        self._fail_run = fail_run
        self.calls = []
        self.saw_prompt_file = False

    def available(self):
        return self._ok, self._reason

    def has_profile(self, profile):
        return profile == "codex-builder"

    def run(self, *, workspace, profile, timeout):
        if self._fail_run:
            raise IsolationUnavailable("daemon dropped")
        ws = Path(workspace)
        prompt_sidecar = ws / ".triad_builder_prompt.txt"
        self.saw_prompt_file = prompt_sidecar.exists()
        self.calls.append((ws, profile, timeout))
        return subprocess.CompletedProcess(["docker"], 0, "docker builder done", "")


class TestBuilderContainment(unittest.TestCase):
    def test_bans_yolo_and_requires_scoped_sandbox_or_docker_profile(self):
        for bad_flag in ("--yolo", "-y", "--dangerously-skip-permissions", "--no-sandbox", "--full-auto"):
            adv = {
                "name": "codex",
                "vendor": "openai",
                "billing": "subscription",
                "roles": ["builder"],
                "docker_profile": "codex-builder",
                "execution_flags": ["exec", bad_flag, "-s", "workspace-write", "-C", "{worktree_dir}"],
            }
            ok, backend, msg = validate_builder_containment(adv, containment="auto", docker_runner=_FakeDockerRunner(ok=True))
            self.assertFalse(ok)
            self.assertEqual(backend, "")
            self.assertIn("Banned unrestricted builder flag", msg)

    def test_rejects_unscoped_builder_even_when_docker_available_without_profile(self):
        adv = {
            "name": "claude",
            "vendor": "anthropic",
            "billing": "subscription",
            "roles": ["builder"],
            "execution_flags": ["-p"],
        }
        for mode in ("auto", "docker", "sandbox"):
            ok, backend, _ = validate_builder_containment(adv, containment=mode, docker_runner=_FakeDockerRunner(ok=True))
            self.assertFalse(ok, f"expected fail-closed in mode={mode}")
            self.assertEqual(backend, "")

    def test_accepts_scoped_workspace_write_or_docker_with_profile_and_cleans_prompt_sidecar(self):
        adv = {
            "name": "codex",
            "vendor": "openai",
            "billing": "subscription",
            "roles": ["builder"],
            "docker_profile": "codex-builder",
            "role_overrides": {
                "builder": {
                    "execution_flags": ["exec", "--ephemeral", "-s", "workspace-write", "-C", "{worktree_dir}"],
                }
            },
            "execution_flags": ["-s", "read-only"],
        }
        ok_sbx, backend_sbx, _ = validate_builder_containment(adv, containment="sandbox", docker_runner=_FakeDockerRunner(ok=False))
        self.assertTrue(ok_sbx)
        self.assertEqual(backend_sbx, "sandbox")

        ok_dk, backend_dk, _ = validate_builder_containment(adv, containment="docker", docker_runner=_FakeDockerRunner(ok=True))
        self.assertTrue(ok_dk)
        self.assertEqual(backend_dk, "docker")

        unavailable = _FakeDockerRunner(ok=False)
        self.assertEqual(validate_builder_containment(adv, containment="auto", docker_runner=unavailable)[:2], (True, "sandbox"))
        self.assertEqual(validate_builder_containment(adv, containment="docker", docker_runner=unavailable), (False, "", "docker disabled in test"))

        with tempfile.TemporaryDirectory() as td:
            wt = Path(td)
            runner = _FakeDockerRunner(ok=True)
            out = _run_docker_builder(adv, "Fix app bug", wt, 60, runner)
            self.assertEqual(out, "docker builder done")
            self.assertTrue(runner.saw_prompt_file)
            self.assertFalse((wt / ".triad_builder_prompt.txt").exists())

            bad_out = _run_docker_builder(adv, "Fix app bug", wt, 60, _FakeDockerRunner(ok=True, fail_run=True))
            self.assertIn("[Error:", bad_out)
            self.assertFalse((wt / ".triad_builder_prompt.txt").exists())

        ok_auto_tools, backend_tools, _ = validate_builder_containment(
            {
                "name": "claude",
                "vendor": "anthropic",
                "roles": ["builder"],
                "execution_flags": ["-p", "--allowedTools", "Edit,Read", "--cwd", "{worktree_dir}"],
            },
            containment="auto",
            docker_runner=_FakeDockerRunner(ok=False),
        )
        self.assertTrue(ok_auto_tools)
        self.assertEqual(backend_tools, "sandbox")


class TestBlindCrossVendorReview(unittest.TestCase):
    def test_selects_distinct_vendor_and_two_vendors_for_deep_risky(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _write_test_advisors_config(root / "advisors.json", deep_risky=True)
            with patch.dict(os.environ, {"TRIAD_NO_OVERLAY": "1", "TRIAD_STATE_DIR": str(root / "state"), "TRIAD_CIRCUIT_PATH": str(root / "circuit.json")}):
                clear_config_cache()
                builder = {"name": "codex", "vendor": "openai", "roles": ["builder"]}

                rev_std, _ = select_blind_reviewers(builder, lane="coding", config_path=cfg, readiness_fn=lambda a: (True, ""))
                self.assertEqual(len(rev_std), 1)
                self.assertNotEqual(rev_std[0]["vendor"], "openai")
                self.assertEqual(rev_std[0]["name"], "claude")

                rev_deep, _ = select_blind_reviewers(builder, lane="deep_risky", config_path=cfg, readiness_fn=lambda a: (True, ""))
                self.assertEqual(len(rev_deep), 2)
                vendors = [r["vendor"] for r in rev_deep]
                self.assertEqual(len(set(vendors)), 2)
                self.assertNotIn("openai", vendors)

                rev_none, notes = select_blind_reviewers({"name": "codex"}, lane="coding", config_path=cfg, readiness_fn=lambda a: (True, ""))
                self.assertEqual(rev_none, [])
                self.assertTrue(notes)

                only_one = [{"name": "claude", "vendor": "anthropic", "billing": "subscription", "roles": ["reviewer"], "enabled": True, "strengths": {"judge": 0.9}}]
                rev_short, notes_short = select_blind_reviewers(builder, lane="deep_risky", advisors=only_one, readiness_fn=lambda a: (True, ""))
                self.assertEqual(rev_short, [])
                self.assertTrue(any("Need 2 ready reviewer" in n for n in notes_short))

    def test_blind_review_prompt_excludes_builder_identity_and_secret_leaks(self):
        prompt = build_blind_review_prompt(
            "Implement token validation",
            "diff --git a/app.py b/app.py\n+API_KEY=sk-1234567890abcdef1234567890abcdef\n+return True\n",
        )
        self.assertIn("VERDICT: APPROVED", prompt)
        self.assertNotIn("codex", prompt.lower())
        self.assertNotIn("openai", prompt.lower())
        self.assertNotIn("sk-1234567890abcdef", prompt)

    def test_blind_review_advisor_outage_marked_non_strike(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = _write_test_advisors_config(root / "advisors.json")
            with patch.dict(os.environ, {"TRIAD_NO_OVERLAY": "1", "TRIAD_STATE_DIR": str(root / "state"), "TRIAD_CIRCUIT_PATH": str(root / "circuit.json")}):
                clear_config_cache()
                res = run_blind_review(
                    {"name": "codex", "vendor": "openai"},
                    "Fix bug in app.py",
                    "diff --git a/app.py b/app.py\n+pass\n",
                    config_path=cfg,
                    readiness_fn=lambda a: (True, ""),
                    executor_fn=lambda adv, p, **kw: "[Claude Session Limit]: cooldown",
                )
                self.assertFalse(res["approved"])
                self.assertTrue(res["advisor_failure"])
                self.assertEqual(res["failure_kind"], "limit")


class TestStrikesAndDispatcherFlow(unittest.TestCase):
    def test_truncate_failure_summary_caps_at_120_lines(self):
        raw = "\n".join(f"line-{i}" for i in range(1, 220))
        capped = truncate_failure_summary(raw)
        lines = capped.splitlines()
        self.assertEqual(len(lines), MAX_FAILURE_SUMMARY_LINES)
        self.assertIn("truncated", lines[-1])

    def test_unverified_patches_never_touch_main_tree_and_two_strikes_logs_decision(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _init_temp_git_repo(root / "repo")
            state_dir = root / "state"
            log_path = root / "ACTIVITY_LOG.jsonl"
            circuit_path = root / "circuit.json"
            cfg = _write_test_advisors_config(root / "advisors.json")

            prompts_seen = []
            session_acquires = []

            def fake_builder(adv, prompt, *, worktree_path, **kwargs):
                prompts_seen.append(prompt)
                (Path(worktree_path) / "app.py").write_text("def greet():\n    return 'broken-change'\n", encoding="utf-8", newline="\n")
                return "edited app.py in worktree"

            def fake_acquire(*args, **kwargs):
                session_acquires.append(True)
                return nullcontext()

            env_patch = {
                "TRIAD_STATE_DIR": str(state_dir),
                "TRIAD_LOG_PATH": str(log_path),
                "TRIAD_CIRCUIT_PATH": str(circuit_path),
                "TRIAD_NO_OVERLAY": "1",
            }
            with patch.dict(os.environ, env_patch), \
                 patch("triad.router.advisor_is_ready", return_value=(True, "")), \
                 patch("triad.dispatcher.GLOBAL_MODEL_SESSION_LIMITER.acquire", side_effect=fake_acquire), \
                 patch("triad.blind_review.GLOBAL_MODEL_SESSION_LIMITER.acquire", side_effect=fake_acquire):
                clear_config_cache()
                long_err = "\n".join(f"test failure detail {i}" for i in range(180))
                opts = DispatchOptions(log_path=log_path)
                hooks = DispatchHooks(
                    docker_runner=_FakeDockerRunner(ok=False),
                    builder_executor=fake_builder,
                    gate_runner=lambda wt, **kw: (False, long_err),
                    review_executor=lambda adv, p, **kw: "VERDICT: APPROVED",
                    review_readiness_fn=lambda a: (True, ""),
                )
                result = run_builder_dispatch(
                    "Fix greet return value in app.py",
                    repo_path=repo,
                    containment="sandbox",
                    apply_verified=True,
                    config_path=cfg,
                    state_dir_override=state_dir,
                    options=opts,
                    hooks=hooks,
                )

                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], "stopped_by_strikes")
                self.assertEqual(result["strikes"], 2)
                self.assertFalse(result["applied"])
                self.assertTrue(result["decision_block_id"])

                self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "def greet():\n    return 'hello'\n")
                status_out = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, text=True, check=True)
                self.assertEqual(status_out.stdout.strip(), "")

                self.assertEqual(len(prompts_seen), 2)
                self.assertIn("Previous Strike 1 failure summary", prompts_seen[1])
                self.assertIn("truncated", prompts_seen[1])

                blocks = query_blocks(log_path=log_path, status="failed")
                self.assertEqual(len(blocks), 1)
                self.assertIn("NEEDS HUMAN", blocks[0]["reasoning"])
                self.assertEqual(len(session_acquires), 2)

                before_calls = len(prompts_seen)
                stopped_again = run_builder_dispatch(
                    "Fix greet return value in app.py",
                    repo_path=repo,
                    containment="sandbox",
                    apply_verified=True,
                    config_path=cfg,
                    state_dir_override=state_dir,
                    options=opts,
                    hooks=hooks,
                )
                self.assertEqual(stopped_again["status"], "stopped_by_strikes")
                self.assertEqual(len(prompts_seen), before_calls)

    def test_advisor_outages_do_not_consume_strikes_and_post_gate_healed_diff_is_promoted(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = _init_temp_git_repo(root / "repo")
            state_dir = root / "state"
            log_path = root / "ACTIVITY_LOG.jsonl"
            circuit_path = root / "circuit.json"
            cfg = _write_test_advisors_config(root / "advisors.json")

            call_count = {"builder": 0, "review": 0}
            diffs_seen_by_review = []

            def fake_builder(adv, prompt, *, worktree_path, **kwargs):
                call_count["builder"] += 1
                (Path(worktree_path) / "app.py").write_text("def greet():\n    return 'pre-heal'\n", encoding="utf-8", newline="\n")
                (Path(worktree_path) / "extra.txt").write_text("new file\n", encoding="utf-8", newline="\n")
                return "updated app.py and added extra.txt"

            def healing_gate(wt_path, **kwargs):
                # Gate self-heal fixes pre-heal -> healed in isolated worktree before passing.
                (Path(wt_path) / "app.py").write_text("def greet():\n    return 'hello world'\n", encoding="utf-8", newline="\n")
                return True, "self-healed in gate"

            def fake_review(adv, prompt, **kwargs):
                call_count["review"] += 1
                self.assertNotIn("codex", prompt.lower())
                diffs_seen_by_review.append(prompt)
                if call_count["review"] == 1:
                    return "[Claude Session Limit]: temporarily cooling down"
                return "VERDICT: REJECTED\napp.py:L2 Missing exclamation" if call_count["review"] == 2 else "VERDICT: APPROVED\nLGTM app.py:L2"

            env_patch = {
                "TRIAD_STATE_DIR": str(state_dir),
                "TRIAD_LOG_PATH": str(log_path),
                "TRIAD_CIRCUIT_PATH": str(circuit_path),
                "TRIAD_NO_OVERLAY": "1",
            }
            with patch.dict(os.environ, env_patch), \
                 patch("triad.router.advisor_is_ready", return_value=(True, "")):
                clear_config_cache()
                for k in ("limit", "timeout", "empty", "error"):
                    out = record_task_strike(repo, "Update greet output", kind=k, summary="transient", state_dir_override=state_dir)
                    self.assertFalse(out["counted"])
                    self.assertEqual(out["strikes"], 0)

                opts = DispatchOptions(log_path=log_path)
                hooks = DispatchHooks(
                    docker_runner=_FakeDockerRunner(ok=False),
                    builder_executor=fake_builder,
                    gate_runner=healing_gate,
                    review_executor=fake_review,
                    review_readiness_fn=lambda a: (True, ""),
                )

                limit_res = run_builder_dispatch(
                    "Update greet output",
                    repo_path=repo,
                    containment="sandbox",
                    apply_verified=True,
                    config_path=cfg,
                    state_dir_override=state_dir,
                    options=opts,
                    hooks=hooks,
                )
                self.assertFalse(limit_res["ok"])
                self.assertEqual(limit_res["status"], "reviewer_unavailable")
                self.assertEqual(get_task_strike(repo, "Update greet output", state_dir_override=state_dir)["strikes"], 0)
                self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "def greet():\n    return 'hello'\n")

                if circuit_path.exists():
                    circuit_path.unlink()
                win_res = run_builder_dispatch(
                    "Update greet output",
                    repo_path=repo,
                    containment="sandbox",
                    apply_verified=True,
                    config_path=cfg,
                    state_dir_override=state_dir,
                    options=opts,
                    hooks=hooks,
                )
                self.assertTrue(win_res["ok"], win_res)
                self.assertEqual(win_res["status"], "applied")
                self.assertTrue(win_res["applied"])
                # Blind reviewer and promoted main workspace received the POST-gate self-healed diff.
                self.assertIn("hello world", diffs_seen_by_review[-1])
                self.assertNotIn("pre-heal", diffs_seen_by_review[-1])
                self.assertIn("hello world", (repo / "app.py").read_text(encoding="utf-8"))
                self.assertEqual((repo / "extra.txt").read_text(encoding="utf-8"), "new file\n")
                self.assertEqual(list_task_strikes(state_dir_override=state_dir), [])

    def test_extract_worktree_diff_includes_untracked_files(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_temp_git_repo(Path(td) / "repo")
            (repo / "new_mod.py").write_text("VALUE = 42\n", encoding="utf-8", newline="\n")
            diff = extract_worktree_diff(repo)
            self.assertIn("new_mod.py", diff)
            self.assertIn("VALUE = 42", diff)

    def test_worktree_gate_timeout_returns_failure_tuple(self):
        with tempfile.TemporaryDirectory() as td:
            repo = _init_temp_git_repo(Path(td) / "repo")
            (repo / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8", newline="\n")
            with patch(
                "triad.dispatcher.subprocess.run",
                side_effect=[subprocess.CompletedProcess(["git"], 0), subprocess.TimeoutExpired(["py"], 60)],
            ):
                ok, msg = _run_worktree_gate(repo)
            self.assertFalse(ok)
            self.assertIn("Gate timed out", msg)

    def test_cli_execute_invokes_dispatcher(self):
        buf = io.StringIO()
        sample = {
            "ok": True,
            "status": "verified",
            "strikes": 0,
            "applied": False,
            "builder": "codex",
            "vendor": "openai",
            "lane": "coding",
            "containment": "sandbox",
            "summary": "Verified in isolated worktree",
        }
        with patch("triad.dispatcher.run_builder_dispatch", return_value=sample) as mock_run, \
             redirect_stdout(buf):
            cmd_dispatch(SimpleNamespace(
                prompt=["fix", "app.py"],
                dry_run=False,
                execute=True,
                json=True,
                lane="coding",
                role="builder",
                strike=0,
                context="",
                context_file="",
                files=None,
                tokens=None,
                probe=False,
                config=None,
                apply_verified=True,
                containment="sandbox",
                ref="HEAD",
                max_gate_retries=1,
                log_path=None,
            ))
        self.assertTrue(mock_run.called)
        self.assertEqual(json.loads(buf.getvalue())["status"], "verified")


@pytest.mark.parametrize("containment", ["sandbox", "auto", "docker"])
def test_cli_execute_containment_with_no_registered_docker_profile(tmp_path, monkeypatch, capsys, containment):
    repo = _init_temp_git_repo(tmp_path / "repo")
    cfg = _write_test_advisors_config(tmp_path / "advisors.json")
    data = json.loads(cfg.read_text(encoding="utf-8"))
    data["advisors"][0]["role_overrides"]["builder"]["docker_profile"] = "unregistered-builder"
    cfg.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("TRIAD_NO_OVERLAY", "1")
    monkeypatch.setenv("TRIAD_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("TRIAD_CIRCUIT_PATH", str(tmp_path / "circuit.json"))
    clear_config_cache()

    def edit_worktree(advisor, prompt, *, role, worktree_dir, **kwargs):
        assert advisor["name"] == "codex"
        assert role == "builder"
        assert worktree_dir != repo
        (worktree_dir / "app.py").write_text("def greet():\n    return 'world'\n", encoding="utf-8")
        return "Edited app.py"

    args = SimpleNamespace(prompt=["Fix", "app.py"], execute=True, json=True, lane="coding", config=cfg, containment=containment)
    with patch("triad.router.advisor_is_ready", return_value=(True, "")), \
         patch("triad.dispatcher.GLOBAL_MODEL_SESSION_LIMITER.acquire", side_effect=lambda **kw: nullcontext()), \
         patch("triad.dispatcher._execute_single_advisor_raw", side_effect=edit_worktree) as sandbox, \
         patch("triad.dispatcher._run_worktree_gate", return_value=(True, "")), \
         patch("triad.dispatcher.run_blind_review", return_value={"advisor_failure": False, "approved": True}), \
         patch("triad.dispatcher.DockerRunner.available", return_value=(True, "ok")) as docker_probe:
        if containment == "sandbox":
            with patch("triad.dispatcher.DockerRunner", side_effect=AssertionError("sandbox touched Docker")) as runner:
                cmd_dispatch(args)
                runner.assert_not_called()
        elif containment == "docker":
            with pytest.raises(SystemExit) as exc:
                cmd_dispatch(args)
            assert exc.value.code == 1
        else:
            cmd_dispatch(args)

        result = json.loads(capsys.readouterr().out)
        docker_probe.assert_not_called()
        assert result["strikes"] == 0
        assert result["applied"] is False
        if containment == "docker":
            sandbox.assert_not_called()
            assert result["ok"] is False
            assert result["status"] == "no_contained_builder"
            assert "unregistered-builder" in result["summary"]
        else:
            sandbox.assert_called_once()
            assert result["ok"] is True
            assert result["status"] == "verified"
            assert result["containment"] == "sandbox"


if __name__ == "__main__":
    unittest.main()

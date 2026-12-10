"""Regression tests for the Gitar review findings on PRs #16-#18 and the vendored copy."""

# Tags: verification, review, protocol-contract
# Links: triad/verdicts.py, triad/dispatcher.py, triad/triad_engine.py
# Queries: "which builder bypass flags are banned", "which paths count as auth risk"

import argparse
import subprocess

import pytest

from triad import dispatcher, triad_engine
from triad.advisor_manager import SessionSlotUnavailable
from triad.dispatcher import ADVISOR_ERROR_STATUSES, classify_advisor_response
from triad.verdicts import classify_diff_risk


@pytest.mark.parametrize("path", ["app/urls.py", "AUTHORS", "src/author.py", "nlp/tokenizer.py", "docs/safeguard_docs.md", "bin/curls.sh"])
def test_lookalike_words_are_routine(path):
    assert classify_diff_risk([path], protected_paths=[])["high_risk"] is False


@pytest.mark.parametrize("path", [
    "src/auth.py", "api/gmail-oauth-callback.ts", "src/authMiddleware.ts", "lib/authentication/x.py",
    "app/permissions.py", "api/_tokens.ts", "pkg/route_guard.py", "api/JWTVerify.ts", "api/oauthcallback.ts",
    "billing/stripe_webhook.py", "src/payments.ts",
    "src/authmiddleware.ts", "lib/auth0.ts", "app/refreshtoken.py", "app/sessionstore.py",
    "api/stripewebhook.py", "api/jwtverify.ts",
    "api/JWTverify.ts", "src/JWTs.ts", "src/AUTHhandler.py", "src/OAUTHcallback.ts",
    "src/SESSIONstore.ts", "lib/RLSpolicy.ts", "app/SECRETstore.py", "src/APITOKENs.ts", "api/_urlSafety.ts",
])
def test_security_and_billing_paths_stay_high_risk(path):
    assert classify_diff_risk([path], protected_paths=[])["high_risk"] is True


@pytest.mark.parametrize("flags", [
    ["--dangerously-bypass-approvals-and-sandbox"],
    ["--permission-mode", "bypassPermissions"],
    ["--permission-mode=bypassPermissions"],
    ["-s", "danger-full-access"],
    ["--sandbox=danger-full-access"],
    ["-c", "sandbox_mode=danger-full-access"],
])
def test_vendor_bypass_flags_are_banned(flags):
    assert dispatcher._extract_banned_flag(["-s", "workspace-write", *flags])


def test_ordinary_permission_mode_is_allowed():
    assert dispatcher._extract_banned_flag(["--permission-mode", "acceptEdits"]) is None


def test_busy_session_slots_become_an_advisor_error(monkeypatch, tmp_path):
    def busy(timeout=None):
        raise SessionSlotUnavailable("both slots busy")

    monkeypatch.setattr(dispatcher.GLOBAL_MODEL_SESSION_LIMITER, "acquire", busy)
    out = dispatcher._invoke_builder_backend({}, "p", tmp_path, "sandbox", "standard", 1, dispatcher.DispatchHooks())
    assert out.startswith("[Error: session slot unavailable")
    assert classify_advisor_response(out) in ADVISOR_ERROR_STATUSES


@pytest.mark.parametrize("command", ["gate", "auto"])
def test_cli_submodule_flags_parse(command):
    extra = ["do it"] if command == "auto" else []
    args = triad_engine.build_parser().parse_args(
        [command, *extra, "--worktree", "--init-submodules", "--allow-file-protocol"]
    )
    assert args.init_submodules is True
    assert args.allow_file_protocol is True


def test_worktree_run_passes_submodule_flags_through(monkeypatch, tmp_path):
    seen = {}

    class Stop(Exception):
        pass

    def fake_isolated_worktree(*_a, **kwargs):
        seen.update(kwargs)
        raise Stop

    real_lazy = triad_engine._lazy
    fakes = {
        "isolated_worktree": fake_isolated_worktree,
        "sanitize_worktree_env": lambda env, *a: env,
        "clean_git_env": lambda **_k: {},
    }
    monkeypatch.setattr(triad_engine, "_lazy", lambda name: fakes.get(name) or real_lazy(name))
    monkeypatch.setattr(triad_engine, "_check_apply_verified_safety", lambda *a: None)
    monkeypatch.setattr(
        triad_engine, "_resolve_isolated_worktree_plan",
        lambda *a: (None, None, "a" * 40, False, None),
    )
    args = argparse.Namespace(init_submodules=True, allow_file_protocol=True, apply_verified=False)
    with pytest.raises(Stop):
        triad_engine._run_in_isolated_worktree(
            args, None, repo_root=tmp_path, prefix="t", require_index=False, runner=None,
            error_label="e", phase_label="p", nm_phase_label="n", enforce_clean_explicit_ref=False,
            pause_commit_after_apply=False, notify_async=False,
        )
    assert seen["init_submodules"] is True
    assert seen["allow_file_protocol"] is True


def test_git_failure_becomes_a_structured_attempt_failure(monkeypatch):
    def boom(**_kwargs):
        raise subprocess.CalledProcessError(128, ["git", "diff"], stderr=b"bad object")

    monkeypatch.setattr(dispatcher, "_run_single_builder_attempt", boom)
    result = dispatcher._run_builder_attempt_safely()
    assert result["ok"] is False
    assert result["advisor_failure"] is True
    assert "bad object" in result["summary"]


def test_worktree_runtime_error_is_structured_too(monkeypatch):
    def boom(**_kwargs):
        raise RuntimeError("Failed to create git worktree")

    monkeypatch.setattr(dispatcher, "_run_single_builder_attempt", boom)
    assert dispatcher._run_builder_attempt_safely()["advisor_failure"] is True


def test_worktree_failure_stops_dispatch_with_the_real_error(monkeypatch, tmp_path):
    for args in (["init", "-q"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "i"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    attempts = []

    def boom(**_kwargs):
        attempts.append(1)
        raise RuntimeError("Failed to create git worktree: bad ref")

    monkeypatch.setattr(dispatcher, "_run_single_builder_attempt", boom)
    monkeypatch.setattr(
        dispatcher, "_select_contained_builder",
        lambda *a, **k: ({"name": "codex"}, "sandbox", []),
    )
    state_ctx = dispatcher.run_builder_dispatch("p", repo_path=tmp_path, state_dir_override=tmp_path / "state")
    assert state_ctx["status"] == "worktree_failed"
    assert "bad ref" in state_ctx["summary"]
    assert len(attempts) == 1


def test_busy_slot_does_not_trip_the_builder_circuit(monkeypatch):
    recorded = []
    monkeypatch.setattr(dispatcher, "record_failure", lambda *a, **k: recorded.append(a))
    dispatcher._record_builder_circuit(
        {"name": "codex"}, "timeout", "[Error: session slot unavailable: both slots busy]",
    )
    assert recorded == []
    dispatcher._record_builder_circuit({"name": "codex"}, "timeout", "[Error: timed out]")
    assert len(recorded) == 1

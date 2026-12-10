"""Regression tests for the Gitar review findings on PRs #16-#18 and the vendored copy."""

# Tags: verification, review, protocol-contract
# Links: triad/verdicts.py, triad/dispatcher.py, triad/triad_engine.py
# Queries: "which builder bypass flags are banned", "which paths count as auth risk"

import subprocess

import pytest

from triad import dispatcher
from triad.advisor_manager import SessionSlotUnavailable
from triad.verdicts import classify_diff_risk


@pytest.mark.parametrize("path", ["app/urls.py", "AUTHORS", "src/author.py", "nlp/tokenizer.py", "docs/safeguard_docs.md", "bin/curls.sh"])
def test_lookalike_words_are_routine(path):
    assert classify_diff_risk([path], protected_paths=[])["high_risk"] is False


@pytest.mark.parametrize("path", [
    "src/auth.py", "api/gmail-oauth-callback.ts", "src/authMiddleware.ts", "lib/authentication/x.py",
    "app/permissions.py", "api/_tokens.ts", "pkg/route_guard.py", "api/JWTVerify.ts", "api/oauthcallback.ts",
    "billing/stripe_webhook.py", "src/payments.ts",
])
def test_security_and_billing_paths_stay_high_risk(path):
    assert classify_diff_risk([path], protected_paths=[])["high_risk"] is True


@pytest.mark.parametrize("flags", [
    ["--dangerously-bypass-approvals-and-sandbox"],
    ["--permission-mode", "bypassPermissions"],
    ["--permission-mode=bypassPermissions"],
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


def test_git_failure_becomes_a_structured_attempt_failure(monkeypatch):
    def boom(**_kwargs):
        raise subprocess.CalledProcessError(128, ["git", "diff"], stderr=b"bad object")

    monkeypatch.setattr(dispatcher, "_run_single_builder_attempt", boom)
    result = dispatcher._run_builder_attempt_safely()
    assert result["ok"] is False
    assert result["failure_kind"] == "gate_failed"
    assert "bad object" in result["summary"]

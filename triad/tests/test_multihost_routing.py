"""Acceptance tests for independent host routing, breakers, guardrails and telemetry."""

# Tags: advisor, failover, test-fixture
# Links: triad/advisor_manager.py, triad/circuit.py, triad/competition.py, triad/guard.py
# Queries: "where are multi-host routing acceptance tests"

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import Barrier, Lock, local
from time import sleep

import pytest

from triad import advisor_manager as am, circuit, competition, dispatcher, router
from triad.blind_review import select_blind_reviewers
from triad.cli import doctor
from triad.guard import GLOBAL_DENY_ENV, SCHEMA_VERSION_CURRENT, check_advisor_zero_payg
from triad.procutil import advisor_limit_class, classify_advisor_response, explicit_host_error, scan_advisor_limit


@pytest.fixture
def env(tmp_path, monkeypatch):
    state = tmp_path / "state"
    home = tmp_path / "home"
    overlay = home / ".agents" / "triad" / "advisors.local.json"
    overlay.parent.mkdir(parents=True)
    monkeypatch.setattr(am.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("TRIAD_STATE_DIR", str(state))
    monkeypatch.setenv("TRIAD_CIRCUIT_PATH", str(state / "circuit_state.json"))
    monkeypatch.setenv("TRIAD_CIRCUIT", "1")
    monkeypatch.setenv("TRIAD_TELEMETRY", "1")
    monkeypatch.setenv("TRIAD_NO_OVERLAY", "0")
    monkeypatch.setenv("TRIAD_ALLOW_MOCK", "0")
    monkeypatch.setenv("TRIAD_RESPONSE_CACHE", "0")
    monkeypatch.setattr(am, "_lookup_cached_advisor_response", lambda *a: (None, None))
    monkeypatch.setattr(am.GLOBAL_MODEL_SESSION_LIMITER, "_slot_dir", tmp_path / "slots")
    for name in ("LIMIT", "RATE_LIMIT", "WEEKLY_LIMIT", "ERROR", "TIMEOUT"):
        monkeypatch.delenv(f"TRIAD_CIRCUIT_{name}_SECONDS", raising=False)
    return tmp_path / "advisors.json", overlay, state / "logs" / "advisor_calls.jsonl"


def _tracked():
    return json.loads(am.DEFAULT_CONFIG_PATH.read_text(encoding="utf-8"))


def _script(text, rc=0):
    stream = "stderr" if rc else "stdout"
    return ["-c", f"import sys; print({text!r}, file=sys.{stream}); sys.exit({rc})"]


def _config(env, *, primary=None, alternate=None, native=None, codex=None):
    path, _, _ = env
    cfg = _tracked()
    cfg["advisors"] = [a for a in cfg["advisors"] if a["name"] in {"claude", "codex", "antigravity"}]
    options = {"claude": primary, "antigravity": native, "codex": codex}
    for host in cfg["advisors"]:
        name = host["name"]
        host.update(binary_path=sys.executable, fallback_binary=None, input_mode="stdin", output_mode="stdout",
                    execution_flags=options[name] or _script(f"{name} OK"))
        if name == "antigravity" and alternate:
            host["routes"][1]["execution_flags"] = alternate
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return cfg


def _enable(env, *, pool="pool_fixture_independent", zero=True, tos=True, route_changes=None, host_changes=None):
    _, overlay, _ = env
    row = dict(route_id="antigravity:claude", model="fixture-claude", model_flag="--model", quota_pool=pool,
               enabled=True, zero_payg_verified=zero, tos_automation_verified=tos)
    row.update(route_changes or {})
    overlay.write_text(json.dumps({"schema_version": 4, "advisors": [
        {"name": "antigravity", **(host_changes or {}), "routes": [row]},
    ]}), encoding="utf-8")


def _rows(env):
    return [json.loads(line) for line in env[2].read_text(encoding="utf-8").splitlines()]


def _query(env, name="auto", **kwargs):
    return am.query_configured_advisor(name, "Review fixture", config_path=env[0], timeout=10, **kwargs)


@pytest.mark.parametrize("track_circuit", [True, False])
def test_1_shared_pool_is_skipped_within_call_and_before_next_readiness_probe(env, monkeypatch, track_circuit):
    _config(env, primary=_script("session limit", 1), alternate=_script("SHARED ROUTE MUST NOT RUN"))
    _enable(env, pool="pool_claude_default")
    seen = []
    original = am.advisor_is_ready

    def ready(adv):
        seen.append(adv["route_id"])
        return original(adv)

    monkeypatch.setattr(am, "advisor_is_ready", ready)
    assert "codex OK" in _query(env, track_circuit=track_circuit, requested_family="claude")
    assert [r["route_id"] for r in _rows(env)] == ["claude:claude", "codex:codex"]
    assert _rows(env)[-1]["skipped_pools"] == ["pool_claude_default"]
    assert _rows(env)[-1]["failover_tier"] == "tier2_cross_family"
    assert circuit.is_pool_open("pool_claude_default") is track_circuit
    if track_circuit:
        seen.clear()
        assert "codex OK" in _query(env)
        assert "claude:claude" not in seen and "antigravity:claude" not in seen
        assert _rows(env)[-1]["attempt"] == 1
        assert _rows(env)[-1]["failover_tier"] == "tier2_cross_family"
        assert _rows(env)[-1]["skipped_pools"] == ["pool_claude_default"]


@pytest.mark.parametrize("kind", ["rate_limit", "session_limit"])
def test_2_breaker_is_route_and_pool_scoped_not_host_scoped(env, kind):
    _config(env)
    _enable(env)
    circuit.record_failure("antigravity:claude", kind, quota_pool="pool_fixture_independent")
    result = _query(env, requested_family="gemini")
    assert "antigravity OK" in result
    assert [r["route_id"] for r in _rows(env)] == ["antigravity:gemini"]
    state = circuit.snapshot_circuits()
    assert state["routes"]["antigravity:claude"]["state"] == "open"
    assert state["routes"]["antigravity:gemini"]["state"] == "closed"
    assert state["advisors"]["antigravity"]["state"] == "closed"


def test_2_pool_opening_while_waiting_for_a_slot_skips_the_spawn(env, monkeypatch):
    _config(env, primary=_script("DO NOT DISPATCH"), alternate=_script("DO NOT DISPATCH"))
    _enable(env, pool="pool_claude_default")
    original = am.GLOBAL_MODEL_SESSION_LIMITER.acquire
    tripped = False

    @contextmanager
    def acquire_and_trip(**kwargs):
        nonlocal tripped
        with original(**kwargs):
            if not tripped:
                circuit.record_failure("other:claude", "session_limit", quota_pool="pool_claude_default")
                tripped = True
            yield

    monkeypatch.setattr(am.GLOBAL_MODEL_SESSION_LIMITER, "acquire", acquire_and_trip)
    assert "codex OK" in _query(env)
    (row,) = _rows(env)
    assert row["attempt"] == 1 and row["route_id"] == "codex:codex"
    assert row["skipped_pools"] == ["pool_claude_default"]


def test_3_cooldowns_are_monotonic_and_reset_is_capped(env, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(circuit.time, "time", lambda: now)
    for kind, seconds in (("rate_limit", 300), ("session_limit", 1800), ("weekly_limit", 21600)):
        route_id, pool = f"{kind}:claude", f"pool_{kind}"
        circuit.record_failure(route_id, kind, quota_pool=pool)
        snapshot = circuit.snapshot_circuits()
        assert snapshot["routes"][route_id]["until"] == now + seconds
        if kind == "rate_limit":
            assert pool not in snapshot["pools"]
        else:
            assert snapshot["pools"][pool]["until"] == now + seconds
    circuit.record_failure("weekly_limit:claude", "weekly_limit", quota_pool="pool_weekly_limit", reset_at=now + 999_999)
    for kind in ("error", "rate_limit"):
        now += 10
        circuit.record_failure("weekly_limit:claude", kind, quota_pool="pool_weekly_limit")
    for section, key in (("routes", "weekly_limit:claude"), ("pools", "pool_weekly_limit")):
        row = circuit.snapshot_circuits()[section][key]
        assert row["limit_class"] == "weekly_limit"
        assert row["until"] == 1_800_604_800
        assert row["reset_at_source"] == "parsed_reset_at"
    for kind, seconds in (("error", 45), ("timeout", 90), ("empty", 45)):
        key = f"{kind}:claude"
        circuit.record_failure(key, kind)
        assert not circuit.is_circuit_open(key)
        circuit.record_failure(key, kind)
        assert circuit.circuit_remaining(key) == seconds


def test_3_legacy_state_is_read_only_until_mutation_and_preserves_call_order(env, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(circuit.time, "time", lambda: now)
    path = circuit.circuit_state_path()
    path.parent.mkdir(parents=True)
    stamps = {"last_failure": now - 20, "last_failure_start": now - 25, "last_success": now - 40,
              "last_success_start": now - 50, "last_call_start": now - 25}
    v1 = {"claude": {"state": "open", "reason": "limit", "failures": 1, "until": now + 40,
                     "until_iso": "legacy-iso", **stamps}}
    path.write_text(json.dumps(v1), encoding="utf-8")
    first = circuit.snapshot_circuits()
    assert circuit.snapshot_circuits() == first
    assert json.loads(path.read_text(encoding="utf-8")) == v1
    assert first["advisors"]["claude"]["remaining_seconds"] == 40
    assert first["routes"]["claude:claude"]["limit_class"] == "session_limit"
    assert first["pools"]["pool_claude_default"]["tripped_by"] == "claude:claude"
    circuit.record_success("claude:claude", call_start_time=now - 30)
    circuit.record_failure("claude:claude", "error", call_start_time=now - 60)
    assert json.loads(path.read_text(encoding="utf-8")) == v1
    circuit.record_success("codex:codex")
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["schema_version"] == 2
    assert "claude" not in persisted
    for key, stamp in stamps.items():
        assert persisted["routes"]["claude:claude"][key] == stamp
    assert persisted["pools"]["pool_claude_default"]["until"] == now + 40
    assert circuit.snapshot_circuits()["routes"]["claude:claude"] == first["routes"]["claude:claude"]


@pytest.mark.parametrize(("message", "expected"), [("quota exceeded", "session_limit"), ("credits exhausted", "weekly_limit")])
def test_4_host_patterns_match_line_fourteen_on_nonzero_exit_only(env, message, expected):
    body = "banner\n" * 13 + message
    _config(env, alternate=_script(body, 1), native=_script(f"[Rate limit] needs handling in this review.\n{body}"))
    _enable(env)
    result = _query(env, "antigravity:claude")
    assert classify_advisor_response(result) == "limit"
    assert advisor_limit_class(result) == expected
    assert circuit.is_circuit_open("antigravity:claude", "pool_fixture_independent")
    assert circuit.is_pool_open("pool_fixture_independent")
    assert circuit.snapshot_circuits()["routes"]["antigravity:claude"]["failures"] == 1
    good = _query(env, "antigravity:gemini")
    assert classify_advisor_response(good) == "ok"
    assert not circuit.is_circuit_open("antigravity:gemini")
    assert [(r["status"], r["limit_class"]) for r in _rows(env)] == [("limit", expected), ("ok", None)]


def test_4_severity_reset_and_line_budget(env, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(circuit.time, "time", lambda: now)
    reset = datetime.fromtimestamp(now + 999_999, timezone.utc).isoformat()
    msg = f"429\nquota exceeded\ncredits exhausted; try again at {reset}"
    _config(env, primary=_script(msg, 1), alternate=_script(msg, 1))
    _enable(env)
    assert advisor_limit_class(_query(env, "claude")) == "rate_limit"  # the AGY-only message is not a Claude rule
    assert advisor_limit_class(_query(env, "antigravity:claude")) == "weekly_limit"
    assert circuit.circuit_remaining("antigravity:claude") == 604800
    rules = _tracked()["limit_patterns"]["agy-cli"]
    assert scan_advisor_limit(1, "banner\n" * 20 + "credits exhausted", "", rules) == (None, None)
    assert scan_advisor_limit(0, "credits exhausted", "quota exceeded", rules) == (None, None)
    envelope = '{"type":"result","is_error":true,"result":"credits exhausted"}'
    assert not explicit_host_error(envelope, rules)
    opted_in = {**rules, "error_envelope": "claude_json_result"}
    assert explicit_host_error(envelope, opted_in)
    assert scan_advisor_limit(0, "", envelope, opted_in, host_error=True) == ("weekly_limit", None)


def test_5_pair_judge_and_blind_review_use_model_vendor(env, monkeypatch):
    _config(env)
    _enable(env, route_changes={"strengths": {"coding": 1, "judge": 1}})
    hosts = am.get_advisors(env[0])
    hosts.append({"name": "third", "vendor": "third-vendor", "billing": "local", "roles": ["reviewer"],
                  "priority": 8, "strengths": {"coding": 0.6, "judge": 0.65}})
    monkeypatch.setattr(competition, "get_advisors", lambda **kwargs: hosts)
    pair, ok = competition.select_competition_pair(("claude:claude", "antigravity:claude"), builder_vendor="Anthropic")
    assert ok and pair == ("codex", "antigravity")
    assert competition.select_judge(pair, builder_vendor="anthropic") == "third"
    assert competition.select_judge(("claude:claude", "codex")) == "antigravity"  # Gemini, not Claude via AGY
    peer_pair, ok = competition.select_competition_pair(("claude", "antigravity:claude"))
    assert ok and peer_pair == ("claude", "codex")
    reviewers, _ = select_blind_reviewers({"vendor": "google", "model_vendor": "anthropic"}, advisors=hosts)
    assert reviewers[0]["route_id"] == "codex:codex"
    assert "codex OK" in _query(env, role="reviewer", builder_vendor="anthropic")


@pytest.mark.parametrize(("zero", "tos"), [(False, True), (True, False), ("true", True)])
def test_6_alternate_requires_both_explicit_verifications(env, zero, tos):
    _config(env, primary=_script("session limit", 1), alternate=_script("UNVERIFIED ROUTE MUST NOT RUN"))
    _enable(env, zero=zero, tos=tos)
    assert "codex OK" in _query(env)
    assert "explicit zero-PAYG and ToS" in _query(env, "antigravity:claude")
    assert [r["route_id"] for r in _rows(env)] == ["claude:claude", "codex:codex"]


def test_6_overlay_denials_are_unioned_and_model_is_passed_to_cli(env, monkeypatch):
    denied = [*GLOBAL_DENY_ENV, "FIXTURE_HOST_KEY", "FIXTURE_BASE_ROUTE_KEY", "FIXTURE_LOCAL_ROUTE_KEY"]
    script = ["-c", "import json,os,sys; print(json.dumps([sys.argv[1:], sorted(k for k in " + repr(denied) + " if k in os.environ)]))"]
    cfg = _config(env, alternate=script)
    agy = next(a for a in cfg["advisors"] if a["name"] == "antigravity")
    agy["routes"][1]["deny_env"].append("FIXTURE_BASE_ROUTE_KEY")
    env[0].write_text(json.dumps(cfg), encoding="utf-8")
    _enable(env, host_changes={"deny_env": ["FIXTURE_HOST_KEY"]}, route_changes={"deny_env": ["FIXTURE_LOCAL_ROUTE_KEY"]})
    for name in denied:
        monkeypatch.setenv(name, "fixture-value")
    monkeypatch.setenv("TRIAD_ANTIGRAVITY_ALLOW_API_KEY", "1")
    monkeypatch.setenv("TRIAD_ANTIGRAVITY_ALLOW_BASE_URL", "1")
    merged = next(a for a in am.load_config(env[0])["advisors"] if a["name"] == "antigravity")
    assert {"GEMINI_API_KEY", "FIXTURE_HOST_KEY"} <= set(merged["deny_env"])
    assert {"ANTHROPIC_API_KEY", "FIXTURE_BASE_ROUTE_KEY", "FIXTURE_LOCAL_ROUTE_KEY"} <= set(merged["routes"][1]["deny_env"])
    argv, leaked = json.loads(_query(env, "antigravity:claude"))
    assert argv == ["--model", "fixture-claude"]
    assert leaked == []
    assert not check_advisor_zero_payg(am.get_active_advisor("antigravity:claude", env[0]), model="openrouter/fixture")[0]


def test_6_tracked_placeholders_and_v3_normalization(env):
    cfg = _tracked()
    assert cfg["schema_version"] == SCHEMA_VERSION_CURRENT == 4
    alternates = [(host, route) for host in cfg["advisors"] for route in host.get("routes", [])
                  if host["name"] != "claude" and route["model_family"] == "claude"]
    assert alternates
    for _, route in alternates:
        assert route["enabled"] is False and route["model"] is None
        assert route["zero_payg_verified"] is False and route["tos_automation_verified"] is False
        assert route["quota_pool"].endswith("_unverified")
        assert set(route) <= {"route_id", "display_name", "model_family", "model_vendor", "quota_pool", "model",
                              "priority", "deny_env", "zero_payg_verified", "tos_automation_verified", "enabled", "notes"}
    assert all(set(host.get("env", {})) <= {"PYTHONIOENCODING"} for host in cfg["advisors"])
    assert {host.get("model") for host in cfg["advisors"]} <= {None, "qwen3:1.7b"}  # stable bundled default only
    env[0].write_text(json.dumps({"schema_version": 3, "advisors": [{"name": "old", "vendor": "old-vendor"}]}), encoding="utf-8")
    legacy = am.load_config(env[0], include_overlay=False)
    assert legacy["schema_version"] == 3
    assert legacy["advisors"][0]["routes"] == [{"route_id": "old:old", "host": "old", "host_vendor": "old-vendor",
                                                 "model_vendor": "old-vendor", "model_family": "old", "quota_pool": "pool_old_default"}]


def test_7_deterministic_tiers_and_full_telemetry(env):
    _config(env, primary=_script("session limit", 1), alternate=_script("429 Too Many Requests", 1))
    _enable(env)
    assert "codex OK" in _query(env, task="architecture", role="reviewer")
    rows = _rows(env)
    fields = ("route_id", "host", "host_vendor", "model_vendor", "model_family", "quota_pool", "limit_class", "failover_tier", "skipped_pools")
    assert [tuple(row[k] for k in fields) for row in rows] == [
        ("claude:claude", "claude-cli", "anthropic", "anthropic", "claude", "pool_claude_default", "session_limit", "primary", []),
        ("antigravity:claude", "agy-cli", "google", "anthropic", "claude", "pool_fixture_independent", "rate_limit", "tier1_same_family", ["pool_claude_default"]),
        ("codex:codex", "codex", "openai", "openai", "codex", "pool_codex_default", None, "tier2_cross_family", ["pool_claude_default"]),
    ]
    assert [row["attempt"] for row in rows] == [1, 2, 3]
    assert len({row["parent_call_id"] for row in rows}) == 1 and rows[0]["parent_call_id"]
    assert [row["status"] for row in rows] == ["limit", "limit", "ok"]
    assert rows[1]["model"] == "fixture-claude"
    assert all(row["lane"] == "architecture" and row["role"] == "reviewer" for row in rows)


def test_7_global_session_cap_wraps_live_attempts_in_both_tiers(env, monkeypatch):
    _config(env)
    _enable(env)
    original = am.GLOBAL_MODEL_SESSION_LIMITER.acquire
    assert am.GLOBAL_MODEL_SESSION_LIMITER.max_concurrent == 2
    held = local()
    lock = Lock()
    first_two = Barrier(2)
    start = Barrier(3)
    attempts = []
    active = peak = 0

    @contextmanager
    def tracked_slot(**kwargs):
        with original(**kwargs):
            held.value = True
            yield
            held.value = False

    def fake_live(adv, *args, **kwargs):
        nonlocal active, peak
        assert held.value
        with lock:
            attempts.append(adv["_failover_tier"])
            active += 1
            peak = max(peak, active)
            first = len(attempts) <= 2
        try:
            if first:
                first_two.wait(timeout=8)
            sleep(0.01)
            return "ok" if adv["model_family"] == "codex" else "[Error: unavailable]"
        finally:
            with lock:
                active -= 1

    def call():
        start.wait(timeout=8)
        return _query(env, track_circuit=False)

    monkeypatch.setattr(am.GLOBAL_MODEL_SESSION_LIMITER, "acquire", tracked_slot)
    monkeypatch.setattr(am, "_execute_single_advisor_raw", fake_live)
    with ThreadPoolExecutor(max_workers=3) as executor:
        results = list(executor.map(lambda _: call(), range(3)))
    assert all(result.endswith("ok") for result in results)
    assert active == 0 and peak == 2
    assert sorted(attempts) == sorted(["primary", "tier1_same_family", "tier2_cross_family"] * 3)


@pytest.mark.parametrize("backend", ["sandbox", "docker"])
def test_f1_f7_f9_f10_builder_weekly_limit_uses_native_route_pool_and_reset(env, monkeypatch, backend):
    now = datetime(2027, 1, 4, tzinfo=timezone.utc).timestamp()
    reset_at = datetime(2027, 1, 5, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(circuit.time, "time", lambda: now)
    message = "weekly limit; resets at 2027-01-05T00:00:00Z (UTC)"
    pool = "pool_fixture_builder"
    cfg = _config(env)
    codex = next(a for a in cfg["advisors"] if a["name"] == "codex")
    codex["docker_profile"] = "fixture"
    codex["role_overrides"]["builder"]["execution_flags"] = [
        "-c", f"import sys; print('  benign warning  ', file=sys.stderr); print({message!r}); sys.exit(1)",
    ]
    env[0].write_text(json.dumps(cfg), encoding="utf-8")
    env[1].write_text(json.dumps({"advisors": [{"name": "codex", "routes": [
        {"route_id": "codex:codex", "quota_pool": pool},
    ]}]}), encoding="utf-8")
    (builder,) = dispatcher._plan_builder_candidates({"selected": {"name": "codex"}}, env[0])

    @contextmanager
    def fixture_worktree(*_args, **_kwargs):
        yield env[0].parent

    class FixtureDockerRunner(dispatcher.DockerRunner):
        def has_profile(self, profile: str) -> bool:
            return profile == "fixture"

        def run(self, *, workspace, profile, timeout):
            assert workspace == env[0].parent and profile == "fixture" and timeout == 10
            return subprocess.CompletedProcess(["fixture"], 1, stdout=message, stderr="  benign warning  ")

    monkeypatch.setattr(dispatcher, "isolated_worktree", fixture_worktree)
    result = dispatcher._run_single_builder_attempt(
        repo_root=env[0].parent, ref="HEAD", builder=builder, backend=backend, prompt="fixture",
        context=None, prior_summary="", lane="coding", config_path=env[0],
        options=dispatcher.DispatchOptions(timeout=10), hooks=dispatcher.DispatchHooks(docker_runner=FixtureDockerRunner({})),
    )
    assert result["advisor_failure"] and result["failure_kind"] == "limit"
    assert result["summary"].endswith(f"benign warning\n{message}")
    snapshot = circuit.snapshot_circuits()
    for section, key in (("routes", "codex:codex"), ("pools", pool)):
        entry = snapshot[section][key]
        assert (entry["limit_class"], entry["until"], entry["reset_at_source"]) == (
            "weekly_limit", reset_at, "parsed_reset_at",
        )
    assert "pool_codex_default" not in snapshot["pools"]
    (row,) = _rows(env)
    fields = ("route_id", "host", "host_vendor", "model_vendor", "model_family", "quota_pool", "role", "limit_class")
    assert tuple(row[key] for key in fields) == ("codex:codex", "codex", "openai", "openai", "codex", pool, "builder", "weekly_limit")


def test_f1_native_callers_honor_pool_only_breaker(env, monkeypatch):
    agy = next(a for a in _tracked()["advisors"] if a["name"] == "antigravity")
    pool = "renamed_gemini"
    agy["routes"][0]["quota_pool"] = pool
    circuit.record_failure("other:gemini", "weekly_limit", quota_pool=pool)
    monkeypatch.setattr(competition, "get_advisors", lambda **_: [agy])
    for module in (competition, router, doctor):
        monkeypatch.setattr(module, "advisor_is_ready", lambda *_: pytest.fail("quota pool should block before readiness"))
    assert not competition._advisor_ready_by_name("antigravity")
    assert router._evaluate_candidate(agy, "long_context", "advisor", 0) == (None, "circuit open")
    assert not doctor._advisor_is_usable(agy, set(), {}, {}, {})


@pytest.mark.parametrize("second_host", [False, True])
def test_f2_f5_long_context_stays_on_tracked_gemini_with_two_overlay_routes(env, second_host):
    _config(env, alternate=_script("Claude must not win long-context ranking"))
    _enable(env)
    overlay = json.loads(env[1].read_text(encoding="utf-8"))
    if second_host:
        overlay["advisors"].append({"name": "gemini-cli", "vendor": "google", "model_family": "gemini",
                                    "billing": "local", "binary_path": sys.executable, "model": None, "priority": 0})
        env[1].write_text(json.dumps(overlay), encoding="utf-8")
        assert am.get_active_advisor("gemini-cli", env[0])["_alternate_route"]
    gemini = am.get_active_advisor("antigravity:gemini", env[0])
    assert gemini["model"] is None and not gemini["_alternate_route"]
    claude_via_agy = am.get_active_advisor("antigravity:claude", env[0])
    assert claude_via_agy["strengths"] == am.get_active_advisor("claude", env[0])["strengths"]
    assert "antigravity OK" in _query(env, task="long_context")
    assert [row["route_id"] for row in _rows(env)] == ["antigravity:gemini"]


def test_f2_alternate_uses_explicit_strengths_or_neutral_without_native_family():
    host = {"name": "host", "vendor": "host-vendor", "strengths": {"long_context": 1.0}, "routes": [
        {"route_id": "host:foreign", "model_family": "foreign", "model_vendor": "foreign-vendor"},
        {"route_id": "host:explicit", "model_family": "explicit", "model_vendor": "other-vendor",
         "strengths": {"long_context": 0.7}},
    ]}
    neutral, explicit = am.expand_advisor_routes([host])
    assert am._advisor_lane_strength(neutral, "long_context") == 0.5
    assert am._advisor_lane_strength(explicit, "long_context") == 0.7


def test_same_family_overlay_keeps_host_judge_exclusion(env):
    _config(env)
    env[1].write_text(json.dumps({"advisors": [{
        "name": "gemini-cli", "vendor": "google", "model_family": "gemini",
        "billing": "local", "strengths": {"judge": 0},
    }]}), encoding="utf-8")

    route = am.get_active_advisor("gemini-cli:gemini", env[0])
    assert route["_alternate_route"] and route["_native_route"]
    assert route["strengths"] == {"judge": 0}
    assert not am.advisor_can_judge(route)


@pytest.mark.parametrize("failure", ["returned", "raised"])
def test_f3_competition_tries_next_independent_judge(env, monkeypatch, failure):
    _config(env)
    hosts = am.get_advisors(env[0]) + [
        {"name": "top", "vendor": "top-vendor", "billing": "local", "strengths": {"judge": 1.0}},
        {"name": "builder", "vendor": "builder-vendor", "billing": "local", "strengths": {"judge": 1.1}},
        {"name": "overridden", "vendor": "other-vendor", "billing": "local", "strengths": {"judge": 1.2},
         "role_overrides": {"judge": {"model_vendor": "builder-vendor"}}},
    ]
    monkeypatch.setattr(competition, "get_advisors", lambda **_: hosts)
    monkeypatch.setattr(competition, "advisor_is_ready", lambda adv: (True, ""))
    attempts = []

    def query(name, _prompt, *, role=None, **kwargs):
        if role != "judge":
            return f"{name} review"
        attempts.append(name)
        assert kwargs["builder_vendor"] == "builder-vendor"
        if name == "top":
            if failure == "raised":
                raise RuntimeError("judge unavailable")
            return "[Error: judge unavailable]"
        return "Independent adjudication"

    monkeypatch.setattr(competition, "query_configured_advisor", query)
    result = competition.query_competition_council("fixture", builder_vendor="builder-vendor", allow_degraded_peer_judge=True)
    assert attempts == ["top", "antigravity"]
    assert (result["judge"], result["status"], result["quorum_met"]) == ("antigravity", "ok", True)
    assert result["synthesis"] == "Independent adjudication"


def test_competition_still_synthesizes_when_one_peer_times_out_at_deadline(env, monkeypatch):
    _config(env)
    monkeypatch.setattr(competition, "get_advisors", lambda **_: am.get_advisors(env[0]))
    monkeypatch.setattr(competition, "advisor_is_ready", lambda _: (True, ""))
    budgets = iter((120, 120, 0))  # Brief, concurrent pair, then judge.
    monkeypatch.setattr(competition, "_remaining_budget", lambda _: next(budgets))
    attempts = []

    def query(name, prompt, *, role=None, timeout, **_):
        if role == "judge":
            attempts.append((name, timeout, prompt))
            return "Synthesis from the surviving peer"
        if name == "codex":
            raise TimeoutError("peer timed out")
        return "Claude's surviving review"

    monkeypatch.setattr(competition, "query_configured_advisor", query)
    result = competition.query_competition_council("fixture")
    (judge, timeout, prompt), = attempts
    assert judge == result["judge"] == "antigravity"
    assert 30 <= timeout <= 90
    assert "Claude's surviving review" in prompt
    assert "peer timed out" in result["responses"]["codex"]
    assert result["synthesis"] == "Synthesis from the surviving peer"
    assert result["status"] == "degraded"


def test_competition_gives_top_judge_full_remainder_before_retry(env, monkeypatch):
    _config(env)
    hosts = am.get_advisors(env[0]) + [
        {"name": name, "vendor": name, "billing": "local", "strengths": {"judge": strength}}
        for name, strength in (("top", 1.0), ("second", 0.9))
    ]
    monkeypatch.setattr(competition, "get_advisors", lambda **_: hosts)
    monkeypatch.setattr(competition, "advisor_is_ready", lambda _: (True, ""))
    budgets = iter((120, 120, 60, 12))  # Brief, pair, first judge, retry.
    monkeypatch.setattr(competition, "_remaining_budget", lambda _: next(budgets))
    attempts = []

    def query(name, _prompt, *, role=None, timeout, **_):
        if role != "judge":
            return f"{name} review"
        attempts.append((name, timeout))
        return "[Error: judge unavailable]" if name == "top" else "Independent adjudication"

    monkeypatch.setattr(competition, "query_configured_advisor", query)
    result = competition.query_competition_council("fixture")
    judges, _ = competition._judge_candidates(("claude", "codex"), competition._competition_routes())
    assert judges == ["top", "second", "antigravity"]
    assert attempts == [("top", 60), ("second", 30)]
    assert (result["judge"], result["status"]) == ("second", "ok")


def test_f3_peer_override_defaults_off_stays_degraded_and_excludes_builder(env, monkeypatch):
    _config(env)
    hosts = am.get_advisors(env[0])
    monkeypatch.delenv("TRIAD_COMPETITION_DEGRADED_PEER_JUDGE", raising=False)
    monkeypatch.setattr(competition, "get_advisors", lambda **_: hosts)
    monkeypatch.setattr(competition, "advisor_is_ready", lambda adv: (adv["name"] != "third", ""))
    judges = []

    def query(name, _prompt, *, role=None, **kwargs):
        assert name != "antigravity"
        if role == "judge":
            judges.append(name)
            assert kwargs["builder_vendor"] == "google"
            return "Peer adjudication"
        return f"{name} review"

    monkeypatch.setattr(competition, "query_configured_advisor", query)
    strict = competition.query_competition_council("fixture", builder_vendor="google")
    assert strict["status"] == "error" and "No independent judge" in strict["synthesis"] and not judges
    monkeypatch.setenv("TRIAD_COMPETITION_DEGRADED_PEER_JUDGE", "1")
    degraded = competition.query_competition_council("fixture", builder_vendor="google")
    assert judges == ["claude"] and degraded["judge"] == "claude"
    assert degraded["status"] == "degraded" and degraded["degraded_peer_judge"]
    assert not degraded["quorum_met"] and degraded["verdict"] is None
    assert degraded["synthesis"].startswith("[Competition Degraded:")
    persisted = env[2].with_name("council_sessions.jsonl")
    assert json.loads(persisted.read_text(encoding="utf-8").splitlines()[-1]) == degraded
    hosts.append({"name": "third", "vendor": "third-vendor", "billing": "local", "strengths": {"judge": 1.0}})
    offline = competition.query_competition_council("fixture", builder_vendor="google")
    assert offline["status"] == "error" and len(judges) == 1


def test_f4_read_only_doctor_and_tracked_force_probe_bypass_circuit_and_cache(env, monkeypatch):
    _config(env)
    route, pool = "claude:claude", "pool_claude_default"
    circuit.record_failure(route, "weekly_limit", quota_pool=pool)
    monkeypatch.setattr(am, "_lookup_cached_advisor_response", lambda *_: pytest.fail("probe used cached output"))
    before = circuit.circuit_state_path().read_bytes()
    blocked = _query(env, "claude")
    assert blocked.startswith("[Triad Circuit Open]") and advisor_limit_class(blocked) == "weekly_limit"
    cfg = {a["name"]: a for a in am.get_advisors(env[0])}
    assert doctor._collect_claude_section(cfg, True, 10, config_path=env[0])["probe"] == "online"
    assert circuit.circuit_state_path().read_bytes() == before
    assert _query(env, "claude", force_probe=True) == "claude OK"
    assert not circuit.is_circuit_open(route, pool) and not circuit.is_pool_open(pool)
    assert len(_rows(env)) == 2


def test_read_only_llama_triage_checks_breaker_and_cache_unless_probing(env, monkeypatch):
    cfg = _config(env)
    cfg["advisors"].append(next(a for a in _tracked()["advisors"] if a["name"] == "llama"))
    env[0].write_text(json.dumps(cfg), encoding="utf-8")
    lookups = []
    live_calls = []

    def cached(*_):
        lookups.append(True)
        return None, "cached triage"

    def live(*_, **__):
        live_calls.append(True)
        return "fresh triage"

    monkeypatch.setattr(am, "_lookup_cached_advisor_response", cached)
    monkeypatch.setattr(am, "_execute_single_advisor_raw", live)
    assert _query(env, "llama", mode="passthrough", track_circuit=False) == "cached triage"
    circuit.record_failure("llama", "weekly_limit")
    before = circuit.circuit_state_path().read_bytes()
    blocked = _query(env, "llama", mode="passthrough", track_circuit=False)
    assert blocked.startswith("[Triad Circuit Open]")
    assert lookups == [True] and not live_calls
    assert _query(env, "llama", track_circuit=False, use_cache=False, respect_circuit=False) == "fresh triage"
    assert _query(env, "llama", track_circuit=False, force_probe=True) == "fresh triage"
    assert lookups == [True] and len(live_calls) == 2
    assert circuit.circuit_state_path().read_bytes() == before


def test_f4_pool_probe_keeps_newer_failure_and_ignores_older_sibling_completion(env, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(circuit.time, "time", lambda: now)
    route, pool = "claude:claude", "shared"
    circuit.record_failure(route, "weekly_limit", call_start_time=now - 10, quota_pool=pool)
    circuit.record_failure("sibling:claude", "weekly_limit", call_start_time=now - 2, quota_pool=pool)
    circuit.record_success(route, call_start_time=now - 3, quota_pool=pool, force_probe=True)
    assert circuit.is_pool_open(pool)
    circuit.record_failure(route, "weekly_limit", call_start_time=now - 1, quota_pool=pool)
    circuit.record_success(route, call_start_time=now - 2, quota_pool=pool, force_probe=True)
    assert circuit.is_circuit_open(route) and circuit.is_pool_open(pool)
    circuit.record_success(route, call_start_time=now, quota_pool=pool, force_probe=True)
    circuit.record_failure("late:claude", "weekly_limit", call_start_time=now - 1, quota_pool=pool)
    assert not circuit.is_circuit_open(route, pool) and not circuit.is_circuit_open("late:claude")


@pytest.mark.parametrize(("message", "valid"), [
    ("resets at 2027-01-05 09:00 PST", False),
    ("resets at 2027-01-05 at 9pm", False),
    ("resets at 2027-01-05 09:00 (PST)", False),
    ("resets at 2027-01-05T00:00:00Z (UTC)", True),
    ("resets at 2027-01-05T01:00:00+01:00", True),
    ("resets at 2027-01-05 (GMT).", True),
    ("resets at 2027-01-05 UTC", True),
    ("resets at 2027-01-05, retry later", True),
])
def test_reset_time_validates_naive_suffix(message, valid):
    expected = datetime(2027, 1, 5, tzinfo=timezone.utc).timestamp() if valid else None
    assert scan_advisor_limit(1, f"weekly limit; {message}", "") == ("weekly_limit", expected)


def test_f4_auto_force_probe_uses_live_call_when_all_routes_are_open(env, monkeypatch):
    _config(env)
    for route in am.expand_advisor_routes(am.get_advisors(env[0], enabled_only=True)):
        if route["enabled"]:
            circuit.record_failure(route["route_id"], "weekly_limit", quota_pool=route["quota_pool"])
    monkeypatch.setattr(am, "_lookup_cached_advisor_response", lambda *_: pytest.fail("force probe used cached output"))
    result = _query(env, force_probe=True)
    assert result.startswith("[Advisor Circuit Fallback:")
    (row,) = _rows(env)
    assert not circuit.is_circuit_open(row["route_id"], row["quota_pool"])


def test_f4_doctor_does_not_report_an_open_error_breaker_as_a_limit(env, monkeypatch):
    _config(env)
    for _ in range(2):
        circuit.record_failure("claude:claude", "error")
    blocked = _query(env, "claude")
    assert blocked.startswith("[Triad Circuit Open]") and classify_advisor_response(blocked) == "error"
    monkeypatch.setattr(doctor, "query_configured_advisor", lambda *_, **__: str(blocked))
    cfg = {a["name"]: a for a in am.get_advisors(env[0])}
    probe = doctor._collect_claude_section(cfg, True, 10, config_path=env[0])
    assert probe["probe"] == "circuit_open"
    warnings = doctor._collect_doctor_warnings(probe, {"enabled": False}, {"nous_enabled": False}, circuit.snapshot_circuits())
    assert any("circuit is open (error," in warning for warning in warnings)
    assert all("session limit" not in warning.lower() for warning in warnings)


@pytest.mark.parametrize("message", ["see line 4290", "request id abc429xyz"])
def test_f6_429_fragments_are_not_rate_limits(env, message):
    _config(env, codex=_script(message, 1))
    result = _query(env, "codex")
    assert classify_advisor_response(result) == "error" and advisor_limit_class(result) is None
    assert scan_advisor_limit(1, "HTTP status 429", "") == ("rate_limit", None)


def test_f7_reset_token_stops_before_trailing_text():
    expected = datetime(2027, 1, 5, tzinfo=timezone.utc).timestamp()
    patterns = _tracked()["limit_patterns"]["claude-cli"]
    for token in ("2027-01-05T00:00:00Z", "2027-01-05T01:00:00+01:00", str(int(expected)), str(int(expected * 1000))):
        assert scan_advisor_limit(1, f"weekly limit; resets at {token} (UTC)", "", patterns) == ("weekly_limit", expected)


def test_f8_local_policy_deep_merges_default_rules_and_honors_scope_and_env(env, monkeypatch):
    _config(env, primary=_script("fixture weekly cap", 1))
    env[1].write_text(json.dumps({
        "limit_patterns": {"claude-cli": {"rules": [{"class": "weekly_limit", "contains": ["fixture weekly cap"]}]}},
        "cooldown_classes": {"weekly_limit": {"scope": "route", "env_override": "FIXTURE_WEEKLY_SECONDS"},
                             "rate_limit": {"scope": "pool", "seconds": 19}},
    }), encoding="utf-8")
    monkeypatch.setenv("FIXTURE_WEEKLY_SECONDS", "31")
    monkeypatch.setenv("TRIAD_CIRCUIT_WEEKLY_LIMIT_SECONDS", "99")
    now = 1_800_000_000
    monkeypatch.setattr(circuit.time, "time", lambda: now)
    cfg = am.load_config(env[0])
    patterns = cfg["limit_patterns"]["claude-cli"]
    assert patterns["scan_lines"] == 20
    assert patterns["rules"][0]["reset_at_regex"] == _tracked()["limit_patterns"]["claude-cli"]["rules"][0]["reset_at_regex"]
    assert scan_advisor_limit(1, "session limit", "", patterns) == ("session_limit", None)
    assert "agy-cli" in cfg["limit_patterns"]
    classes = cfg["cooldown_classes"]
    assert classes["weekly_limit"]["trip_after"] == 1 and classes["session_limit"]["scope"] == "pool"
    assert advisor_limit_class(_query(env, "claude")) == "weekly_limit"
    assert circuit.circuit_remaining("claude:claude") == 31
    assert not circuit.is_pool_open("pool_claude_default")
    circuit.record_failure("other:claude", "rate_limit", quota_pool="reconfigured", classes=classes)
    assert circuit.circuit_remaining("sibling:claude", "reconfigured") == 19

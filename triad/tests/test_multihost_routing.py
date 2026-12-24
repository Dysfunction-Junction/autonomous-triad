"""Acceptance tests for independent host routing, breakers, guardrails and telemetry."""

# Tags: advisor, failover, test-fixture
# Links: triad/advisor_manager.py, triad/circuit.py, triad/competition.py, triad/guard.py
# Queries: "where are multi-host routing acceptance tests"

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import Barrier, Lock, local
from time import sleep

import pytest

from triad import advisor_manager as am, circuit, competition
from triad.blind_review import select_blind_reviewers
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

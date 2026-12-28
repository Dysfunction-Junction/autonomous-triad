"""System health & cost audit CLI command (`triad doctor`)."""

# Tags: cli, ops-runbook, cost, failover
# Links: triad/circuit.py, triad/nous_bridge.py, scripts/verify.ps1
# Queries: "what does triad doctor check", "how do I see projected cost", "which advisors are unhealthy"

import json
import os
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

try:
    from triad.paths import (
        get_connector_path,
        PORT_HERMES_RELAY, PORT_PIECES_OS, PORT_TRIAD_SERVER, local_llm_port,
        PORT_EXOCORTEX_DAEMON, PORT_PIECES_PROXY, PORT_PIECES_FOR_ALL,
        PORT_AGENT_MESH_MCP, PORT_NEO4J_BOLT, local_backend, llama_cpp_url,
    )
    from triad.procutil import is_port_open, classify_advisor_response
    from triad.circuit import snapshot_circuits, is_circuit_open, reset_circuit
    from triad.advisor_manager import (
        query_configured_advisor, get_advisors, advisor_is_ready,
        _build_advisor_env, advisor_circuit_args, effective_advisor, is_test_advisor,
    )
    from triad.guard import (
        GLOBAL_DENY_ENV, extract_advisor_models, find_present_denied_env,
        is_metered_model_slug, is_missing_billing_enforced, validate_billing,
    )
except ImportError:
    from paths import (
        get_connector_path,
        PORT_HERMES_RELAY, PORT_PIECES_OS, PORT_TRIAD_SERVER, local_llm_port,
        PORT_EXOCORTEX_DAEMON, PORT_PIECES_PROXY, PORT_PIECES_FOR_ALL,
        PORT_AGENT_MESH_MCP, PORT_NEO4J_BOLT, local_backend, llama_cpp_url,
    )
    from procutil import is_port_open, classify_advisor_response
    from circuit import snapshot_circuits, is_circuit_open, reset_circuit
    from advisor_manager import (
        query_configured_advisor, get_advisors, advisor_is_ready,
        _build_advisor_env, advisor_circuit_args, effective_advisor, is_test_advisor,
    )
    from guard import (
        GLOBAL_DENY_ENV, extract_advisor_models, find_present_denied_env,
        is_metered_model_slug, is_missing_billing_enforced, validate_billing,
    )

CODEX_MAX_REFRESH_AGE = timedelta(days=30)


def _is_codex_refresh_valid(auth_data: Dict[str, Any], has_refresh: bool) -> bool:
    last_refresh_raw = auth_data.get("last_refresh")
    if not (has_refresh and last_refresh_raw):
        return False
    try:
        lr_dt = datetime.fromisoformat(str(last_refresh_raw).replace("Z", "+00:00"))
        if lr_dt.tzinfo is None:
            lr_dt = lr_dt.replace(tzinfo=timezone.utc)
        delta = datetime.now(timezone.utc) - lr_dt
        return -timedelta(minutes=5) <= delta <= CODEX_MAX_REFRESH_AGE
    except Exception:
        return False


def _codex_status_from_id_token(id_token: Any, is_refresh_valid: bool, info: Dict[str, Any]) -> None:
    import base64

    parts = id_token.split(".") if isinstance(id_token, str) else []
    if len(parts) < 2:
        if is_refresh_valid:
            info["status"] = "refreshable"
        return
    padded = parts[1] + "=" * ((4 - len(parts[1]) % 4) % 4)
    payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace"))
    auth_meta = payload.get("https://api.openai.com/auth", {})
    info["plan"] = auth_meta.get("chatgpt_plan_type")
    until_raw = auth_meta.get("chatgpt_subscription_active_until")
    if not until_raw:
        if is_refresh_valid:
            info["status"] = "refreshable"
        return
    info["active_until"] = str(until_raw)[:10]
    try:
        until_dt = datetime.fromisoformat(str(until_raw).replace("Z", "+00:00"))
        if until_dt.tzinfo is None:
            until_dt = until_dt.replace(tzinfo=timezone.utc)
        if until_dt >= datetime.now(timezone.utc):
            info["status"] = "active"
        else:
            info["status"] = "refreshable" if is_refresh_valid else "expired"
    except ValueError:
        info["status"] = "refreshable" if is_refresh_valid else "unknown"


def _decode_codex_auth(auth_path: Path) -> Dict[str, Any]:
    """
    Inspect the Codex OAuth cache without touching the network. Returns plan metadata
    and a computed ``status`` of ``active`` / ``refreshable`` / ``expired`` / ``unknown`` / ``missing``.
    """
    info: Dict[str, Any] = {"status": "missing", "plan": None, "active_until": None, "refreshable": False, "has_refresh_token": False}
    if not auth_path.exists():
        return info
    try:
        with open(auth_path, "r", encoding="utf-8") as f:
            auth_data = json.load(f)
        raw_tokens = auth_data.get("tokens")
        tokens = raw_tokens if isinstance(raw_tokens, dict) else {}
        has_refresh = bool(tokens.get("refresh_token"))
        info["has_refresh_token"] = has_refresh
        is_refresh_valid = _is_codex_refresh_valid(auth_data, has_refresh)
        info["refreshable"] = is_refresh_valid
        info["status"] = "unknown"
        _codex_status_from_id_token(tokens.get("id_token", ""), is_refresh_valid, info)
    except Exception as e:
        info["status"] = "unknown"
        info["error"] = str(e)
    return info


def _collect_claude_section(by_name: Dict[str, Any], probe_advisors: bool, claude_probe_timeout: int,
                            *, config_path: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    claude_cfg = by_name.get("claude", {})
    claude_enabled = bool(claude_cfg.get("enabled", False))
    claude_path = get_connector_path("CLAUDE_PATH")
    claude_ready, _ = advisor_is_ready(claude_cfg) if (claude_cfg and claude_enabled) else (False, "")
    claude = {
        "binary": str(claude_cfg.get("binary_path") or claude_path),
        "present": claude_ready or claude_path.exists(),
        "enabled": claude_enabled,
        "probe": "skipped",
        "probe_detail": "",
    }
    if probe_advisors and claude["present"] and claude["enabled"]:
        resp = query_configured_advisor("claude", "Respond with OK", mode="general", timeout=claude_probe_timeout,
                                         track_circuit=False, config_path=config_path,
                                         use_cache=False, respect_circuit=False)
        kind = classify_advisor_response(resp)
        if resp.lstrip().startswith("[Triad Circuit Open]"):
            claude["probe"] = "circuit_open"
        elif kind == "limit":
            claude["probe"] = "limit"
        elif kind == "ok" and "OK" in resp:
            claude["probe"] = "online"
        else:
            claude["probe"] = "error"
        claude["probe_detail"] = resp.strip()[:160]
    elif not claude["present"]:
        claude["probe"] = "missing"
    return claude


def _collect_codex_section(by_name: Dict[str, Any]) -> Dict[str, Any]:
    codex_cfg = by_name.get("codex", {})
    codex_enabled = bool(codex_cfg.get("enabled", False))
    codex_path = get_connector_path("CODEX_PATH")
    codex_auth = get_connector_path("CODEX_AUTH")
    codex_ready, _ = advisor_is_ready(codex_cfg) if (codex_cfg and codex_enabled) else (False, "")
    codex = {
        "binary": str(codex_cfg.get("binary_path") or codex_path),
        "present": codex_ready or codex_path.exists(),
        "enabled": codex_enabled,
        "auth_file": str(codex_auth),
    }
    if codex_enabled:
        codex.update(_decode_codex_auth(codex_auth))
    else:
        codex.update({"status": "disabled", "plan": None, "active_until": None, "refreshable": False, "has_refresh_token": False})
    codex["has_api_key"] = bool(
        os.environ.get("OPENAI_API_KEY", "").strip()
        or os.environ.get("CODEX_API_KEY", "").strip()
        or (codex_cfg.get("env") or {}).get("OPENAI_API_KEY")
        or (codex_cfg.get("env") or {}).get("CODEX_API_KEY")
    )
    return codex


def _collect_hermes_section(by_name: Dict[str, Any]) -> Dict[str, Any]:
    nous_cfg = by_name.get("nous", {})
    nous_enabled = bool(nous_cfg.get("enabled", False))
    nous_authed = False
    general_cascade: List[str] = []
    nous_error = ""
    if nous_enabled:
        try:
            try:
                from triad.nous_bridge import get_nous_token, TASK_MODEL_CASCADES
            except ImportError:
                from nous_bridge import get_nous_token, TASK_MODEL_CASCADES
            nous_authed = bool(get_nous_token())
            general_cascade = list(TASK_MODEL_CASCADES.get("general", []))
        except Exception as e:
            nous_error = str(e)
    hermes_path = get_connector_path("HERMES_PATH")
    return {
        "binary": str(hermes_path),
        "present": hermes_path.exists(),
        "nous_authed": nous_authed,
        "nous_enabled": nous_enabled,
        "nous_priority": nous_cfg.get("priority"),
        "nous_lead_model": general_cascade[0] if general_cascade else None,
        "nous_error": nous_error,
        "relay_port": PORT_HERMES_RELAY,
        "relay_listening": is_port_open("127.0.0.1", PORT_HERMES_RELAY),
    }


def _advisor_is_usable(adv: Dict[str, Any], open_circuits: set, claude: Dict[str, Any], codex: Dict[str, Any], hermes: Dict[str, Any]) -> bool:
    name = str(adv.get("name") or "")
    if not name:
        return False
    circuit_keys = advisor_circuit_args(adv)
    if (len(circuit_keys) == 1 and name in open_circuits) or is_circuit_open(*circuit_keys):
        return False
    ready, _ = advisor_is_ready(adv)
    if not ready:
        return False
    if name == "claude" and claude["probe"] in ("error", "limit", "missing", "circuit_open"):
        return False
    if name == "codex" and codex["status"] in ("expired", "missing", "disabled"):
        return False
    if name == "nous" and not hermes["nous_authed"]:
        return False
    return True


def _collect_codex_warnings(codex: Dict[str, Any]) -> List[str]:
    """Collect Codex authentication/subscription warnings."""
    if not codex["enabled"]:
        return []
    warnings: List[str] = []
    if codex.get("has_api_key"):
        warnings.append(
            "Metered OPENAI_API_KEY or CODEX_API_KEY is set; unset it so Codex uses your $0 ChatGPT subscription instead of pay-as-you-go billing."
        )
    if codex["status"] == "expired":
        warnings.append(f"Codex ChatGPT subscription appears expired (active until {codex['active_until']}).")
    elif codex["status"] == "missing":
        warnings.append(f"Codex auth cache not found at {codex['auth_file']}; run 'codex login'.")
    elif codex["status"] == "unknown":
        warnings.append("Codex authentication is unverified; operating with session cache.")
    return warnings


def _collect_doctor_warnings(claude: Dict[str, Any], codex: Dict[str, Any], hermes: Dict[str, Any], circuits: Dict[str, Any]) -> List[str]:
    warnings: List[str] = []
    if claude["probe"] == "limit":
        warnings.append("Claude Code reported a usage or rate limit; failover to the next advisor is armed.")
    if claude["probe"] in ("error", "circuit_open"):
        warnings.append(f"Claude Code probe failed: {claude['probe_detail']}")
    warnings.extend(_collect_codex_warnings(codex))
    if hermes["nous_enabled"] and not hermes["nous_authed"]:
        warnings.append("Nous advisor is enabled but no NOUS_API_KEY / Hermes auth.json token was found.")
    for section, label in (("routes", "Advisor route"), ("pools", "Quota pool")):
        for name, entry in (circuits.get(section) or {}).items():
            if isinstance(entry, dict) and entry.get("state") == "open":
                warnings.append(f"{label} '{name}' circuit is open ({entry.get('reason')}, {entry.get('remaining_seconds', 0)}s remaining).")
    return warnings


def _audit_advisor_billing(
    eff: Dict[str, Any], name: str, enforce_missing: bool, result: Dict[str, Any]
) -> None:
    status, msg = validate_billing(eff)
    if status == "missing":
        if is_test_advisor(eff) and not enforce_missing:
            return
        result["missing_billing"].append(name)
        result["warnings"].append(msg)
        if enforce_missing:
            result["strict_violations"].append(msg)
    elif status == "unknown":
        result["unknown_billing"][name] = eff.get("billing")
        result["warnings"].append(msg)
        result["strict_violations"].append(msg)


def _audit_single_advisor_zero_payg(
    adv: Dict[str, Any], enforce_missing: bool, result: Dict[str, Any]
) -> None:
    eff = effective_advisor(adv)
    name = str(eff.get("name") or "unknown")
    _audit_advisor_billing(eff, name, enforce_missing, result)
    for model_slug in extract_advisor_models(eff):
        if is_metered_model_slug(model_slug):
            msg = f"Advisor '{name}' configures metered model slug {model_slug!r}."
            result["metered_models"].append({"advisor": name, "model": model_slug})
            result["warnings"].append(msg)
            result["strict_violations"].append(msg)
    if eff.get("transport") == "openai_http":
        return
    cfg_hits = find_present_denied_env(eff.get("env") or {}, eff)
    if cfg_hits:
        result["config_metered_env"][name] = cfg_hits
        result["warnings"].append(f"Advisor '{name}' config env sets denied key(s): {', '.join(cfg_hits)} (stripped at spawn).")
    child_env = _build_advisor_env(eff, task=None)
    leaked = find_present_denied_env(child_env, eff)
    if leaked:
        result["leaked_child_env"][name] = leaked
        msg = f"Metered env var(s) {', '.join(leaked)} would reach advisor '{name}' child process."
        result["warnings"].append(msg)
        result["strict_violations"].append(msg)


def _check_host_and_runtime_zero_payg(advisors: List[Dict[str, Any]], result: Dict[str, Any]) -> None:
    deny_upper = {k.upper() for k in GLOBAL_DENY_ENV}
    host_hits = sorted(k for k, v in os.environ.items() if k.upper() in deny_upper and str(v or "").strip())
    if host_hits:
        result["host_metered_env"] = host_hits
        result["warnings"].append(
            f"Host environment has metered key/base-URL var(s) set ({', '.join(host_hits)}); Triad strips them from child processes."
        )
        result["global_config_recommendations"].append(
            f"Unset {', '.join(host_hits)} in your shell profile (Triad never edits external configs)."
        )

    by_name = {str(a.get("name") or "").lower(): a for a in advisors}
    nous_cfg = by_name.get("nous") or {}
    if nous_cfg.get("enabled", True) and os.environ.get("NOUS_ALLOW_PAID", "").strip().lower() in ("1", "true", "yes", "on"):
        msg = "NOUS_ALLOW_PAID is enabled while 'nous' advisor is active."
        result["warnings"].append(msg)
        result["strict_violations"].append(msg)

    llama_cfg = by_name.get("llama") or {}
    if llama_cfg.get("enabled", True) and local_backend() != "ollama":
        try:
            llama_cpp_url()
        except ValueError as exc:
            msg = f"Local llama.cpp URL violates loopback-only rule: {exc}"
            result["warnings"].append(msg)
            result["strict_violations"].append(msg)


def _collect_zero_payg_section(
    advisors: List[Dict[str, Any]],
    enforce_missing_billing: Optional[bool] = None,
) -> Dict[str, Any]:
    enforce_missing = is_missing_billing_enforced() if enforce_missing_billing is None else enforce_missing_billing
    result: Dict[str, Any] = {
        "strict_ok": True,
        "missing_billing": [],
        "unknown_billing": {},
        "metered_models": [],
        "config_metered_env": {},
        "leaked_child_env": {},
        "host_metered_env": [],
        "global_config_recommendations": [],
        "warnings": [],
        "strict_violations": [],
    }
    for adv in advisors:
        if adv.get("enabled", True):
            _audit_single_advisor_zero_payg(adv, enforce_missing, result)

    _check_host_and_runtime_zero_payg(advisors, result)
    result["strict_ok"] = len(result["strict_violations"]) == 0
    return result


def _collect_profiles_section() -> Dict[str, Any]:
    try:
        try:
            from triad.profiles import sync_profiles
        except ImportError:
            from profiles import sync_profiles
        return sync_profiles(dry_run=True)
    except Exception as exc:
        return {"component": "profiles", "status": "error", "has_drift": False, "has_error": True, "detail": str(exc)}


def collect_doctor_report(
    probe_advisors: bool = True,
    claude_probe_timeout: int = 15,
    *,
    strict: bool = False,
    enforce_missing_billing: Optional[bool] = None,
    config_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """
    Gather the health of every Triad layer as structured data (no printing).

    ``probe_advisors=False`` skips the live Claude round-trip, which otherwise spends a
    Claude Pro turn on every ``triad doctor`` run.
    """
    advisors = get_advisors(config_path=config_path)
    by_name = {a.get("name"): a for a in advisors}
    agy_path = get_connector_path("AGY_PATH")
    agy = {"binary": str(agy_path), "present": agy_path.exists()}
    claude = _collect_claude_section(by_name, probe_advisors, claude_probe_timeout, config_path=config_path)
    codex = _collect_codex_section(by_name)
    hermes = _collect_hermes_section(by_name)

    from concurrent.futures import ThreadPoolExecutor

    subsystem_targets = {
        "pieces_os": PORT_PIECES_OS,
        "exocortex_daemon": PORT_EXOCORTEX_DAEMON,
        "pieces_proxy": PORT_PIECES_PROXY,
        "pieces_for_all": PORT_PIECES_FOR_ALL,
        "agent_mesh": PORT_AGENT_MESH_MCP,
        "neo4j": PORT_NEO4J_BOLT,
        "llama": local_llm_port(),
        "triad_server": PORT_TRIAD_SERVER,
    }
    with ThreadPoolExecutor(max_workers=len(subsystem_targets)) as executor:
        futures = {k: executor.submit(is_port_open, "127.0.0.1", port) for k, port in subsystem_targets.items()}
        local = {k: {"port": subsystem_targets[k], "online": futures[k].result()} for k in subsystem_targets}

    circuits = snapshot_circuits()
    open_circuits = {
        name for name, entry in (circuits.get("advisors") or {}).items()
        if isinstance(entry, dict) and entry.get("state") == "open"
    }
    usable = [
        str(adv.get("name") or "")
        for adv in get_advisors(config_path=config_path, enabled_only=True, production_only=True)
        if _advisor_is_usable(adv, open_circuits, claude, codex, hermes)
    ]
    warnings = _collect_doctor_warnings(claude, codex, hermes, circuits)
    zero_payg = _collect_zero_payg_section(advisors, enforce_missing_billing=enforce_missing_billing)
    for w in zero_payg["warnings"]:
        if w not in warnings:
            warnings.append(w)
    profiles = _collect_profiles_section()

    return {
        "healthy": bool(usable),
        "strict": strict,
        "strict_ok": zero_payg["strict_ok"],
        "usable_advisors": usable,
        "warnings": warnings,
        "antigravity": agy,
        "claude": claude,
        "codex": codex,
        "hermes": hermes,
        "local": local,
        "circuits": circuits,
        "zero_payg": zero_payg,
        "profiles": profiles,
    }


def _ok_flag(ok: bool, yes: str = "OK", no: str = "MISSING") -> str:
    return yes if ok else no


def _render_codex_section(x: Dict[str, Any]) -> None:
    print("\n[3] OpenAI Codex (High-Availability Failover Advisor)")
    print(f"    - Binary:       {x['binary']} ({_ok_flag(x['present'])})")
    if x["status"] == "missing":
        print(f"    - Status:       Auth config not found at {x['auth_file']}")
        return
    plan = (x.get("plan") or "plus").capitalize()
    until = x.get("active_until") or "unknown"
    if x["status"] == "refreshable":
        print(f"    - Plan:         ChatGPT {plan} (subscription claim lapsed {until})")
    else:
        print(f"    - Plan:         ChatGPT {plan} (active until {until})")
    print("    - Mode:         chatgpt OAuth via WebSockets")
    if x.get("has_api_key"):
        print("    - Billing:      WARNING — metered API key present (OPENAI_API_KEY/CODEX_API_KEY); unset for $0 ChatGPT subscription")
    else:
        print("    - Billing:      $0 extra (Included in ChatGPT subscription)")
    status_label = "REFRESH TOKEN PRESENT (unverified session)" if x["status"] == "refreshable" else x["status"].upper()
    print(f"    - Status:       {status_label} | advisors.json enabled={x['enabled']}")


def _render_circuits_section(circ: Dict[str, Any]) -> None:
    print("\n[6] Advisor Circuits (skip open advisors instead of waiting out their timeout)")
    if not circ.get("enabled", True):
        print("    - Disabled (TRIAD_CIRCUIT=0)")
        return
    advisors_circ = circ.get("advisors") or {}
    if not advisors_circ:
        print("    - All closed (no recent failures)")
    else:
        for name, entry in advisors_circ.items():
            if not isinstance(entry, dict):
                continue
            state = str(entry.get("state") or "closed").upper()
            if state == "OPEN":
                print(f"    - {name}: OPEN ({entry.get('reason')}, {entry.get('remaining_seconds', 0)}s remaining)")
            else:
                print(f"    - {name}: closed")
    if circ.get("path"):
        print(f"    - State:        {circ['path']}")


_SUBSYSTEM_LABELS = [
    ("pieces_os", "PiecesOS"),
    ("exocortex_daemon", "Exocortex Daemon"),
    ("pieces_proxy", "Pieces Proxy"),
    ("pieces_for_all", "Pieces Gateway"),
    ("agent_mesh", "Agent Mesh MCP"),
    ("neo4j", "Neo4j Graph"),
    ("llama", "llama.cpp"),
    ("triad_server", "Triad HTTP"),
]


def _render_hermes_section(h: Dict[str, Any]) -> None:
    """Render Hermes Agent & Nous Research diagnostic section."""
    print("\n[4] Hermes Agent & Nous Research (Device Specialist & Advisory Member)")
    print(f"    - Binary:       {h['binary']} ({_ok_flag(h['present'])})")
    if h["nous_lead_model"]:
        print(f"    - Advisory Lead: {h['nous_lead_model']} (general cascade default, $0 cost)")
    if h["nous_error"]:
        print(f"    - Nous Auth:    ERROR ({h['nous_error']})")
    else:
        auth_state = "OK (token found)" if h["nous_authed"] else "MISSING (no NOUS_API_KEY / Hermes auth.json entry)"
        print(f"    - Nous Auth:    {auth_state}")
    advisory_status = "ONLINE" if (h["nous_enabled"] and h["nous_authed"]) else "OFFLINE"
    prio = h["nous_priority"] if h["nous_priority"] is not None else "n/a"
    print(f"    - Advisory:     {advisory_status} (advisors.json enabled={h['nous_enabled']}, priority {prio})")
    relay = (
        f"Port {h['relay_port']} LISTENING (Phone bridge connected)"
        if h["relay_listening"]
        else f"Port {h['relay_port']} STANDBY (Will accept connection from com.hermesandroid.bridge)"
    )
    print(f"    - Android Relay: {relay}")


def _subsystem_state_label(key: str, online: bool) -> str:
    """Return status label for a local subsystem entry."""
    if key == "triad_server":
        return "LISTENING" if online else "NOT RUNNING"
    return "ONLINE" if online else "OFFLINE"


def _render_zero_payg_and_profiles(zp: Dict[str, Any], prof: Dict[str, Any]) -> None:
    if not (zp or prof):
        return
    print("\n[7] Zero-PAYG Guard & Triad-Owned Profiles")
    if zp:
        guard_label = "PASS" if zp.get("strict_ok", True) else "VIOLATION"
        print(f"    - Guard:        {guard_label}")
        if zp.get("host_metered_env"):
            print(f"    - Host Env:     {', '.join(zp['host_metered_env'])} (stripped from child processes)")
        for rec in zp.get("global_config_recommendations") or []:
            print(f"    - Recommend:    {rec}")
    if prof:
        p_status = str(prof.get("status") or "unknown").upper()
        note = " (run 'triad profiles --apply' to sync)" if prof.get("has_drift") else ""
        print(f"    - Profiles:     {p_status}{note}")


def _render_doctor_report(report: Dict[str, Any]) -> None:
    print("================================================================================")
    print("           AUTONOMOUS MULTI-AGENT TRIAD: SYSTEM HEALTH & COST AUDIT              ")
    print("================================================================================")
    print("Policy: STRICT ZERO INCREMENTAL COST (Flat-rate subscriptions & local execution)\n")

    agy = report["antigravity"]
    print("[1] Antigravity (Executive Engine & Context Shield)")
    print(f"    - Binary:       {agy['binary']} ({_ok_flag(agy['present'])})")
    print("    - Context:      Up to 2,000,000 tokens")
    print("    - Billing:      $0 extra (Included in Antigravity IDE access)")

    c = report["claude"]
    print("\n[2] Claude Code (Chief Architect & Diff Verifier)")
    print(f"    - Binary:       {c['binary']} ({_ok_flag(c['present'])})")
    print(f"    - Subscription: Claude Pro (Flat-rate, $0 extra API cost) | advisors.json enabled={c['enabled']}")
    probe_text = {
        "online": "ONLINE & READY",
        "limit": f"PAUSED ({c['probe_detail']}) -> Auto-Failover armed",
        "circuit_open": f"NOT PROBED ({c['probe_detail']})",
        "error": f"ERROR ({c['probe_detail']})",
        "skipped": "NOT PROBED (--quick)",
        "missing": "BINARY NOT FOUND",
    }.get(c["probe"], c["probe"])
    print(f"    - Status:       {probe_text}")

    _render_codex_section(report["codex"])
    _render_hermes_section(report["hermes"])

    loc = report["local"]
    print("\n[5] Local Subsystems (On-Device Local Memory & Execution)")
    for key, label in _SUBSYSTEM_LABELS:
        sub = loc.get(key)
        if sub:
            st = _subsystem_state_label(key, sub["online"])
            print(f"    - {label:<17} {st:<11} (port {sub['port']})")

    _render_circuits_section(report.get("circuits") or {})

    zp = report.get("zero_payg") or {}
    prof = report.get("profiles") or {}
    _render_zero_payg_and_profiles(zp, prof)

    print("\n================================================================================")
    if report.get("strict") and not report.get("strict_ok", True):
        print("TRIAD AUDIT SUMMARY: FAILED (--strict zero-PAYG policy violation).")
        for v in (zp.get("strict_violations") or []):
            print(f"  x {v}")
    elif report["healthy"]:
        print(f"TRIAD AUDIT SUMMARY: HEALTHY. Usable advisors: {', '.join(report['usable_advisors'])}.")
    else:
        print("TRIAD AUDIT SUMMARY: DEGRADED. No enabled advisor is currently usable.")
    for w in report["warnings"]:
        print(f"  ! {w}")
    print("================================================================================\n")


def cmd_doctor(args):
    """
    Run the diagnostic audit across all platform layers.

    Exit code is 0 when at least one enabled advisor is usable, otherwise 1 - so the
    command is meaningful in scripts (``scripts/verify.ps1`` previously always succeeded).
    ``--quick`` skips the live Claude probe; ``--json`` emits the structured report.
    """
    if getattr(args, "reset_circuits", False):
        reset_circuit(None)
        print("[Triad] Cleared advisor circuit-breaker cooldowns.")
    if getattr(args, "clear_cache", False):
        try:
            from triad.response_cache import clear_cache
        except ImportError:
            from response_cache import clear_cache
        removed = clear_cache()
        print(f"[Triad] Cleared {removed} cached advisor response(s).")
    quick = bool(getattr(args, "quick", False))
    strict = bool(getattr(args, "strict", False))
    report = collect_doctor_report(probe_advisors=not quick, strict=strict)
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2, default=str))
    else:
        _render_doctor_report(report)
    if not report["healthy"] or (strict and not report.get("strict_ok", True)):
        sys.exit(1)

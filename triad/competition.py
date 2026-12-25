"""
Competition Mode: Concurrent Dual-Advisor Execution & Structured Synthesis.
Runs Claude Code and OpenAI Codex concurrently, synthesizes agreements,
isolated points, and contradictions, and logs full telemetry.
"""

# Tags: advisor, review, cost
# Links: triad/advisor_manager.py, triad/triad_engine.py
# Queries: "how do two advisors run at once", "how is a structured synthesis built", "what happens when both agree"

import os
import sys
import re
import json
import time
import hashlib
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from typing import Dict, Any, Tuple, List, Optional

try:
    from triad.advisor_manager import (
        query_configured_advisor, get_advisors, is_test_advisor, advisor_is_ready,
        dispatch_allowed, rank_advisors_for_task, expand_advisor_routes, advisor_circuit_args, effective_advisor,
    )
    from triad.guard import get_advisor_vendor, check_advisor_zero_payg
    from triad.procutil import is_failed_advisor_response, strip_diff_bloat, prepare_synthesis_evidence, is_approved_verdict
    from triad.circuit import is_circuit_open
except ImportError:
    from advisor_manager import (
        query_configured_advisor, get_advisors, is_test_advisor, advisor_is_ready,
        dispatch_allowed, rank_advisors_for_task, expand_advisor_routes, advisor_circuit_args, effective_advisor,
    )
    from guard import get_advisor_vendor, check_advisor_zero_payg
    from procutil import is_failed_advisor_response, strip_diff_bloat, prepare_synthesis_evidence, is_approved_verdict
    from circuit import is_circuit_open

try:
    from triad.paths import state_dir, write_state_file
except ImportError:
    from paths import state_dir, write_state_file

_COUNCIL_SESSIONS_FILENAME = "council_sessions.jsonl"
LOGS_DIR = state_dir() / "logs"
COUNCIL_SESSIONS_LOG = LOGS_DIR / _COUNCIL_SESSIONS_FILENAME
_LEGACY_COUNCIL_LOGS = (
    Path(__file__).resolve().parent / "logs" / _COUNCIL_SESSIONS_FILENAME,
    Path.home() / ".agents" / "triad" / "logs" / _COUNCIL_SESSIONS_FILENAME,
)

DEFAULT_ADVISOR_PAIR: Tuple[str, str] = ("claude", "codex")
DEFAULT_LABELS = {"claude": "Claude Code", "codex": "OpenAI Codex"}


def _brief_threshold() -> int:
    try:
        return max(1000, int(os.environ.get("TRIAD_BRIEF_THRESHOLD", "30000")))
    except ValueError:
        return 30000


def _advisor_ready_by_name(name: str) -> bool:
    for adv in get_advisors():
        if adv.get("name") == name:
            if not dispatch_allowed(adv) or is_circuit_open(*advisor_circuit_args(adv)):
                return False
            return advisor_is_ready(adv)[0]
    return False


def _maybe_condense_brief(prompt: str, context: Optional[str], diff: str, rem_timeout: int) -> Optional[str]:
    """Phase 4.2: Use Antigravity (mode='brief') to condense oversized diff+context."""
    total_len = len(diff or "") + len(context or "")
    # Reserve at least 45s for the actual competition + synthesis steps.
    if total_len <= _brief_threshold() or rem_timeout < 60:
        return context
    if not _advisor_ready_by_name("antigravity"):
        return context
    brief_prompt = (
        "Condense the following diff/context into a <=2000-token engineering brief: "
        "touched symbols, invariants, call sites, and key risks.\n\n"
        f"Task: {prompt[:1000]}"
    )
    brief = query_configured_advisor(
        "antigravity",
        brief_prompt,
        context=context,
        diff=diff,
        mode="brief",
        timeout=min(30, rem_timeout - 45),
    )
    if is_failed_advisor_response(brief):
        return context
    return f"[Antigravity Context Brief]:\n{brief.strip()}"


def _maybe_nous_tiebreaker(synthesis: str, diff: str, synth_engine: Optional[str], rem_timeout: int,
                          *, builder_vendor: Optional[str] = None) -> str:
    """Phase 4.2: Invoke Nous as tiebreaker only on BLOCKER Direct Contradictions."""
    if not synthesis or synth_engine == "nous" or rem_timeout <= 5:
        return synthesis
    match = re.search(
        r"(?:^|\n)###?\s*(?:3\.?\s*)?Direct Contradictions\b",
        synthesis,
        re.IGNORECASE,
    )
    if not match:
        return synthesis
    rest = synthesis[match.end():]
    next_sec = re.search(r"\n###?\s", rest)
    contradictions = (rest[:next_sec.start()] if next_sec else rest).strip()
    if not contradictions or contradictions.lower() in ("none", "none.", "n/a"):
        return synthesis
    if "BLOCKER" not in contradictions.upper():
        return synthesis
    if not _advisor_ready_by_name("nous"):
        return synthesis

    evidence, _ = prepare_synthesis_evidence(diff, None, [synthesis])
    tie_prompt = (
        "Resolve this BLOCKER contradiction concisely using only the cited evidence:\n\n"
        f"--- DIRECT CONTRADICTIONS ---\n{contradictions[:3000]}\n\n"
        f"{evidence}"
    )
    tie_resp = query_configured_advisor("nous", tie_prompt, mode="general", timeout=min(45, rem_timeout),
                                        role="judge", builder_vendor=builder_vendor)
    if is_failed_advisor_response(tie_resp):
        return synthesis
    return f"{synthesis.rstrip()}\n\n### Tiebreaker (Nous)\n{tie_resp.strip()}"


def hash_content(text: str) -> str:
    """Generate a hash of diff or prompt for session correlation (non-security use)."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:12]


def _route_selector(advisor: dict) -> str:
    return advisor["name"] if advisor.get("_native_route") else advisor["route_id"]


def _competition_routes() -> List[dict]:
    return expand_advisor_routes(get_advisors(production_only=True))


def _eligible_routes(routes: List[dict], excluded_vendors: set[str], excluded_ids: Optional[set[str]] = None,
                     *, require_ready: bool = True) -> List[dict]:
    return [adv for adv in routes
            if adv.get("enabled") and adv["route_id"] not in (excluded_ids or ())
            and get_advisor_vendor(adv) not in excluded_vendors
            and (not excluded_vendors or get_advisor_vendor(adv))
            and not is_test_advisor(adv) and dispatch_allowed(adv) and check_advisor_zero_payg(adv)[0]
            and (not require_ready or (not is_circuit_open(*advisor_circuit_args(adv)) and advisor_is_ready(adv)[0]))]


def _by_selector(routes: List[dict]) -> Dict[str, dict]:
    lookup = {adv["route_id"]: adv for adv in routes}
    for adv in routes:
        if adv.get("_native_route"):
            for key in [adv["name"], *(adv.get("aliases") or [])]:
                lookup.setdefault(str(key).lower(), adv)
    return lookup


def select_competition_pair(
    requested: Optional[Tuple[str, str]] = DEFAULT_ADVISOR_PAIR,
    *,
    task: Optional[str] = None,
    builder_vendor: Optional[str] = None,
) -> Tuple[Tuple[str, str], bool]:
    """Resolve two ready model vendors, honoring requested route order when possible."""
    if requested == ("mock", "mock") and not builder_vendor:
        return requested, True
    builder = (builder_vendor or "").strip().lower()
    vendors = {builder} if builder else set()
    ready = _eligible_routes(_competition_routes(), vendors)
    if requested is None:
        lane = (task or "coding").strip().lower()
        candidates = rank_advisors_for_task(ready, "coding" if lane in ("", "auto", "general") else lane)
    else:
        by_selector = _by_selector(ready)
        candidates = [by_selector[key] for name in requested if (key := name.lower()) in by_selector] + ready
    selected: List[str] = []
    selected_ids: set[str] = set()
    for adv in candidates:
        vendor = get_advisor_vendor(adv)
        if adv["route_id"] in selected_ids or (vendor and vendor in vendors):
            continue
        selected.append(_route_selector(adv))
        selected_ids.add(adv["route_id"])
        if vendor:
            vendors.add(vendor)
        if len(selected) == 2:
            return (selected[0], selected[1]), True
    return (selected[0] if selected else "", ""), False


def select_judge(pair: Tuple[str, str], task: Optional[str] = "judge", *, builder_vendor: Optional[str] = None) -> Optional[str]:
    """Best ready judge outside the competing pair. Strength 0 is excluded by the ranker."""
    judges, _ = _judge_candidates(pair, _competition_routes(), task, builder_vendor=builder_vendor)
    return judges[0] if judges else None


def _judge_candidates(pair: Tuple[str, str], routes: List[dict], task: Optional[str] = "judge",
                      *, builder_vendor: Optional[str] = None, allow_degraded_peer_judge: bool = False,
                      successful_peers: Tuple[str, ...] = ()) -> Tuple[List[str], bool]:
    lane = (task or "judge").strip().lower() or "judge"
    peers = _by_selector(routes)
    peer_routes = [peers[name.lower()] for name in pair if name.lower() in peers]
    builder = (builder_vendor or "").strip().lower()
    peer_vendors = {get_advisor_vendor(adv) for adv in peer_routes} - {""}
    excluded = peer_vendors | ({builder} if builder else set())
    independent = _eligible_routes(routes, excluded, {adv["route_id"] for adv in peer_routes}, require_ready=False)
    # Match the legacy name-only roster when no vendor exclusions are known.
    # A known peer or builder vendor still requires a known, distinct judge vendor.
    eligible_judges = [adv for adv in _eligible_routes(independent, excluded)
                       if not excluded or get_advisor_vendor(effective_advisor(adv, role="judge")) not in excluded | {""}]
    ranked = rank_advisors_for_task(eligible_judges, lane)
    if ranked:
        return [_route_selector(adv) for adv in ranked], False
    # An offline, cooled-down, or non-judging third vendor does not authorize a peer judge.
    if not allow_degraded_peer_judge or independent or len(peer_vendors) != 2 or builder in peer_vendors:
        return [], False
    successful = [peers[name.lower()] for name in successful_peers if name.lower() in peers]
    eligible_peers = [adv for adv in _eligible_routes(successful, {builder} if builder else set())
                      if get_advisor_vendor(effective_advisor(adv, role="judge")) == get_advisor_vendor(adv)]
    ranked = rank_advisors_for_task(eligible_peers, lane)
    return [_route_selector(adv) for adv in ranked], bool(ranked)


def _label_for(name: str) -> str:
    if name in DEFAULT_LABELS:
        return DEFAULT_LABELS[name]
    route = _by_selector(_competition_routes()).get(name.lower(), {})
    return route.get("display_name", name)


def _fence(t: str) -> str:
    """Generate dynamic markdown fence that cannot be broken out of by inner backticks."""
    text = str(t or "")
    runs = [len(m) for m in re.findall(r"`+", text)] if text else []
    f = "`" * (max(runs + [2]) + 1)
    return f"{f}\n{text}\n{f}"


def build_synthesis_prompt(
    prompt: str,
    claude_resp: str,
    codex_resp: str,
    context: str = None,
    diff: str = None,
    adv1_label: str = "Claude Code",
    adv2_label: str = "OpenAI Codex",
) -> str:
    """Constructs rigorous 4-part synthesis prompt with breakout-resistant fencing."""
    cited_diff, short_context = prepare_synthesis_evidence(diff, context, [claude_resp, codex_resp])
    return (
        "You are the Chief Adjudicator of an elite Multi-Agent Advisory Council.\n"
        "Two independent premier AI models evaluated the same task. Your goal is NOT to average their answers, "
        "but to conduct a rigorous, evidence-based adjudication.\n\n"
        f"ORIGINAL TASK / QUERY:\n{prompt}\n\n"
        + (f"DIFF:\n{_fence(cited_diff)}\n\n" if cited_diff else "")
        + (f"CONTEXT:\n{_fence(short_context)}\n\n" if short_context else "")
        + f"--- ADVISOR 1 ({adv1_label}) REVIEW ---\n{_fence(claude_resp)}\n\n"
        f"--- ADVISOR 2 ({adv2_label}) REVIEW ---\n{_fence(codex_resp)}\n\n"
        "Provide your adjudication in exactly these 4 structured sections:\n"
        "### 1. Points of Unanimous Agreement\n"
        "List all high-confidence findings, approvals, or bugs that BOTH advisors independently caught.\n\n"
        "### 2. Points Raised by Only One Advisor\n"
        "Itemize points raised by only one model. Adjudicate each: is it genuinely valid, a false positive, or speculative?\n\n"
        "### 3. Direct Contradictions\n"
        "Identify anywhere the advisors directly contradicted each other on facts, types, or correctness. If none, explicitly write 'None'.\n\n"
        "### 4. Final Adjudicated Verdict & Action Plan\n"
        "Give the single authoritative verdict. State which advisor's reasoning was more accurate and why, with the definitive fix/recommendation."
    )


def build_adversarial_synthesis_prompt(
    prompt: str,
    blue_resp: str,
    red_resp: str,
    context: str = None,
    diff: str = None,
    blue_label: str = "Blue Team",
    red_label: str = "Red Team",
) -> str:
    """Constructs adversarial referee prompt adjudicating Generator (Blue) vs Adversary (Red) with dynamic fencing."""
    cited_diff, short_context = prepare_synthesis_evidence(diff, context, [blue_resp, red_resp])
    return (
        "You are the Chief Security Referee of the Triad Adversarial Arena.\n"
        "Blue Team drafted the proposed solution. Red Team conducted an aggressive adversarial attack "
        "to find race conditions, unhandled edge cases, security regressions, or generate failing tests.\n\n"
        f"TARGET TASK / CODE:\n{prompt}\n\n"
        + (f"DIFF:\n{_fence(cited_diff)}\n\n" if cited_diff else "")
        + (f"CONTEXT:\n{_fence(short_context)}\n\n" if short_context else "")
        + f"--- BLUE TEAM PROPOSAL ({blue_label}) ---\n{_fence(blue_resp)}\n\n"
        f"--- RED TEAM ATTACK AUDIT ({red_label}) ---\n{_fence(red_resp)}\n\n"
        "Deliver your authoritative verdict in exactly 4 sections:\n"
        "### 1. Red Team Attack Surface & Break Vectors\n"
        "Itemize each failure mode, race condition, or exploit claimed by Red Team.\n\n"
        "### 2. Validity of Break Attempts\n"
        "Which of Red Team's attacks successfully broke the code? Which were false positives or mitigated?\n\n"
        "### 3. Adversarial Arena Verdict\n"
        "State 'VERDICT: RESILIENT' (if Blue Team holds against attacks) or 'VERDICT: VULNERABLE' (if broken).\n\n"
        "### 4. Hardened Patch & Action Items\n"
        "Provide the final, fully-hardened implementation incorporating fixes for all valid Red Team findings."
    )


def _is_closing_fence(m: Optional[re.Match], line: str, fence_char: str, fence_len: int) -> bool:
    if not m:
        return False
    delimiter = m.group(1)
    return delimiter[0] == fence_char and len(delimiter) >= fence_len and not line[m.end():].strip()


def _strip_fences_and_quotes(synthesis: str) -> List[str]:
    out = []
    fence_char = None
    fence_len = 0
    for line in synthesis.splitlines():
        m = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence_char is None:
            if m:
                delimiter = m.group(1)
                fence_char, fence_len = delimiter[0], len(delimiter)
            elif not line.strip().startswith(">") and not line.startswith(("    ", "\t")):
                out.append(line)
        elif _is_closing_fence(m, line, fence_char, fence_len):
            fence_char, fence_len = None, 0
    return out


def parse_adversarial_verdict(synthesis: str) -> Optional[str]:
    """
    Parses the final authoritative adversarial verdict from Chief Security Referee synthesis.
    Strips code blocks (backticks, tildes, indented code) and quotes to prevent spoofing.
    Strictly requires an authoritative Section 3 (Adversarial Arena Verdict) and a standalone
    verdict declaration. Returns 'RESILIENT', 'VULNERABLE', or None if ambiguous, missing, or conflicting.
    """
    if not synthesis:
        return None

    lines = _strip_fences_and_quotes(synthesis)
    cleaned = "\n".join(lines)

    section_three = re.compile(r"###\s*3\.?\s*(?:Adversarial Arena )?Verdict\b", re.IGNORECASE)
    section_four = re.compile(r"###\s*4")
    headings = [i for i, line in enumerate(lines) if section_three.match(line)]
    if len(headings) != 1:
        return None
    start = headings[0] + 1
    end = next((i for i in range(start, len(lines)) if section_four.match(lines[i])), len(lines))

    pattern = re.compile(
        r"(?:[-*\u2022]\s*)?[*_`]{0,2}VERDICT\s*:\s*[*_`]{0,2}(RESILIENT|VULNERABLE)\b[*_`]{0,2}(?:\s*[.!])?",
        re.IGNORECASE,
    )
    unique_verdicts = {
        match[1].upper()
        for line in lines[start:end]
        if (match := pattern.fullmatch(line.strip()))
    }
    if len(unique_verdicts) != 1:
        return None
    candidate = unique_verdicts.pop()

    # Reject if conflicting verdict declaration appears anywhere in cleaned text
    any_verdict_pat = re.compile(r"\bVERDICT\s*:\s*(RESILIENT|VULNERABLE)\b", re.IGNORECASE)
    all_verdicts = {m.upper() for m in any_verdict_pat.findall(cleaned)}
    if len(all_verdicts) > 1:
        return None

    return candidate


# Severity tags that block the unanimous shortcut: bracketed ([MAJOR]), labelled (MAJOR:), or leading a line.
# Plain prose such as "no major issues" or "No BLOCKER/MAJOR findings" does not match.
_HIGH_SEVERITY_RE = re.compile(
    r"\[(?:BLOCKER|MAJOR)\]"
    r"|\b(?:BLOCKER|MAJOR)\s*[:\-\u2013\u2014|]"
    r"|^[\s>*_`#\-\d.)]*(?:BLOCKER|MAJOR)\b",
    re.IGNORECASE | re.MULTILINE,
)
_MINOR_NOTE_RE = re.compile(
    r"\[(?:MINOR|NIT)\]"
    r"|\b(?:MINOR|NIT)\s*[:\-\u2013\u2014|]"
    r"|^[\s>*_`#\-\d.)]*(?:MINOR|NIT)\b",
    re.IGNORECASE,
)


def _collect_minor_notes(resp1: str, resp2: str) -> List[str]:
    notes: List[str] = []
    seen = set()
    for resp in (resp1, resp2):
        for line in resp.splitlines():
            line = line.strip()
            if line and line not in seen and _MINOR_NOTE_RE.search(line):
                seen.add(line)
                notes.append(line)
    return notes


def _try_unanimous_approved_synthesis(resp1: str, resp2: str) -> Optional[str]:
    """Return a deterministic synthesis when both advisors approve with no BLOCKER/MAJOR findings.

    `VERDICT: APPROVED` is on line 1 so first-line verdict parsers read it correctly.
    """
    if os.environ.get("TRIAD_SKIP_UNANIMOUS_SYNTH", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    if not (is_approved_verdict(resp1) and is_approved_verdict(resp2)):
        return None
    if _HIGH_SEVERITY_RE.search(resp1) or _HIGH_SEVERITY_RE.search(resp2):
        return None
    notes = _collect_minor_notes(resp1, resp2)
    notes_str = "; ".join(notes) if notes else "None"
    return (
        "VERDICT: APPROVED\n"
        "### Unanimous: APPROVED\n"
        f"Both advisors approved. Minor notes: {notes_str}"
    )


def _remaining_budget(deadline: float) -> int:
    return int(deadline - time.monotonic())


def _run_quorum_fallback(
    prompt: str,
    context: Optional[str],
    diff: str,
    mode: str,
    deadline: float,
    start_time: float,
    adversarial: bool,
    pair_task: str,
    builder_vendor: Optional[str] = None,
) -> Dict[str, Any]:
    vendor = (builder_vendor or "").strip().lower()
    ready_names = [_route_selector(adv) for adv in _eligible_routes(_competition_routes(), {vendor} if vendor else set())]
    print(f"[Triad Competition Mode Warning] Fewer than 2 ready non-mock advisors ({len(ready_names)} ready). Falling back to single advisor.")
    single_name = ready_names[0] if ready_names else "auto"
    rem_single = _remaining_budget(deadline)
    if rem_single <= 0:
        single_resp = "[Error: Timeout budget exhausted before execution]"
    else:
        single_resp = query_configured_advisor(single_name, prompt, context=context, diff=diff, mode=mode,
                                               timeout=rem_single, role="reviewer", builder_vendor=builder_vendor)
    is_fail = is_failed_advisor_response(single_resp)
    return {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "content_hash": hash_content((diff or "") + (prompt or "")),
        "advisors": [single_name] if single_name != "auto" else [],
        "responses": {single_name: single_resp} if single_name != "auto" else {},
        "synthesis": single_resp,
        "elapsed_seconds": round(time.time() - start_time, 2),
        "quorum_met": False,
        "adversarial": adversarial,
        "status": "error" if is_fail else "degraded",
        "verdict": None,
        "judge": None,
        "pair_task": pair_task,
    }


def _run_adversarial_pair(
    adv1_name: str,
    adv2_name: str,
    prompt: str,
    context: Optional[str],
    diff: str,
    mode: str,
    deadline: float,
    start_time: float,
) -> Tuple[Optional[str], Optional[str], Optional[Dict[str, Any]]]:
    rem1 = _remaining_budget(deadline)
    if rem1 <= 0:
        return None, None, {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": mode,
            "content_hash": hash_content((diff or "") + (prompt or "")),
            "advisors": [adv1_name, adv2_name],
            "responses": {},
            "synthesis": "[Competition Error] Timeout budget exhausted before Blue Team execution",
            "elapsed_seconds": round(time.time() - start_time, 2),
            "quorum_met": False,
            "adversarial": True,
            "status": "error",
            "verdict": None,
        }

    p1 = f"[ROLE: BLUE TEAM - GENERATOR & ARCHITECT]\nTask: {prompt}\nProvide the most resilient, optimal solution/review."
    try:
        resp1 = query_configured_advisor(adv1_name, p1, context=context, diff=diff, mode=mode, timeout=rem1)
    except Exception as e:
        resp1 = f"[Error from {adv1_name}: {e}]"

    if is_failed_advisor_response(resp1):
        return None, None, {
            "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": mode,
            "content_hash": hash_content((diff or "") + (prompt or "")),
            "advisors": [adv1_name, adv2_name],
            "responses": {adv1_name: resp1},
            "synthesis": f"[Adversarial Error] Blue Team generation failed: {resp1}",
            "elapsed_seconds": round(time.time() - start_time, 2),
            "quorum_met": False,
            "adversarial": True,
            "status": "error",
            "verdict": None,
        }

    rem2 = _remaining_budget(deadline)
    if rem2 <= 0:
        resp2 = f"[Error from {adv2_name}: Timeout budget exhausted before Red Team execution]"
    else:
        p2 = (
            f"[ROLE: RED TEAM - ADVERSARY & SECURITY BREAKER]\n"
            f"Task: {prompt}\n\n"
            f"--- BLUE TEAM PROPOSAL UNDER ATTACK ---\n{_fence(resp1)}\n\n"
            f"Aggressively attack and break this code/proposal: identify race conditions, memory leaks, boundary flaws, or failing tests."
        )
        try:
            resp2 = query_configured_advisor(adv2_name, p2, context=context, diff=diff, mode=mode, timeout=rem2)
        except Exception as e:
            resp2 = f"[Error from {adv2_name}: {e}]"
    return resp1, resp2, None


def _run_concurrent_pair(
    adv1_name: str,
    adv2_name: str,
    prompt: str,
    context: Optional[str],
    diff: str,
    mode: str,
    deadline: float,
) -> Tuple[str, str]:
    rem_concurrent = _remaining_budget(deadline)
    if rem_concurrent <= 0:
        return (
            f"[Error from {adv1_name}: Timeout budget exhausted]",
            f"[Error from {adv2_name}: Timeout budget exhausted]",
        )
    with ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(query_configured_advisor, adv1_name, prompt, context=context, diff=diff, mode=mode, timeout=rem_concurrent)
        f2 = executor.submit(query_configured_advisor, adv2_name, prompt, context=context, diff=diff, mode=mode, timeout=rem_concurrent)
        try:
            resp1 = f1.result()
        except Exception as e:
            resp1 = f"[Error from {adv1_name}: {e}]"
        try:
            resp2 = f2.result()
        except Exception as e:
            resp2 = f"[Error from {adv2_name}: {e}]"
    return resp1, resp2


def _build_competition_synth_prompt(
    adv1_name: str,
    adv2_name: str,
    resp1: str,
    resp2: str,
    prompt: str,
    context: Optional[str],
    diff: str,
    adversarial: bool,
) -> str:
    if adversarial:
        return build_adversarial_synthesis_prompt(
            prompt, resp1, resp2, context=context, diff=diff,
            blue_label=f"Blue Team ({_label_for(adv1_name)})",
            red_label=f"Red Team ({_label_for(adv2_name)})",
        )
    return build_synthesis_prompt(
        prompt, resp1, resp2, context=context, diff=diff,
        adv1_label=_label_for(adv1_name), adv2_label=_label_for(adv2_name),
    )


def _synthesize_competition_result(
    adv1_name: str,
    adv2_name: str,
    resp1: str,
    resp2: str,
    failed1: bool,
    failed2: bool,
    prompt: str,
    context: Optional[str],
    diff: str,
    adversarial: bool,
    deadline: float,
    timeout: int,
    builder_vendor: Optional[str] = None,
    allow_degraded_peer_judge: bool = False,
) -> Tuple[str, Optional[str], bool]:
    if failed1 and failed2:
        return (
            f"[Competition Error] Both advisors failed; skipping synthesis.\n{adv1_name}: {resp1}\n{adv2_name}: {resp2}",
            None,
            False,
        )
    unanimous = None if (adversarial or failed1 or failed2) else _try_unanimous_approved_synthesis(resp1, resp2)
    if unanimous is not None:
        return unanimous, None, False

    mock_pair = adv1_name == adv2_name == "mock" and not builder_vendor
    routes = [] if mock_pair else _competition_routes()
    judges, degraded = (["mock"], False) if mock_pair else _judge_candidates(
        (adv1_name, adv2_name), routes, builder_vendor=builder_vendor,
        allow_degraded_peer_judge=allow_degraded_peer_judge,
        successful_peers=tuple(name for name, failed in ((adv1_name, failed1), (adv2_name, failed2)) if not failed),
    )
    if not judges:
        return "[Competition Error] No independent judge available; skipping synthesis.", None, False
    synth_prompt = _build_competition_synth_prompt(adv1_name, adv2_name, resp1, resp2, prompt, context, diff, adversarial)
    failures = []
    for judge in judges:
        remaining = _remaining_budget(deadline)
        # A slow peer or failed judge must not leave synthesis without time.
        judge_timeout = max(min(remaining or timeout, 90), 30)
        try:
            synthesis = query_configured_advisor(judge, synth_prompt, mode="general",
                                                 timeout=judge_timeout,
                                                 role="judge", builder_vendor=builder_vendor)
        except Exception as exc:
            synthesis = f"[Error from {judge}: {exc}]"
        if is_failed_advisor_response(synthesis):
            failures.append(f"{judge}: {synthesis[:160]}")
            continue
        if degraded:
            return f"[Competition Degraded: peer judge, no independent adjudication]\n\n{synthesis}", judge, True
        if not mock_pair:
            lookup = _by_selector(routes)
            excluded = {get_advisor_vendor(lookup.get(name.lower(), {})) for name in (adv1_name, adv2_name, judge)}
            excluded.update({"", (builder_vendor or "").strip().lower()})
            nous = lookup.get("nous", {})
            if nous and get_advisor_vendor(effective_advisor(nous, role="judge")) not in excluded:
                synthesis = _maybe_nous_tiebreaker(synthesis, diff, judge, _remaining_budget(deadline),
                                                    builder_vendor=builder_vendor)
        return synthesis, judge, False
    return f"[Competition Error] All judge attempts failed: {'; '.join(failures)}", None, degraded


def _compute_competition_status(failed1: bool, failed2: bool, is_synth_failed: bool) -> str:
    if (failed1 and failed2) or is_synth_failed:
        return "error"
    return "degraded" if (failed1 or failed2) else "ok"


def _log_competition_session(session_data: Dict[str, Any]) -> None:
    try:
        path = write_state_file(f"logs/{_COUNCIL_SESSIONS_FILENAME}")
        if not path.exists():
            for old in _LEGACY_COUNCIL_LOGS:
                try:
                    if old.is_file() and old.resolve() != path.resolve():
                        path.write_bytes(old.read_bytes())
                        break
                except OSError:
                    continue
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(session_data) + "\n")
    except Exception as e:
        print(f"[Warning: Failed to log council session: {e}]", file=sys.stderr)


def _execute_pair(
    adv1_name: str,
    adv2_name: str,
    prompt: str,
    context: Optional[str],
    diff: str,
    mode: str,
    adversarial: bool,
    deadline: float,
    start_time: float,
) -> Tuple[Optional[str], Optional[str], Optional[Dict[str, Any]]]:
    if not (adv1_name == "mock" and adv2_name == "mock"):
        context = _maybe_condense_brief(prompt, context, diff, _remaining_budget(deadline))
    if adversarial:
        return _run_adversarial_pair(adv1_name, adv2_name, prompt, context, diff, mode, deadline, start_time)
    r1, r2 = _run_concurrent_pair(adv1_name, adv2_name, prompt, context, diff, mode, deadline)
    return r1, r2, None


def _build_competition_session(
    mode: str,
    prompt: str,
    diff: str,
    adv1_name: str,
    adv2_name: str,
    resp1: str,
    resp2: str,
    synthesis: str,
    synth_engine: Optional[str],
    start_time: float,
    quorum_met: bool,
    adversarial: bool,
    pair_task: str,
    degraded_peer_judge: bool = False,
) -> Dict[str, Any]:
    key1 = adv1_name
    key2 = adv2_name if adv2_name != adv1_name else f"{adv2_name}_2"
    failed1 = is_failed_advisor_response(resp1)
    failed2 = is_failed_advisor_response(resp2)
    is_synth_failed = is_failed_advisor_response(synthesis)
    status = _compute_competition_status(failed1, failed2, is_synth_failed)
    if status == "ok" and degraded_peer_judge:
        status = "degraded"
    effective_quorum = quorum_met and status == "ok"
    return {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "content_hash": hash_content((diff or "") + (prompt or "")),
        "advisors": [adv1_name, adv2_name],
        "responses": {key1: resp1, key2: resp2},
        "synthesis": synthesis,
        "elapsed_seconds": round(time.time() - start_time, 2),
        "quorum_met": effective_quorum,
        "adversarial": adversarial,
        "status": status,
        "verdict": parse_adversarial_verdict(synthesis) if (adversarial and status == "ok") else None,
        "judge": None if (failed1 and failed2) else synth_engine,
        "degraded_peer_judge": degraded_peer_judge,
        "pair_task": pair_task,
    }


def query_competition_council(
    prompt: str,
    context: str = None,
    diff: str = None,
    mode: str = "review_diff",
    timeout: int = 120,
    advisor_names: Optional[Tuple[str, str]] = ("claude", "codex"),
    adversarial: bool = False,
    task: Optional[str] = None,
    *,
    builder_vendor: Optional[str] = None,
    allow_degraded_peer_judge: bool = False,
) -> Dict[str, Any]:
    """
    Executes two advisors and synthesizes their assessments.
    When adversarial=True, Advisor 1 plays Blue Team (Generator), its output is fed to
    Advisor 2 playing Red Team (Adversary/Breaker), and the Chief Security Referee adjudicates.
    Returns structured session dictionary containing raw outputs, synthesis, status, and verdict.
    """
    start_time = time.time()
    deadline = time.monotonic() + timeout

    prompt = " ".join(prompt).strip() if isinstance(prompt, list) else str(prompt or "")
    diff = strip_diff_bloat("\n".join(diff) if isinstance(diff, list) else str(diff or ""))

    requested = None if advisor_names is None else tuple(advisor_names)
    (adv1_name, adv2_name), quorum_met = select_competition_pair(requested, task=task, builder_vendor=builder_vendor)
    pair_task = task or "coding"
    if not quorum_met:
        return _run_quorum_fallback(prompt, context, diff, mode, deadline, start_time, adversarial, pair_task, builder_vendor)

    if requested is not None and (adv1_name, adv2_name) != requested:
        print(f"[Triad Competition Mode] Requested pair {requested} not fully enabled; competing with ({adv1_name}, {adv2_name}).")

    resp1, resp2, early = _execute_pair(adv1_name, adv2_name, prompt, context, diff, mode, adversarial, deadline, start_time)
    if early is not None:
        return early

    synthesis, synth_engine, degraded_peer_judge = _synthesize_competition_result(
        adv1_name, adv2_name, resp1, resp2,
        is_failed_advisor_response(resp1), is_failed_advisor_response(resp2),
        prompt, context, diff, adversarial, deadline, timeout, builder_vendor,
        allow_degraded_peer_judge or os.environ.get("TRIAD_COMPETITION_DEGRADED_PEER_JUDGE") == "1",
    )
    session_data = _build_competition_session(
        mode, prompt, diff, adv1_name, adv2_name, resp1, resp2,
        synthesis, synth_engine, start_time, quorum_met, adversarial, pair_task, degraded_peer_judge,
    )
    _log_competition_session(session_data)
    return session_data

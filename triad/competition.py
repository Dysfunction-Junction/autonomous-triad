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
        dispatch_allowed, rank_advisors_for_task,
    )
    from triad.procutil import is_failed_advisor_response, strip_diff_bloat, prepare_synthesis_evidence, is_approved_verdict
    from triad.circuit import is_circuit_open
except ImportError:
    from advisor_manager import (
        query_configured_advisor, get_advisors, is_test_advisor, advisor_is_ready,
        dispatch_allowed, rank_advisors_for_task,
    )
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
            if not dispatch_allowed(adv) or is_circuit_open(name):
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


def _maybe_nous_tiebreaker(synthesis: str, diff: str, synth_engine: Optional[str], rem_timeout: int) -> str:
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
    tie_resp = query_configured_advisor("nous", tie_prompt, mode="general", timeout=min(45, rem_timeout))
    if is_failed_advisor_response(tie_resp):
        return synthesis
    return f"{synthesis.rstrip()}\n\n### Tiebreaker (Nous)\n{tie_resp.strip()}"


def hash_content(text: str) -> str:
    """Generate a hash of diff or prompt for session correlation (non-security use)."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:12]


def _ready_production_names() -> List[str]:
    names: List[str] = []
    for a in get_advisors(enabled_only=True, production_only=True):
        name = str(a.get("name") or "")
        if not name or is_circuit_open(name):
            continue
        if not dispatch_allowed(a):
            continue
        ok, _ = advisor_is_ready(a)
        if ok:
            names.append(name)
    return names


def select_competition_pair(
    requested: Optional[Tuple[str, str]] = DEFAULT_ADVISOR_PAIR,
    *,
    task: Optional[str] = None,
) -> Tuple[Tuple[str, str], bool]:
    """
    Resolve which two advisors should compete.

    Explicit ``requested`` pairs keep today's backfill algorithm (still filtered by
    ``dispatch_allowed``). ``requested is None`` ranks by lane strengths for ``task``.
    """
    if requested is not None and "mock" in requested:
        return requested, True

    enabled = [a for a in get_advisors(enabled_only=True) if not is_test_advisor(a)]
    if len(enabled) < 2:
        fallback = requested or DEFAULT_ADVISOR_PAIR
        return fallback, False

    ready_names = _ready_production_names()

    if requested is None:
        lane = (task or "coding").strip().lower()
        if lane in ("", "auto", "general"):
            lane = "coding"
        pool = [
            a for a in get_advisors(enabled_only=True, production_only=True)
            if str(a.get("name") or "") in ready_names
        ]
        ranked = rank_advisors_for_task(pool, lane)
        names = [str(a.get("name") or "") for a in ranked if a.get("name")]
        if len(names) >= 2:
            return (names[0], names[1]), True
        return DEFAULT_ADVISOR_PAIR, False

    pair: List[str] = []
    for name in requested:
        if name in ready_names and name not in pair:
            pair.append(name)
    for name in ready_names:
        if len(pair) >= 2:
            break
        if name not in pair:
            pair.append(name)

    if len(pair) >= 2:
        return (pair[0], pair[1]), True
    return requested, False


def select_judge(pair: Tuple[str, str], task: Optional[str] = "judge") -> Optional[str]:
    """Best ready judge outside the competing pair. Strength 0 is excluded by the ranker."""
    lane = (task or "judge").strip().lower() or "judge"
    exclude = {pair[0], pair[1]}
    pool = [
        a for a in get_advisors(enabled_only=True, production_only=True)
        if str(a.get("name") or "") not in exclude
        and str(a.get("name") or "") in _ready_production_names()
    ]
    ranked = rank_advisors_for_task(pool, lane)
    for adv in ranked:
        name = str(adv.get("name") or "")
        if name:
            return name
    return None


def _label_for(name: str) -> str:
    if name in DEFAULT_LABELS:
        return DEFAULT_LABELS[name]
    for a in get_advisors():
        if a.get("name") == name:
            return a.get("display_name", name)
    return name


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


def parse_adversarial_verdict(synthesis: str) -> Optional[str]:
    """
    Parses the final authoritative adversarial verdict from Chief Security Referee synthesis.
    Strips code blocks (backticks, tildes, indented code) and quotes to prevent spoofing.
    Strictly requires an authoritative Section 3 (Adversarial Arena Verdict) and a standalone
    verdict declaration. Returns 'RESILIENT', 'VULNERABLE', or None if ambiguous, missing, or conflicting.
    """
    if not synthesis:
        return None

    # 1. Line-based scanner tracking opening delimiter character and length
    lines = synthesis.splitlines()
    out = []
    fence_char = None
    fence_len = 0

    for line in lines:
        stripped = line.strip()
        m = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence_char is None:
            if m:
                delimiter = m.group(1)
                fence_char = delimiter[0]
                fence_len = len(delimiter)
                continue
            # Strip blockquotes (> ...)
            if stripped.startswith(">"):
                continue
            # Strip indented code blocks (4 spaces or tab at start of line)
            if line.startswith("    ") or line.startswith("\t"):
                continue
            out.append(line)
        else:
            # Inside code fence: check for matching closing fence
            if m:
                delimiter = m.group(1)
                if delimiter[0] == fence_char and len(delimiter) >= fence_len:
                    rest = line[m.end():].strip()
                    if not rest:
                        fence_char = None
                        fence_len = 0

    cleaned = "\n".join(out)

    # 2. Strictly require exactly one authoritative Section 3
    section_three = re.compile(r"###\s*3\.?\s*(?:Adversarial Arena )?Verdict\b", re.IGNORECASE)
    section_four = re.compile(r"###\s*4")
    lines = cleaned.splitlines()
    headings = [i for i, line in enumerate(lines) if section_three.match(line)]
    if len(headings) != 1:
        return None
    start = headings[0] + 1
    end = next((i for i in range(start, len(lines)) if section_four.match(lines[i])), len(lines))

    # 3. Find standalone verdict declaration lines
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
    notes: List[str] = []
    seen = set()
    for resp in (resp1, resp2):
        for line in resp.splitlines():
            line = line.strip()
            if not _MINOR_NOTE_RE.search(line):
                continue
            if line and line not in seen:
                seen.add(line)
                notes.append(line)
    notes_str = "; ".join(notes) if notes else "None"
    return (
        "VERDICT: APPROVED\n"
        "### Unanimous: APPROVED\n"
        f"Both advisors approved. Minor notes: {notes_str}"
    )


def query_competition_council(
    prompt: str,
    context: str = None,
    diff: str = None,
    mode: str = "review_diff",
    timeout: int = 120,
    advisor_names: Optional[Tuple[str, str]] = ("claude", "codex"),
    adversarial: bool = False,
    task: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Executes two advisors and synthesizes their assessments.
    When adversarial=True, Advisor 1 plays Blue Team (Generator), its output is fed to
    Advisor 2 playing Red Team (Adversary/Breaker), and the Chief Security Referee adjudicates.
    Returns structured session dictionary containing raw outputs, synthesis, status, and verdict.
    """
    start_time = time.time()
    start_mono = time.monotonic()
    deadline = start_mono + timeout

    def _rem_timeout() -> int:
        return int(deadline - time.monotonic())

    if isinstance(prompt, list):
        prompt = " ".join(prompt).strip()
    if isinstance(diff, list):
        diff = "\n".join(diff)
    prompt = str(prompt or "")
    diff = strip_diff_bloat(str(diff or ""))

    results = {}

    # Resolve the competing pair against the live config (quorum + substitution)
    requested = None if advisor_names is None else tuple(advisor_names)
    (adv1_name, adv2_name), quorum_met = select_competition_pair(requested, task=task)
    pair_task = (task or "coding")
    if not quorum_met:
        ready_names = _ready_production_names()
        print(f"[Triad Competition Mode Warning] Fewer than 2 ready non-mock advisors ({len(ready_names)} ready). Falling back to single advisor.")
        single_name = ready_names[0] if ready_names else "auto"
        rem_single = _rem_timeout()
        if rem_single <= 0:
            single_resp = "[Error: Timeout budget exhausted before execution]"
        else:
            single_resp = query_configured_advisor(single_name, prompt, context=context, diff=diff, mode=mode, timeout=rem_single)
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
    if requested is not None and (adv1_name, adv2_name) != requested:
        print(f"[Triad Competition Mode] Requested pair {requested} not fully enabled; competing with ({adv1_name}, {adv2_name}).")

    if not (adv1_name == "mock" and adv2_name == "mock"):
        context = _maybe_condense_brief(prompt, context, diff, _rem_timeout())

    if adversarial:
        # Sequential Blue -> Red: Blue Team generates proposal/defense
        rem1 = _rem_timeout()
        if rem1 <= 0:
            return {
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

        # If Blue Team generation fails, do not run Red Team attack on error string
        if is_failed_advisor_response(resp1):
            elapsed = time.time() - start_time
            return {
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                "mode": mode,
                "content_hash": hash_content((diff or "") + (prompt or "")),
                "advisors": [adv1_name, adv2_name],
                "responses": {adv1_name: resp1},
                "synthesis": f"[Adversarial Error] Blue Team generation failed: {resp1}",
                "elapsed_seconds": round(elapsed, 2),
                "quorum_met": False,
                "adversarial": True,
                "status": "error",
                "verdict": None,
            }

        rem2 = _rem_timeout()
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
    else:
        # Concurrent evaluation
        rem_concurrent = _rem_timeout()
        if rem_concurrent <= 0:
            resp1 = f"[Error from {adv1_name}: Timeout budget exhausted]"
            resp2 = f"[Error from {adv2_name}: Timeout budget exhausted]"
        else:
            with ThreadPoolExecutor(max_workers=2) as executor:
                future_adv1 = executor.submit(
                    query_configured_advisor,
                    adv1_name,
                    prompt,
                    context=context,
                    diff=diff,
                    mode=mode,
                    timeout=rem_concurrent
                )
                future_adv2 = executor.submit(
                    query_configured_advisor,
                    adv2_name,
                    prompt,
                    context=context,
                    diff=diff,
                    mode=mode,
                    timeout=rem_concurrent
                )

                try:
                    resp1 = future_adv1.result()
                except Exception as e:
                    resp1 = f"[Error from {adv1_name}: {e}]"

                try:
                    resp2 = future_adv2.result()
                except Exception as e:
                    resp2 = f"[Error from {adv2_name}: {e}]"

    key1 = adv1_name
    key2 = adv2_name if adv2_name != adv1_name else f"{adv2_name}_2"
    results[key1] = resp1
    results[key2] = resp2

    failed1 = is_failed_advisor_response(resp1)
    failed2 = is_failed_advisor_response(resp2)

    # 2. Synthesize using a *successful* advisor. If both reviews failed, do not
    #    burn another full timeout synthesizing two error strings.
    # Synthesis uses the remaining timeout budget, clamped between 30s and 90s
    rem_synth = _rem_timeout()
    synth_timeout = max(min(rem_synth if rem_synth > 0 else timeout, 90), 30)
    synth_engine = None
    if failed1 and failed2:
        synthesis = (
            f"[Competition Error] Both advisors failed; skipping synthesis.\n"
            f"{adv1_name}: {resp1}\n{adv2_name}: {resp2}"
        )
    else:
        unanimous = None if (adversarial or failed1 or failed2) else _try_unanimous_approved_synthesis(resp1, resp2)
        if unanimous is not None:
            synthesis = unanimous
        else:
            if adversarial:
                # Blue never judges itself. Prefer an independent judge by lane strength.
                if adv1_name == adv2_name == "mock":
                    synth_engine = "mock"
                else:
                    synth_engine = select_judge((adv1_name, adv2_name)) or (
                        adv2_name if not failed2 else adv1_name
                    )
                synth_prompt = build_adversarial_synthesis_prompt(
                    prompt, resp1, resp2, context=context, diff=diff,
                    blue_label=f"Blue Team ({_label_for(adv1_name)})",
                    red_label=f"Red Team ({_label_for(adv2_name)})",
                )
            else:
                synth_engine = select_judge((adv1_name, adv2_name))
                if not synth_engine:
                    synth_engine = adv2_name if failed1 and not failed2 else adv1_name
                synth_prompt = build_synthesis_prompt(
                    prompt, resp1, resp2, context=context, diff=diff,
                    adv1_label=_label_for(adv1_name), adv2_label=_label_for(adv2_name),
                )
            synthesis = query_configured_advisor(synth_engine, synth_prompt, mode="general", timeout=synth_timeout)
            if is_failed_advisor_response(synthesis):
                # Retry the successful competitor once. Never the judge again. Never a fourth model.
                if not failed1 and adv1_name != synth_engine:
                    other = adv1_name
                elif not failed2 and adv2_name != synth_engine:
                    other = adv2_name
                else:
                    other = adv2_name if adv1_name == synth_engine else adv1_name
                if other != synth_engine:
                    synthesis = query_configured_advisor(other, synth_prompt, mode="general", timeout=synth_timeout)
            if not is_failed_advisor_response(synthesis) and not (adv1_name == adv2_name == "mock"):
                synthesis = _maybe_nous_tiebreaker(synthesis, diff, synth_engine, _rem_timeout())

    elapsed = time.time() - start_time
    is_synth_failed = is_failed_advisor_response(synthesis)
    if (failed1 and failed2) or is_synth_failed:
        status = "error"
    elif failed1 or failed2:
        status = "degraded"
    else:
        status = "ok"

    effective_quorum = quorum_met and (not failed1) and (not failed2) and (not is_synth_failed)
    verdict = None
    if adversarial and status == "ok":
        verdict = parse_adversarial_verdict(synthesis)

    session_data = {
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "content_hash": hash_content((diff or "") + (prompt or "")),
        "advisors": [adv1_name, adv2_name],
        "responses": {
            key1: resp1,
            key2: resp2
        },
        "synthesis": synthesis,
        "elapsed_seconds": round(elapsed, 2),
        "quorum_met": effective_quorum,
        "adversarial": adversarial,
        "status": status,
        "verdict": verdict,
        "judge": synth_engine if not (failed1 and failed2) else None,
        "pair_task": pair_task,
    }

    # 3. Log to telemetry file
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

    return session_data

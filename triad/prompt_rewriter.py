"""
Autonomous Multi-Agent Triad: Prompt Rewriter (prompt_rewriter.py).

Expands sparse developer prompts into fully-specified agent briefs without
burning subscription tokens. Uses the local Intent Engine for routing metadata
and deterministic templates for structure.

Optional ``--llm`` mode can polish via the advisory council, but the default
path is pure local / zero-cost.
"""

# Tags: intent, review
# Links: triad/intent_engine.py, triad/prw.py
# Queries: "how is a rough prompt expanded", "what does the rewriter add before a review"

from __future__ import annotations

import json
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

try:
    from triad.intent_engine import IntentClassification, classify_intent
except ImportError:
    from intent_engine import IntentClassification, classify_intent  # type: ignore

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")


# ---------------------------------------------------------------------------
# Heuristics
# ---------------------------------------------------------------------------

_STOPWORDS = {
    "a", "an", "the", "to", "for", "of", "and", "or", "in", "on", "at", "is",
    "it", "this", "that", "with", "from", "into", "my", "me", "we", "you",
    "please", "just", "can", "could", "would", "should", "i", "im", "i'm",
    "want", "need", "make", "do", "be", "as", "by", "up", "out", "about",
}

_QUESTION_RE = re.compile(
    r"\b(what|why|how|when|where|which|who|does|do|is|are|can|should|would)\b|\?",
    re.IGNORECASE,
)
_ACTION_RE = re.compile(
    r"\b(fix|add|implement|create|build|refactor|rename|delete|remove|update|"
    r"migrate|rewrite|optimize|debug|review|test|write|port|wire|integrate|"
    r"deploy|document|explain|compare|design|investigate|trace|diagnose)\b",
    re.IGNORECASE,
)
_CONSTRAINT_RE = re.compile(
    r"\b(don't|do not|without|must not|never|only|no\s+\w+|avoid|keep|"
    r"preserve|don't touch|do not touch|backwards?[- ]compat|no new deps|"
    r"no new dependencies|minimal|small change|surgical)\b",
    re.IGNORECASE,
)
_ABS_PATH_RE = re.compile(r"(?:[A-Za-z]:)?(?:[\\/][\w.-]+)+\.\w{1,8}")
_REL_PATH_RE = re.compile(r"[\w.-]+(?:/[\w.-]+)+\.\w{1,8}")
_EXT_PATH_RE = re.compile(
    r"[\w.-]+\.(?:py|tsx?|jsx?|go|rs|java|kt|cs|rb|php|md|json)\b",
    re.IGNORECASE,
)
_EXT_CFG_PATH_RE = re.compile(
    r"[\w.-]+\.(?:yaml|yml|toml|sql|sh|ps1)\b",
    re.IGNORECASE,
)
_ERROR_HINT_RE = re.compile(
    r"\b(error|exception|traceback|stack trace|fails?|failing|crash(?:es|ed|ing)?|"
    r"broken|bug|regression|TypeError|ReferenceError|panic)\b",
    re.IGNORECASE,
)
_SCOPE_HINT_RE = re.compile(
    r"\b(entire|whole|all files|codebase|repo[- ]wide|everywhere|project[- ]wide)\b",
    re.IGNORECASE,
)


@dataclass
class Ambiguity:
    code: str
    question: str
    severity: str  # high | medium | low


@dataclass
class RewrittenPrompt:
    """Structured expansion of a raw developer prompt."""

    original: str
    rewritten: str
    intent: str
    confidence: float
    high_stakes: bool
    task_category: str
    suggested_mode: str
    suggested_engine: str
    suggested_model_tier: str
    goal: str
    action: str
    constraints: List[str] = field(default_factory=list)
    paths: List[str] = field(default_factory=list)
    acceptance_criteria: List[str] = field(default_factory=list)
    out_of_scope: List[str] = field(default_factory=list)
    ambiguities: List[Ambiguity] = field(default_factory=list)
    missing_context: List[str] = field(default_factory=list)
    efficiency_notes: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        return payload


# ---------------------------------------------------------------------------
# Extraction helpers
# ---------------------------------------------------------------------------

def _clean_prompt(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def _extract_paths(text: str) -> List[str]:
    src = text or ""
    found = []
    for pattern in (_ABS_PATH_RE, _REL_PATH_RE, _EXT_PATH_RE, _EXT_CFG_PATH_RE):
        for m in pattern.finditer(src):
            p = m.group(0)
            if p not in found and not any(p in existing and p != existing for existing in found):
                found.append(p)
    return found


def _extract_constraints(text: str) -> List[str]:
    constraints: List[str] = []
    # Split on sentence ends and dash/semicolon clause breaks, then keep
    # only the clause that actually carries the constraint (avoids
    # "fix X — don't touch Y" becoming "X — don't touch Y").
    parts = re.split(r"[.!?\n;]+|(?<=\s)[\u2014\u2013-](?=\s)", text or "")
    for sentence in parts:
        s = sentence.strip(" \t\"'")
        if not s or len(s) < 3:
            continue
        if not _CONSTRAINT_RE.search(s):
            continue
        # Drop leading junk like "Ts" fragments if any slipped through
        s = re.sub(r"^[A-Za-z]{1,3}\s+[—–-]\s+", "", s).strip()
        cleaned = s[0].upper() + s[1:] if len(s) > 1 else s.upper()
        if cleaned not in constraints:
            constraints.append(cleaned)
    return constraints


_INTENT_DEFAULT_VERBS = {
    "REVIEW": "review",
    "DEBUG": "debug",
    "ARCHITECT": "design",
    "GATE": "verify",
    "SCRAPE": "extract",
    "BROWSE": "locate",
    "REASONING": "analyze",
    "MEMORY": "recall",
    "DEVICE": "operate",
    "MICRO": "format",
    "SYNC": "synchronize",
    "MESH": "coordinate",
    "DOCTOR": "audit",
}

_INTENT_FIXED_ACTIONS = {
    "REVIEW": "Review the change set for correctness, regressions, and risk.",
    "ARCHITECT": "Compare options, recommend one approach, and justify tradeoffs.",
    "GATE": "Run verification (types/tests/review) and report blockers.",
}

_ACTION_DIAGNOSE_FIX = "Diagnose root cause, apply a minimal fix, and verify."
_ACTION_IMPLEMENT_TESTS = "Implement the requested behavior with tests or a verification step."

_VERB_FIXED_ACTIONS = {
    "fix": _ACTION_DIAGNOSE_FIX,
    "debug": _ACTION_DIAGNOSE_FIX,
    "diagnose": _ACTION_DIAGNOSE_FIX,
    "add": _ACTION_IMPLEMENT_TESTS,
    "implement": _ACTION_IMPLEMENT_TESTS,
    "create": _ACTION_IMPLEMENT_TESTS,
    "build": _ACTION_IMPLEMENT_TESTS,
    "write": _ACTION_IMPLEMENT_TESTS,
    "refactor": "Refactor without changing external behavior; keep the diff surgical.",
    "explain": "Explain clearly with references to concrete code/paths; no edits.",
    "compare": "Compare options with tradeoffs and a recommendation.",
    "review": "Review for bugs, edge cases, and maintainability; prioritize findings.",
}


def _infer_action(text: str, classification: IntentClassification) -> str:
    m = _ACTION_RE.search(text or "")
    verb = m.group(1).lower() if m else _INTENT_DEFAULT_VERBS.get(classification.intent, "implement")

    if classification.intent == "DEBUG" or _ERROR_HINT_RE.search(text or ""):
        return _ACTION_DIAGNOSE_FIX
    if classification.intent in _INTENT_FIXED_ACTIONS:
        return _INTENT_FIXED_ACTIONS[classification.intent]
    if _QUESTION_RE.search(text or "") and not _ACTION_RE.search(text or ""):
        return "Answer the question with concrete evidence; do not change code unless asked."
    return _VERB_FIXED_ACTIONS.get(verb, f"{verb.capitalize()} the requested change with minimal scope.")


def _infer_goal(text: str) -> str:
    cleaned = _clean_prompt(text)
    if not cleaned:
        return "Unspecified goal — prompt was empty."
    # Prefer the user's words as the goal spine
    if len(cleaned) <= 160:
        return cleaned.rstrip(".")
    # Truncate long prompts to a goal-sized summary line
    first = re.split(r"[.!?\n]", cleaned, maxsplit=1)[0].strip()
    return first[:200] if first else cleaned[:200]


def _default_acceptance(classification: IntentClassification, paths: Sequence[str], is_question: bool) -> List[str]:
    if is_question:
        return [
            "Answer addresses the actual question (not a related tangent).",
            "Claims are grounded in files, commands, or observable behavior when possible.",
            "Uncertainty is stated explicitly rather than invented.",
        ]
    criteria = [
        "Changes match the stated goal and stay within declared scope.",
        "No unrelated refactors or drive-by edits.",
    ]
    if paths:
        criteria.append(f"Primary touchpoints respected: {', '.join(paths[:6])}.")
    if classification.intent in ("DEBUG", "REVIEW", "GATE") or classification.task_category == "coding":
        criteria.append("Verification step included (test, typecheck, or concrete manual check).")
    if classification.high_stakes:
        criteria.append("Security/data-loss risks called out; irreversible actions require explicit confirmation.")
    return criteria


def _default_out_of_scope(classification: IntentClassification, text: str) -> List[str]:
    items = [
        "Unrelated refactors, renames, or formatting sweeps.",
        "New dependencies unless explicitly requested.",
        "Committing, pushing, or opening PRs unless explicitly requested.",
    ]
    if _QUESTION_RE.search(text or "") and not _ACTION_RE.search(text or ""):
        items.insert(0, "Code or config mutations (this is a question, not an implementation request).")
    if not _SCOPE_HINT_RE.search(text or ""):
        items.append("Repo-wide rewrites beyond the files/paths implied by the request.")
    if classification.intent == "MICRO":
        items = ["Behavioral changes", "Architecture shifts", "New features"]
    return items


def _check_intent_ambiguities(
    cleaned: str,
    classification: IntentClassification,
    paths: Sequence[str],
    is_question: bool,
) -> List[Ambiguity]:
    amb: List[Ambiguity] = []
    if not paths and classification.intent in ("DEBUG", "REVIEW", "GENERAL", "MICRO") and not is_question:
        amb.append(
            Ambiguity(
                "missing_paths",
                "Which files, packages, or entrypoints should be touched or inspected?",
                "medium",
            )
        )
    if classification.intent == "DEBUG" and not _ERROR_HINT_RE.search(cleaned):
        amb.append(
            Ambiguity(
                "missing_error",
                "What is the exact error message, stack trace, or failing test name?",
                "high",
            )
        )
    lowered = cleaned.lower()
    if classification.intent == "ARCHITECT" and "compare" not in lowered and " vs " not in lowered and "should" not in lowered:
        amb.append(
            Ambiguity(
                "missing_options",
                "What options are on the table, and what constraints matter most (latency, cost, complexity)?",
                "low",
            )
        )
    return amb


def _find_ambiguities(
    text: str,
    classification: IntentClassification,
    paths: Sequence[str],
    constraints: Sequence[str],
) -> List[Ambiguity]:
    amb: List[Ambiguity] = []
    cleaned = _clean_prompt(text)
    words = [w for w in re.split(r"\W+", cleaned.lower()) if w and w not in _STOPWORDS]
    is_question = bool(_QUESTION_RE.search(cleaned)) and not bool(_ACTION_RE.search(cleaned))

    if len(cleaned) < 12:
        amb.append(Ambiguity("too_short", "What exactly should be done, and to which file/system?", "high"))
    elif len(words) <= 3 and not paths:
        amb.append(Ambiguity("underspecified", "Can you name the target file, feature, or error?", "high"))

    amb.extend(_check_intent_ambiguities(cleaned, classification, paths, is_question))

    if _SCOPE_HINT_RE.search(cleaned):
        amb.append(
            Ambiguity(
                "broad_scope",
                "Repo-wide scope is expensive — can this be limited to a directory or module?",
                "medium",
            )
        )
    if classification.high_stakes and not constraints:
        amb.append(
            Ambiguity(
                "high_stakes_no_constraints",
                "This looks high-stakes (auth/payments/migrations). Any hard constraints (no downtime, backwards compatible, no schema drop)?",
                "high",
            )
        )
    if is_question and classification.intent == "GENERAL":
        amb.append(
            Ambiguity(
                "question_vs_action",
                "Is this ask-only, or should the agent also implement a fix/change?",
                "medium",
            )
        )

    return amb


def _missing_context(classification: IntentClassification, text: str, paths: Sequence[str]) -> List[str]:
    missing: List[str] = []
    if classification.intent == "DEBUG":
        if not _ERROR_HINT_RE.search(text or ""):
            missing.append("Exact error text / stack trace / failing command output")
        missing.append("Reproduction steps (command, inputs, environment)")
    if classification.intent == "REVIEW" and "diff" not in (text or "").lower():
        missing.append("Diff source (staged, unstaged, PR URL, or paste)")
    if classification.intent == "ARCHITECT":
        missing.append("Current constraints: scale, latency, team familiarity, must-keep interfaces")
    if not paths and classification.intent in ("GENERAL", "DEBUG", "REVIEW"):
        missing.append("Relevant file paths or module names")
    if classification.high_stakes:
        missing.append("Blast radius / rollback plan expectations")
    return missing


def _efficiency_notes(classification: IntentClassification, text: str, paths: Sequence[str]) -> List[str]:
    notes: List[str] = []
    if classification.efficiency_rationale:
        notes.append(classification.efficiency_rationale)
    if _SCOPE_HINT_RE.search(text or ""):
        notes.append("Broad scope inflates tokens — prefer path-bounded requests.")
    if not paths and classification.intent in ("DEBUG", "GENERAL", "REVIEW"):
        notes.append("Adding 1–3 concrete paths usually cuts exploratory tool calls.")
    if classification.suggested_model_tier in ("tier_0_local", "tier_0_or_flash", "local_tools_or_slm"):
        notes.append(f"Suitable for cheaper tier: {classification.suggested_model_tier}.")
    if classification.high_stakes:
        notes.append("High-stakes: dual-advisor competition may be worth the extra tokens.")
    return notes


# ---------------------------------------------------------------------------
# Core rewrite
# ---------------------------------------------------------------------------

def _merge_rewrite_paths(original: str, context: Optional[str]) -> List[str]:
    paths = _extract_paths(original)
    if context:
        for p in _extract_paths(context):
            if p not in paths:
                paths.append(p)
    return paths


def _merge_rewrite_constraints(original: str, extra_constraints: Optional[Sequence[str]]) -> tuple[List[str], List[str]]:
    user_constraints = _extract_constraints(original)
    for c in extra_constraints or ():
        c = (c or "").strip()
        if c and c not in user_constraints:
            user_constraints.append(c)

    hygiene = (
        "Prefer the smallest change that satisfies acceptance criteria.",
        "Do not invent files, APIs, or test results — inspect or say what's unknown.",
        "Do not commit/push unless explicitly requested.",
    )
    constraints = list(user_constraints)
    for h in hygiene:
        if h not in constraints:
            constraints.append(h)
    return user_constraints, constraints


@dataclass(frozen=True)
class RepoContextOptions:
    """Bounds and path overrides for §5.8 compact repository context."""

    max_agents_chars: int = 2500
    decision_log_limit: int = 20
    index_limit: int = 5
    decision_log_path: Optional[Path] = None
    index_state_dir: Optional[Path] = None


def _is_safe_regular_file(root: Path, candidate: Path) -> bool:
    try:
        if candidate.is_symlink() or (hasattr(candidate, "is_junction") and candidate.is_junction()):
            return False
        resolved_root = root.resolve()
        resolved_file = candidate.resolve()
        return resolved_file.is_relative_to(resolved_root) and candidate.is_file()
    except OSError:
        return False


def _load_truncated_agents_md(repo_root: Path, max_chars: int = 2500) -> str:
    limit = max(0, int(max_chars))
    agents_file = repo_root / "AGENTS.md"
    if limit == 0 or not _is_safe_regular_file(repo_root, agents_file):
        return ""
    try:
        raw = agents_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    if not raw or len(raw) <= limit:
        return raw
    return raw[: max(1, limit - 16)].rstrip() + "\n... [truncated]"


def _load_recent_decision_log(
    repo_root: Path,
    limit: int = 20,
    log_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    if limit <= 0:
        return []
    try:
        from triad.decision_log import query_blocks
    except ImportError:
        from decision_log import query_blocks  # type: ignore
    try:
        return query_blocks(project=repo_root.name, limit=limit, log_path=log_path)
    except Exception:
        return []


def _expected_index_db_path(repo_root: Path, base_state: Path) -> Path:
    import hashlib
    import os as _os

    try:
        from triad.repo_index import _is_windows  # optional
        is_win = _is_windows()
    except Exception:
        is_win = _os.name == "nt"
    key_str = str(repo_root).casefold() if is_win else str(repo_root)
    digest_hex = hashlib.sha256(key_str.encode("utf-8")).hexdigest()[:24]
    return base_state / f"{digest_hex}.sqlite3"


def _load_repo_index_hits(
    repo_root: Path,
    query: str,
    limit: int = 5,
    state_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    if limit <= 0 or not (query or "").strip():
        return []
    try:
        from triad.procutil import is_port_open
        from triad.repo_index import DEFAULT_STATE, RepoIndex
    except ImportError:
        from procutil import is_port_open  # type: ignore
        from repo_index import DEFAULT_STATE, RepoIndex  # type: ignore

    base_state = Path(state_dir).resolve() if state_dir is not None else DEFAULT_STATE.resolve()
    try:
        resolved_repo = repo_root.resolve(strict=True)
    except OSError:
        return []
    if not _expected_index_db_path(resolved_repo, base_state).is_file():
        return []

    embed_fn = None if is_port_open("127.0.0.1", 8081, timeout=0.1) else (lambda _texts: None)
    try:
        idx = RepoIndex(resolved_repo, state_dir=base_state, embedder=embed_fn)
        return idx.search(query.strip()[:400], limit=min(50, limit))
    except Exception:
        return []


def _sanitize_context_block(text: str, repo_root: Path) -> str:
    try:
        from triad.egress import sanitize_egress
    except ImportError:
        from egress import sanitize_egress  # type: ignore
    return sanitize_egress(text, root=repo_root)


def build_repo_brief_context(
    prompt: str,
    repo_root: Union[str, Path],
    opts: Optional[RepoContextOptions] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Collect truncated AGENTS.md, recent decision-log entries, and repo-index paths."""
    cfg = opts or RepoContextOptions()
    root = Path(repo_root).resolve()
    agents_excerpt = _load_truncated_agents_md(root, max_chars=cfg.max_agents_chars)
    ledger_entries = _load_recent_decision_log(root, limit=cfg.decision_log_limit, log_path=cfg.decision_log_path)
    index_hits = _load_repo_index_hits(root, prompt, limit=cfg.index_limit, state_dir=cfg.index_state_dir)

    sections: List[str] = []
    if agents_excerpt:
        sections.append(f"### AGENTS.md (excerpt)\n{agents_excerpt}")
    if ledger_entries:
        ledger_lines = [
            f"- [{b.get('status', 'proposed')}] {b.get('id', '')}: {b.get('intent', '')} -> {str(b.get('reasoning', ''))[:140]}"
            for b in ledger_entries
        ]
        sections.append("### Recent decision log\n" + "\n".join(ledger_lines))
    if index_hits:
        hit_lines = [
            f"- {h.get('path', '')} ({h.get('retrieval', 'keyword')}, score={h.get('score', 0)})"
            for h in index_hits
        ]
        sections.append("### Indexed repo matches\n" + "\n".join(hit_lines))

    raw_block = "\n\n".join(sections)
    sanitized_block = _sanitize_context_block(raw_block, root) if raw_block else ""
    stats = {
        "agents_chars": len(agents_excerpt),
        "decision_entries": len(ledger_entries),
        "index_hits": len(index_hits),
        "raw_chars": len(raw_block),
        "sanitized_chars": len(sanitized_block),
    }
    return sanitized_block, stats


def _resolve_effective_context(
    original: str,
    context: Optional[str],
    cwd: Optional[str],
    *,
    include_repo_context: bool,
    repo_root: Optional[Union[str, Path]],
    repo_context_opts: Optional[RepoContextOptions],
) -> Tuple[Optional[str], str, Optional[Dict[str, Any]]]:
    if not include_repo_context:
        return context, "", None
    target_root = Path(repo_root) if repo_root is not None else Path(cwd or ".")
    repo_block, repo_stats = build_repo_brief_context(original, target_root, opts=repo_context_opts)
    if not repo_block:
        return context, "", repo_stats
    base = context.strip() if context and context.strip() else ""
    merged = f"{base}\n\n{repo_block}" if base else repo_block
    return merged, repo_block, repo_stats


def _apply_debug_fallback(original: str, classification: IntentClassification) -> IntentClassification:
    if classification.intent != "GENERAL" or not _ERROR_HINT_RE.search(original):
        return classification
    from copy import copy

    updated = copy(classification)
    updated.intent = "DEBUG"
    updated.suggested_mode = "debug"
    updated.task_category = "coding"
    updated.confidence = max(updated.confidence, 0.82)
    updated.reason = "Error/failure keywords detected by prompt rewriter"
    return updated


def rewrite_prompt(
    prompt: str,
    *,
    context: Optional[str] = None,
    diff: Optional[str] = None,
    cwd: Optional[str] = None,
    extra_constraints: Optional[Sequence[str]] = None,
    style: str = "brief",  # brief | markdown | compact
    include_repo_context: bool = False,
    repo_root: Optional[Union[str, Path]] = None,
    repo_context_opts: Optional[RepoContextOptions] = None,
) -> RewrittenPrompt:
    """
    Expand a raw prompt into a fully-detailed agent brief.

    Zero external API calls. Deterministic and fast.
    """
    original = (prompt or "").strip()
    effective_context, repo_block, repo_stats = _resolve_effective_context(
        original,
        context,
        cwd,
        include_repo_context=include_repo_context,
        repo_root=repo_root,
        repo_context_opts=repo_context_opts,
    )
    classification = _apply_debug_fallback(original, classify_intent(original, context=effective_context, diff=diff))

    paths = _merge_rewrite_paths(original, effective_context)
    user_constraints, constraints = _merge_rewrite_constraints(original, extra_constraints)

    is_question = bool(_QUESTION_RE.search(original)) and not bool(_ACTION_RE.search(original))
    goal = _infer_goal(original)
    action = _infer_action(original, classification)
    acceptance = _default_acceptance(classification, paths, is_question)
    out_of_scope = _default_out_of_scope(classification, original)
    ambiguities = _find_ambiguities(original, classification, paths, user_constraints)
    missing = _missing_context(classification, original, paths)
    efficiency = _efficiency_notes(classification, original, paths)

    if cwd:
        efficiency.append(f"Working directory hint: {cwd}")

    rewritten = _render(
        style=style,
        original=original,
        classification=classification,
        goal=goal,
        action=action,
        constraints=constraints,
        paths=paths,
        acceptance=acceptance,
        out_of_scope=out_of_scope,
        ambiguities=ambiguities,
        missing=missing,
        efficiency=efficiency,
        context=effective_context,
    )
    input_chars = len(original) + len(context or "") + len(diff or "") + len(repo_block)
    output_chars = len(rewritten)

    return RewrittenPrompt(
        original=original,
        rewritten=rewritten,
        intent=classification.intent,
        confidence=classification.confidence,
        high_stakes=classification.high_stakes,
        task_category=classification.task_category,
        suggested_mode=classification.suggested_mode,
        suggested_engine=classification.suggested_engine,
        suggested_model_tier=classification.suggested_model_tier,
        goal=goal,
        action=action,
        constraints=constraints,
        paths=list(paths),
        acceptance_criteria=acceptance,
        out_of_scope=out_of_scope,
        ambiguities=ambiguities,
        missing_context=missing,
        efficiency_notes=efficiency,
        metadata={
            "style": style,
            "has_context": bool(effective_context and effective_context.strip()),
            "has_diff": bool(diff and diff.strip()),
            "intent_reason": classification.reason,
            "size_metrics": {
                "input_chars": input_chars,
                "output_chars": output_chars,
                "estimated_input_tokens": round(input_chars / 3.5, 1),
                "estimated_output_tokens": round(output_chars / 3.5, 1),
                "repo_context": repo_stats,
            },
        },
    )


def _render_compact_brief(
    goal: str,
    action: str,
    header: str,
    paths: Sequence[str],
    constraints: Sequence[str],
    acceptance: Sequence[str],
    ambiguities: Sequence[Ambiguity],
) -> str:
    bits = [f"GOAL: {goal}", f"ACTION: {action}", header]
    if paths:
        bits.append("PATHS: " + ", ".join(paths[:8]))
    if constraints:
        bits.append("CONSTRAINTS: " + " | ".join(constraints[:6]))
    if acceptance:
        bits.append("DONE WHEN: " + " | ".join(acceptance[:4]))
    if ambiguities:
        bits.append("OPEN: " + " | ".join(f"{a.code}: {a.question}" for a in ambiguities[:4]))
    return "\n".join(bits)


def _render(
    *,
    style: str,
    original: str,
    classification: IntentClassification,
    goal: str,
    action: str,
    constraints: Sequence[str],
    paths: Sequence[str],
    acceptance: Sequence[str],
    out_of_scope: Sequence[str],
    ambiguities: Sequence[Ambiguity],
    missing: Sequence[str],
    efficiency: Sequence[str],
    context: Optional[str],
) -> str:
    stakes = "yes" if classification.high_stakes else "no"
    header = (
        f"INTENT: {classification.intent} "
        f"(confidence={classification.confidence:.2f}, mode={classification.suggested_mode}, "
        f"engine={classification.suggested_engine}, tier={classification.suggested_model_tier}, "
        f"high_stakes={stakes})"
    )

    if style == "compact":
        return _render_compact_brief(goal, action, header, paths, constraints, acceptance, ambiguities)

    lines: List[str] = [
        "# Agent Task Brief",
        "",
        "## Goal",
        goal,
        "",
        "## Action",
        action,
        "",
        "## Routing",
        header,
        "",
        "## Original prompt",
        original.strip(),
    ]
    if context and context.strip():
        lines.extend(["", "## Context", context.strip()[:4000]])
    if paths:
        lines.extend(["", "## Paths", *[f"- {p}" for p in paths[:20]]])
    if constraints:
        lines.extend(["", "## Constraints", *[f"- {c}" for c in constraints]])
    if acceptance:
        lines.extend(["", "## Acceptance criteria", *[f"- {a}" for a in acceptance]])
    if out_of_scope:
        lines.extend(["", "## Out of scope", *[f"- {o}" for o in out_of_scope]])
    if ambiguities:
        lines.extend([
            "",
            "## Ambiguities / questions",
            *[f"- [{a.severity}] {a.code}: {a.question}" for a in ambiguities],
        ])
    if missing:
        lines.extend(["", "## Missing context", *[f"- {m}" for m in missing]])
    if efficiency:
        lines.extend(["", "## Efficiency notes", *[f"- {e}" for e in efficiency]])
    lines.append("")
    return "\n".join(lines)


def format_output(
    brief: RewrittenPrompt,
    *,
    as_json: bool = False,
    include_meta: bool = True,
) -> str:
    if as_json:
        payload = brief.to_dict()
        if not include_meta:
            payload.pop("metadata", None)
        return json.dumps(payload, indent=2, ensure_ascii=False)
    text = brief.rewritten
    if include_meta:
        meta = {
            "intent": brief.intent,
            "confidence": brief.confidence,
            "high_stakes": brief.high_stakes,
            "paths": brief.paths,
            "ambiguities": [a.code for a in brief.ambiguities],
        }
        text = (
            text.rstrip()
            + "\n\n<!-- triad-rewrite-meta\n"
            + json.dumps(meta, ensure_ascii=False)
            + "\n-->\n"
        )
    return text


def polish_with_llm(brief: RewrittenPrompt, engine: str = "auto") -> str:
    """Optional paid polish via the advisory council. Default path does not call this."""
    try:
        from triad.advisor_manager import query_configured_advisor
    except ImportError:
        from advisor_manager import query_configured_advisor  # type: ignore

    prompt = (
        "Polish this agent task brief for clarity. Keep all constraints, paths, "
        "acceptance criteria, and ambiguities. Do not invent new scope.\n\n"
        + brief.rewritten
    )
    return query_configured_advisor(engine, prompt, mode="general", task="micro")

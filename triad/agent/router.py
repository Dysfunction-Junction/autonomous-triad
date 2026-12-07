"""Dynamic Zero-Cost Model Router.

References & Prior Art:
- RouteLLM (LMSYS Org / UC Berkeley, 2024 - Ong et al.):
  Dynamic routing between strong (frontier) and weak/free models using preference scoring
  and thresholding 'c' to achieve 95%+ frontier capability at 50-85% lower usage/token drain.
- Aider (Paul Gauthier, 2023):
  Architect / Editor pattern — routing high-level planning and code synthesis to strong
  reasoners while offloading routine formatting, edits, and tool runs.
- LiteLLM Router:
  Cooldown-aware fallback cascades with circuit breaking.

3-Tier Waterfall:
  Tier 1: Primary Frontier (Claude Code / Codex via Triad Bridge) [Paid Subscription Limit]
  Tier 2: Cloud Free-Tier (Nous Research stepfun/step-3.7-flash:free) [Zero Cost Cloud]
  Tier 3: Local Hardware (llama-server :8080 qwen3 / qwen2.5-coder) [Zero Cost Local]
"""

# Tags: agent, routing, cost
# Links: triad/agent/tracker.py, triad/agent/runtime.py
# Queries: "how is a model chosen for this turn", "what is the adaptive threshold", "how is difficulty classified"

import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional, Tuple

try:
    from triad.agent.tracker import RollingWindowTracker
except ImportError:
    from agent.tracker import RollingWindowTracker

NOUS_AUTH_PATH = Path.home() / "AppData" / "Local" / "hermes" / "auth.json"
DEFAULT_NOUS_MODEL = os.environ.get("TRIAD_NOUS_MODEL", "upstage/solar-mini4:free")
NOUS_MODEL_CASCADE = list(dict.fromkeys([
    DEFAULT_NOUS_MODEL,
    "meituan/longcat-2.5:free",
    "tencent/hy4-flash:free",
    "stepfun/step-3.7-flash:free",
]))


def validate_free_nous_slug(model: str) -> str:
    """Refuse metered provider prefixes and non-``:free`` Nous slugs unless NOUS_ALLOW_PAID=1."""
    cleaned = str(model or "").strip()
    if cleaned:
        try:
            from triad.guard import validate_model_slug
        except ImportError:
            from guard import validate_model_slug
        metered_err = validate_model_slug(cleaned)
        if metered_err:
            raise ValueError(metered_err)
    allow_paid = os.environ.get("NOUS_ALLOW_PAID", "").strip().lower() in ("1", "true", "yes", "on")
    if cleaned and not cleaned.endswith(":free") and not allow_paid:
        raise ValueError(f"Refusing non-free Nous model {cleaned!r}; set NOUS_ALLOW_PAID=1 to override")
    return cleaned


def local_llama_v1_url() -> str:
    """OpenAI-compatible base URL for the local llama-server."""
    try:
        from triad.paths import llama_cpp_url
    except ImportError:
        from paths import llama_cpp_url
    return llama_cpp_url().rstrip("/") + "/v1"


class ModelTier(str, Enum):
    TIER_1_PRIMARY = "primary"        # Claude Pro / Codex via Triad Bridge
    TIER_2_CLOUD_FREE = "nous_free"   # stepfun/step-3.7-flash:free via Nous Portal
    TIER_3_LOCAL = "llama_local"      # llama-server.exe on port 8080


@dataclass
class RoutingDecision:
    selected_tier: ModelTier
    model_name: str
    difficulty_score: float
    threshold_c: float
    reason: str
    fallback_chain: list


class RouteLLMClassifier:
    """Lightweight heuristic & matrix-factorization-inspired difficulty scorer.
    
    Evaluates prompt complexity to estimate P(Strong Model Needed) in [0.0, 1.0].
    Prioritizes getting complex, multi-file code right the first time while
    offloading routine syntax fixes, documentation, single-file edits, and batch queries.
    """

    # High complexity indicators (bias towards Tier 1 Strong Model)
    COMPLEXITY_PATTERNS = [
        r"\b(refactor|architect|redesign|migrate|migration|concurrency|race condition)\b",
        r"\b(type\s*error|generic|trait|interface\s+segregation|polymorphism)\b",
        r"\b(state\s*machine|event\s*loop|distributed|deadlock|memory\s*leak)\b",
        r"\b(traceback|stack\s*trace|segfault|undefined\s+is\s+not\s+a\s+function)\b",
        r"\b(security|cryptograph|vulnerability|audit|sanitize)\b",
        r"(diff\s+--git|@@\s+-\d+,\d+\s+\+\d+,\d+\s+@@)",
    ]

    # Low complexity indicators (bias towards Tier 2/3 Free/Local Models)
    ROUTINE_PATTERNS = [
        r"\b(format|lint|prettier|beautify|indent|typo|spelling)\b",
        r"\b(docstring|readme|document|comment|explain\s+this\s+function)\b",
        r"\b(rename\s+variable|extract\s+constant|add\s+logging|print)\b",
        r"\b(regex|generate\s+dummy|json\s+schema|boilerplate)\b",
        r"\b(batch|summarize|list\s+files|find\s+all)\b",
    ]

    def score_prompt(self, prompt: str, context_length: int = 0) -> float:
        """Returns difficulty score in [0.0, 1.0]. Higher = requires stronger model."""
        p_lower = prompt.lower()
        score = 0.40  # Neutral baseline

        # 1. Pattern matching heuristics
        for pattern in self.COMPLEXITY_PATTERNS:
            if re.search(pattern, p_lower):
                score += 0.12

        for pattern in self.ROUTINE_PATTERNS:
            if re.search(pattern, p_lower):
                score -= 0.12

        # 2. Size / Context weight
        # Very short prompts or huge multi-file contexts
        prompt_len = len(prompt)
        if prompt_len > 2500 or context_length > 8000:
            score += 0.15
        elif prompt_len < 80:
            score -= 0.08

        # 3. Code density: ratio of special syntax chars
        code_chars = sum(1 for c in prompt if c in "{}[]()<>=:;/*&$|^~")
        code_ratio = code_chars / max(1, prompt_len)
        if code_ratio > 0.08:
            score += 0.10

        return max(0.05, min(0.95, score))


class ZeroCostRouter:
    """Zero-Cost Multi-Tier Dynamic Router.
    
    Coordinates between:
    - RouteLLM difficulty scoring
    - Rolling 5-hour window tracker (soft limit = 0.80)
    - 3-tier waterfall execution
    """

    def __init__(self, tracker: Optional[RollingWindowTracker] = None, base_threshold_c: float = 0.50):
        self.tracker = tracker or RollingWindowTracker()
        self.classifier = RouteLLMClassifier()
        self.base_threshold_c = base_threshold_c

    def get_effective_threshold(self) -> Tuple[float, str]:
        """Calculates adaptive threshold 'c'.
        
        When primary quota utilization is low, c remains at 0.50 (giving complex tasks to Claude/Codex).
        When primary quota exceeds the 80% soft limit or is cooling down, c dynamically shifts up
        to shed load down to Nous Free / Local compute.
        """
        stats = self.tracker.get_window_stats(provider="primary")
        utilization = stats.get("utilization", 0.0)
        is_cooling = stats.get("is_cooling_down", False)

        if is_cooling:
            return 1.0, f"Primary is cooling down after rate limit (utilization: {utilization*100:.1f}%)"

        if utilization >= 0.80:
            # Proactively shed load: increase c so only ultra-high complexity tasks hit primary
            boost = (utilization - 0.70) * 1.5
            effective_c = min(0.90, self.base_threshold_c + boost)
            return effective_c, f"Primary soft-limit reached ({utilization*100:.1f}% >= 80%); adaptive threshold shifted to {effective_c:.2f}"

        return self.base_threshold_c, f"Primary quota healthy ({utilization*100:.1f}% < 80%)"

    def select_route(
        self,
        prompt: str,
        context_length: int = 0,
        force_tier: Optional[str] = None
    ) -> RoutingDecision:
        """Determines the optimal model tier for the prompt."""
        # 1. User overrides via flags or commands
        if force_tier in ("primary", "pro", "heavy", "architect", "council"):
            return RoutingDecision(
                selected_tier=ModelTier.TIER_1_PRIMARY,
                model_name="claude-code",
                difficulty_score=1.0,
                threshold_c=0.0,
                reason="Delegated to Chief Architect (Claude Code / Codex)",
                fallback_chain=[ModelTier.TIER_2_CLOUD_FREE, ModelTier.TIER_3_LOCAL]
            )
        if force_tier in ("free", "nous"):
            return RoutingDecision(
                selected_tier=ModelTier.TIER_2_CLOUD_FREE,
                model_name=DEFAULT_NOUS_MODEL,
                difficulty_score=0.0,
                threshold_c=1.0,
                reason="Explicit user override: --free / --nous",
                fallback_chain=[ModelTier.TIER_3_LOCAL]
            )
        if force_tier in ("local", "llama", "fast"):
            return RoutingDecision(
                selected_tier=ModelTier.TIER_3_LOCAL,
                model_name="qwen3:1.7b",
                difficulty_score=0.0,
                threshold_c=1.0,
                reason="Explicit user override: --local / --fast",
                fallback_chain=[]
            )

        # 2. RouteLLM Scoring & Thresholding (Triad Local Orchestrator Default)
        difficulty = self.classifier.score_prompt(prompt, context_length=context_length)
        threshold_c, _ = self.get_effective_threshold()

        # F2: skip the local tier when the prompt cannot fit llama-server's n_ctx.
        # Escalates to Nous free, never to a premium council seat.
        try:
            from triad.paths import exceeds_context_budget
        except ImportError:
            from paths import exceeds_context_budget
        budget = exceeds_context_budget(prompt, max_tokens=1024)
        if budget:
            return RoutingDecision(
                selected_tier=ModelTier.TIER_2_CLOUD_FREE,
                model_name=DEFAULT_NOUS_MODEL,
                difficulty_score=round(difficulty, 3),
                threshold_c=round(threshold_c, 3),
                reason=f"Skipped local tier: {budget}",
                fallback_chain=[],
            )

        # Default: Triad handles conversation & routine tasks locally unless :8080 is cooling down.
        # Chief Architect (Claude) is reserved for big decisions, explicit delegation, or consult_architect tool.
        if self.tracker.is_cooling_down("llama_local"):
            return RoutingDecision(
                selected_tier=ModelTier.TIER_2_CLOUD_FREE,
                model_name=DEFAULT_NOUS_MODEL,
                difficulty_score=round(difficulty, 3),
                threshold_c=round(threshold_c, 3),
                reason="Local llama-server (:8080) cooling down; routed directly to Nous.",
                fallback_chain=[]
            )

        return RoutingDecision(
            selected_tier=ModelTier.TIER_3_LOCAL,
            model_name="qwen3:1.7b",
            difficulty_score=round(difficulty, 3),
            threshold_c=round(threshold_c, 3),
            reason=f"Handled by Triad locally (port 8080). Task complexity: {difficulty:.2f}. Chief Architect on standby for big decisions.",
            fallback_chain=[ModelTier.TIER_2_CLOUD_FREE]
        )

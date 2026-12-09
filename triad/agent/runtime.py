"""Autonomous Agent Execution Engine & Waterfall Dispatcher.

Orchestrates multi-turn autonomous tool execution loops across the 3-tier zero-cost waterfall:
  Tier 1: Claude Code / Codex (Primary Subscription Limit)
  Tier 2: Nous Research Free (stepfun/step-3.7-flash:free via auth.json)
  Tier 3: Local llama-server (:8080)
"""

# Tags: agent, routing, failover
# Links: triad/agent/router.py, triad/agent/tools.py
# Queries: "how does the waterfall fall through", "what happens when a tier is exhausted", "how is a turn executed"

import os
import json
import time
import urllib.request
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple, Callable

try:
    from triad.agent.router import (
        ZeroCostRouter,
        ModelTier,
        RoutingDecision,
        NOUS_AUTH_PATH,
        DEFAULT_NOUS_MODEL,
        NOUS_MODEL_CASCADE,
        local_llama_v1_url,
    )
    from triad.agent.tools import ToolRegistry
    from triad.agent.tracker import RollingWindowTracker
except ImportError:
    from agent.router import (
        ZeroCostRouter,
        ModelTier,
        RoutingDecision,
        NOUS_AUTH_PATH,
        DEFAULT_NOUS_MODEL,
        NOUS_MODEL_CASCADE,
        local_llama_v1_url,
    )
    from agent.tools import ToolRegistry
    from agent.tracker import RollingWindowTracker

_RATE_LIMIT_PHRASE = "rate limit"

try:
    from triad.paths import state_dir
except ImportError:
    from paths import state_dir

DEFAULT_SESSION_DIR = state_dir() / "sessions"


class AgentRuntime:
    def __init__(
        self,
        workspace_root: Optional[Path] = None,
        auto_approve: bool = False,
        router: Optional[ZeroCostRouter] = None,
        max_turns: int = 25,
        model_override: Optional[str] = None,
        concise: bool = False,
        max_history_chars: int = 24000,
    ):
        self.workspace_root = Path(workspace_root or Path.cwd()).resolve()
        self.auto_approve = auto_approve
        self.tools = ToolRegistry(workspace_root=self.workspace_root, auto_approve=self.auto_approve)
        self.tracker = router.tracker if router is not None else RollingWindowTracker()
        self.router = router or ZeroCostRouter(tracker=self.tracker)
        self.max_turns = max_turns
        self.model_override = model_override.strip() if isinstance(model_override, str) and model_override.strip() else None
        self.concise = concise
        self.max_history_chars = max_history_chars
        self.session_id = f"session_{int(time.time())}"
        self.history: List[Dict[str, str]] = []
        self._turn_active: bool = False
        self._turn_start: int = 0

    def _get_system_prompt(self) -> str:
        base = f"""You are Triad, an autonomous terminal engineer and orchestrator working directly in {self.workspace_root}.
You talk directly with the user and execute tasks locally. You handle routine code, workspace exploration, edits, and terminal commands using your local tools.

CHIEF ARCHITECT ON STANDBY (CLAUDE CODE / CODEX):
Claude Code and OpenAI Codex serve as your Chief Architect and Advisory Council. They are reserved for BIG DECISIONS:
- High-level architectural designs, system refactors, and migrations
- Complex state machines, concurrency models, and security designs
- Stubborn bugs or failures that you cannot solve after investigation
- Architectural signoff

When you encounter an architectural fork or a stubborn bug, use the `consult_architect` tool to delegate the question to the Chief Architect. Review the advice received, and proceed with executing it.

AVAILABLE TOOLS:
1. read_file(path: str, start_line: int = 1, end_line: int = 500)
2. write_file(path: str, content: str)
3. edit_file(path: str, target: str, replacement: str)
4. list_dir(path: str = ".", pattern: str = "*", recursive: bool = false)
5. search_code(pattern: str, path: str = ".")
6. run_command(command: str)
7. consult_architect(query: str, context: str = ""): Delegate big decisions or stubborn bugs to Claude/Codex.
8. recall_memory(query: str, limit: int = 5): Recall persistent context from local Mem0 / PiecesOS.
9. mesh_delegate(action: str = "ping", skill_id: str = "", payload: dict = None): Coordinate with local Agent Mesh (:39401).

TO CALL A TOOL:
Output a single tool call block formatted exactly like this:
```tool_call
{{
  "name": "tool_name",
  "arguments": {{
    "arg1": "value1"
  }}
}}
```
After you output a tool call, wait for the tool output to be provided in the next turn.
When your task is complete or you have answered the user, output your final response without tool calls.
Lead with the direct answer, command, or file path first. Be concise, surgical, and fact-based. Never leave placeholders."""
        if self.concise:
            return base + "\nCONCISE MODE: Reply in 1-5 short lines or bullets. Answer first; skip preamble.\n"
        return base + "\n"

    @staticmethod
    def _first_nonempty_key(mapping: Any, keys: Tuple[str, ...]) -> Optional[str]:
        if not isinstance(mapping, dict):
            return None
        for key_name in keys:
            token = mapping.get(key_name)
            if isinstance(token, str) and token.strip():
                return token.strip()
        return None

    def _get_nous_api_key(self) -> Optional[str]:
        env_key = os.environ.get("NOUS_API_KEY")
        if isinstance(env_key, str) and env_key.strip():
            return env_key.strip()
        if not NOUS_AUTH_PATH.exists():
            return None
        try:
            data = json.loads(NOUS_AUTH_PATH.read_text(encoding="utf-8"))
            providers = data.get("providers")
            nous_auth = providers.get("nous") if isinstance(providers, dict) else None
            return (
                self._first_nonempty_key(nous_auth, ("agent_key", "access_token", "api_key"))
                or self._first_nonempty_key(data, ("api_key", "access_token", "token"))
            )
        except Exception:
            return None

    def _call_http_openai_compatible(
        self,
        base_url: str,
        model: str,
        messages: List[Dict[str, str]],
        api_key: Optional[str] = None,
        timeout: int = 120,
        max_tokens: int = 2048,
        loopback: bool = False,
    ) -> str:
        endpoint = f"{base_url.rstrip('/')}/chat/completions"
        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": max_tokens,
        }
        headers = {"Content-Type": "application/json", "User-Agent": "triad-agent"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers
        )
        if loopback:
            try:
                from triad.paths import validate_loopback_url
            except ImportError:
                from paths import validate_loopback_url
            validate_loopback_url(base_url)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
        else:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # nosec B310 - Nous HTTPS API; loopback calls use a proxy-disabled opener
                raw = resp.read()
        data = json.loads(raw.decode("utf-8"))
        choice = data["choices"][0]
        msg = choice.get("message") or {}
        content = msg.get("content") or ""
        reasoning = msg.get("reasoning_content") or ""
        if not content and reasoning:
            content = f"[Model Thought]:\n{reasoning}"
        self._record_http_usage(data, messages, content)
        return content

    def _record_http_usage(self, data: Dict[str, Any], messages: List[Dict[str, str]], content: str) -> None:
        usage = data.get("usage") or {}
        ptok_raw = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        ctok_raw = usage.get("completion_tokens") if isinstance(usage, dict) else None
        has_nonzero_usage = (
            (ptok_raw is not None or ctok_raw is not None)
            and (int(ptok_raw or 0) > 0 or int(ctok_raw or 0) > 0 or not content)
        )
        if has_nonzero_usage:
            self._last_usage = (
                int(ptok_raw or 0),
                int(ctok_raw or 0),
            )
            self._last_token_source = "reported"
        else:
            prompt_chars = sum(len(str(m.get("content") or "")) for m in messages)
            self._last_usage = (
                int(round(prompt_chars / 3.5)),
                int(round(len(str(content)) / 3.5)),
            )
            self._last_token_source = "estimated"
        self._last_cached_tokens = 0

    def _call_tier_primary(self, messages: List[Dict[str, str]]) -> str:
        """Tier 1 goes through the council advisor path: MCP stripping, session cap, circuit, failover.

        Tool execution stays in the local ToolRegistry. This path does not pass
        ``--dangerously-skip-permissions``.
        """
        conversation_text = ""
        for m in messages:
            role = m["role"].upper()
            content = m["content"]
            conversation_text += f"\n--- {role} ---\n{content}\n"
        conversation_text += "\nAssistant response:\n"
        try:
            from triad.advisor_manager import (
                clear_last_advisor_usage,
                get_last_advisor_usage,
                query_configured_advisor,
            )
            from triad.procutil import is_failed_advisor_response
        except ImportError:
            from advisor_manager import (
                clear_last_advisor_usage,
                get_last_advisor_usage,
                query_configured_advisor,
            )
            from procutil import is_failed_advisor_response
        clear_last_advisor_usage()
        text = query_configured_advisor("claude", conversation_text, mode="passthrough")
        if is_failed_advisor_response(text):
            clear_last_advisor_usage()
            text = query_configured_advisor("codex", conversation_text, mode="passthrough")
        if is_failed_advisor_response(text):
            lowered = text.lower()
            if _RATE_LIMIT_PHRASE in lowered or "usage limit" in lowered or "429" in lowered:
                raise RuntimeError(f"RATE_LIMIT: {text[:200]}")
            raise RuntimeError(f"CLI Error: {text[:200]}")

        adv_usage = get_last_advisor_usage()
        if adv_usage is not None:
            self._last_usage = (
                int(adv_usage.get("input_tokens") or 0),
                int(adv_usage.get("output_tokens") or 0),
            )
            self._last_token_source = str(adv_usage.get("token_source") or "estimated")
            self._last_cached_tokens = int(adv_usage.get("cached_tokens") or 0)
            self._last_primary_model = str(adv_usage.get("model") or adv_usage.get("advisor") or "")
        else:
            self._last_usage = (
                int(round(len(conversation_text) / 3.5)),
                int(round(len(text.strip()) / 3.5)),
            )
            self._last_token_source = "estimated"
            self._last_cached_tokens = 0
            self._last_primary_model = ""
        return text.strip()

    def _nous_candidate_models(self, decision: RoutingDecision) -> List[str]:
        """Return ordered list of Nous model IDs to attempt for this turn."""
        try:
            from triad.agent.router import validate_free_nous_slug
        except ImportError:
            from agent.router import validate_free_nous_slug
        if self.model_override:
            return [validate_free_nous_slug(self.model_override)]
        env_pin = os.environ.get("TRIAD_NOUS_MODEL", "").strip()
        if env_pin:
            validate_free_nous_slug(env_pin)
        lead = (
            decision.model_name
            if decision.selected_tier == ModelTier.TIER_2_CLOUD_FREE and decision.model_name
            else DEFAULT_NOUS_MODEL
        )
        candidates = list(dict.fromkeys(([env_pin] if env_pin else []) + [lead] + list(NOUS_MODEL_CASCADE)))
        return [validate_free_nous_slug(m) for m in candidates]

    def _call_tier_cloud_free(
        self,
        decision: RoutingDecision,
        messages: List[Dict[str, str]],
        on_status: Optional[Callable[[str], None]],
    ) -> str:
        key = self._get_nous_api_key()
        candidates = self._nous_candidate_models(decision)

        nous_exc: Optional[Exception] = None
        for idx, nous_model in enumerate(candidates):
            try:
                self._last_usage = (0, 0)
                text = self._call_http_openai_compatible(
                    base_url="https://inference-api.nousresearch.com/v1",
                    model=nous_model,
                    messages=messages,
                    api_key=key,
                    timeout=90,
                )
                ptok, ctok = getattr(self, "_last_usage", (0, 0))
                provider_label = "nous_free" if nous_model.endswith(":free") else "nous_paid_override"
                self.tracker.record_request(
                    provider=provider_label,
                    model=nous_model,
                    prompt_tokens=ptok,
                    completion_tokens=ctok,
                    token_source=getattr(self, "_last_token_source", "estimated"),
                )
                return text
            except Exception as candidate_exc:
                nous_exc = candidate_exc
                msg_l = str(candidate_exc).lower()
                retryable = any(code in msg_l for code in ("429", "500", "502", "503", "504", _RATE_LIMIT_PHRASE, "timed out"))
                if retryable and idx + 1 < len(candidates):
                    if on_status:
                        on_status(f"Nous model [{nous_model}] failed ({str(candidate_exc)[:60]}). Trying [{candidates[idx + 1]}]...")
                    continue
                raise
        raise nous_exc if nous_exc is not None else RuntimeError("No Nous candidates available")

    def _call_tier_local(self, decision: RoutingDecision, messages: List[Dict[str, str]]) -> str:
        try:
            from triad.paths import exceeds_context_budget
        except ImportError:
            from paths import exceeds_context_budget
        transcript = "\n".join(m.get("content", "") for m in messages)
        budget = exceeds_context_budget(transcript, max_tokens=1024)
        if budget:
            decision.reason = budget
            raise RuntimeError(budget)
        self._last_usage = (0, 0)
        text = self._call_http_openai_compatible(
            base_url=local_llama_v1_url(),
            model="default",
            messages=messages,
            timeout=120,
            max_tokens=1024,
            loopback=True,
        )
        ptok, ctok = getattr(self, "_last_usage", (0, 0))
        self.tracker.record_request(
            provider="llama_local",
            model="qwen3:1.7b",
            prompt_tokens=ptok,
            completion_tokens=ctok,
            token_source="not_metered",
        )
        return text

    def _record_tier_failure(self, tier: ModelTier, err_msg: str) -> None:
        err_l = err_msg.lower()
        if tier == ModelTier.TIER_1_PRIMARY and "rate_limit" in err_l:
            self.tracker.mark_circuit_break("primary", cooldown_seconds=600)
        elif tier == ModelTier.TIER_2_CLOUD_FREE and ("429" in err_l or _RATE_LIMIT_PHRASE in err_l):
            self.tracker.mark_circuit_break("nous_free", cooldown_seconds=300)
        elif tier == ModelTier.TIER_3_LOCAL and any(
            tok in err_l for tok in ("10061", "connection refused", "urlopen error", "timed out")
        ):
            self.tracker.mark_circuit_break("llama_local", cooldown_seconds=120)

    def _dispatch_waterfall(
        self,
        decision: RoutingDecision,
        messages: List[Dict[str, str]],
        on_status: Optional[Callable[[str], None]] = None
    ) -> Tuple[str, ModelTier]:
        """Executes LLM completion across the 3-tier waterfall with automatic fallback."""
        tiers_to_try = [decision.selected_tier] + decision.fallback_chain
        last_error = None

        for tier in tiers_to_try:
            if on_status:
                on_status(f"Querying [{tier.value}] model...")
            try:
                if tier == ModelTier.TIER_1_PRIMARY:
                    text = self._call_tier_primary(messages)
                    ptok, ctok = getattr(self, "_last_usage", (0, 0))
                    served_model = getattr(self, "_last_primary_model", "") or decision.model_name
                    self.tracker.record_request(
                        provider="primary",
                        model=served_model,
                        prompt_tokens=ptok,
                        completion_tokens=ctok,
                        token_source=getattr(self, "_last_token_source", "estimated"),
                        cached_tokens=getattr(self, "_last_cached_tokens", 0),
                    )
                    return text, tier
                if tier == ModelTier.TIER_2_CLOUD_FREE:
                    return self._call_tier_cloud_free(decision, messages, on_status), tier
                if tier == ModelTier.TIER_3_LOCAL:
                    return self._call_tier_local(decision, messages), tier
            except Exception as exc:
                last_error = str(exc)
                if on_status:
                    on_status(f"Tier [{tier.value}] failed ({last_error[:80]}). Cascading down waterfall...")
                self._record_tier_failure(tier, last_error)

        raise RuntimeError(f"All waterfall tiers exhausted. Last error: {last_error}")

    @staticmethod
    def _extract_tool_call_from_block(block: str) -> Optional[Dict[str, Any]]:
        block = block.strip()
        for label in ("tool_call", "json"):
            remainder = block.removeprefix(label)
            if remainder != block and remainder and (remainder[0].isspace() or remainder[0] == "{"):
                block = remainder.lstrip()
                break
        if not block.startswith("{"):
            return None
        try:
            data = json.loads(block)
            if isinstance(data, dict) and isinstance(data.get("name"), str) and data["name"]:
                return data
        except Exception:
            return None
        return None

    def _parse_tool_call(self, text: str) -> Optional[Dict[str, Any]]:
        """Extracts JSON tool call block from model response."""
        if text.startswith("[Model Thought]:"):
            return None
        for block in text.split("```")[1:-1:2]:
            parsed = self._extract_tool_call_from_block(block)
            if parsed is not None:
                return parsed
        return None

    def _enrich_architect_context(self, args: Dict[str, Any]) -> Optional[str]:
        raw_ctx = args.get("context")
        if raw_ctx is not None and not isinstance(raw_ctx, str):
            return json.dumps({"error": "Invalid argument: 'context' must be a string."})
        if not (raw_ctx or "").strip() and len(self.history) > 1:
            recent = [m for m in self.history[1:] if m.get("content")]
            snippets = []
            for m in recent[-6:]:
                role = m.get("role", "user").upper()
                body = (m.get("content") or "").strip().replace("\n", " ")
                if len(body) > 400:
                    body = body[:397] + "..."
                snippets.append(f"[{role}] {body}")
            args["context"] = "\n".join(snippets)[-3000:]
        return None

    def _execute_tool(self, tool_call: Dict[str, Any]) -> str:
        """Routes tool call to ToolRegistry."""
        name = tool_call.get("name")
        raw_args = tool_call.get("arguments")
        args = dict(raw_args) if isinstance(raw_args, dict) else {}

        if name == "consult_architect":
            err = self._enrich_architect_context(args)
            if err is not None:
                return err

        method = getattr(self.tools, name, None)
        if not method or not callable(method):
            return json.dumps({"error": f"Unknown tool: {name}"})

        try:
            res = method(**args)
            return json.dumps(res, indent=2)
        except Exception as exc:
            return json.dumps({"error": f"Tool execution failed: {exc}"})

    def _step_turn(
        self,
        decision: RoutingDecision,
        on_status: Optional[Callable[[str], None]],
        on_text: Optional[Callable[[str], None]],
    ) -> Optional[str]:
        if sum(len(m.get("content", "")) for m in self.history) > self.max_history_chars:
            compacted = self.compact_history()
            if compacted.get("removed", 0) > 0 and on_status:
                on_status(
                    f"\033[1;30m[Auto-Compacted]\033[0m {compacted['removed']} older messages "
                    f"({compacted['chars_before']} -> {compacted['chars_after']} chars)"
                )

        assistant_reply, active_tier = self._dispatch_waterfall(
            decision=decision,
            messages=self.history,
            on_status=on_status,
        )
        if active_tier != decision.selected_tier:
            if active_tier in decision.fallback_chain:
                idx = decision.fallback_chain.index(active_tier)
                decision.fallback_chain = decision.fallback_chain[idx + 1:]
            decision.selected_tier = active_tier

        tool_call = self._parse_tool_call(assistant_reply)
        if not tool_call:
            self.history.append({"role": "assistant", "content": assistant_reply})
            if on_text:
                on_text(assistant_reply)
            return assistant_reply

        tool_name = tool_call.get("name")
        if on_status:
            on_status(f"\033[1;36m[Tool Action]\033[0m {tool_name}({json.dumps(tool_call.get('arguments', {}))[:80]}...)")

        self.history.append({"role": "assistant", "content": assistant_reply})
        tool_output = self._execute_tool(tool_call)
        if len(tool_output) > 12000:
            orig_len = len(tool_output)
            tool_output = (
                tool_output[:8000]
                + f"\n\n... [truncated {orig_len - 11000} chars] ...\n\n"
                + tool_output[-3000:]
            )
            self._record_savings_safe(orig_len - len(tool_output), source="tool_truncation")
        self.history.append({"role": "user", "content": f"TOOL_OUTPUT for {tool_name}:\n{tool_output}"})
        return None

    def run_turn(
        self,
        user_input: str,
        force_tier: Optional[str] = None,
        on_status: Optional[Callable[[str], None]] = None,
        on_text: Optional[Callable[[str], None]] = None
    ) -> str:
        """Runs an autonomous multi-turn loop until completion or max_turns."""
        decision = self.router.select_route(
            prompt=user_input,
            context_length=sum(len(m.get("content", "")) for m in self.history),
            force_tier=force_tier
        )
        if on_status:
            on_status(f"\033[1;34m[Route Selected]\033[0m {decision.selected_tier.value} ({decision.reason})")

        if not self.history:
            self.history.append({"role": "system", "content": self._get_system_prompt()})

        self._turn_start = len(self.history)
        self._turn_active = True
        self.history.append({"role": "user", "content": user_input})

        current_turn = 0
        final_response = ""
        try:
            while current_turn < self.max_turns:
                current_turn += 1
                done = self._step_turn(decision, on_status, on_text)
                if done is not None:
                    final_response = done
                    break

            if current_turn >= self.max_turns and not final_response:
                final_response = f"[Turn limit reached] The agent reached the maximum turn limit ({self.max_turns}) without completing the task."
                if on_text:
                    on_text(final_response)

            self._save_session()
            return final_response
        except BaseException:
            del self.history[self._turn_start:]
            self._save_session()
            raise
        finally:
            self._turn_active = False

    def abort_current_turn(self) -> bool:
        """Cleans up session history after an interrupted or canceled turn."""
        if getattr(self, "_turn_active", False):
            del self.history[self._turn_start:]
            self._turn_active = False
            self._save_session()
            return True
        return False

    @staticmethod
    def _summarize_history_slice(middle: List[Dict[str, str]], summary_prefix: str) -> Dict[str, str]:
        summary_lines = []
        for m in middle:
            content = (m.get("content") or "").strip()
            if content.startswith(summary_prefix):
                summary_lines.extend(line.strip() for line in content.splitlines()[1:] if line.strip())
                continue
            role = m.get("role", "user").upper()
            flat = content.replace("\n", " ")
            if len(flat) > 180:
                flat = flat[:177] + "..."
            if flat:
                summary_lines.append(f"- [{role}] {flat}")
        return {
            "role": "user",
            "content": summary_prefix + "\n" + "\n".join(summary_lines[-25:]),
        }

    def _trim_oversized_tool_outputs(self, start_idx: int) -> None:
        if sum(len(m.get("content", "")) for m in self.history) <= self.max_history_chars:
            return
        for idx in range(start_idx, len(self.history)):
            msg = self.history[idx]
            c = msg.get("content") or ""
            if c.startswith("TOOL_OUTPUT for ") and len(c) > 3000:
                msg["content"] = c[:2000] + "\n... [compacted tool output] ...\n" + c[-800:]

    def compact_history(self, keep_recent: int = 6) -> Dict[str, int]:
        """Compress older turns and tool outputs while keeping system prompt, active turn, and recent turns."""
        chars_before = sum(len(m.get("content", "")) for m in self.history)
        has_system = bool(self.history and self.history[0].get("role") == "system")
        head = [self.history[0]] if has_system else []
        start_idx = 1 if has_system else 0

        cutoff = min(len(self.history) - keep_recent, self._turn_start) if (self._turn_active and self._turn_start > start_idx) else (len(self.history) - keep_recent)
        removed = 0
        if cutoff > start_idx:
            middle = self.history[start_idx:cutoff]
            tail = self.history[cutoff:]
            compacted_msg = self._summarize_history_slice(middle, "[Compacted Earlier Turns — Historical Context Only]")
            self.history = head + [compacted_msg] + tail
            removed = len(middle)
            if self._turn_active:
                self._turn_start = max(len(head) + 1, self._turn_start - removed + 1)

        self._trim_oversized_tool_outputs(start_idx)

        chars_after = sum(len(m.get("content", "")) for m in self.history)
        if chars_before > chars_after:
            self._record_savings_safe(chars_before - chars_after, source="compaction")
        return {
            "removed": removed,
            "chars_before": chars_before,
            "chars_after": chars_after,
        }

    def _record_savings_safe(self, chars_saved: int, source: str) -> None:
        """Best-effort savings telemetry; never abort a turn or compaction on ledger errors."""
        try:
            self.tracker.record_savings(chars_saved, source=source)
        except Exception:
            pass

    def _save_session(self) -> None:
        try:
            DEFAULT_SESSION_DIR.mkdir(parents=True, exist_ok=True)
            sess_file = DEFAULT_SESSION_DIR / f"{self.session_id}.json"
            sess_file.write_text(json.dumps({
                "session_id": self.session_id,
                "timestamp": time.time(),
                "workspace": str(self.workspace_root),
                "messages": self.history
            }, indent=2), encoding="utf-8")

            # Update latest symlink/file
            latest = DEFAULT_SESSION_DIR / "latest.json"
            latest.write_text(json.dumps({"latest_session": self.session_id}), encoding="utf-8")
        except Exception:
            pass

    def load_latest_session(self) -> bool:
        """Resumes the most recent session if available."""
        latest_file = DEFAULT_SESSION_DIR / "latest.json"
        if not latest_file.exists():
            return False
        try:
            info = json.loads(latest_file.read_text(encoding="utf-8"))
            sess_id = info.get("latest_session")
            target = DEFAULT_SESSION_DIR / f"{sess_id}.json"
            if target.exists():
                data = json.loads(target.read_text(encoding="utf-8"))
                self.session_id = sess_id
                self.history = data.get("messages", [])
                return True
        except Exception:
            pass
        return False

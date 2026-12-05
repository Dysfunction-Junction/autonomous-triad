"""Interactive CLI Entrypoint for Triad Agent.

Provides an interactive REPL and non-interactive print mode matching 'agy' ergonomics:
  triad agent                 # Launch interactive session
  triad agent -p "prompt"     # Single-shot execution
  triad agent -c              # Resume most recent conversation
  triad agent -y              # Auto-approve tool modifications
"""

# Tags: agent, cli
# Links: triad/agent/runtime.py, bin/tr.cmd
# Queries: "how do I start the agent REPL", "what does a single-shot run do"

import os
import sys
import time
import argparse
import urllib.request
from typing import Optional

try:
    from triad.agent.runtime import AgentRuntime
    from triad.agent.router import local_llama_v1_url, DEFAULT_NOUS_MODEL
except ImportError:
    from agent.runtime import AgentRuntime
    from agent.router import local_llama_v1_url, DEFAULT_NOUS_MODEL


def read_piped_stdin() -> str:
    """Non-blocking read of stdin on Windows and POSIX."""
    if sys.stdin.isatty():
        return ""
    try:
        if os.name == "nt":
            import msvcrt
            import ctypes
            from ctypes import wintypes
            try:
                handle = msvcrt.get_osfhandle(sys.stdin.fileno())
                avail = wintypes.DWORD()
                if ctypes.windll.kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None):
                    if avail.value > 0:
                        return sys.stdin.read(avail.value).strip()
            except Exception:
                return ""
        else:
            import select
            if select.select([sys.stdin], [], [], 0.0)[0]:
                return sys.stdin.read().strip()
    except Exception:
        pass
    return ""


def print_banner():
    banner = r"""
  _____     _           _ 
 |_   _| __(_) __ _  __| |   Triad Terminal Agent
   | || '__| |/ _` |/ _` |   Local Orchestrator & Autonomous Engineer
   | || |  | | (_| | (_| |   Engine: Local llama-server (:8080)
   |_||_|  |_|\__,_|\__,_|   Chief Architect: Claude Code / Codex (On-Demand)
"""
    print(f"\033[1;36m{banner}\033[0m")
    print("  Talk to \033[1;32mTriad\033[0m directly. Chief Architect is on standby for big decisions.")
    print("  Commands: \033[1m/architect <query>\033[0m, \033[1m/cancel\033[0m, \033[1m/status\033[0m, \033[1m/clear\033[0m, \033[1m/exit\033[0m (Ctrl+C cancels turn)\n")


def print_status(runtime: AgentRuntime):
    stats = runtime.tracker.get_window_stats(provider="primary")
    util = stats.get("utilization", 0.0) * 100
    turns = stats.get("total_turns", 0)
    tokens = stats.get("total_tokens", 0)
    cooling = stats.get("is_cooling_down", False)
    nous_stats = runtime.tracker.get_window_stats(provider="nous_free")
    nous_turns = nous_stats.get("total_turns", 0)
    nous_tokens = nous_stats.get("total_tokens", 0)
    savings = runtime.tracker.get_savings_stats()
    local_cooling = runtime.tracker.is_cooling_down("llama_local")
    nous_ready = "READY" if runtime._get_nous_api_key() else "MISSING AUTH"
    active_nous_model = runtime.model_override or DEFAULT_NOUS_MODEL
    thresh, reason = runtime.router.get_effective_threshold()

    # Probe local llama server health
    local_url = local_llama_v1_url()
    local_health = "OFFLINE"
    try:
        req = urllib.request.Request(f"{local_url.rstrip('/')}/health", headers={"User-Agent": "triad-agent"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=1.5) as r:
            if r.status == 200:
                local_health = "ONLINE / HEALTHY"
    except Exception:
        pass

    print("\n\033[1;34m=== Triad Agent Status & Quota ===\033[0m")
    print(f"  Primary 5-Hour Utilization: {util:.1f}% ({turns} turns, {tokens} tokens)")
    print(f"  Primary Cooldown Status:    {'COOLING DOWN' if cooling else 'ACTIVE / READY'}")
    print(f"  RouteLLM Threshold (c):     {thresh:.2f} ({reason})")
    print(f"  Nous Cloud Tier:            {active_nous_model} ({nous_ready}, {nous_turns} turns, {nous_tokens} tokens)")
    print(f"  Context Savings:            ~{savings['estimated_tokens_saved']} est. tokens ({savings['events']} compactions)")
    print(f"  Local Llama Server:         {local_url} ({local_health}, circuit: {'COOLING DOWN' if local_cooling else 'CLOSED'})")
    print(f"  Active Session ID:          {runtime.session_id}")
    print(f"  Workspace:                  {runtime.workspace_root}\n")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="triad agent",
        description="Autonomous Zero-Cost Terminal AI Agent with RouteLLM Waterfall."
    )
    parser.add_argument(
        "-p", "--print", "--prompt",
        dest="prompt",
        type=str,
        help="Run a single prompt non-interactively and print the response."
    )
    parser.add_argument(
        "-c", "--continue",
        dest="resume",
        action="store_true",
        help="Resume the most recent conversation session."
    )
    parser.add_argument(
        "-y", "--auto", "--dangerously-skip-permissions",
        dest="auto_approve",
        action="store_true",
        help="Auto-approve file edits, writes, and shell commands without prompting."
    )
    parser.add_argument(
        "--heavy", "--pro", "--architect", "--council",
        dest="force_heavy",
        action="store_true",
        help="Delegate to Chief Architect (Claude Code / Codex)."
    )
    parser.add_argument(
        "--free", "--nous",
        dest="force_free",
        action="store_true",
        help="Force Nous Research free tier (default: upstage/solar-mini4:free)."
    )
    parser.add_argument(
        "--local", "--fast",
        dest="force_local",
        action="store_true",
        help="Force local llama-server on port 8080 (Triad default)."
    )
    parser.add_argument(
        "--model",
        dest="model",
        type=str,
        default=None,
        help="Override the Nous cloud model ID (e.g. deepseek/deepseek-v4-flash-0731)."
    )
    parser.add_argument(
        "--concise",
        dest="concise",
        action="store_true",
        help="Enable answer-first concise mode (1-5 short lines)."
    )
    return parser


def _run_noninteractive(runtime: AgentRuntime, combined_prompt: str, force_tier: Optional[str]) -> int:
    def on_status(msg):
        sys.stderr.write(f"{msg}\n")
        sys.stderr.flush()

    try:
        res = runtime.run_turn(user_input=combined_prompt, force_tier=force_tier, on_status=on_status)
        print(res)
        return 0
    except KeyboardInterrupt:
        sys.stderr.write("\n[Interrupted / Canceled]\n")
        runtime.abort_current_turn()
        return 130


def _handle_model_cmd(runtime: AgentRuntime, user_input: str) -> None:
    parts = user_input.split(maxsplit=1)
    if len(parts) == 1:
        print(f"Active Nous model: {runtime.model_override or DEFAULT_NOUS_MODEL}")
    elif parts[1].strip().lower() in ("reset", "default"):
        runtime.model_override = None
        print(f"\033[1;33m[Model Reset]\033[0m Active Nous model: {DEFAULT_NOUS_MODEL}")
    else:
        runtime.model_override = parts[1].strip()
        print(f"\033[1;32m[Model Override]\033[0m Active Nous model: {runtime.model_override}")


def _print_repl_help() -> None:
    print("\nCommands:")
    print("  \033[1m/architect <query>\033[0m  Delegate a big decision directly to Claude Code / Codex")
    print("  \033[1m/cancel\033[0m             Cancel or clear active turn state")
    print("  \033[1m/status\033[0m             Show 5-hour quota, Nous model, and local engine health")
    print("  \033[1m/model [id|reset]\033[0m   Show or override the Nous cloud model")
    print("  \033[1m/compact\033[0m            Compress older turns to save context tokens")
    print("  \033[1m/concise\033[0m            Toggle answer-first concise mode")
    print("  \033[1m/clear\033[0m              Reset session conversation history")
    print("  \033[1m/exit\033[0m               Exit Triad CLI (or Ctrl+C twice)\n")


_REPL_SIMPLE_COMMANDS = {
    "/status": lambda rt: print_status(rt),
    "/clear": lambda rt: (setattr(rt, "history", []), print("\033[1;33m[Cleared]\033[0m Conversation history reset.")),
    "/help": lambda _rt: _print_repl_help(),
}


def _handle_repl_concise(runtime: AgentRuntime) -> None:
    runtime.concise = not runtime.concise
    if runtime.history and runtime.history[0].get("role") == "system":
        runtime.history[0]["content"] = runtime._get_system_prompt()
    print(f"\033[1;33m[Concise Mode]\033[0m {'ON' if runtime.concise else 'OFF'}")


def _dispatch_repl_command(runtime: AgentRuntime, user_input: str, force_tier: Optional[str]) -> tuple[bool, Optional[str], str]:
    """Handle slash commands. Returns (should_continue_loop, turn_force_tier, prompt_text)."""
    lowered = user_input.lower()
    if lowered in ("/cancel", "/abort"):
        msg = "\033[1;33m[Canceled]\033[0m Active turn state cleared." if runtime.abort_current_turn() else "No active turn to cancel. (Press Ctrl+C during a running turn to cancel it)"
        print(msg)
        return True, force_tier, user_input
    if lowered in _REPL_SIMPLE_COMMANDS:
        _REPL_SIMPLE_COMMANDS[lowered](runtime)
        return True, force_tier, user_input
    if lowered == "/model" or lowered.startswith("/model "):
        _handle_model_cmd(runtime, user_input)
        return True, force_tier, user_input
    if lowered == "/compact":
        res = runtime.compact_history()
        print(f"\033[1;33m[Compacted]\033[0m Removed {res['removed']} older messages ({res['chars_before']} -> {res['chars_after']} chars).")
        return True, force_tier, user_input
    if lowered == "/concise":
        _handle_repl_concise(runtime)
        return True, force_tier, user_input
    if lowered.startswith(("/architect", "/council", "/ask-claude")):
        parts = user_input.split(maxsplit=1)
        if len(parts) == 1:
            print("Usage: /architect <question or architectural decision>")
            return True, force_tier, user_input
        return False, "architect", parts[1]
    return False, force_tier, user_input


def _read_repl_input(last_sigint: float) -> tuple[Optional[str], float, bool]:
    """Read one line from REPL stdin. Returns (user_input, new_last_sigint, should_exit)."""
    try:
        return input("\033[1;32mtriad\033[0m> ").strip(), last_sigint, False
    except KeyboardInterrupt:
        now = time.monotonic()
        if now - last_sigint < 2.0:
            print("\nExiting Triad Agent. Goodbye!")
            return None, now, True
        print("\n\033[1;30m(Press Ctrl+C again or type /exit to quit)\033[0m")
        return None, now, False
    except EOFError:
        print("\nExiting Triad Agent. Goodbye!")
        return None, last_sigint, True


def _execute_repl_turn(runtime: AgentRuntime, prompt_text: str, turn_force_tier: Optional[str]) -> None:
    """Execute one non-command turn in the REPL loop."""
    try:
        print()
        reply = runtime.run_turn(user_input=prompt_text, force_tier=turn_force_tier, on_status=print)
        if reply:
            print(reply)
        print()
    except KeyboardInterrupt:
        print("\n\033[1;33m[Turn Canceled by user (Ctrl+C)]\033[0m\n")
        runtime.abort_current_turn()
    except Exception as exc:
        print(f"\n\033[1;31m[Error]\033[0m {exc}\n")


def _run_repl(runtime: AgentRuntime, force_tier: Optional[str]) -> None:
    print_banner()
    last_sigint = 0.0
    while True:
        user_input, last_sigint, should_exit = _read_repl_input(last_sigint)
        if should_exit:
            return
        if not user_input:
            continue
        if user_input.lower() in ("/exit", "/quit", "exit", "quit"):
            print("Exiting Triad Agent. Goodbye!")
            return
        handled, turn_force_tier, prompt_text = _dispatch_repl_command(runtime, user_input, force_tier)
        if not handled:
            _execute_repl_turn(runtime, prompt_text, turn_force_tier)


def _resolve_force_tier(args) -> Optional[str]:
    """Map CLI flags to forced tier override, or None."""
    if args.force_heavy:
        return "architect"
    if args.force_free:
        return "free"
    if args.force_local:
        return "local"
    return None


def main(argv=None):
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    runtime = AgentRuntime(auto_approve=args.auto_approve, model_override=args.model, concise=args.concise)
    if args.resume:
        if runtime.load_latest_session():
            sys.stderr.write(f"\033[1;32m[Resumed]\033[0m Session {runtime.session_id} ({len(runtime.history)} prior messages loaded)\n")
        else:
            sys.stderr.write("\033[1;33m[Notice]\033[0m No prior session found to resume. Starting fresh session.\n")

    force_tier = _resolve_force_tier(args)
    piped_stdin = read_piped_stdin()

    if args.prompt or piped_stdin:
        combined_prompt = args.prompt or ""
        if piped_stdin:
            combined_prompt = f"{combined_prompt}\n\n[Piped Input]:\n{piped_stdin}" if combined_prompt else piped_stdin
        return _run_noninteractive(runtime, combined_prompt, force_tier)

    _run_repl(runtime, force_tier)
    return 0


if __name__ == "__main__":
    sys.exit(main())

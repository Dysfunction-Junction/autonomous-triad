# 0003. Execution Sandbox Boundary for Untrusted Checks

**Tags:** worktree, verification, docker, ops-runbook
**Links:** triad/worktree.py, triad/dispatcher.py, docs/adr/0004-proof-based-adversarial-council.md
**Queries:** "why is a git worktree not a security sandbox", "what is required before running challenger snippets"

Status: proposed

A git worktree shares `.git` state with the main checkout and is not a security boundary for untrusted code. Executing **Challenger** test snippets or untrusted **Builder** checks directly in a host worktree risks credential exposure, hook execution, and repo corruption.

Phase A hardens `triad/worktree.py` (disabling repo hooks via `core.hooksPath=/dev/null`, making submodule init opt-in, and guarding process-wide `cwd`). Full activation of ADR 0004's proof-test runner requires a disposable worker with no host credentials, no network, and OS/container resource limits.

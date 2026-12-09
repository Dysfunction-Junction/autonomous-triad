# 0005. Hybrid Compaction Checkpoints

**Tags:** agent, cost, verification, ops-runbook
**Links:** GLOSSARY.md, triad/agent/runtime.py, docs/OPERATING_PARAMETERS.md
**Queries:** "how does long-chat compaction work without losing rules", "what is a hybrid checkpoint"

Status: accepted

Prefix-clipping old messages at 180 characters silently drops constraints stated later in a turn, while pure LLM summarization risks rule drift and fails when quotas are exhausted.

Long-chat compaction uses a Hybrid **Checkpoint**: deterministic code extracts and locks the factual spine (original goal, pinned rules, touched files, candidate-bound test results, and an access-controlled full-transcript path), while the active model optionally appends a brief `"Plan & Why"` note tagged as untrusted provenance, with a clean code-only fallback on rate limits.

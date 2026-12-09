# 0001. Split Decision, Run, and Usage Records

**Tags:** ledger, cost, protocol-contract, ops-runbook
**Links:** GLOSSARY.md, triad/decision_log.py, triad/efficiency.py
**Queries:** "why are decision records separate from run journal and usage records", "how does triad preserve foundry ledger interop"

Status: accepted

The word "ledger" was overloaded across architectural decisions (`triad/decision_log.py`), call telemetry (`triad/efficiency.py`), and resumable task state. Mixing high-growth execution and telemetry rows into `decision_log.py` breaks its full-file JSONL scan and threatens Foundry `facts-ledger` SQLite sidecar compatibility.

We split them into three distinct records linked by `trace_id`: **Decision Record** (architectural choices, keeping `decision_log.py` lean and Foundry-compatible), **Run Journal** (intent-before-side-effect, stable run/attempt/operation IDs, `UNKNOWN` stop state for crash recovery), and **Usage Record** (attempt-level telemetry distinguishing `reported`, `estimated`, `not_metered`, and `unavailable`, never mixing estimates into cost totals).

# Architectural Specification: Autonomous Multi-Agent Triad
**Tags:** engine, advisor, protocol-contract, review
**Links:** GLOSSARY.md, docs/OPERATING_PARAMETERS.md, docs/adr/0001-split-decision-run-usage-records.md, triad/triad_engine.py, triad/guard.py, triad/server.py, docs/BLUEPRINT.md
**Queries:** "how do the advisors talk to each other", "what are the invariant rules", "how is a prompt classified"

## 1. System Topology & Communication

```
+-------------------------------------------------------------------------+
|                        Autonomous Triad (v3.3.0)                        |
|        Zero-PAYG Router · Canonical Lanes · PWA Control Plane (/app)    |
+------------------------------------+------------------------------------+
                                     |
           +-------------------------+-------------------------+
           |                                                   |
           v                                                   v
+------------------------+                           +--------------------+
|  Subscription Lanes    |                           | Free & Local Lanes |
|  - Claude / Codex      |                           | - Nous (:free)     |
|  - Grok / Antigravity  |                           | - llama-server     |
|  (triad/guard.py)      |                           |   (:8080)          |
+------------------------+                           +--------------------+
           |                                                   |
           v                                                   v
+------------------------+                           +--------------------+
|  Contained Execution   |                           | Records (trace_id) |
|  - Worktree Dispatch   |                           | - Decision Record  |
|  - Blind Cross-Vendor  |                           | - Usage / Strikes  |
+------------------------+                           +--------------------+
```

See [GLOSSARY.md](../GLOSSARY.md) for canonical **Provider** and **Role** definitions (`Advisor`, `Builder`, `Challenger`, `Judge`), and [docs/adr/](adr/) for accepted and proposed architectural decisions. (PiecesOS `:39300` is retired/disabled.)

## 2. Invariant Rules

1. **Context Shielding:**
   Antigravity must ingest raw build logs, git logs, and expansive multi-file contexts up to 2M tokens. When consulting Claude Code or OpenAI Codex, queries must be minimal, distilled, and focused on architectural decisions or diff reviews to conserve the 5-hour rolling session limit.

2. **Zero-Token MCP Stripping:**
   Local CLI invocations of `claude` and `codex` must bypass local MCP configs by supplying an empty configuration (`empty-mcp.json`) and `--ignore-user-config`. Measured 2026-10-06 (`projects/token-audits/`): the shipped flags cut a Claude advisor call from ~62k to ~15k input tokens (−76%), and the follow-up fixes brought the same call to 674 tokens. The earlier "~304,000 → under 500" figure did not reproduce and is retired.

3. **High-Availability Zero-Downtime Failover:**
   When Claude Code returns a session limit or error, the bridge automatically routes the identical prompt to OpenAI Codex (`gpt-6-astra`), returning an authoritative response without user intervention.

4. **Zero Incremental Cost (Deny-by-Default Guard):**
   `triad/guard.py` strips metered API keys (`GLOBAL_DENY_API_KEYS`) and base-URL overrides (`GLOBAL_DENY_BASE_URLS`), blocks metered model prefixes, and fails closed on unknown billing in `triad/advisors.json` (schema v3). Only flat-rate subscriptions, `:free` tiers, and local compute (`llama-server :8080`) are permitted by default.

## 3. Unified Intent Engine & Autonomous Routing

The Triad includes a deterministic, zero-latency Intent Engine (`triad/intent_engine.py`) executing in <1ms without token burn:

```
                      +-----------------------+
                      | Raw Developer Request |
                      +-----------+-----------+
                                  |
                                  v
                  +-------------------------------+
                  |  Deterministic Classifier     |
                  |  (Regex & Subsystem Heuristics|
                  +---------------+---------------+
                                  |
            +---------------------+---------------------+
            |                     |                     |
            v                     v                     v
   [REVIEW / GATE / DBG]       [DEVICE]              [MEMORY]
            |                     |                     |
     High Stakes?                 v                     v
     /        \             Hermes Agent           PiecesOS (:39300)
    v          v             (:8766 Bridge)        + Mem0 Semantic DB
[Claude/Codex] [Dual-Council
  Advisory]      Competition]
```

### Classification Categories:
1. **REVIEW:** Unified diffs, git patches, or pull requests -> routes to `cmd_review`.
2. **GATE:** Pre-commit verifications, typecheck, or test passes -> routes to `cmd_gate`.
3. **DEBUG:** Stack traces (Python, JS/TS, Kotlin/Java, Rust, Go) or compiler outputs -> routes to `cmd_debug`.
4. **DEVICE:** Mobile automation, SMS, notification, or Android relay triggers -> routes to Hermes Agent (`:8766`).
5. **MEMORY:** Retrospective queries ("what did I do yesterday...") -> queries PiecesOS (`:39300`) and Mem0.
6. **DOCTOR:** Health checks, audits, subscriptions, ports -> routes to `cmd_doctor`.
7. **ARCHITECT / GENERAL:** System design, tradeoffs, schema design -> routes to `cmd_consult`.

### High-Stakes Auto-Adjudication:
When intent classification detects high-risk architectural concerns (auth, cryptography, JWT, database migrations, RLS, payment gateways, concurrency/deadlocks), it automatically promotes the query to **Competition Mode**, launching Claude Code and OpenAI Codex in parallel and synthesizing their verdicts via an automated impartial adjudicator.

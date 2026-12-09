# Autonomous Triad

**Tags:** advisor, routing, review, ledger, protocol-contract
**Links:** AGENTS.md, docs/OPERATING_PARAMETERS.md, docs/adr/0001-split-decision-run-usage-records.md, docs/adr/0002-deterministic-risk-and-coverage-verdicts.md
**Queries:** "what do triad domain terms mean", "difference between provider and role", "what is a verdict or run journal"

A model-agnostic engineering harness that coordinates specialized AI roles under explicit subscription budgets, isolated workspaces, and evidence-based verification.

## Language

**Provider**:
A configured model backend or CLI (such as Claude, Codex, Grok, Nous, or local llama.cpp) with explicit billing and permission boundaries.
_Avoid_: engine, backend, calling **Builder**s "advisors"

**Role**:
A bounded responsibility assigned to a **Provider** for a specific step: **Advisor**, **Builder**, **Challenger**, or **Judge**.

**Advisor**:
A read-only **Role** for design counsel, debugging, and triage that never edits files.

**Builder**:
A **Role** that writes code and runs local checks inside an isolated workspace.
_Avoid_: advisor

**Challenger**:
A narrative-free adversarial **Role** that inspects a candidate change, stays read-only, and emits ready-to-run test snippets or concrete findings.
_Avoid_: Red Team, referee

**Judge**:
An evidence-based **Role** that verifies repairs against requirements and issues a **Verdict**.
_Avoid_: arbiter

**Lane**:
The category of engineering work being routed (such as `architecture`, `coding`, `mechanical`, `deep_risky`, `long_context`, or `micro`).

**Tier**:
The billing and execution class of a **Provider** (`subscription`, `free_tier`, or `local`).

**Decision Record**:
An append-only record of an architectural choice, its reasoning, touched paths, and verification, linked by `trace_id`. ("Ledger" is kept as a legacy ecosystem alias.)
_Avoid_: monolithic ledger

**Run Journal**:
The authoritative, resumable per-task execution state (patches, checks, approvals, and external action IDs), linked to **Decision Record**s by `trace_id`.

**Usage Record**:
An append-only record of a model call's token and strike telemetry (`reported`, `estimated`, `not_metered`, or `unavailable`), kept separate from dollar billing.

**Verdict**:
A formal review outcome: `APPROVED`, `APPROVED_WITH_LIMITS` (routine work with documented **Coverage Limit**s), `INCONCLUSIVE` (missing coverage or exhausted budget), or `REJECTED`.

**Coverage Limit**:
An explicit manifest of files or lines omitted from a review (including deletions, mode-only changes, binaries, generated files, and submodules).

**Checkpoint**:
A structured long-chat memory snapshot combining a deterministic factual spine (goal, pinned rules, touched files, test results, transcript path) with an optional model-written summary.

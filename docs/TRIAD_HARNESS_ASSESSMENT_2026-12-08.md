# Triad Harness Assessment: Token Preservation, Council Review, and Competitive Position

**Tags:** advisor, cost, review, routing, ledger, verification
**Links:** GLOSSARY.md, docs/ZERO_PAYG_ROUTER_PROPOSAL.md, docs/ARCHITECTURE.md, docs/adr/0001-split-decision-run-usage-records.md, docs/adr/0002-deterministic-risk-and-coverage-verdicts.md, triad/procutil.py, triad/advisor_manager.py, triad/agent/runtime.py, triad/decision_log.py, triad/guard.py
**Queries:** "what would make triad competitive", "how are tokens measured and estimated", "what are the known limits of context compaction"

**Date:** 2026-12-08
**Subject:** `autonomous-triad` @ `master` (`f895977`), v3.3.0
**Scope:** how the current token-preservation and advisor-review machinery works, what is measured versus estimated, where it can lose necessary context, and what it would take to make the harness genuinely competitive.

---

## 0. How to read this document

This is a synthesis of a code review, a comparison against the vendored copy, and a review of the owner's own token audits and shared memory. Claims are labelled so you can tell what is proven from what is believed:

| Label | Meaning |
| --- | --- |
| **Verified in code** | Read directly from the current source tree, with a file reference. |
| **Measured** | Backed by a recorded run in `projects/token-audits/` (2026-10-06). Historical and configuration-specific, not a fresh benchmark. |
| **Estimated** | Computed from a heuristic (for example, characters ÷ 4), not from provider accounting. |
| **Unverified** | Asserted somewhere in the docs, with no reproducing measurement found. |

Nothing in this document was applied to the system. No settings, subscriptions, or services were changed.

---

## 1. Executive assessment

Triad already solves a real problem that most agent harnesses ignore: **it runs expensive specialist models as bounded advisors instead of as the whole runtime.** That is the correct shape. The MCP stripping, response cache, circuit breaker, worktree isolation, and decision ledger are not toy features — they are the pieces a production harness needs, and they are built.

The honest gaps are narrower than "the tool is weak." They are:

1. **Context reduction is currently lossy by clipping**, not by semantic compression with retrieval. This is the single biggest technical risk.
2. **Accounting mixes measured, estimated, and assumed numbers** in ways that can be misread as billing truth.
3. **The council is real but not yet a rigorous protocol.** Roles exist (blue/red/referee), but there is no enforced rule that a red-team finding must become a reproducing test, or that a verdict binds to an exact patch hash.
4. **The competitive claim is currently unproven.** The headline "304k → 500 tokens" does not reproduce; the real, measured number is different and smaller.

The strongest version of this product is not "three models agree." It is:

> **A model-agnostic engineering harness that coordinates builders, adversarial reviewers, and evidence-based judges under explicit subscription budgets — with durable, recoverable context — and proves the result per verified task.**

That is a defensible position. The rest of this document argues it in detail.

---

## 2. What Triad already does well (verified in code)

### 2.1 Advisors and Challengers are deliberately toothless

**Advisor** and **Challenger** roles advise; they do not act. This is enforced in configuration, not by convention. (Phase 3 **Builder** lanes use explicit `role_overrides.builder` profiles inside contained worktrees via `triad/dispatcher.py`.)

- **Claude** runs with `--tools=`, `--strict-mcp-config`, an empty MCP config, and `--disable-slash-commands` (`triad/advisors.json:16-25`). `ANTHROPIC_API_KEY` is denied (`triad/advisors.json:10`).
- **Codex** runs `--ignore-user-config`, `-s read-only`, anchored at `{triad_dir}`, with a long list of `--disable` flags for plugins, multi-agent, tool suggestions, image generation, browser, hooks, and more (`triad/advisors.json:77-121`). `OPENAI_API_KEY` and `CODEX_API_KEY` are denied (`triad/advisors.json:59`).
- **Grok** runs in plan mode with a deny-list covering file, shell, web, and MCP tools (`triad/advisors.json:300-319`).

**Why this matters:** a review model that can silently edit files is not a reviewer. Removing tool and MCP surface is what keeps an advisor honest *and* cheap at the same time. This is the clearest expression of the design thesis, and it is done right.

### 2.2 Zero-PAYG enforcement is deny-by-default

`triad/guard.py` strips metered credentials and base-URL overrides before an advisor subprocess is spawned:

- `GLOBAL_DENY_API_KEYS` covers OpenAI, Codex, Anthropic, xAI, OpenRouter, Featherless, Gemini/Google, Moonshot/Kimi, and Muse keys (`triad/guard.py:25-38`).
- `GLOBAL_DENY_BASE_URLS` covers the corresponding base-URL overrides (`triad/guard.py:40-45`).
- `METERED_MODEL_PREFIXES` blocks `openrouter/` and `featherless/` slugs (`triad/guard.py:50`, `164-175`).
- `check_advisor_zero_payg` fails closed on unknown billing and warns-then-fails on missing billing (`triad/guard.py:219-241`).
- `strip_metered_env` performs the actual environment filtering, with a per-advisor escape hatch (`TRIAD_<NAME>_ALLOW_API_KEY`) (`triad/guard.py:262-276`).

This is the correct default. A guard that fails *open* is not a guard.

### 2.3 Repeat work is cached, not re-run

`triad/response_cache.py` is a content-addressed cache with sensible engineering:

- Cache key spans advisor, mode, task, repo `HEAD`, model signature, schema version, and the redacted prompt/diff/context (`triad/advisor_manager.py:1445-1476`, `triad/response_cache.py:76-105`).
- 7-day TTL, 50 MiB cap, LRU eviction, atomic writes (`triad/response_cache.py:24-26`, `197-284`).
- Failed responses are never cached, and verdict modes only cache an *approved* verdict (`triad/response_cache.py:216-223`, `triad/advisor_manager.py:1481-1493`).

**Avoiding an entire inference call is the largest single saving available**, larger than any prompt trim. This is the highest-leverage feature in the codebase and it is implemented conservatively.

### 2.4 Isolation and honesty about limits

- `ModelSessionLimiter` caps concurrent advisor sessions at two, in-process and across processes, with a cross-platform file lock (`triad/advisor_manager.py:1293-1405`).
- Failures stop the work: the gate fails when retries run out, adversarial review fails unless `RESILIENT`, and the daemon will not start without a token.
- `classify_advisor_response` inspects only the leading bracketed tag, so a review that merely *mentions* "limit" is not misread as a failure (`triad/procutil.py:129-163`). That is a subtle correctness detail done properly.

### 2.5 The decision ledger is the right primitive

`triad/decision_log.py` is an append-only JSONL log with `id`, `ts`, `agent`, `project`, `parent`, `trace_id`, `status`, `intent`, `reasoning`, `actions`, `verification`, `touches`, and `supersedes`, guarded by a SQLite sidecar lock (`triad/decision_log.py:206-251`).

The `parent` chain and `trace_id` are the important part: they let a regression be traced to the *decision* that caused it, not just the commit that surfaced it. This is a better continuity primitive than replaying conversation history, and it is already built.

---

## 3. How usage and cost are actually calculated

Understanding the accounting model is prerequisite to trusting any savings claim.

### 3.1 Inference cost model

For a given call:

```
cost = Σ over calls [ input_tokens   × input_rate
                    + output_tokens  × output_rate
                    + cached_tokens  × cached_rate ]
     + separately billed tools (e.g. web search)
```

- Cache **reads** are usually cheaper than fresh input; cache **writes** are usually more expensive and are reported separately.
- A single user request can produce many model calls (exploration, tool use, self-check, synthesis), so "one prompt" is not "one charge."
- The same token count costs different amounts on different models.

### 3.2 What Triad records, and how it labels it

`triad/advisor_manager.py` labels every call with a `token_source`:

| Source | Meaning | How it is produced |
| --- | --- | --- |
| `reported` | Provider gave real numbers | Parsed from a trailing JSON line containing `usage` (`triad/advisor_manager.py:310-343`) |
| `estimated` | Derived from character counts | `prompt_chars / 3.5`, `output_chars / 3.5` (`triad/advisor_manager.py:367-369`) |
| `not_metered` | Local model | Billing class `local` |

This labeling is genuinely good practice — most tools silently present estimates as fact. Triad does not.

### 3.3 Where the accounting becomes misleading

1. **The quota ledger is a heuristic, not provider truth.** `triad/agent/tracker.py` models a 5-hour window with fixed constants: 45 turns and 120,000 tokens per window, 80% soft limit (`triad/agent/tracker.py:36-39`). These are assumptions, not measurements of the provider's real rolling limit.
2. **Primary-tier calls are recorded with zero tokens.** In `triad/agent/runtime.py`, `_call_tier_primary` records a request without prompt/completion counts (`triad/agent/runtime.py:342`), while the Nous and local tiers do capture usage (`267-274`, `306-312`). So the *most expensive* tier contributes the *least* accounting data.
3. **"Tokens saved" is estimated context reduction.** `record_savings` stores characters and `get_savings_stats` reports `chars // 4` as "estimated_tokens_saved" (`triad/agent/tracker.py:198-220`). This is a prompt-size delta, not a billing delta.
4. **Cost is only computed for `reported` + a rate table.** `_compute_entry_cost` returns `None` otherwise (`triad/efficiency.py:121-141`). Correct behavior, but it means most rows show no cost at all.

**Conclusion:** Triad's numbers are honest *if read carefully*, and the labels exist to support that. The risk is presentation: a dashboard that shows "tokens saved" next to "cost" invites the reader to treat an estimate as a bill.

---

## 4. Evidence review: measured, estimated, and unverified

### 4.1 Measured (from `projects/token-audits/`, 2026-10-06)

These are the owner's own recorded runs, using a "reply OK" probe with input = input + cache_creation + cache_read.

| Technique | Before → after | Saving |
| --- | --- | --- |
| Claude shipped flags (`--tools= --strict-mcp-config --mcp-config empty`) | 61,893 → 14,652 | **−76%** |
| `+ --setting-sources ""` (not shipped at the time of measurement; `--setting-sources=` added in Phase A) | → 2,936 | −95% vs baseline |
| `+ short --system-prompt` (not shipped at the time of measurement; later shipped in `triad/advisors.json`) | → 594 | −99% vs baseline |
| Codex `--ignore-user-config` | 15,547 → 16,105 | ~0% (noise) |
| Diff sanitizer over 251 commits × 4 repos | 1,724,633 → 1,217,724 | **−29.4%** |

Follow-up (after fixes pushed):

| Path | Before | After | Change |
| --- | --- | --- | --- |
| Triad Claude advisor call | 15,101 | **674** | −95.5% |
| Triad Codex advisor call | 19,380 | **11,669** | −39.8% |
| pieces-for-all Ask (Claude provider) | 576,120 | **655** | −99.9% |

Diff sanitizer split: **lossless** (lockfile/minified/binary) −7.2%; **lossy** (>500-line hunk truncation) −22.2%.

**Interpretation.** The real, reproducible saving from the shipped MCP stripping is roughly **76%**, not 99.8%. The 99.8% figure required `--setting-sources ""` *and* a short `--system-prompt` (`--system-prompt` was already shipped in `triad/advisors.json`; `--setting-sources=` was added in Phase A). A 76% reduction on advisor overhead is a strong result and stands on its own; the larger number should be retired or explicitly qualified.

### 4.2 Estimated

- "Tokens saved" from compaction and tool truncation (`chars // 4`).
- Diff sanitizer percentages when converted to tokens via `chars/4`.
- Cache-read share and input:output ratios in the stack audit, which depend on how each CLI reports `cached_tokens` inside or outside `input_tokens`.

### 4.3 Unverified

- **`docs/ARCHITECTURE.md` (fixed in `47babd2`) & `docs/BLUEPRINT.md` (cleaned up in Phase A):** The unverified "~304,000 → under ~500" claim was retired in favor of the measured 2026-10-06 figures (~62k → ~15k, and 674 tokens after follow-up fixes).
- **"2×–3× effective subscription capacity"** (stack audit, §3): plausible direction, no before/after measurement.
- **"87.5% defect catch rate / 12.5% false positive"**: the README itself now flags these as unverified (no results file in the repo).

---

## 5. Where the token-reduction logic is unsound

These are the findings that matter most, because they are the difference between "cheaper" and "cheaper *and still correct*."

### 5.1 Compaction clips message prefixes instead of preserving meaning

`compact_history` summarizes older turns by taking each message, flattening it, and truncating to 180 characters, keeping only the last 25 summary lines (`triad/agent/runtime.py`, `compact_history`). `_trim_oversized_tool_outputs` clips large tool outputs to a 2,000 + 800 character head/tail (`triad/agent/runtime.py`, `_trim_oversized_tool_outputs`).

**Risk:** an acceptance criterion or a critical constraint stated later in a long message can be dropped entirely, and the model will not know it was ever there. The summary does not record *what was omitted*, so nothing signals the loss.

**Direction:** summarize into a **structured checkpoint** (goals, constraints, decisions, unresolved items, evidence references) rather than clipping prefixes, and keep a pointer to the full artifact for retrieval.

### 5.2 Diff reduction removes review evidence

`strip_diff_bloat` (`triad/procutil.py:474`) collapses pure deletions to `[N lines deleted]` (`424-433`), truncates per-file hunks past `DEFAULT_DIFF_MAX_FILE_LINES = 250` (`306`), enforces a global budget of `DEFAULT_DIFF_MAX_TOTAL_LINES = 800` (`307`), and replaces whole trailing files with a one-line marker (`381-402`).

**Risk:** the reviewer is told a file changed but not *how*. An 800-line global budget across a multi-file change means later files may be invisible. A reviewer that did not see the change cannot legitimately approve it.

**Direction:** this is fine for navigation, but a review verdict must record **what was not inspected**, and omitted content must be retrievable by reference. "Approved" must never silently mean "approved the visible subset."

### 5.3 Session-limit detection is narrow

Limit detection scans only the first five non-empty lines of stdout/stderr for a fixed marker set (`README.md`, `triad/procutil.py`). If a CLI changes its limit message, Triad will misclassify the failure as a generic error and the circuit breaker will apply the wrong cooldown.

**Direction:** broaden detection and treat an unknown failure on a primary tier as a soft signal to reduce concurrency, not only as an error.

### 5.4 The most expensive tier is the least measured

As noted in §3.3: primary calls record no token counts. Any dashboard or quota calculation that includes primary usage is therefore incomplete in exactly the place it matters most.

---

## 6. The vendored copy is not an upgrade

`sovereign-exocortex/packages/triad` is a read-only vendor pinned to commit `97627d8` (`sovereign-exocortex/tools/triad.lock.json`); the canonical checkout is at `f895977`.

| File | Relationship |
| --- | --- |
| `triad/procutil.py` | identical |
| `triad/response_cache.py` | identical |
| `triad/competition.py` | identical |
| `triad/agent/tracker.py` | identical |
| `triad/decision_log.py` | identical |
| `triad/advisor_manager.py` | differs (canonical newer) |
| `triad/agent/runtime.py` | differs |
| `triad/agent/router.py` | differs |
| `triad/prompt_rewriter.py` | differs |
| `triad/efficiency.py` | **missing in vendor** |
| `triad/guard.py` | **missing in vendor** |

**Conclusion:** the vendor lacks the zero-PAYG guard and the efficiency/ledger reporting. It is not better for token preservation — and the shared machinery that *is* identical does not address any of the risks in §5. Keep editing the canonical tree; the vendor picks up changes only on the next `scripts/update-triad.ps1` run.

---

## 7. What would put Triad ahead of other tools

Existing harnesses already offer persistence, compression, sandboxing, and model adapters (for example, the [OpenHands Software Agent SDK](https://docs.openhands.dev/sdk/arch/overview), which explicitly lists automatic context compression and event-sourced state). "Ahead of every tool" cannot come from feature parity. It has to come from a *combination* that is measurably better.

Four differentiators, in order of defensibility:

### 7.1 Subscription-aware orchestration

Most harnesses assume metered API billing. Triad is built around **flat-rate subscriptions, free tiers, and local compute**, and the owner's stack audit shows that is a 12×–28× cost advantage for this workload (API-equivalent $1,598–$2,427/mo vs $131.39/mo of subscriptions). A harness that treats "which subscription has headroom, and which specialist should spend it" as a first-class routing input is genuinely differentiated.

### 7.2 A real adversarial protocol, not a debate

The council should be a **protocol with enforced rules**, not three opinions:

- **Blue — Builder:** implements; states assumptions and verification evidence.
- **Red — Challenger:** examines requirements *and* patch **without the builder's persuasive narrative** (to reduce anchoring); may request more source and run bounded checks.
- **Judge — Arbiter:** resolves findings against requirements and executable evidence; may accept, request revision, reject, or escalate.

Non-negotiable rules:

1. A red-team finding must be convertible into a **reproducing test**.
2. The judge verifies the **repair**, not just the argument.
3. A verdict binds to an **exact patch hash**; later changes invalidate it.
4. Acceptance criteria are frozen; the builder cannot weaken a test to pass.
5. Different vendors improve diversity but do not guarantee independence of *errors*.

**This is the differentiator:** a finding becomes a test, and the judge checks the fix.

### 7.3 A context compiler, not a truncator

Replace blind clipping with role-specific, bounded packets:

- Task and acceptance criteria; non-negotiable constraints.
- Relevant source, interfaces, dependencies.
- Current patch and verification results.
- Relevant decisions and unresolved questions.
- **References** to retrieve anything omitted.

Full artifacts stay outside the prompt. Compression must never silently convert "partially reviewed" into "approved."

### 7.4 Trustworthy, per-task accounting

Report separately: fresh input, cache write, cache read, output, reasoning (where exposed), provider-reported vs estimated, subscription utilization vs incremental spend vs local compute. Cache keys must include the **complete** relevant input and effective config, even when the prompt contains a reduced view.

The defensible promise: **"Triad spends less context on repetition and more reasoning on finding mistakes — and proves the result."**

---

## 8. Target architecture

```mermaid
flowchart TD
    Task["Engineering task + acceptance criteria"] --> Router["Router: capability × availability × budget × independence"]
    Router --> Builder["Blue / Builder\n(implementation + local verification)"]
    Builder --> Patch["Patch (hashed)"]
    Patch --> Red["Red / Challenger\n(no builder narrative; may run bounded checks)"]
    Red --> Findings["Findings -> reproducing tests"]
    Findings --> Judge["Judge / Arbiter\n(evidence-based verdict on exact hash)"]
    Judge -->|accept| Ledger["Decision ledger: task state, decisions, evidence"]
    Judge -->|revise| Builder
    Judge -->|escalate| Human["Human checkpoint"]
    Ledger --> Views["Derived role-specific views\n(never the whole ledger inline)"]
    Views --> Router
```

### 8.1 The ledger becomes authoritative task state

The current decision log records decisions well. Task execution needs more: requirements and versions; dependencies, ownership, and isolated workspaces; decisions and superseded decisions; unresolved findings; tool actions, artifact hashes, patches, and test results; model calls with measured usage; approvals and permission grants.

Derive **small** role-specific views from that record. Do not re-inject the whole ledger.

### 8.2 Resumability means not repeating external actions

Restoring chat history is not enough. The harness must resume after a crash **without re-running completed external actions**. That requires action identifiers, reconciliation, and explicit approval state.

### 8.3 Progressive assurance (spend where risk is)

| Task risk | Assurance |
| --- | --- |
| Routine | Builder + deterministic checks |
| Normal | Builder + one independent reviewer |
| High risk / disagreement | Full Blue/Red/Judge council |
| Unresolved or budget exhausted | Stop and ask a human |

Reserve review budget **before** building starts, or implementation will consume the capacity needed to verify it.

---

## 9. How to prove it (evaluation plan)

The competitive claim must be earned with numbers. Compare:

1. Strong single-agent baseline.
2. Triad without context optimization.
3. Triad without the council.
4. Full Triad.
5. Selected competing harnesses.

Use identical task snapshots, comparable models and budgets, repeated runs, and held-out tasks.

Measure:

- **Verified completion rate** (did it actually work).
- **Escaped defects** and **false-positive findings**.
- **Tokens and dollars per verified completion** (not per response).
- **Latency** and **human interventions**.
- **Constraint retention** after compaction (did the dropped detail matter).
- **Recovery correctness** after interruption.

Optimize **cost per accepted, verified task**. A stronger model that finishes correctly can be cheaper than repeated weak-model attempts.

---

## 10. Prioritized roadmap

**First — one excellent end-to-end workflow.** A task enters → Blue produces a patch → Red finds or attempts to reproduce defects → Blue repairs → Judge evaluates evidence → a verified patch plus a compact audit trail come out. Build this on reliable retrieval, exact accounting, isolation, and resumable state.

Then, in order:

1. **Correct the public claims.** *(Done: `ARCHITECTURE.md` fixed in `47babd2`; `BLUEPRINT.md` cleaned up in Phase A.)*
2. **Make compaction semantic.** Structured checkpoint + retrieval reference, not prefix clipping.
3. **Record what a review did not see.** Verdicts must state coverage limits.
4. **Count the primary tier.** Capture usage on `_call_tier_primary`, or mark it explicitly unknown.
5. **Encode the adversarial protocol.** Hash-bound verdicts; finding → test; judge verifies repair.
6. **Build the context compiler** with on-demand tool/schema loading and artifact references.
7. **Separate the accounting surfaces** so estimates are never displayed as bills.
8. **Add the evaluation harness** and publish real numbers.

---

## 11. Corrections and open questions

- **All-time totals disagree:** the stack audit headline says 29.5B, the body says 30.37B. Reconcile before quoting.
- **OpenCode output row** lists `865,987 (+1.27M reas)` under a column labelled "Output (incl. Reasoning)". Pick one convention.
- **API cache pricing ≠ subscription quota math.** The audit's counterfactual is useful as a *value* estimate, not as a statement of how quotas are computed.
- **Stale `"Claude 3.7 Sonnet"` strings** live in `triad/triad_engine.py` help/docstrings and `triad/tests/test_circuit.py` (`triad/advisors.json` already uses `"Claude Code (Claude Subscription)"`).
- **`--setting-sources=""`** was added to the read-only Claude profile in `triad/advisors.json` in Phase A alongside `GLOSSARY.md` and `docs/adr/0001`–`0005`.

---

## 12. Evidence index

| Source | What it establishes |
| --- | --- |
| `triad/procutil.py` (129-163, 306-307, 474-529, 663-694) | Response classification; diff truncation limits (250/file, 800 total); sanitizer; synthesis evidence budgeting |
| `triad/advisor_manager.py` (300-379, 1293-1405, 1445-1493) | Token-source labelling; char/3.5 estimation; two-session cap; cache lookup/store |
| `triad/response_cache.py` (24-26, 76-105, 197-284) | 7-day TTL, 50 MiB cap, key composition, LRU, atomic writes |
| `triad/agent/tracker.py` (36-39, 198-220) | Rolling-window constants; chars//4 savings estimate |
| `triad/agent/runtime.py` (`_call_tier_primary`, `_trim_oversized_tool_outputs`, `compact_history`) | History cap; tool-output truncation; prefix-clipping compaction; primary-tier usage gap |
| `triad/competition.py` (53-57, 69-125) | 30k brief threshold; Antigravity condensation; Nous tiebreaker |
| `triad/guard.py` (25-50, 143-175, 219-276) | Deny lists; metered prefixes; billing validation; env stripping |
| `triad/decision_log.py` (206-251) | Append-only schema and locking |
| `docs/ARCHITECTURE.md` & `docs/BLUEPRINT.md` | Retired `304k → 500` claim (replaced with measured 2026-10-06 figures) |
| `projects/token-audits/2026-10-06_opus-5.5.md`, `..._sonnet-5.md` | Measured savings; the 76% figure; the post-fix 674-token advisor call |
| `OneDrive/Desktop/token_usage_and_cost_analysis.md` (2026-12-06) | Stack-wide volume, cache-read share, subscription-vs-API economics, four telemetry leaks |

---

## 13. Bottom line

The hard parts of this system — bounded advisors, zero-PAYG guarding, caching, isolation, and a decision ledger — are already built and mostly built well. The remaining work is not "add more agents." It is:

**Make the reduction recoverable, make the council a protocol, and make the numbers true.**

Do those three things and Triad has a claim no feature-comparison can match: *it finds more mistakes per unit of subscription capacity, and it can prove it.*

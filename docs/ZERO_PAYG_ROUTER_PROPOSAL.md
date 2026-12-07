# Zero-PAYG multi-subscription router: proposed path forward
**Tags:** routing, cost, advisor, review, ledger
**Links:** triad/advisors.json, triad/advisor_manager.py, triad/cli/doctor.py, docs/TRIAD_V34_UNIFICATION_SPEC.md
**Queries:** "how would zero-PAYG routing be enforced", "what is the phased plan for adding new agent CLIs", "what must be fixed before the router work starts"

> **Status: proposal. None of this is implemented.** Code citations point at `master` @ `97627d8` (2026-12-05) and were checked on 2026-12-06. Statements without a citation are design proposals. Claims that couldn't be checked are listed in [§8](#8-unverified-claims-register).

## 1. Goal

For each prompt, pick the agent, the model, and the reasoning effort, using only subscription CLIs, free tiers, and local models. Specifically:

- **No pay-as-you-go.** Work never goes through a metered API key or a pay-per-token provider.
- **Route on three things.** Choose the model and the effort for the task, not just the advisor.
- **Let a builder write code safely.** Builders work in an isolated worktree. A patch is merged only after it passes the gate and a review by a different vendor.
- **Stop early.** After two real failures on the same task, stop instead of spending more quota.
- **Measure.** Log every call, with token counts where the CLI reports them.

This document rewrites the 2026-12-06 "Zero-PAYG Multi-Subscription Router & Kimi Optimization" plan and its revised version. The goals are the same. The mechanics change wherever the plan:

- duplicated something Triad already has,
- edited global configs that Triad doesn't own, or
- relied on numbers nobody has measured here.

## 2. What changed from the original plan

| Plan item | Decision | Reason |
| :--- | :--- | :--- |
| Hard zero-PAYG guard | **Keep.** Make it deny-by-default. | Today the only key stripped from a child process is `XAI_API_KEY`, and only for Grok (`triad/advisor_manager.py:768-771`). |
| Agent + model + effort routing | **Keep.** Validate flags at runtime. | Lane ranking exists (`advisor_manager.py:118-132`). Model and effort selection don't. |
| New `builders.json` and `builder_router.py` | **Change:** extend `advisors.json` to schema v3 instead. | A second registry would duplicate readiness checks, circuits, the local overlay, and telemetry. The v2 loader ignores unknown keys (`docs/TRIAD_V34_UNIFICATION_SPEC.md` §6.1, rule 5), so new fields stay backward compatible. |
| Hardcoded model slugs and effort flags | **Change:** probe each CLI and cache the result. | Slugs and flags change faster than this repo releases. Owner-specific slugs belong in `advisors.local.json`, not in tracked defaults. |
| Kimi profiles and a lean skills directory | **Change:** Triad-owned profiles under `$TRIAD_STATE_DIR/profiles/`. | Triad shouldn't edit `~/.kimi-code/`, `~/.config/opencode/`, `~/.claude/settings.json`, or any `auth.json`. |
| Remove OpenRouter and Featherless from global configs | **Change:** Triad refuses them in its own routes and leaves user configs alone. | Triad can enforce its own dispatch. Editing other tools' credential stores is out of scope. |
| Two-strike rule | **Keep.** Count task failures only. | The circuit breaker already handles quota and timeout failures (`triad/circuit.py:94-107`). Counting them again would penalize the same failure twice. |
| Blind cross-vendor review | **Keep.** Build on the existing judging code. | Competition mode already picks a judge from outside the competing pair (`triad/competition.py:204-209`). The bench stops Codex grading its own patch, but by design it lets Claude judge Claude (`triad/bench/run_bench.py:51-59`). |
| Compact brief (`AGENTS.md`, the last 20 ledger entries, and paths) | **Keep.** Extend `prompt_rewriter`. | `rewrite_prompt` exists but reads no repository files (`triad/prompt_rewriter.py:404`). |
| A `LEDGER.md` committed to each repo | **Change:** an append-only JSONL file under the state dir. | `advisor_calls.jsonl` already exists, but has no token fields (`advisor_manager.py:262`). A committed ledger causes merge conflicts and puts prompt metadata into git history. |
| `triad dispatch` and `triad efficiency` | **Keep.** Dispatch must go through the worktree, the gate, and `--apply-verified`. | Unverified builder output must never touch the main tree. |
| Statusline | **Optional.** Last phase. | Cosmetic and tool-specific. |
| Copilot CLI with `--yolo` | **Change:** no auto-approve flags. Add Copilot only after its overage budget is set to $0. | Since 2026-06-01, Copilot bills CLI use in token-based AI Credits ([§5.10](#510-onboarding-new-clis)). |
| Muse `--disable-reminders` | **Keep**, gated on the capability probe. | The "38.8% reminder tax" figure is unmeasured ([§8](#8-unverified-claims-register)). |
| FreeTheAI provider | **Drop** from the defaults. | The operator and terms are unknown. Even sanitized code would still leave the machine. |
| Abliterated model lane and Kaggle/Colab GPU tunnel | **Drop.** The revised plan already removed it. | A remote tunnel breaks the loopback-only rule for local model URLs (`triad/paths.py:169-179`). It also depends on third-party notebook terms. |
| Disable the global Vercel plugin, lower Claude's `autoCompactWindow`, change Muse's default effort | **Drop.** | These are the owner's global preferences, not router behavior. |
| "$0.00 forever" and the cache-hit percentages | **Drop.** | Free tiers and plans change, and Copilot's billing did on 2026-06-01. The percentages can't be reproduced from this repo. |

## 3. What Triad already has

The router should extend these pieces, not replace them.

| Capability | Where | Gap for this plan |
| :--- | :--- | :--- |
| **Advisor registry** (schema v2):<br>`claude` P1, `codex` P2, `antigravity` P3, `nous` P4, `llama` P5, `oz` P6 (disabled), `grok` P7, `mock` P99 (test role). | `triad/advisors.json` | No vendor, billing, model, or effort fields. |
| **Local overlay** `advisors.local.json`. Read from the state dir, then `~/.agents/triad/`, then `~/.agents/`. `TRIAD_NO_OVERLAY=1` turns it off. | `advisor_manager.py:379-411` | None. Owner-specific model slugs belong here. |
| **Lane ranking.** Nine lanes: `architecture`, `coding`, `reasoning`, `judge`, `red_team`, `long_context`, `micro`, `scraping`, `browsing`. Advisors are sorted by strength, then by priority. A strength of 0 excludes an advisor. | `advisor_manager.py:118-132` | • Ignores context size and failure history.<br>• No code requests the `red_team` or `long_context` lanes. Competition and the arena pick their pair from the task's lane (`triad/competition.py:147-156`). |
| **Intent classification.** Deterministic. High-stakes keywords force competition mode: auth, crypto, RLS, migrations, payments, race conditions, and deadlocks. | `triad/intent_engine.py:66-73` | Doesn't separate mechanical work from standard coding. |
| **Review triage.**<br>• Diffs that only touch docs or formatting are approved without a model call.<br>• Local llama labels the risk of everything else.<br>• `HIGH` goes to competition; small `TRIVIAL` diffs go to Nous free. | `triad/cli/review.py:103-129` | Applies to review only. |
| **Readiness.** Binary, port, and interactive-mode checks, plus a parallel probe with a 1.5 s deadline. | `advisor_manager.py:211`, `1214-1217` | Doesn't check auth or whether a model is available. |
| **Circuit breaker.**<br>• Cooldowns: limit 1800 s, error 45 s, timeout 90 s, empty reply 45 s.<br>• A limit trips the breaker on the first failure; other failures trip it on the second.<br>• Repeated failures back off by up to ×8. | `triad/circuit.py:94-107`, `313` | Tracks advisors, not tasks. |
| **Limit detection.** Scans the first five non-empty lines of stdout and stderr for `session limit`, `rate limit`, `usage limit`, or `weekly limit`. | `advisor_manager.py:80`, `826-828` | The limit messages of new CLIs aren't known yet. |
| **Concurrency cap.** At most two live advisor sessions. | `advisor_manager.py:957`, `1069` | None. |
| **Token hygiene:**<br>• Claude runs with an empty MCP config and an empty tool list.<br>• Codex runs with `--ignore-user-config` in a read-only sandbox.<br>• Egress redaction and ignore rules.<br>• A 7-day response cache.<br>• Antigravity condenses competition context over 30,000 characters. | `advisors.json`, `triad/egress.py:12`, `138`, `triad/response_cache.py`, `competition.py:53-76` | Not applied to future builder CLIs. |
| **Verified patching:**<br>• `--worktree`, `gate`, and `--apply-verified`.<br>• Self-healing retries (`--max-retries`, default 1) fail closed.<br>• Docker isolation refuses to run as root. | `triad/cli/gate.py:649-676`, `triad/docker_runner.py:143` | Advisors only advise. Nothing builds. |
| **Telemetry.**<br>• `advisor_calls.jsonl` records time, advisor, mode, status, elapsed seconds, and prompt characters. `TRIAD_TELEMETRY=0` disables it.<br>• The terminal agent keeps a separate token ledger. | `advisor_manager.py:259-262`, `triad/agent/tracker.py:126-143` | Advisor calls have no token, lane, model, or effort fields. |
| **Decision log.** Append-only `ACTIVITY_LOG.jsonl` with add, resolve, query, and tail. | `triad/decision_log.py:107`, `254`, `304`, `404` | Not linked to dispatch. |
| **Owner-gated onboarding.** `oz` stays disabled until "a bounded noninteractive transport and $0 incremental-cost route are verified". | `advisors.json:209-217` | This should be the pattern for every new CLI. |
| **Config lifecycle.** `triad sync` previews by default. `--check` exits 2 on drift. `--apply` writes the changes and keeps five backups. | `triad/cli/sync.py:91`, `triad/sync_manager.py:127` | Can be reused for profiles. |

## 4. Phase 0: fix the base first

The router adds new code paths to a repo whose own checks currently fail. The items below came up while preparing this document. Each is small. Fix them before Phase 1.

| # | Finding | Evidence | Fix | Done when |
| :--- | :--- | :--- | :--- | :--- |
| 0.1 | CI is switched off. | • GitHub reports the `CI` workflow (`.github/workflows/ci.yml`) as `disabled_manually`.<br>• The last run, on `180d699` (2026-11-18), failed at "Lint (ruff)".<br>• None of the 21 commits since then has run CI. | Fix 0.2–0.5, then re-enable CI. | CI passes on `master`. |
| 0.2 | `triad/metrics.py` is Markdown saved as Python. | • 53 ruff syntax errors.<br>• `python -m compileall -q triad` fails.<br>• Bandit can't parse it.<br>• Nothing imports it.<br>• Also flagged in `docs/HERMES_HANDOFF_2026-12-04_SONARCLOUD.md`. | Move it to `docs/` as Markdown, or rewrite it as a tested module. | `compileall` passes. |
| 0.3 | 88 unused-import findings (ruff F401). | • 86 are in `triad/triad_engine.py`. They are deliberate backward-compatible re-exports.<br>• 2 are in `triad/gc.py`. | List the re-exports in `__all__` or mark them `# noqa: F401`. Don't delete them. | `ruff check triad/` passes. |
| 0.4 | Bandit B608 (medium). | `triad/morpho.py:498`. It's a false positive: the column names are constants, and the values are bound with `?`. | Add `# nosec B608` with that reason. | The CI bandit command exits 0. |
| 0.5 | The built wheel is broken. | • `pyproject.toml:59` lists `triad`, `triad.bench`, and `triad.agent`, but not `triad.cli`.<br>• Installed from the wheel, `triad --help` fails with `ModuleNotFoundError: No module named 'cli'`.<br>• Checkouts and editable installs work. | Add `triad.cli`, or switch to package discovery. Add a wheel-install smoke test to CI. | `triad --help` works from a wheel in a clean venv. |
| 0.6 | Three different version numbers. | • The README said v3.4 until this change.<br>• `pyproject.toml:11` says 3.3.0.<br>• `triad/__init__.py:7` says 3.2.0, and that is what `/health` reports.<br>• `package.json` says 1.0.0, but it is a private manifest that only holds npm scripts. | Keep one source of truth. | All three agree. |
| 0.7 | Stale project URL. | `pyproject.toml:56` points to `github.com/Papa-Bear4216/autonomous-triad`. | Point it at `Dysfunction-Junction/autonomous-triad`. | — |
| 0.8 | `doctor` and the installer suggest a metered fallback. | • `triad/cli/doctor.py:201` says "run 'codex login' or set OPENAI_API_KEY".<br>• With `OPENAI_API_KEY` or `CODEX_API_KEY` set (lines 142-147), Codex counts as usable even when its subscription is expired or missing (line 187), and the subscription warnings are skipped (line 196).<br>• The Codex section always prints "Billing: $0 extra" (line 294).<br>• `scripts/install.ps1:87` tells the user to "configure API keys" when no advisor is signed in. | Suggest `codex login` only, in both places. Report a present API key as a cost risk. | Neither `doctor` nor `install.ps1` recommends an API key, and `doctor` never reports $0 while a key is present. |
| 0.9 | Nous accepts any pinned model. | • `_select_nous_models` puts the `model` argument and `NOUS_MODEL` ahead of the free cascade without checking for `:free` (`triad/nous_bridge.py:209-224`).<br>• The terminal agent does the same. `--model` replaces its cascade (`triad/agent/runtime.py:230-231`), and `TRIAD_NOUS_MODEL` sets the lead model (`triad/agent/router.py:36`). The agent logs every such call as `nous_free`, whatever the model (`triad/agent/runtime.py:260-262`). | Refuse non-`:free` pins in both places unless the owner sets an explicit override. | A test shows that a paid slug is refused. |
| 0.10 | Self-healing's protected paths don't match this repo's layout. | • `triad/protected_paths.txt` lists `packages/triad/triad/`. That is the layout used when `sovereign-exocortex` vendors Triad (`scripts/repo-tags.mjs:295`).<br>• In this repo, the protection check (`triad/morphogenetic.py:313`) returns False for `triad/morphogenetic.py`, `triad/advisor_manager.py`, and `triad/protected_paths.txt` itself.<br>• Exposure is limited. Self-healing is off unless `TRIAD_MORPHOGENETIC=1` (`triad/morphogenetic.py:39-45`), and no `triad` command, gate step, or daemon route in this repo calls `morpho.py` or `morphogenetic.py`; only tests do. | Add entries for the standalone layout, or resolve entries relative to the package. | A test shows that engine files are protected in both layouts. |
| 0.11 | Two unused modules. | Nothing imports `triad/gc.py` or `triad/metrics.py`. | Wire them in or remove them. | — |
| 0.12 | Minor doc drift. | • The `triad/server.py:8` docstring lists a `/gate` endpoint, but no handler exists.<br>• `rewrite --llm` is described as a "paid polish pass" (`triad/triad_engine.py:1926`). In fact it goes through the advisor council with `task="micro"` (`triad/prompt_rewriter.py:606-618`).<br>• `advisors.json` display names mention specific models (`Claude 3.7 Sonnet`, `gpt-6-astra`, `Gemini 2.5 Pro`). None of the invocations passes a model flag, so each CLI runs its own default model. The `triad agent --heavy` help text has the same drift (`triad/triad_engine.py:1934`). | Fix the wording. | — |
| 0.13 | Stale branches. | • `claude/dazzling-planck-291g3t`, `fix/ci-rollback-inode-reuse`, and `feat/sp6-service-token-1108` are already merged.<br>• `base44/setup-b9ffc82c` holds an unmerged bot commit (`7d9cfc7`). Spec decision D7 says to archive it. | Delete the merged branches. Archive the base44 branch. | — |
| 0.14 | The daemon's `POST /auto` acknowledges some intents without running them. | • `_execute_remote_intent` (`triad/server.py:1394-1407`) runs REVIEW, ARCHITECT, GENERAL, MICRO, and DEBUG.<br>• DOCTOR, DEVICE, and MEMORY return status only (`server.py:1372-1392`).<br>• Every other intent, including REASONING and SCRAPE, gets HTTP 200 with only `{"message": "Intent … received"}`. | Run REASONING and SCRAPE the way the CLI does. Return an explicit "not available over HTTP" error for the rest. | A test covers every intent over HTTP. |

Test suite status on 2026-12-06:

- 690 tests were collected.
- As a non-root user with Docker available: 689 passed and 1 was skipped. The skipped test needs an authenticated Claude CLI.
- As root, 22 tests fail. They fail because Docker isolation refuses to run as root (`docker_runner.py:143`), which is intended.

## 5. Design

### 5.1 One registry: `advisors.json` schema v3

Each advisor gets new optional fields. Existing v2 files keep working.

```jsonc
{
  "name": "codex",
  "vendor": "openai",                   // model provider, used for blind review
  "billing": "subscription",            // subscription | allowance_metered | free_tier | local
  "roles": ["advisor", "reviewer"],     // add "builder" only after the Phase 3 checks pass
  "deny_env": ["OPENAI_API_KEY", "CODEX_API_KEY"],
  "lanes": {
    "standard": { "model": null, "effort": "medium" },
    "hard":     { "model": null, "effort": "high" }
  },
  "capability_probe": { "args": ["--help"], "ttl_hours": 24 }
}
```

| Field | Meaning |
| :--- | :--- |
| `vendor` | Who serves the model. A reviewer's vendor must differ from the builder's. |
| `billing` | One of:<br>• `subscription`: a flat-rate plan with usage limits.<br>• `allowance_metered`: an included allowance, then pay per use (Copilot).<br>• `free_tier`: free models only (Nous `:free`).<br>• `local`: llama.cpp or Ollama.<br>An advisor with any other value, or none, is never dispatched as a builder or reviewer. |
| `roles` | • `advisor`: today's behavior.<br>• `builder`: may write inside a worktree.<br>• `reviewer`: read-only. |
| `lanes` | Model and effort per lane. `model: null` means the CLI's own default. A slug is used only after the probe confirms it. |
| `deny_env` | Extra variables to remove before spawning, on top of the global list in §5.2. |
| `capability_probe` | How to confirm that the CLI accepts the flags Triad will pass. Results are cached in the state dir. |
| `zero_payg_attested` | For `allowance_metered` advisors only. The date the owner confirmed that the overage budget is $0. |

The tracked defaults stay generic. The plan's per-lane slugs go in the owner's `advisors.local.json`.

### 5.2 Zero-PAYG guard

These rules are enforced in `_build_advisor_env` (`advisor_manager.py:759-773`) and when a route is selected:

1. **Strip metered keys by default.** Remove these from every child process, plus each advisor's `deny_env`:
   - `OPENAI_API_KEY`
   - `CODEX_API_KEY`
   - `ANTHROPIC_API_KEY`
   - `XAI_API_KEY`
   - `OPENROUTER_API_KEY`
   - `FEATHERLESS_API_KEY`
   - `GEMINI_API_KEY`
   - `GOOGLE_API_KEY`

   This extends the existing Grok rule, and its owner override `TRIAD_GROK_ALLOW_API_KEY`, to every advisor. Whether a CLI prefers an inherited key over its subscription login depends on the CLI. Stripping the keys makes that irrelevant. Keys that a $0 route needs stay. For example, Nous free models use `NOUS_API_KEY` (`nous_bridge.py:159`).
2. **Refuse metered providers in routes.**
   - Reject model slugs that start with `openrouter/` or `featherless/`.
   - Reject any builder or reviewer whose `billing` is missing or unknown.
3. **Free means `:free`.** Nous dispatch accepts only `:free` slugs unless the owner overrides it (fix 0.9).
4. **Allowance-metered advisors need an attestation.** Copilot-style advisors stay disabled until `zero_payg_attested` is set. `doctor` warns when the attestation is more than 30 days old.
5. **`triad doctor --strict`.** It exits non-zero if any enabled advisor has unknown billing, if a metered key would reach a child process, or if an attestation is missing.

### 5.3 Triad-owned profiles

- Profiles live in `$TRIAD_STATE_DIR/profiles/<advisor>/`. The state dir defaults to `~/.triad/` (`paths.py:249`).
- Triad passes them on each call through flags the CLI supports, as it already does for Claude's empty MCP config. The capability probe must confirm each flag first.
- They follow the `triad sync` lifecycle: preview by default, `--check` exits 2 on drift, and `--apply` writes the changes with backups.
- If a setting can only be changed in a CLI's global config, `doctor` reports the recommendation. Triad doesn't edit the file.

This covers the plan's `kimi-fast`, `kimi-1m-builder`, and `kimi-reviewer` profiles and its empty skills directory, provided the probe confirms `--agent-file` and `--skills-dir`.

### 5.4 Routing: lane, model, effort

The revised plan's six lanes, mapped onto what exists today:

| Lane | Signals | Today |
| :--- | :--- | :--- |
| micro | Formatting, commit messages, docstrings | The `micro` task: local llama first, then Nous free |
| mechanical | Renames, boilerplate, simple tests | No equivalent. Falls into `general`. |
| standard | Features, bug fixes with a repro | The `coding` lane |
| hard reasoning | Race conditions, state machines, a second attempt after a failure | The `reasoning` lane |
| large context | Estimated input above a set share of the smallest candidate's context window | • `long_context` lane strengths<br>• Competition-mode condensing (`competition.py:53-76`)<br>• The local context-budget check (`paths.py:231`) |
| deep / risky | Auth, crypto, RLS, migrations, payments | High-stakes keywords force competition mode (`intent_engine.py:66-73`) |

How today's classifier handles the plan's own test prompts (run on 2026-12-06):

| Prompt | Today | Proposed lane |
| :--- | :--- | :--- |
| "rename variable foo to bar in utils.ts" | `general`, engine `auto` | mechanical |
| "fix race condition deadlock in sqlite claims lock" | `general`, high stakes, competition | hard reasoning, still treated as high stakes |
| "refactor across all 6 packages in monorepo" | `general`, engine `auto` | large context, once file sizes are known |
| "update Supabase RLS policy and Stripe webhook HMAC" | `general`, high stakes, competition | deep / risky |
| "generate docstring for parse_config" | `micro`, engine `llama` | micro |

How a route is selected:

1. **Lane.** Determined from:
   - `classify_intent`
   - the context estimate (characters ÷ 3.5, as in `paths.py:231-240`)
   - the task's strike count
2. **Candidates.** Advisors that meet all of these:
   - have the needed role and a non-zero strength for the lane
   - pass the guard
   - are ready
   - have a closed circuit
3. **Model and effort.** Taken from `lanes[lane]` only if the probe confirmed them. Otherwise Triad uses the CLI's default and logs `effort: "default"`.
4. **Escalation.** After strike 1, raise the effort one step or move to the next-ranked advisor.
5. **Preview first.** `--dry-run` prints the route and the reasons for it without spawning anything. Natural-language invocations preview by default, as `triad sync` does (`cli/sync.py:91`).

### 5.5 `triad dispatch`

- Dispatch always runs in an isolated worktree, using the existing `--worktree` path.
- The builder's output is treated as a patch. It must pass `gate`, and only `--apply-verified` merges it.
- Builders can write only inside the worktree. Reviewers are read-only, as Codex is today (`-s read-only`).
- The two-session cap applies to builders too.
- No auto-approve flags such as `--yolo`. The worktree is the sandbox.

### 5.6 Two-strike rule

Strikes count task failures, not advisor failures:

| Failure | Strike? | Handled by |
| :--- | :--- | :--- |
| Quota or rate limit | No | The circuit breaker. It trips immediately, with a 30-minute cooldown. |
| Timeout, empty reply, process error | No | The circuit breaker. It trips on the second failure. |
| Patch doesn't apply | Yes | The patch pipeline |
| Gate fails (type check or tests) | Yes | The gate's self-healing loop (`cli/gate.py:649-676`) |
| Reviewer rejects the patch | Yes | — |

- **Strike 1:** Retry once with higher effort or the next advisor. Include a failure summary of at most 120 lines.
- **Strike 2:** Stop and spend no more quota. Write a `failed` decision-log entry marked as needing a human.
- Store strikes in the state dir, keyed by repository and task fingerprint.
- Share the retry budget with `gate --max-retries` rather than adding a second counter.

### 5.7 Blind cross-vendor review

- The reviewer's `vendor` must differ from the builder's.
- The reviewer sees the sanitized diff and the brief, not the builder's transcript.
- Reuse competition mode's judge selection, which already excludes the competing pair (`competition.py:204-209`).
- Deep / risky work gets two reviewers from different vendors, as in today's competition mode.
- The bench keeps its own rule (`run_bench.py:51-59`). Changing that rule is a separate decision.

### 5.8 Compact brief

Extend `rewrite_prompt` (`prompt_rewriter.py:404`) with optional, size-capped repository context:

- The repository's `AGENTS.md`, truncated.
- The last *N* decision-log entries for the repository (`decision_log.py`, `tail`).
- The top matches from the repository index, if the repository is registered (`repo_index.py --query`).

All of it passes through egress sanitization (`egress.py:138`). Log the brief's size before and after, so the savings are measured, not assumed.

### 5.9 Ledger and `triad efficiency`

- Extend `record_advisor_call` (`advisor_manager.py:262`) with these optional fields:
  - `lane`, `role`, `model`, `effort`
  - `vendor`, `billing`, `strike`
  - `input_tokens`, `output_tokens`, `cached_tokens`, `token_source`
- `token_source` is one of:
  - `reported`: parsed from the CLI's own usage output.
  - `estimated`: characters ÷ 3.5.
  - `not_metered`.
- The plan named several token sources. Use each one only after the probe confirms its format:
  - Codex and Claude session JSONL
  - Copilot usage output
  - Kimi wire logs
  - OpenCode's database
  - Muse `--json`
- `TRIAD_TELEMETRY=0` still turns logging off.
- `triad efficiency` summarizes calls, success rate, strikes, cache hits, and tokens, grouped by advisor and lane. It shows money only for `reported` tokens with a known rate.

### 5.10 Onboarding new CLIs

Kimi, OpenCode, Copilot, and Muse join the way `oz` did (`advisors.json:209-217`): registered but disabled, with a `dispatch_status` that names what's missing. Enable one only when all of these are true:

1. Its binary resolves through `resolve_binary_path`, with a `TRIAD_<NAME>_PATH` override (`paths.py:62`).
2. A bounded, non-interactive invocation has been verified.
3. Its billing class is recorded. For `allowance_metered`, the owner has capped overage at $0.
4. The capability probe passes, and the slugs and flags are recorded in the overlay.
5. Its quota and limit messages are captured and added to limit detection.
6. Unit tests cover it with a fake binary, like the existing advisor tests.

**Copilot billing.** According to GitHub's documentation, read on 2026-12-06:

- **Monthly plans.** Since 2026-06-01, monthly Copilot Pro and Pro+ plans bill Copilot CLI usage in GitHub AI Credits. Credits are computed from input, output, and cached tokens. Each plan includes a monthly allowance, and you can pay for more usage.
- **Annual plans.** Annual Pro and Pro+ plans keep premium-request billing until they expire. GitHub's guidance for these plans is to set premium-request budgets to $0 and enable "Stop usage when budget limit is reached".

So Copilot is `allowance_metered`, never free. Before enabling it, confirm that the account's additional-usage budget is $0. Check the billing pages again at that point too, because they change.

### 5.11 Statusline

The statusline is optional and comes only after the ledger exists. It reads the ledger and never affects routing.

## 6. Rollout

| Phase | Scope | Done when |
| :--- | :--- | :--- |
| **0. Repo health** | Everything in §4. | • CI is re-enabled and green.<br>• The wheel smoke test passes. |
| **1. Guard and profiles** | • Schema v3 fields `vendor`, `billing`, and `deny_env`.<br>• Global key stripping.<br>• The Nous `:free` check.<br>• `doctor --strict`.<br>• Profiles with the sync lifecycle. | Tests show that:<br>• No listed key reaches a child process. This extends the Grok test at `triad/tests/test_advisor_manager.py:606-645`.<br>• A paid Nous pin is refused.<br>• `doctor` never suggests an API key.<br>• `profiles --check` exits 2 on drift. |
| **2. Routing preview** | • The six lanes.<br>• The capability probe and its cache.<br>• `triad dispatch --dry-run`.<br>• New CLIs registered as disabled. | • The §5.4 prompts land in the expected lanes.<br>• When the probe fails, Triad falls back to the CLI default and logs it.<br>• Disabled CLIs are never selected. |
| **3. Builder dispatch** | • Worktree dispatch.<br>• The gate.<br>• Blind review.<br>• Strikes. | • An unverified patch never reaches the main tree.<br>• A reviewer never shares the builder's vendor.<br>• Strike 2 stops the task and writes a decision-log entry. |
| **4. Measurement** | • Ledger fields.<br>• `triad efficiency`.<br>• Optional statusline. | • `efficiency` totals match the ledger.<br>• Every token count is labeled with its source. |

Each phase lands as its own PR. Before merging, these must all pass:

- `ruff`
- `bandit`
- `compileall`
- the test suite
- the tag gate

## 7. Open questions for the owner

1. Should new CLIs start as reviewers only, or as builders too?
2. Which billing class should each current advisor get? The proposal:
   - Claude, Codex, Antigravity, and Grok: `subscription`.
   - Nous: `free_tier`.
   - llama: `local`.
3. Should a missing `billing` field block dispatch immediately, or only warn for one release?
4. Is Copilot worth including now that its CLI usage is token-metered?
5. Should `triad/gc.py` and `triad/metrics.py` be kept or deleted?
6. In the standalone layout, should all of `triad/` be protected from self-healing, or only named files?
7. Is a statusline wanted at all?

## 8. Unverified claims register

These claims come from the plan and weren't reproduced here. Don't treat them as facts until a probe or the ledger confirms them.

| Claim | Status | How to check |
| :--- | :--- | :--- |
| Model slugs:<br>`gpt-6.2-sol`, `gpt-6.2-astra`, `gpt-6-luna`,<br>`kimi-code/kimi-for-coding(-highspeed)`, `kimi-code/k3-256k`, `kimi-code/k3.1-pro`,<br>`muse-spark-1.3`, `muse-wonder-1.0`,<br>`gemini-4-{hydrogen,carbon,neon}-*`,<br>`opencode/*-free`, `grok-4.7-build-fast` | The plan's author reports probing them on 2026-12-06. | Capability probe |
| Flags:<br>`--effort`, `-c model_reasoning_effort=…`, `--agent-file`, `--skills-dir`,<br>`--disable-reminders`, `--contributor-mode`, `--usage-output-file` | The plan's author reports probing them on 2026-12-06. | Capability probe |
| Nous models `upstage/solar-mini-4-5:free` and `stealth/tinsel-alpha` | • Neither is in the repo's cascade.<br>• The cascade uses `upstage/solar-mini4:free`, `meituan/longcat-2.5:free`, `tencent/hy4-flash:free`, and `stepfun/step-3.7-flash:free` (`nous_bridge.py:43-46`).<br>• `stealth/tinsel-alpha` has no `:free` suffix, so the guard in §5.2 would refuse it. | Query the Nous model list |
| "38.8% reminder-agent token tax" (Muse) | Unmeasured | Compare reported tokens with and without `--disable-reminders` |
| "98.9% cache" (Antigravity) and "97.97% cache hit" (OpenCode) | Unmeasured | The share of `cached_tokens` in the ledger |
| "$0.00 forever" | Can't be guaranteed. Plans change, as Copilot's did on 2026-06-01. | `doctor --strict`, plus re-attesting periodically |
| MCP stripping cuts a query from ~304k to ~500 tokens | A design estimate repeated in `docs/ARCHITECTURE.md` and `docs/BLUEPRINT.md`. The repo has no measurement. | Measure with a CLI that reports tokens |
| Bench: 87.5% defect catch, 12.5% false positives | Earlier versions of the README stated this. The repo has no results file. | Re-run `triad bench --suite cases` and commit the results |

## 9. Sources

- **Code:** this repository at `97627d8`, with the line references above.
- **Test and lint results:** local runs on 2026-12-06, using the CI commands from `.github/workflows/ci.yml`.
- **CI state:** the GitHub Actions API, on 2026-12-06.
- **Copilot billing:** all read on 2026-12-06.
  - GitHub Docs: [Usage-based billing for individuals](https://docs.github.com/en/copilot/concepts/billing-and-usage/individuals/billing)
  - GitHub Docs: [Overview of request-based billing (legacy)](https://docs.github.com/en/copilot/reference/copilot-billing/request-based-billing-legacy/github-copilot-premium-requests)
  - GitHub Blog: [GitHub Copilot is moving to usage-based billing](https://blog.github.com/news-insights/company-news/github-copilot-is-moving-to-usage-based-billing/) (2026-04-27)
- **Related specs:** `docs/TRIAD_UPGRADE_SPEC.md` and `docs/TRIAD_V34_UNIFICATION_SPEC.md`.

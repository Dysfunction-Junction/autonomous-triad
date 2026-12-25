# Autonomous Multi-Agent Triad
**Tags:** engine, advisor, cli, routing, ops-runbook
**Links:** triad/triad_engine.py, triad/advisors.json, docs/ARCHITECTURE.md, docs/ZERO_PAYG_ROUTER_PROPOSAL.md, bin/triad
**Queries:** "what does the triad do", "which commands does the CLI expose", "how is zero incremental cost enforced"

Triad is a Python command-line orchestrator for coding work. It sends design questions, debugging, diff reviews, and pre-commit checks to the AI coding CLIs and local models already on your machine:

- Claude Code
- OpenAI Codex
- Google Antigravity
- the Grok CLI
- Nous Portal free-tier models
- a local llama.cpp server

The goal is zero incremental cost. Triad uses subscriptions, free tiers, and local compute instead of metered API calls.

> **Status (Zero-PAYG Router Phases 0–4 + PWA Control Plane complete)**
> - **Version:** `3.3.0` (unified across `pyproject.toml`, `triad.__version__`, and `/health`).
> - **CI & Gates:** GitHub Actions CI enabled (`ruff`, `bandit`, `compileall`, wheel build + `triad --help` smoke test, `pytest`, tag-header gate, SonarCloud, and Gitar).
> - **Zero-PAYG Router & PWA Control Plane:** Global API-key and base-URL stripping (`triad/guard.py`), Triad-owned profiles (`triad profiles`), canonical lane routing (`triad dispatch`), contained worktree execution with blind cross-vendor review & two-strike stopping (`triad/dispatcher.py`), compact repo briefs (`triad rewrite --repo-context`), telemetry efficiency (`triad efficiency`, `triad ledger export`), and installable PWA Control Plane (`/app`).
> - **Spec:** [docs/ZERO_PAYG_ROUTER_PROPOSAL.md](docs/ZERO_PAYG_ROUTER_PROPOSAL.md).

## How it works

```mermaid
flowchart TD
    CLI["triad CLI"] --> IE["Intent engine<br/>(regex and keyword scores, no model call)"]
    HTTP["HTTP daemon :8789"] --> IE
    IE --> CONSULT["consult / debug"]
    IE --> REVIEW["review / gate"]
    IE --> LOCAL["doctor / sync / mesh / browse"]
    IE --> EXT["device (Hermes relay :8766)<br/>memory (Mem0, PiecesOS :39300)"]
    CONSULT --> AM["advisor_manager<br/>lanes · readiness · circuit breaker · cache · redaction"]
    REVIEW --> AM
    REVIEW --> WT["Isolated worktree<br/>tsc + tests + self-healing"]
    AM --> CL["claude"]
    AM --> CX["codex"]
    AM --> AG["antigravity"]
    AM --> GK["grok"]
    AM --> NS["nous (free tier)"]
    AM --> LL["llama (local)"]
```

- **Routing is deterministic.** `triad/intent_engine.py` classifies each prompt with regexes and keyword scores, without calling a model. High-stakes keywords switch the request to competition mode.
- **Every advisor call takes the same path through `triad/advisor_manager.py`.** It:
  - ranks advisors for the task,
  - skips any that aren't ready or are cooling down,
  - redacts secrets from the prompt,
  - checks the response cache, and
  - logs telemetry.
- **Advisors only advise.**
  - Claude runs with no tools and an empty MCP config.
  - Codex runs in a read-only sandbox.
  - Grok runs in plan mode, with its file, shell, web, and MCP tools on a deny-list.

  Files change only through Triad's own code paths:
  - gate self-healing inside an isolated worktree, plus `--apply-verified`
  - patches approved through the daemon
  - the terminal agent's tools, which ask before changing files unless you pass `-y`
- **Failures stop the work.**
  - The gate fails when its retry budget runs out.
  - Adversarial review fails unless the verdict is `RESILIENT`.
  - The daemon won't start without a token.

## Advisors

Advisors are declared in [`triad/advisors.json`](triad/advisors.json) (schema v2).

| Priority | Name | How it's called | Intended plan | Notes |
| :--- | :--- | :--- | :--- | :--- |
| 1 | `claude` | `claude -p`. The prompt goes on stdin. | Claude subscription | • `--tools=` gives it no tools.<br>• `--strict-mcp-config` loads an empty MCP config.<br>• Slash commands are disabled. |
| 2 | `codex` | `codex exec --ephemeral`. The prompt goes on stdin; the answer is read from the `-o` file. | ChatGPT subscription (`codex login`) | • `--ignore-user-config`.<br>• `-s read-only`.<br>• Optional features are disabled. |
| 3 | `antigravity` | `agy -p "<prompt>"` | Google Antigravity | • 90 s print timeout.<br>• Ranked first on the `long_context` lane. |
| 4 | `nous` | `python triad/nous_bridge.py`. The prompt goes on stdin. | Nous Portal free tier | • Tries four `:free` models in turn.<br>• Auth comes from `NOUS_API_KEY` or the Hermes `auth.json`. |
| 5 | `llama` (aliases `ollama`, `local`) | OpenAI-compatible HTTP to llama-server on port 8080 | Local | • Model: `qwen3:1.7b`.<br>• `TRIAD_LOCAL_BACKEND=ollama` switches to `ollama run qwen3:1.7b --think=false`. |
| 6 | `oz` | — | — | Disabled until a bounded non-interactive transport and a $0 route are verified. |
| 7 | `grok` | `grok --prompt-file` | Grok subscription CLI | • Plan mode, one turn, no subagents, no web search.<br>• `--disallowed-tools` blocks its file, shell, web, and MCP tools.<br>• 180 s timeout.<br>• `XAI_API_KEY` is removed from its environment unless `TRIAD_GROK_ALLOW_API_KEY=1`.<br>• `TRIAD_GROK=0` turns it off. |
| 99 | `mock` | — | — | Test role. Never chosen unless `TRIAD_ALLOW_MOCK=1`. |

- **Finding the binaries.** Triad checks an environment override first, then `PATH`, then the usual install locations. The overrides are:
  - `TRIAD_CLAUDE_PATH`
  - `TRIAD_CODEX_PATH`
  - `TRIAD_AGY_PATH`
  - `TRIAD_HERMES_PATH`
  - `TRIAD_LLAMA_SERVER_PATH`
  - `TRIAD_OLLAMA_PATH`
- **Display names are labels only.** Native routes use the CLI default unless configured otherwise. Alternate routes require an explicit model and model flag.
- **Local changes.** To change advisors without editing the tracked file, add an `advisors.local.json` to `$TRIAD_STATE_DIR` (default `~/.triad`), `~/.agents/triad/`, or `~/.agents/`. Triad merges every one it finds. `TRIAD_NO_OVERLAY=1` ignores them.
- **Alternate Claude hosts.** `auto` tries eligible hosts for the selected model family before switching families. A host name or `host:family` route ID selects one route; Python callers can use `requested_family` with `auto` to pin the family before fallback. The tracked `antigravity:claude` route is disabled. To opt in, use a local overlay entry under `advisors[name=antigravity].routes` with `route_id: "antigravity:claude"`, the verified `model` and `model_flag`, and a redacted `quota_pool` ID. Use the same ID for routes sharing a quota. Verify headless model selection, no tools or MCP, subscription-only billing, and permission for automation before setting `enabled`, `zero_payg_verified`, and `tos_automation_verified` to `true`. Alternate routes always strip global, host, and route denylisted environment variables, even if a native host override is set.

- **Local breaker policy.** `advisors.local.json` can override `limit_patterns` and `cooldown_classes` without replacing the tables. Limit rules merge by `class`; a supplied `contains` list replaces that rule's list. `scope: "route"` affects only the route; `scope: "pool"` also records the failure against its configured quota pool. `env_override` names the variable that takes precedence over `seconds` (use `null` to disable the environment override for that class). Live doctor probes don't change breakers; a successful tracked `force_probe` can clear its route and pool unless a newer call has already updated the breaker.
- **Competition judges.** Synthesis tries ranked independent judges within the remaining time budget. The owner may set `TRIAD_COMPETITION_DEGRADED_PEER_JUDGE=1` (or pass `allow_degraded_peer_judge=True`) to allow a successful peer to synthesize when only the two peer vendors are eligible and no third independent vendor is configured and allowed. The result is degraded, does not satisfy quorum, and cannot approve a gate. The builder's model vendor remains excluded. An offline or cooling-down third vendor does not enable the fallback.

## Cost controls

**What Triad does today**

- The tracked advisors are subscription CLIs, Nous free-tier models, and a local model.
- Claude loads no tools or MCP servers. Codex ignores your user config and runs with its optional features turned off. Both keep each call small.
- `XAI_API_KEY` is removed from Grok's environment unless you set `TRIAD_GROK_ALLOW_API_KEY=1`.
- `oz` stays disabled until a $0 route is verified.
- Review triage saves model calls:
  - Docs-only diffs are approved without a model call.
  - Small low-risk diffs go to the Nous free tier.
- The response cache (7 days) skips repeat calls for the same input at the same commit.
- At most two advisor sessions run at once.

**Known gaps.** These are tracked in [Phase 0 of the proposal](docs/ZERO_PAYG_ROUTER_PROPOSAL.md#4-phase-0-fix-the-base-first).

- **API keys pass through.** Advisors inherit your whole environment (`triad/advisor_manager.py:760`). Only `XAI_API_KEY` is removed, and only for Grok. If `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, or `CODEX_API_KEY` is set, the Claude or Codex CLI may bill that key instead of your subscription.
- **Setup tools point to metered keys.**
  - `triad doctor` suggests `OPENAI_API_KEY` as a fix for Codex, and it always prints "Billing: $0 extra" for Codex.
  - `scripts/install.ps1` tells you to "configure API keys" when no advisor is signed in.
- **Pinned Nous models aren't checked for `:free`.** This covers `NOUS_MODEL`, `TRIAD_NOUS_MODEL`, and `triad agent --model`.

## Routing

### Intents

`triad "<request>"` is the same as `triad auto "<request>"`. It classifies the request and runs the matching command. `triad auto --classify-only "<request>"` prints the classification and runs nothing.

| Intent | Example request | What runs |
| :--- | :--- | :--- |
| ARCHITECT | "Compare a queue-based vs cron-based job runner" | `consult` on the `architecture` lane. |
| REASONING | "Prove this state machine has no deadlock" | `consult` on the `reasoning` lane. This example runs in competition mode because "deadlock" is a high-stakes keyword. |
| GENERAL | "Design JWT auth and RLS migration" | `consult` in competition mode (high stakes). |
| MICRO | "generate docstring for parse_config" | `consult` on the local llama when port 8080 is open. Otherwise `consult` with the `auto` engine. |
| SCRAPE | "Scrape the pricing table from this page" | `consult` on the `scraping` lane. |
| BROWSE | "list files in triad/cli" | Lists matching workspace paths. Pure locator phrases such as "where is" or "list files in" stop there. Other browse requests continue to `consult`, with the paths as context. |
| DEBUG | "TypeError: Cannot read properties of undefined" | `debug` |
| REVIEW | "Review my code for regressions" | `review` |
| GATE | "Run gate before I commit" | `gate` |
| DOCTOR | "Run a system health audit" | `doctor` |
| SYNC | "sync triad engine and launchers to runtime" | `sync` |
| MESH | "show agent mesh status" | `mesh` |
| DEVICE | "Send SMS to test number via Android bridge" | Checks the Hermes relay on port 8766, sanitizes the prompt, then runs `hermes -z "<prompt>"`. |
| MEMORY | "What did I do on Monday" | A Mem0 search, when the query is allowed, plus a PiecesOS health check on port 39300. |

**High-stakes keywords** switch `auto` requests to competition mode (`triad/intent_engine.py:66-73`):

- auth, OAuth, JWT, crypto
- password, secret, private key, tokens
- migrations, RLS
- concurrency, deadlock, race condition
- Stripe, billing, payment, PCI
- data loss, irreversible

### Lanes

`--task` picks a lane. With `auto`, the intent's lane is used. Advisors are sorted by their per-lane strength in `advisors.json`, then by priority. A strength of 0 excludes an advisor.

| Lane | Order |
| :--- | :--- |
| `architecture`, `coding` | claude → codex → grok → antigravity → nous → llama |
| `reasoning` | codex → claude → grok → antigravity → nous → llama |
| `judge` | claude → grok → codex → antigravity → nous |
| `red_team` | codex → grok → claude → antigravity → nous |
| `long_context` | antigravity → grok → claude → codex → nous |
| `micro`, `scraping`, `browsing` | llama → nous → antigravity → claude → codex |
| `general` | claude → codex → antigravity → nous → llama → grok (no strengths, so priority order) |

- `judge` is used to pick a judge from outside the competing pair.
- `red_team` and `long_context` have strength scores, but no code requests them yet.
- None of these three is a `--task` choice.

### Review triage

`review` and `gate` triage a diff when the engine is `auto` and competition isn't forced (`triad/cli/review.py:103-129`):

1. High-stakes diffs go to competition mode.
2. Docs-only or formatting-only diffs are approved without a model call: `VERDICT: APPROVED (trivial: docs/format)`.
3. Otherwise the local llama labels the first 3,600 characters of the diff `TRIVIAL`, `NORMAL`, or `HIGH`, with a 15-second limit.
   - `HIGH` goes to competition mode.
   - A `TRIVIAL` diff of 3,600 characters or fewer goes to Nous when Nous is ready.

`TRIAD_TRIAGE=0` turns triage off.

## Reliability

- **Circuit breaker** (`triad/circuit.py`).
  - Rate limits trip the route immediately for 5 minutes. Session and weekly limits trip the route and all routes sharing its quota pool for 30 minutes and 6 hours respectively, unless the host reports a future reset (capped at 7 days).
  - Errors, timeouts, and empty replies trip it on the second failure, with cooldowns of 45, 90, and 45 seconds.
  - Repeated transient failures back off by up to ×8. Shorter cooldowns cannot shorten an open breaker.
  - State is kept in `$TRIAD_STATE_DIR/circuit_state.json`; legacy entries are migrated on read and persisted on the next mutation.
  - `triad doctor --reset-circuits` clears it, and `TRIAD_CIRCUIT=0` disables it.
- **Limit detection.** On a nonzero exit or explicit host error envelope, Triad scans up to 20 lines per output stream using host-specific rules. Successful review prose does not trip a quota breaker.
- **Readiness.** An advisor is skipped if its readiness port is closed or its binary can't be found. The probes run in parallel with a 1.5-second deadline.
- **Session cap.** At most two advisor sessions run at once.
- **Response cache.**
  - Entries last 7 days, with a 50 MiB cap.
  - The key covers the advisor, mode, task, redacted input, repo `HEAD`, and model.
  - The cache works only inside a git repo.
  - `TRIAD_CACHE=0` disables it, and `triad doctor --clear-cache` empties it.
- **Telemetry.** Each call adds one JSON line to `$TRIAD_STATE_DIR/logs/advisor_calls.jsonl`, with the time, advisor, mode, status, elapsed seconds, and prompt length in characters. `TRIAD_TELEMETRY=0` disables it.
- **Egress redaction** (`triad/egress.py`). Before a prompt goes to any advisor, Triad:
  - Drops diff sections for `eval/`, `*.jsonl`, `*.db`, `*.sqlite*`, `.env*`, `secrets/`, and any paths listed in the repo's `.triadignore`.
  - Masks:
    - private keys and bearer tokens
    - secret assignments
    - `sk-`, `ghp_`, and `github_pat_` tokens
    - AWS access keys and JWTs
    - email addresses and phone numbers
    - values of env vars whose names end in `TOKEN`, `SECRET`, `PASSWORD`, or `API_KEY`

## Review modes

| Mode | How to get it | What happens |
| :--- | :--- | :--- |
| Single advisor | Default | The top-ranked ready advisor answers. If it fails, the next one in the ranking takes over. |
| Competition | `--competition`, or automatic for high-stakes requests | • The two top-ranked ready advisors for the lane answer in parallel. `auto` and `general` use the `coding` lane, so the pair is usually claude and codex.<br>• A judge from outside the pair writes the synthesis.<br>• If both approve with no blocker or major findings, Triad writes the synthesis itself and skips the judge. `TRIAD_SKIP_UNANIMOUS_SYNTH=0` turns this off.<br>• Context over 30,000 characters is condensed by Antigravity first (`TRIAD_BRIEF_THRESHOLD`). |
| Adversarial arena | `--adversarial` | • The blue team proposes, the red team attacks, and a referee rules `VERDICT: RESILIENT` or `VERDICT: VULNERABLE`.<br>• The command exits 1 unless the verdict is `RESILIENT`. It also exits 1 when too few advisors are ready. |

## Commands

```text
triad "<request>"                     # same as: triad auto "<request>"
triad auto [--classify-only] [--task LANE] [--engine NAME] [--competition | --adversarial]
           [--worktree [--ref REF] [--apply-verified]] "<request>"
triad consult "<question>" [--context TEXT | --context-file PATH] [--task LANE] [--engine NAME]
              [--competition | --adversarial]
triad debug "<error>" [--context TEXT | --context-file PATH] [--engine NAME] [--competition | --adversarial]
triad review ["<context>"] [--cached | --head | --diff-file PATH] [--engine NAME] [--competition | --adversarial]
triad gate [--worktree] [--ref REF] [--apply-verified] [--max-retries N] [--timeout S] [--test-timeout S]
           [--target PATTERN | --targeted] [--parallel] [--engine NAME] [--competition]
triad doctor [--quick] [--strict] [--json] [--reset-circuits] [--clear-cache]
triad profiles [--advisor NAME] [--dry-run | --check | --apply] [--json]
triad dispatch [--dry-run | --execute [--apply-verified] [--containment auto|docker|sandbox]]
               [--lane LANE] [--role advisor|builder|reviewer] [--strike 0|1|2] [--json] "<prompt>"
triad efficiency [--days N] [--repo NAME] [--json]
triad ledger export [--limit N] [--days N] [--repo NAME] [-o FILE] [--append] [--json]
triad sync [engine|launchers|skills|hooks|profiles|all] [--check | --apply] [--json]
triad worktree list | create [--ref REF] [--prefix P] | remove PATH [--force] | prune
triad hook install [--force] | uninstall [--force] | status
triad listen [--host 127.0.0.1] [--port 8789]                     # alias: serve (PWA UI at /app)
triad mesh [status|doctor|tools|serve] [--origin NAME] [--json]   # alias: swarm
triad rewrite "<rough prompt>" [--context TEXT] [--repo-context] [--agents-chars N]
              [--decision-limit N] [--index-limit N] [--style brief|markdown|compact]
              [--json | --plain] [-o FILE] [--llm]                 # aliases: prompt, brief
triad bench [--suite cases|swebench] [--limit N] [--case ID] [--engine NAME]
            [--judge-engine claude|auto|codex|asymmetric] [--docker off|auto|on] [--workers 1|2]
triad agent [-p PROMPT] [-c] [-y] [--heavy | --free | --local] [--model ID] [--concise]
```

**Flag values**

- `--task` takes one of: `auto`, `architecture`, `reasoning`, `scraping`, `browsing`, `coding`, `micro`, `general`.
- `--engine` takes an advisor name or alias.

**Diff sources for `review`**

| Flag | Reviews |
| :--- | :--- |
| None (default) | Unstaged changes |
| `--cached` (or `--staged`) | Staged changes |
| `--head` | `HEAD~1..HEAD` |
| `--diff-file PATH` | A diff file. Use `-` to read the diff from stdin. |

**Command notes**

- **`doctor`** runs a health and billing audit across the advisors and local services. It exits 1 when no advisor is usable.
- **`sync`**:
  - It previews changes by default. `--check` exits 2 on drift, and `--apply` writes the changes and keeps five backups.
  - It manages:
    - the engine link at `~/.agents/triad`: a junction on Windows, a symlink elsewhere
    - the launchers in `~/.local/bin`
    - the `claude-advisor` skill in `~/.agents/skills/`
    - git hooks in the repos listed in `TRIAD_SYNC_REPOS`. When that's unset, it uses whichever of `~/projects/{autonomous-triad,sovereign-exocortex,agent-mesh-mcp,bear-house-classic}` exist.
- **`rewrite`** turns a rough prompt into a detailed agent brief locally, without calling a model. `--llm` adds a polish pass through the advisor council on the `micro` lane. `triad/prw.py` is a standalone wrapper around it.
- **`mesh`** runs the Agent Mesh MCP server. The default path is `~/projects/agent-mesh-mcp/dist/server.js`; override it with `TRIAD_AGENT_MESH_SERVER`.

**Launchers**

| How you run it | What it is |
| :--- | :--- |
| `bin/triad` | POSIX `sh` launcher |
| `bin/triad.cmd`, `bin/triad.ps1` | Windows launchers |
| `bin/tr.cmd`, `bin/tr.ps1` | Start `triad agent` |
| `triad`, `triad-agent` | Console scripts, installed by `pip install -e .` |
| `python -m triad` | Works from a checkout |

## Gate, hook, and worktrees

`triad gate` runs three steps:

1. **Type check.** Runs `npx tsc --noEmit` when TypeScript or JavaScript files changed and a `tsconfig.json` exists.
2. **Tests.**
   - If `package.json` has a test script that isn't a Python runner, the gate runs `npm test -- --run`.
   - Otherwise it runs the Python tests with `python -m unittest discover`.
   - `--parallel` switches to `pytest` with xdist when xdist is installed.
   - `--targeted` (or `TRIAD_TARGETED_TESTS=1`) runs only tests related to the changed files.
   - Docs-only changes skip tests.
3. **Review.** The diff goes to the advisors, with the triage described above.

**Self-healing.** When step 1 or step 2 fails, the gate asks the advisor council for a fix as a unified diff.

- **Without `--worktree`,** Triad never edits your files. It saves the patch to `<git dir>/triad-review/triad_proposed_fix.patch`, and the gate fails.
- **With `--worktree`:**
  - The patch is applied in the isolated worktree, and validation starts again.
  - This repeats up to `--max-retries` times (default 1). After that, the gate fails.
  - `--apply-verified` copies a fix that passed back into your working tree. It can't be combined with `--target` or `--targeted`.

**Worktrees.** `--worktree`:

- Copies the working tree into an ephemeral git worktree, including unstaged and untracked files. Untracked dependency folders such as `node_modules` are excluded from the copy and re-linked.
- Initializes submodules.
- Runs the work there.

**Pre-commit hook.** `triad hook install` writes `.git/hooks/pre-commit`, which runs `triad gate --worktree --apply-verified`.

- If `triad` isn't on `PATH`, the hook tries `triad.cmd`, then `python3 -m triad`, then `python -m triad`.
- An existing hook is renamed to `pre-commit.legacy` and runs first. If the legacy hook is missing or a broken link, the hook fails.
- The legacy hook can pass environment variables to the gate by writing exports to `$TRIAD_ENV_FILE`.
- `--force` overwrites the existing hook without keeping a backup.

## HTTP daemon

`triad listen` (alias `serve`) starts a daemon on `127.0.0.1:8789`.

- It won't start without `TRIAD_SERVER_TOKEN` unless `TRIAD_INSECURE_DEV=1`.
- It binds to IPv4 loopback only. For remote access, put a TLS reverse proxy in front of it.
- It accepts only `Host` headers for `localhost`, `127.0.0.1`, or `::1`.
- Send the token as `Authorization: Bearer <token>` or in an `x-webhook-token` header. It's compared in constant time.
- Request bodies are capped at 4 MiB (`TRIAD_MAX_BODY_BYTES`).
- `/action/approve` applies patches only inside the server's own repo, unless `TRIAD_ALLOWED_REPOS` lists others.

| Endpoint | Auth | Purpose |
| :--- | :--- | :--- |
| `GET /`, `GET /health` | None | Status and version |
| `GET /telemetry?limit=N` | Token required | Recent advisor calls |
| `GET /doctor?probe=1` | Token required | Health report |
| `POST /auto` | Token, if one is configured | Classify a request and run it |
| `POST /review` | Token, if one is configured | Review a diff, with one advisor or in competition mode |
| `POST /action/approve`, `POST /action/reject` | Token required | Apply or discard a stored patch after checking its SHA-256 |
| `POST /mishmash/delegate` | Loopback client, plus the token if one is configured | v1 delegation envelope: `ping`, `classify`, `approval_contract`, `approve`, `reject` |

Over HTTP, `/auto` doesn't run every intent:

- REVIEW, ARCHITECT, GENERAL, MICRO, and DEBUG run.
- DOCTOR, DEVICE, and MEMORY return status only.
- Every other intent is acknowledged but not run. This is Phase 0 item 0.14.
- `"worktree": true` returns 501. Use `triad auto --worktree` locally instead.

**Notifications.** `triad/notifier.py` posts events to Bear House:

- URL: `BEAR_HOUSE_URL` (default `http://localhost:5173`) at `/api/triad-notify`.
- Token: `BEAR_HOUSE_TOKEN`, optional.
- If that post fails and `IFTTT_WEBHOOKS_KEY` is set, it falls back to an IFTTT `triad_alert` webhook.

## Self-healing engine (opt-in, not wired in)

`triad/morpho.py` and `triad/morphogenetic.py` implement a self-repair loop.

- It's off unless `TRIAD_MORPHOGENETIC=1`. No `triad` command, gate step, or daemon route calls it yet; only tests do.
- Its only input is a check that already fails on `main`: a red test or a `tsc --noEmit` error. No model writes the test.
- Each candidate fix may change one file and at most 200 lines (`TRIAD_MORPHOGENETIC_MAX_CHANGED_LINES`).
- A fix that survives becomes a `morpho/<event_id>` branch, with a gate report to use as the PR body.
- `triad/docker_runner.py` provides a sandbox for verification runs:
  - no network
  - dropped capabilities
  - a read-only root filesystem
  - resource limits
  - `--pull never`

  It refuses to run as root.
- The protected paths in `triad/protected_paths.txt` follow the vendored layout and don't cover this repo's own files. This is Phase 0 item 0.10.

## Terminal agent

`triad agent` (also `triad-agent` or `tr`) is a coding agent with local tools. It runs interactively or one prompt at a time.

- **Default model.** It answers with the local llama server (port 8080, `qwen3:1.7b`). It switches to the Nous free tier when the prompt won't fit the local context window or the local server is cooling down. The Nous model is `TRIAD_NOUS_MODEL`, default `upstage/solar-mini4:free`.
- **Forcing a tier:**

  | Flag (alias) | Effect |
  | :--- | :--- |
  | `--heavy` (`--pro`) | Sends the turn to Claude, then to Codex, through the advisor path |
  | `--free` (`--nous`) | Forces Nous |
  | `--local` (`--fast`) | Forces llama, with no fallback |

- **Escalation.** The model can call the `consult_architect` tool to hand a hard question to Claude or Codex.
- **Other flags:**

  | Flag | Effect |
  | :--- | :--- |
  | `-p` | Runs one prompt |
  | `-c` | Resumes the last session |
  | `-y` | Auto-approves tool actions |
  | `--concise` | Gives answer-first replies |

- **State.** Sessions are kept in `$TRIAD_STATE_DIR/sessions/`, and the token ledger in `$TRIAD_STATE_DIR/usage_ledger.json`.

## Repo knowledge, decision log, and claims

| Command | What it does | Storage |
| :--- | :--- | :--- |
| `python -m triad.repo_index {register,sync,search,status,watch,backfill}` | Indexes registered repos for search, using a local embedding server (`http://127.0.0.1:8081`, `nomic-embed-text`). See [docs/REPO_KNOWLEDGE.md](docs/REPO_KNOWLEDGE.md). | `~/.local/share/repo-knowledge` |
| `python -m triad.decision_log {add,resolve,query,tail}` | Keeps an append-only log of decisions. | `~/projects/ACTIVITY_LOG.jsonl` (`TRIAD_LOG_PATH`) |
| `python -m triad.claims {claim,release,status,contest}` | Records who is working on which paths right now, so agents don't collide. `contest` asks the advisor council to decide and logs its verdict to the decision log. | `~/projects/CLAIMS.json` (`TRIAD_CLAIMS_PATH`) |

## Runtime state

```text
$TRIAD_STATE_DIR (default ~/.triad)
├── advisors.local.json         optional advisor overlay
├── circuit_state.json          circuit breaker
├── cache/                      response cache
├── logs/
│   ├── advisor_calls.jsonl     telemetry
│   └── council_sessions.jsonl  competition sessions
├── patches/                    patches waiting for /action/approve
├── sessions/                   terminal agent sessions
└── usage_ledger.json           terminal agent token ledger
```

Triad still reads files from older state layouts.

## Configuration

| Variable | Default | Effect |
| :--- | :--- | :--- |
| `TRIAD_STATE_DIR` | `~/.triad` | Runtime state directory. |
| `TRIAD_SERVER_TOKEN` | — | Daemon token. Required unless `TRIAD_INSECURE_DEV=1`. |
| `TRIAD_ALLOWED_REPOS` | The server's own repo | Repos the daemon may patch. |
| `TRIAD_MAX_BODY_BYTES` | 4 MiB | Daemon request size limit. |
| `TRIAD_NO_OVERLAY` | — | `1` ignores `advisors.local.json`. |
| `TRIAD_ALLOW_MOCK` | — | `1` allows the mock advisor. |
| `TRIAD_GROK` | On | `0` disables Grok. |
| `TRIAD_GROK_ALLOW_API_KEY` | — | `1` lets Grok see `XAI_API_KEY`. |
| `TRIAD_LOCAL_BACKEND` | llama.cpp | `ollama` switches the local advisor to Ollama. |
| `LLAMA_CPP_URL` | `http://127.0.0.1:8080` | llama-server URL. Must be plain `http` on loopback. |
| `NOUS_API_KEY`, `NOUS_MODEL` | Hermes `auth.json`; free cascade | Nous auth and pinned model. |
| `TRIAD_NOUS_MODEL` | `upstage/solar-mini4:free` | The terminal agent's Nous model. |
| `TRIAD_CIRCUIT` | On | `0` disables the circuit breaker. |
| `TRIAD_CIRCUIT_LIMIT_SECONDS`, `TRIAD_CIRCUIT_ERROR_SECONDS`, `TRIAD_CIRCUIT_TIMEOUT_SECONDS` | 1800, 45, 90 | Cooldowns. The error value also applies to empty replies. |
| `TRIAD_CACHE`, `TRIAD_CACHE_TTL`, `TRIAD_CACHE_MAX_BYTES` | On, 7 days, 50 MiB | Response cache. |
| `TRIAD_TELEMETRY` | On | `0` disables telemetry. |
| `TRIAD_TRIAGE` | On | `0` disables review triage. |
| `TRIAD_BRIEF_THRESHOLD` | 30000 | Characters of context before competition condenses it. |
| `TRIAD_SKIP_UNANIMOUS_SYNTH` | On | `0` always calls the judge. |
| `TRIAD_GATE_ENGINE` | — | Advisor for the gate's review when `--engine` is `auto`. |
| `TRIAD_TARGETED_TESTS` | — | `1` is the same as `--targeted`. |
| `TRIAD_TEST_TIMEOUT` | — | Overrides `--test-timeout`. |
| `TRIAD_DIFF_CONTEXT` | 1 | Context lines in review diffs. |
| `TRIAD_MORPHOGENETIC` | Off | `1` enables the self-healing engine. |
| `TRIAD_LOG_PATH`, `TRIAD_CLAIMS_PATH` | `~/projects/…` | Decision log and claims files. |
| `TRIAD_SYNC_REPOS` | Known `~/projects` repos | Repos that `triad sync` installs hooks into. |
| `BEAR_HOUSE_URL`, `BEAR_HOUSE_TOKEN`, `IFTTT_WEBHOOKS_KEY` | `http://localhost:5173` | Phone notifications. |

Binary path overrides are listed under [Advisors](#advisors).

**Ports.** Each port can be overridden with the variable shown.

| Service | Port | Override |
| :--- | :--- | :--- |
| Triad daemon | 8789 | `TRIAD_PORT` |
| Hermes Android relay | 8766 | `TRIAD_PORT_HERMES_RELAY` |
| Pieces proxy | 8787 | `TRIAD_PORT_PIECES_PROXY` |
| Exocortex daemon | 8788 | `TRIAD_PORT_EXOCORTEX_DAEMON` |
| llama-server | 8080 | `TRIAD_PORT_LLAMA_SERVER` |
| Ollama | 11434 | `TRIAD_PORT_OLLAMA` |
| PiecesOS | 39300 | `TRIAD_PORT_PIECES_OS` |
| Pieces for all | 39400 | `TRIAD_PORT_PIECES_FOR_ALL` |
| Agent Mesh | 39401 | `TRIAD_PORT_AGENT_MESH` |
| Neo4j Bolt | 7687 | `TRIAD_PORT_NEO4J_BOLT` |

## Installation

Windows is the main target:

```powershell
.\scripts\install.ps1   # copies launchers to ~/.local/bin, the engine to ~/.agents/triad, and the claude-advisor skill;
                        # adds ~/.local/bin to PATH; then runs `triad doctor --quick`
.\scripts\verify.ps1    # runs triad doctor
triad hook install      # optional: gate every commit in the current repo
```

From a checkout, on any OS:

```bash
bin/triad doctor        # or: python -m triad doctor
pip install -e .        # editable install that provides `triad` and `triad-agent`
```

**Requirements**

- Python 3.10 or later. The only runtime dependency is `psutil`.
- Install the advisor CLIs you want (`claude`, `codex`, `agy`, `grok`) and sign in with your subscriptions.
- For Codex, run `codex login`. Don't set `OPENAI_API_KEY`.

**Don't install from a built wheel.** It's currently broken because `pyproject.toml` leaves out `triad.cli` (Phase 0 item 0.5). Use a checkout or an editable install instead.

## Development

```bash
uv sync --extra dev --locked
uv run pytest triad/tests -n auto --dist=loadfile     # run as a non-root user; the Docker tests need a daemon
uv run ruff check triad/
uv run bandit -r triad/ -x triad/tests,triad/bench/.cache --severity-level medium
uv run python -m compileall -q triad
npm run tags:audit && npm run tags:check              # `npm run tags` regenerates the index
```

- **Known failures.** `ruff`, `bandit`, and `compileall` fail on `master` today. See Phase 0 items 0.2–0.4.
- **File headers.** Tracked files can start with `Tags`, `Links`, and `Queries` header lines.
  - `tags:audit` checks the tags against [docs/TAG_VOCABULARY.md](docs/TAG_VOCABULARY.md).
  - `tags:check` fails if the generated [docs/REPO_TAGS.md](docs/REPO_TAGS.md) is out of date.

## Benchmarks

`triad bench` scores how accurately reviews catch defects.

- **`--suite cases`** (default)
  - 16 hand-written cases in `triad/bench/cases/`: 8 with a buried defect and 8 clean controls.
  - A judge model grades the reviews (`--judge-engine`, default `claude`).
  - An older 12-case set lives in `triad/bench/cases_v1/`.
- **`--suite swebench`**
  - 30 SWE-bench Verified instances, listed in `triad/bench/swebench_instances.json`.
  - Each proposed patch is checked with `git apply --check` and `git apply`, then judged against the gold patch.
  - `--docker on` or `--docker auto` runs the repo's own tests in Docker when a local clone exists.
  - `scripts/prepare_bench_env.py` prepares the environment.

The previous README quoted an 87.5% defect catch rate and a 12.5% false-positive rate. No results file in the repo backs those numbers, so treat them as unverified.

## Repository layout

```text
autonomous-triad/
├── bin/                      triad (sh), triad.cmd, triad.ps1, tr.cmd, tr.ps1
├── triad/
│   ├── triad_engine.py       CLI parser, command handlers, backward-compatible re-exports
│   ├── cli/                  doctor, gate, hook, mesh, review, sync
│   ├── intent_engine.py      deterministic intent classifier
│   ├── advisor_manager.py    advisor registry, lane ranking, dispatch, failover
│   ├── advisors.json         advisor definitions (schema v2)
│   ├── circuit.py            circuit breaker
│   ├── competition.py        competition mode and adversarial arena
│   ├── response_cache.py     response cache
│   ├── egress.py             redaction and ignore rules
│   ├── nous_bridge.py        Nous Portal advisor
│   ├── prompt_rewriter.py    triad rewrite (prw.py wraps it)
│   ├── patching.py           verified patch apply, rollback, tree snapshots
│   ├── worktree.py           isolated worktrees
│   ├── server.py             HTTP daemon
│   ├── notifier.py           phone notifications
│   ├── sync_manager.py       triad sync
│   ├── repo_index.py         repo knowledge index
│   ├── decision_log.py       decision log
│   ├── claims.py             live work claims
│   ├── morpho.py             self-healing intake, branch, and report
│   ├── morphogenetic.py      self-healing engine
│   ├── docker_runner.py      Docker sandbox
│   ├── ts_verify/            TypeScript verification image
│   ├── agent/                terminal agent: cli, router, runtime, tools, tracker
│   ├── bench/                benchmark harness and cases
│   ├── paths.py, procutil.py shared paths, ports, and subprocess helpers
│   ├── gc.py, metrics.py     unused (Phase 0 item 0.11)
│   ├── protected_paths.txt   self-healing protected paths
│   ├── empty-mcp.json        empty MCP config for Claude
│   └── tests/                test suite
├── skills/claude-advisor/    Antigravity skill (SKILL.md, advisor.py)
├── scripts/                  install, verify, bench, repo knowledge, and tag scripts
├── docs/                     see Documentation
├── AGENTS.md                 agent index
└── HERMES_HANDOFF_*.md       older handoff notes
```

## Documentation

| Document | Covers |
| :--- | :--- |
| [docs/ZERO_PAYG_ROUTER_PROPOSAL.md](docs/ZERO_PAYG_ROUTER_PROPOSAL.md) | The proposed zero-PAYG router and the Phase 0 fixes. Not implemented. |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Architecture specification |
| [docs/BLUEPRINT.md](docs/BLUEPRINT.md) | Original blueprint |
| [docs/TRIAD_V34_UNIFICATION_SPEC.md](docs/TRIAD_V34_UNIFICATION_SPEC.md) | v3.4 unification spec, including the advisor schema rules |
| [docs/TRIAD_UPGRADE_SPEC.md](docs/TRIAD_UPGRADE_SPEC.md) | v3.4 upgrade spec |
| [docs/TRIAD_V34_MERGE_MAP.md](docs/TRIAD_V34_MERGE_MAP.md) | Generated v3.4 merge map |
| [docs/REPO_KNOWLEDGE.md](docs/REPO_KNOWLEDGE.md) | Repo knowledge index |
| [docs/2026-11-23_REPO_KNOWLEDGE_RESEARCH.md](docs/2026-11-23_REPO_KNOWLEDGE_RESEARCH.md) | Tool inventory and assessment |
| [docs/superpowers/](docs/superpowers/) | Repo knowledge plan and design spec |
| [docs/HERMES_HANDOFF_2026-11-23_REPO_KNOWLEDGE.md](docs/HERMES_HANDOFF_2026-11-23_REPO_KNOWLEDGE.md) | Repo knowledge handoff |
| [docs/HERMES_HANDOFF_2026-12-04_SONARCLOUD.md](docs/HERMES_HANDOFF_2026-12-04_SONARCLOUD.md) | SonarCloud audit handoff |
| [docs/TAG_VOCABULARY.md](docs/TAG_VOCABULARY.md), [docs/REPO_TAGS.md](docs/REPO_TAGS.md) | Tag vocabulary and generated tag index |
| [AGENTS.md](AGENTS.md) | Agent index and rules for the canonical checkout |

## Known issues

The full list, with evidence and fixes, is in [Phase 0 of the proposal](docs/ZERO_PAYG_ROUTER_PROPOSAL.md#4-phase-0-fix-the-base-first).

- **Checks fail.** CI is disabled, and three checks fail:
  - `ruff` reports 141 findings. They are mostly deliberate re-exports in `triad_engine.py` and syntax errors in `metrics.py`, which is Markdown saved as `.py`.
  - `bandit` reports one false positive, B608.
  - `compileall` fails on `metrics.py`.
- **Broken wheel.** The built wheel leaves out `triad.cli`.
- **Versions disagree.** `pyproject.toml` says 3.3.0 and `triad/__init__.py` says 3.2.0.
- **Cost-control gaps:**
  - `doctor` suggests `OPENAI_API_KEY` for Codex and always reports "$0 extra". `install.ps1` suggests API keys too.
  - Only `XAI_API_KEY` is removed from advisor environments.
  - Pinned Nous models aren't checked for `:free`.
- **Self-healing gap.** Its protected paths don't match this repo's layout.
- **Daemon gap.** `POST /auto` acknowledges some intents without running them.
- **Stale URL.** The project URL in `pyproject.toml` points to the old owner.

## License

MIT. See [LICENSE](LICENSE).

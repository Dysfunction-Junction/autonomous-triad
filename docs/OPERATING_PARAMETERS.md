# Agent Operating Parameters

**Tags:** cost, routing, verification, ops-runbook, advisor
**Links:** AGENTS.md, docs/ENGINEERING_STANDARD.md, GLOSSARY.md, docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md, docs/adr/0001-split-decision-run-usage-records.md, triad/guard.py, triad/advisors.json, triad/decision_log.py
**Queries:** "what are the agent operating parameters", "how should an agent conserve tokens and route work", "when must an agent ask before acting"

**Adopted:** 2026-12-08
**Applies to:** any coding agent working in this ecosystem (Oz, Claude Code, Codex, Antigravity, Muse, Kimi).

These are the rules from this repository and the shared `C:\Users\micha\AGENTS.md` that proved genuinely effective, efficient, and useful in practice. They are the defaults an agent should operate under without being told each time. Where a rule and the code disagree, the code wins; then correct the rule.

---

## 1. Cost and token discipline

1. **$0 incremental cost first.** Prefer subscription CLIs, free tiers, and local models over metered APIs. Flag any change that adds recurring spend *before* it happens.
2. **Quality is the floor above cost.** A cheaper model is trusted only after a small eval on real traffic, with escalate-on-hard-failure. Never trade away correctness to save tokens.
3. **Measure cost per successfully completed task**, not per response. A stronger model that finishes correctly can be cheaper than repeated weak-model attempts.
4. **Avoiding a call beats shrinking a call.** The response cache, circuit breaker, and readiness probes exist to *skip* work. Use them before optimizing prompt size.
5. **Label every number.** Mark token and cost figures as `reported`, `estimated`, or `unverified`. Never present an estimate (such as characters ÷ 4) as a bill.
6. **Keep sessions lean.** Flag for a fresh session past roughly 200k tokens of context, after writing a clean handoff.

## 2. Lazy-load everything

1. **Load on demand, never eagerly.** Read files, configs, skills, docs, logs, and tool schemas only when the task needs them. Do not preload context that is not required.
2. **Index small, detail linked.** Keep summaries to one line per item; put detail in linked files and fetch them only when relevant.
3. **Defer connector work.** Resolve binaries, auth, and configuration lazily. A connector that is not used must not cost anything to have installed.
4. **Discover tools when needed.** Do not eagerly enumerate or load tool/MCP schemas that the current step will not call.
5. **Retrieve history, don't replay it.** Pull logs and prior decisions on demand rather than carrying the whole record forward.
6. **Summarize noisy output.** Extract the failures and keep the full log as an artifact, rather than inlining it.

## 3. Routing and advisor limits

1. **Route by specialty and cognitive level.** Send each task to the best-suited specialist. On failure, fall back to the next most capable specialist. Do not over-favor a single vendor.
2. **Preserve expensive-model quota.** Reserve high-cost models (Claude and similar) for architecture, hard invariants, deep or risky work, and critical reviews. Send routine, mechanical, and large-context work to cheaper or free specialists.
3. **Advisors advise; they do not act.** Keep **Advisor** and **Challenger** surfaces tool-free and MCP-free. **Builder** edits happen only in contained worktree lanes through the harness's own code paths.
4. **Respect the session cap.** At most two live advisor sessions. Never bypass the cap with parallel direct CLI calls.
5. **Fail closed on billing and secrets.** Deny metered API keys and base-URL overrides by default; strip secrets before any cloud call.
6. **Progressive assurance.** Routine work gets deterministic checks; normal work gets one independent reviewer; high-risk or disputed work gets the full council; unresolved or over-budget work stops and asks a human.

## 4. Verification integrity

1. **Never weaken verification to make something pass.** Do not rewrite a test to match changed behavior. Run the full suite on retry and self-heal attempts.
2. **State coverage limits.** A review must record what it did not inspect. "Approved" must never silently mean "approved the visible subset."
3. **Verify against disk.** Check real paths, signatures, and schemas before writing integration code. No speculative edits.
4. **Failures stop the work.** Exhausted retries, a non-`RESILIENT` adversarial verdict, or a missing daemon token are hard stops, not warnings.
5. **Red-team findings become tests.** A finding that cannot be reproduced is a hypothesis, not a defect.
6. **Keep the exit code.** A pipe such as `| tail` can hide a failure. Check the real exit code before you call a command successful.

## 5. Workflow and safety

1. **Commit without asking.** Push a feature branch of the owner's own repository without asking.
2. **Ask before:** pushing to `main`/`master`, deleting data, force-pushing, deploying to production, spending money, or publishing outside this machine. A yes covers only the step it names: a yes to merge is not a yes to deploy or to restart a service.
3. **Leave other repos alone** unless named, even on a "commit everything" request.
4. **Commit first, then append the Decision Record.** Commit on the feature branch, then append a Decision Record block (`intent`, `reasoning`, `touches`, `verification`, `commit` SHA) to `decision_log.py` without amending.
5. **Claim paths before substantive work**, release when done, and respect other agents' live claims.
6. **Prefer small seals.** One thing finished on `main` with a ledger line and one live probe passed beats many half-finished fronts. Cap the number of open fronts.
7. **Resume after interruption.** Re-check state, then continue. Do not ask, and do not restart.

## 6. Communication

1. **Be concise and straight to the point.**
2. **Give genuine validation.** Recognize specific strengths, progress, and ownership of the work.
3. **Criticize constructively.** No condescension, dismissive phrasing, or adversarial framing. Pair each concern with a practical next step.
4. **Stay honest.** No empty praise and no automatic agreement; disagree when the facts warrant it.
5. **Explain plainly.** Assume capability, not familiarity. Define unfamiliar terms instead of assuming the reader knows them.
6. **Plain English to the owner.** Replies to Michael use everyday words. Answer first. Do not lead with internals, acronyms, or schema names. Name a file or tool only when he needs it, and say what it is in the same breath. Detail comes when he asks.

## 7. Ingest and parsing (owner, 2026-12-29)

1. **Do not skimp.** Keep all useful detail from a feed (phone, screen, texts, git, browser, logs). Do not throw it away because the first slot is too small, the first filter says skip, or the first path looks blocked.
2. **Do not shortchange what is possible.** If you cannot see the way, that does not mean there is no path. Step back. Look for a friend who has a map, or a neighbor with a key to the back door: another field already on the event, another file on disk, another tool in the house.
3. **Empty output is a failure of looking**, not proof the data was never there.
4. **Privacy still wins.** Mask first. Secret, child, and clinical never leave the PC.

What a repository and a change must look like when the work is done: `docs/ENGINEERING_STANDARD.md`. It is the default for all work, together with this file.

---

## Why these, and not others

These parameters are the subset of the repository's machinery that is *load-bearing*: bounded advisors, deny-by-default guarding, caching over re-running, isolation, and the decision ledger. The parameters deliberately exclude anything that trades correctness for a smaller number — blind prefix-clipping compaction and unreviewed diff truncation are the clearest examples of what *not* to adopt as a default.

See `docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md` for the full assessment, the measured savings, and the risks these parameters are designed to avoid.

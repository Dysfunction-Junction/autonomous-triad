# Tag: `cost`

[← index](../REPO_TAGS.md) · 29 files

| File | Links | Queries |
| --- | --- | --- |
| `docs/adr/0001-split-decision-run-usage-records.md` | `GLOSSARY.md`<br>`triad/decision_log.py`<br>`triad/efficiency.py` | `why are decision records separate from run journal and usage records`<br>`how does triad preserve foundry ledger interop` |
| `docs/adr/0005-hybrid-compaction-checkpoints.md` | `GLOSSARY.md`<br>`triad/agent/runtime.py`<br>`docs/OPERATING_PARAMETERS.md` | `how does long-chat compaction work without losing rules`<br>`what is a hybrid checkpoint` |
| `docs/BLUEPRINT.md` | `docs/ARCHITECTURE.md`<br>`triad/competition.py`<br>`triad/circuit.py` | `what is the zero-token marginal cost design`<br>`how does dual-advisor consensus work`<br>`what is an ephemeral execution` |
| `docs/OPERATING_PARAMETERS.md` | `AGENTS.md`<br>`docs/ENGINEERING_STANDARD.md`<br>`GLOSSARY.md`<br>`docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md`<br>`docs/adr/0001-split-decision-run-usage-records.md`<br>`triad/guard.py`<br>`triad/advisors.json`<br>`triad/decision_log.py` | `what are the agent operating parameters`<br>`how should an agent conserve tokens and route work`<br>`when must an agent ask before acting` |
| `docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md` | `GLOSSARY.md`<br>`docs/ZERO_PAYG_ROUTER_PROPOSAL.md`<br>`docs/ARCHITECTURE.md`<br>`docs/adr/0001-split-decision-run-usage-records.md`<br>`docs/adr/0002-deterministic-risk-and-coverage-verdicts.md`<br>`triad/procutil.py`<br>`triad/advisor_manager.py`<br>`triad/agent/runtime.py`<br>`triad/decision_log.py`<br>`triad/guard.py` | `what would make triad competitive`<br>`how are tokens measured and estimated`<br>`what are the known limits of context compaction` |
| `docs/TRIAD_UPGRADE_SPEC.md` | `docs/TRIAD_V34_UNIFICATION_SPEC.md`<br>`triad/cli/review.py` | `what does v3.4 change about reviews`<br>`how much are tokens meant to drop`<br>`what is the phase order` |
| `docs/ZERO_PAYG_ROUTER_PROPOSAL.md` | `triad/advisors.json`<br>`triad/advisor_manager.py`<br>`triad/cli/doctor.py`<br>`docs/TRIAD_V34_UNIFICATION_SPEC.md` | `how would zero-PAYG routing be enforced`<br>`what is the phased plan for adding new agent CLIs`<br>`what must be fixed before the router work starts` |
| `skills/claude-advisor/advisor.py` | `triad/advisor_manager.py`<br>`triad/competition.py`<br>`skills/claude-advisor/SKILL.md` | `how does the bridge pick claude or codex`<br>`what happens at the claude session limit`<br>`how is the failover made free` |
| `triad/advisor_manager.py` | `triad/advisors.json`<br>`triad/circuit.py`<br>`triad/triad_engine.py` | `which advisor runs for this task`<br>`how does the cascade order work`<br>`what happens when an advisor is unhealthy`<br>`how is a free tier preferred` |
| `triad/agent/__init__.py` | `triad/agent/cli.py`<br>`triad/agent/router.py` | `what is the agent waterfall`<br>`which tiers are available with no spend` |
| `triad/agent/router.py` | `triad/agent/tracker.py`<br>`triad/agent/runtime.py` | `how is a model chosen for this turn`<br>`what is the adaptive threshold`<br>`how is difficulty classified` |
| `triad/agent/tracker.py` | `triad/agent/router.py` | `how is the quota window tracked`<br>`when does a tier count as used up` |
| `triad/bench/run_bench.py` | `triad/bench/swebench_runner.py`<br>`triad/triad_engine.py` | `how do I run the benchmark`<br>`what counts as a pass`<br>`how is cost reported` |
| `triad/cli/dispatch.py` | `triad/router.py`<br>`triad/capability_probe.py`<br>`triad/triad_engine.py` | `how do I preview a routed dispatch without spawning an advisor` |
| `triad/cli/doctor.py` | `triad/circuit.py`<br>`triad/nous_bridge.py`<br>`scripts/verify.ps1` | `what does triad doctor check`<br>`how do I see projected cost`<br>`which advisors are unhealthy` |
| `triad/cli/efficiency.py` | `triad/efficiency.py`<br>`triad/triad_engine.py` | `how do I inspect calls, success rate, strikes, cache hits, and tokens by advisor and lane` |
| `triad/cli/ledger.py` | `triad/efficiency.py`<br>`triad/triad_engine.py` | `how do I export state-dir JSONL call telemetry to LEDGER.md format` |
| `triad/cli/profiles.py` | `triad/profiles.py`<br>`triad/triad_engine.py` | `how do I preview, check, or apply Triad-owned advisor profiles` |
| `triad/competition.py` | `triad/advisor_manager.py`<br>`triad/triad_engine.py` | `how do two advisors run at once`<br>`how is a structured synthesis built`<br>`what happens when both agree` |
| `triad/efficiency.py` | `triad/advisor_manager.py`<br>`triad/strikes.py`<br>`triad/cli/efficiency.py`<br>`triad/cli/ledger.py` | `how does triad compute efficiency and token source breakdowns`<br>`how does triad export ledger entries` |
| `triad/guard.py` | `triad/advisor_manager.py`<br>`triad/advisors.json`<br>`triad/cli/doctor.py` | `which env vars are stripped from advisor subprocesses`<br>`how is billing validated`<br>`which model prefixes are refused` |
| `triad/nous_bridge.py` | `triad/advisor_manager.py`<br>`triad/cli/doctor.py` | `which nous models are tried and in what order`<br>`what is the per-model timeout`<br>`when does the free cascade fall through` |
| `triad/profiles.py` | `triad/paths.py`<br>`triad/sync_manager.py`<br>`triad/cli/profiles.py` | `where do Triad-owned profiles live`<br>`how are profile drift and backups handled`<br>`which advisor profiles does Triad manage` |
| `triad/response_cache.py` | `triad/advisor_manager.py`<br>`triad/cli/doctor.py` | `how is a model response cached`<br>`what makes a cache key`<br>`what does a cache hit save` |
| `triad/router.py` | `triad/intent_engine.py`<br>`triad/advisor_manager.py`<br>`triad/capability_probe.py`<br>`triad/guard.py` | `how does canonical lane routing work`<br>`how is Claude quota preserved`<br>`how does triad dispatch select a route` |
| `triad/tests/test_agent.py` | `triad/agent/router.py`<br>`triad/agent/runtime.py` | `how is routing tested`<br>`is quota tracking covered` |
| `triad/tests/test_lazy_connectors.py` | `triad/paths.py`<br>`triad/advisor_manager.py`<br>`triad/triad_engine.py`<br>`triad/cli/doctor.py` | `are connectors lazy loaded`<br>`does load_config cache by mtime`<br>`does doctor warn on OPENAI_API_KEY` |
| `triad/tests/test_phase1_guard_and_profiles.py` | `triad/guard.py`<br>`triad/profiles.py`<br>`triad/cli/doctor.py`<br>`triad/cli/profiles.py`<br>`triad/advisor_manager.py` | `are all metered API keys and base URLs stripped`<br>`does doctor --strict flag unknown billing`<br>`does profiles --check exit 2 on drift` |
| `triad/tests/test_phase4_measurement_and_brief.py` | `triad/efficiency.py`<br>`triad/cli/efficiency.py`<br>`triad/cli/ledger.py`<br>`triad/prompt_rewriter.py`<br>`triad/advisor_manager.py` | `how do efficiency totals match the ledger`<br>`how are token sources labeled` |

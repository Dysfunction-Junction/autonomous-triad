# Tag: `routing`

[← index](../REPO_TAGS.md) · 26 files

| File | Links | Queries |
| --- | --- | --- |
| `docs/OPERATING_PARAMETERS.md` | `AGENTS.md`<br>`docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md`<br>`triad/guard.py`<br>`triad/advisors.json`<br>`triad/decision_log.py` | `what are the agent operating parameters`<br>`how should an agent conserve tokens and route work`<br>`when must an agent ask before acting` |
| `docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md` | `docs/ZERO_PAYG_ROUTER_PROPOSAL.md`<br>`docs/ARCHITECTURE.md`<br>`triad/procutil.py`<br>`triad/advisor_manager.py`<br>`triad/agent/runtime.py`<br>`triad/decision_log.py`<br>`triad/guard.py` | `what would make triad competitive`<br>`how are tokens measured and estimated`<br>`what are the known limits of context compaction` |
| `docs/ZERO_PAYG_ROUTER_PROPOSAL.md` | `triad/advisors.json`<br>`triad/advisor_manager.py`<br>`triad/cli/doctor.py`<br>`docs/TRIAD_V34_UNIFICATION_SPEC.md` | `how would zero-PAYG routing be enforced`<br>`what is the phased plan for adding new agent CLIs`<br>`what must be fixed before the router work starts` |
| `HERMES_HANDOFF_2026-10-27.md` | `triad/agent/router.py`<br>`triad/agent/runtime.py`<br>`docs/ARCHITECTURE.md` | `when did the agent stop using ollama`<br>`what does RouteLLM classify`<br>`which advisor signed off` |
| `README.md` | `triad/triad_engine.py`<br>`triad/advisors.json`<br>`docs/ARCHITECTURE.md`<br>`docs/ZERO_PAYG_ROUTER_PROPOSAL.md`<br>`bin/triad` | `what does the triad do`<br>`which commands does the CLI expose`<br>`how is zero incremental cost enforced` |
| `triad/advisor_manager.py` | `triad/advisors.json`<br>`triad/circuit.py`<br>`triad/triad_engine.py` | `which advisor runs for this task`<br>`how does the cascade order work`<br>`what happens when an advisor is unhealthy`<br>`how is a free tier preferred` |
| `triad/agent/__init__.py` | `triad/agent/cli.py`<br>`triad/agent/router.py` | `what is the agent waterfall`<br>`which tiers are available with no spend` |
| `triad/agent/router.py` | `triad/agent/tracker.py`<br>`triad/agent/runtime.py` | `how is a model chosen for this turn`<br>`what is the adaptive threshold`<br>`how is difficulty classified` |
| `triad/agent/runtime.py` | `triad/agent/router.py`<br>`triad/agent/tools.py` | `how does the waterfall fall through`<br>`what happens when a tier is exhausted`<br>`how is a turn executed` |
| `triad/blind_review.py` | `triad/dispatcher.py`<br>`triad/advisor_manager.py`<br>`triad/guard.py` | `how are blind cross-vendor reviewers selected`<br>`how is builder identity stripped from review prompts` |
| `triad/capability_probe.py` | `triad/advisor_manager.py`<br>`triad/router.py`<br>`triad/paths.py` | `how are CLI flags and models probed`<br>`where are capability probe results cached`<br>`what happens when a capability probe fails` |
| `triad/cli/dispatch.py` | `triad/router.py`<br>`triad/capability_probe.py`<br>`triad/triad_engine.py` | `how do I preview a routed dispatch without spawning an advisor` |
| `triad/dispatcher.py` | `triad/router.py`<br>`triad/strikes.py`<br>`triad/blind_review.py`<br>`triad/worktree.py`<br>`triad/patching.py`<br>`triad/docker_runner.py` | `how does triad dispatch builders safely in isolated worktrees`<br>`how does apply-verified promote worktree diffs` |
| `triad/efficiency.py` | `triad/advisor_manager.py`<br>`triad/strikes.py`<br>`triad/cli/efficiency.py`<br>`triad/cli/ledger.py` | `how does triad compute efficiency and token source breakdowns`<br>`how does triad export ledger entries` |
| `triad/guard.py` | `triad/advisor_manager.py`<br>`triad/advisors.json`<br>`triad/cli/doctor.py` | `which env vars are stripped from advisor subprocesses`<br>`how is billing validated`<br>`which model prefixes are refused` |
| `triad/intent_engine.py` | `triad/cli/review.py`<br>`triad/triad_engine.py`<br>`docs/ARCHITECTURE.md` | `how is a prompt classified`<br>`what makes a task high stakes`<br>`when is it auto-adjudicated` |
| `triad/nous_bridge.py` | `triad/advisor_manager.py`<br>`triad/cli/doctor.py` | `which nous models are tried and in what order`<br>`what is the per-model timeout`<br>`when does the free cascade fall through` |
| `triad/router.py` | `triad/intent_engine.py`<br>`triad/advisor_manager.py`<br>`triad/capability_probe.py`<br>`triad/guard.py` | `how does canonical lane routing work`<br>`how is Claude quota preserved`<br>`how does triad dispatch select a route` |
| `triad/strikes.py` | `triad/dispatcher.py`<br>`triad/decision_log.py`<br>`triad/paths.py` | `how are builder task strikes tracked`<br>`when does strike 2 write to decision log` |
| `triad/tests/test_agent.py` | `triad/agent/router.py`<br>`triad/agent/runtime.py` | `how is routing tested`<br>`is quota tracking covered` |
| `triad/tests/test_intent_engine.py` | `triad/intent_engine.py` | `which classifications are covered`<br>`how are high-stakes prompts detected` |
| `triad/tests/test_lazy_connectors.py` | `triad/paths.py`<br>`triad/advisor_manager.py`<br>`triad/triad_engine.py`<br>`triad/cli/doctor.py` | `are connectors lazy loaded`<br>`does load_config cache by mtime`<br>`does doctor warn on OPENAI_API_KEY` |
| `triad/tests/test_phase2_routing_preview.py` | `triad/router.py`<br>`triad/capability_probe.py`<br>`triad/cli/dispatch.py`<br>`triad/advisors.json` | `do the §5.4 prompts land in canonical lanes`<br>`does probe failure fall back to CLI default`<br>`are disabled CLIs never selected` |
| `triad/tests/test_phase3_builder_dispatch.py` | `triad/dispatcher.py`<br>`triad/blind_review.py`<br>`triad/strikes.py`<br>`triad/cli/dispatch.py` | `how does builder containment ban --yolo`<br>`when does strike 2 stop tasks and log to decision_log` |
| `triad/tests/test_phase4_measurement_and_brief.py` | `triad/efficiency.py`<br>`triad/cli/efficiency.py`<br>`triad/cli/ledger.py`<br>`triad/prompt_rewriter.py`<br>`triad/advisor_manager.py` | `how do efficiency totals match the ledger`<br>`how are token sources labeled` |
| `triad/tests/test_phase5_pwa_integration.py` | `triad/server.py`<br>`triad/pwa/__init__.py`<br>`triad/pwa/index.html`<br>`triad/pwa/manifest.json` | `does the Triad server serve the installable PWA shell with strict CSP` |

# Tag: `advisor`

[← index](../REPO_TAGS.md) · 29 files

| File | Links | Queries |
| --- | --- | --- |
| `AGENTS.md` | `README.md`<br>`docs/ARCHITECTURE.md`<br>`triad/advisors.json` | `which checkout is canonical for triad`<br>`how does packages/triad relate to this repo`<br>`which port does triad listen on` |
| `docs/ARCHITECTURE.md` | `triad/triad_engine.py`<br>`triad/server.py`<br>`docs/BLUEPRINT.md` | `how do the advisors talk to each other`<br>`what are the invariant rules`<br>`how is a prompt classified` |
| `docs/BLUEPRINT.md` | `docs/ARCHITECTURE.md`<br>`triad/competition.py`<br>`triad/circuit.py` | `what is the zero-token marginal cost design`<br>`how does dual-advisor consensus work`<br>`what is an ephemeral execution` |
| `docs/OPERATING_PARAMETERS.md` | `AGENTS.md`<br>`docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md`<br>`triad/guard.py`<br>`triad/advisors.json`<br>`triad/decision_log.py` | `what are the agent operating parameters`<br>`how should an agent conserve tokens and route work`<br>`when must an agent ask before acting` |
| `docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md` | `docs/ZERO_PAYG_ROUTER_PROPOSAL.md`<br>`docs/ARCHITECTURE.md`<br>`triad/procutil.py`<br>`triad/advisor_manager.py`<br>`triad/agent/runtime.py`<br>`triad/decision_log.py`<br>`triad/guard.py` | `what would make triad competitive`<br>`how are tokens measured and estimated`<br>`what are the known limits of context compaction` |
| `docs/ZERO_PAYG_ROUTER_PROPOSAL.md` | `triad/advisors.json`<br>`triad/advisor_manager.py`<br>`triad/cli/doctor.py`<br>`docs/TRIAD_V34_UNIFICATION_SPEC.md` | `how would zero-PAYG routing be enforced`<br>`what is the phased plan for adding new agent CLIs`<br>`what must be fixed before the router work starts` |
| `README.md` | `triad/triad_engine.py`<br>`triad/advisors.json`<br>`docs/ARCHITECTURE.md`<br>`docs/ZERO_PAYG_ROUTER_PROPOSAL.md`<br>`bin/triad` | `what does the triad do`<br>`which commands does the CLI expose`<br>`how is zero incremental cost enforced` |
| `skills/claude-advisor/advisor.py` | `triad/advisor_manager.py`<br>`triad/competition.py`<br>`skills/claude-advisor/SKILL.md` | `how does the bridge pick claude or codex`<br>`what happens at the claude session limit`<br>`how is the failover made free` |
| `skills/claude-advisor/SKILL.md` | `skills/claude-advisor/advisor.py` | `how does an agent load the advisor skill`<br>`when should an agent consult an advisor` |
| `triad/advisor_manager.py` | `triad/advisors.json`<br>`triad/circuit.py`<br>`triad/triad_engine.py` | `which advisor runs for this task`<br>`how does the cascade order work`<br>`what happens when an advisor is unhealthy`<br>`how is a free tier preferred` |
| `triad/blind_review.py` | `triad/dispatcher.py`<br>`triad/advisor_manager.py`<br>`triad/guard.py` | `how are blind cross-vendor reviewers selected`<br>`how is builder identity stripped from review prompts` |
| `triad/capability_probe.py` | `triad/advisor_manager.py`<br>`triad/router.py`<br>`triad/paths.py` | `how are CLI flags and models probed`<br>`where are capability probe results cached`<br>`what happens when a capability probe fails` |
| `triad/circuit.py` | `triad/advisor_manager.py` | `when is an advisor marked unhealthy`<br>`how long does the breaker stay open`<br>`what does auto-failover skip` |
| `triad/cli/dispatch.py` | `triad/router.py`<br>`triad/capability_probe.py`<br>`triad/triad_engine.py` | `how do I preview a routed dispatch without spawning an advisor` |
| `triad/cli/review.py` | `triad/intent_engine.py`<br>`triad/competition.py` | `what review modes exist`<br>`how do I consult an advisor from the shell`<br>`what does triage decide` |
| `triad/competition.py` | `triad/advisor_manager.py`<br>`triad/triad_engine.py` | `how do two advisors run at once`<br>`how is a structured synthesis built`<br>`what happens when both agree` |
| `triad/efficiency.py` | `triad/advisor_manager.py`<br>`triad/strikes.py`<br>`triad/cli/efficiency.py`<br>`triad/cli/ledger.py` | `how does triad compute efficiency and token source breakdowns`<br>`how does triad export ledger entries` |
| `triad/guard.py` | `triad/advisor_manager.py`<br>`triad/advisors.json`<br>`triad/cli/doctor.py` | `which env vars are stripped from advisor subprocesses`<br>`how is billing validated`<br>`which model prefixes are refused` |
| `triad/profiles.py` | `triad/paths.py`<br>`triad/sync_manager.py`<br>`triad/cli/profiles.py` | `where do Triad-owned profiles live`<br>`how are profile drift and backups handled`<br>`which advisor profiles does Triad manage` |
| `triad/router.py` | `triad/intent_engine.py`<br>`triad/advisor_manager.py`<br>`triad/capability_probe.py`<br>`triad/guard.py` | `how does canonical lane routing work`<br>`how is Claude quota preserved`<br>`how does triad dispatch select a route` |
| `triad/server.py` | `triad/triad_engine.py`<br>`triad/intent_engine.py`<br>`AGENTS.md` | `which port does the daemon listen on`<br>`which routes does it expose`<br>`how does a phone or mesh call it` |
| `triad/tests/test_advisor_manager.py` | `triad/advisor_manager.py` | `what does the advisor manager guarantee`<br>`which failover paths are covered` |
| `triad/tests/test_circuit.py` | `triad/circuit.py` | `when does the breaker open and close`<br>`what is skipped while open` |
| `triad/tests/test_competition.py` | `triad/competition.py` | `how is concurrent dual-advisor output synthesised`<br>`what if one advisor fails` |
| `triad/tests/test_lazy_connectors.py` | `triad/paths.py`<br>`triad/advisor_manager.py`<br>`triad/triad_engine.py`<br>`triad/cli/doctor.py` | `are connectors lazy loaded`<br>`does load_config cache by mtime`<br>`does doctor warn on OPENAI_API_KEY` |
| `triad/tests/test_local_llm_backend.py` | `triad/advisor_manager.py`<br>`triad/nous_bridge.py` | `which endpoint is the local backend`<br>`is the local tier last in the cascade` |
| `triad/tests/test_phase1_guard_and_profiles.py` | `triad/guard.py`<br>`triad/profiles.py`<br>`triad/cli/doctor.py`<br>`triad/cli/profiles.py`<br>`triad/advisor_manager.py` | `are all metered API keys and base URLs stripped`<br>`does doctor --strict flag unknown billing`<br>`does profiles --check exit 2 on drift` |
| `triad/tests/test_phase2_routing_preview.py` | `triad/router.py`<br>`triad/capability_probe.py`<br>`triad/cli/dispatch.py`<br>`triad/advisors.json` | `do the §5.4 prompts land in canonical lanes`<br>`does probe failure fall back to CLI default`<br>`are disabled CLIs never selected` |
| `triad/tests/test_synthesis_trim.py` | `triad/competition.py` | `how are cited hunks extracted`<br>`what is trimmed from synthesis`<br>`what counts as unanimous` |

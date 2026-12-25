# Tag: `verification`

[← index](../REPO_TAGS.md) · 47 files

| File | Links | Queries |
| --- | --- | --- |
| `.github/workflows/ci.yml` | `pyproject.toml`<br>`scripts/repo-tags.mjs` | `what does CI run on a pull request`<br>`is the tag gate enforced in CI` |
| `docs/adr/0002-deterministic-risk-and-coverage-verdicts.md` | `GLOSSARY.md`<br>`triad/blind_review.py`<br>`triad/procutil.py`<br>`triad/protected_paths.txt` | `how are high-risk changes classified`<br>`what do verdict states mean`<br>`how are verdicts bound to code` |
| `docs/adr/0003-execution-sandbox-boundary.md` | `triad/worktree.py`<br>`triad/dispatcher.py`<br>`docs/adr/0004-proof-based-adversarial-council.md` | `why is a git worktree not a security sandbox`<br>`what is required before running challenger snippets` |
| `docs/adr/0004-proof-based-adversarial-council.md` | `GLOSSARY.md`<br>`docs/adr/0002-deterministic-risk-and-coverage-verdicts.md`<br>`docs/adr/0003-execution-sandbox-boundary.md` | `how does the challenger and judge proof loop work`<br>`when is a defect proven` |
| `docs/adr/0005-hybrid-compaction-checkpoints.md` | `GLOSSARY.md`<br>`triad/agent/runtime.py`<br>`docs/OPERATING_PARAMETERS.md` | `how does long-chat compaction work without losing rules`<br>`what is a hybrid checkpoint` |
| `docs/ENGINEERING_STANDARD.md` | `docs/OPERATING_PARAMETERS.md`<br>`docs/adr/0001-split-decision-run-usage-records.md`<br>`AGENTS.md` | `what must every repository have`<br>`when is a change done`<br>`where do decisions and handoffs go`<br>`when do I delete a worktree` |
| `docs/HERMES_HANDOFF_2026-12-04_SONARCLOUD.md` | `README.md`<br>`docs/REPO_KNOWLEDGE.md` | `what did SonarCloud find in Autonomous Triad`<br>`which Triad SonarCloud issues are highest priority` |
| `docs/OPERATING_PARAMETERS.md` | `AGENTS.md`<br>`docs/ENGINEERING_STANDARD.md`<br>`GLOSSARY.md`<br>`docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md`<br>`docs/adr/0001-split-decision-run-usage-records.md`<br>`triad/guard.py`<br>`triad/advisors.json`<br>`triad/decision_log.py` | `what are the agent operating parameters`<br>`how should an agent conserve tokens and route work`<br>`when must an agent ask before acting` |
| `docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md` | `GLOSSARY.md`<br>`docs/ZERO_PAYG_ROUTER_PROPOSAL.md`<br>`docs/ARCHITECTURE.md`<br>`docs/adr/0001-split-decision-run-usage-records.md`<br>`docs/adr/0002-deterministic-risk-and-coverage-verdicts.md`<br>`triad/procutil.py`<br>`triad/advisor_manager.py`<br>`triad/agent/runtime.py`<br>`triad/decision_log.py`<br>`triad/guard.py` | `what would make triad competitive`<br>`how are tokens measured and estimated`<br>`what are the known limits of context compaction` |
| `docs/TRIAD_UPGRADE_SPEC.md` | `docs/TRIAD_V34_UNIFICATION_SPEC.md`<br>`triad/cli/review.py` | `what does v3.4 change about reviews`<br>`how much are tokens meant to drop`<br>`what is the phase order` |
| `docs/TRIAD_V34_MERGE_MAP.md` | `scripts/triad_unify_audit.py`<br>`docs/TRIAD_V34_UNIFICATION_SPEC.md` | `which files diverge between triad and packages/triad`<br>`how is this file regenerated` |
| `docs/TRIAD_V34_UNIFICATION_SPEC.md` | `docs/TRIAD_UPGRADE_SPEC.md`<br>`scripts/triad_unify_audit.py`<br>`docs/TRIAD_V34_MERGE_MAP.md` | `which spec wins when the two disagree`<br>`what evidence backs the plan`<br>`how do the two trees get unified` |
| `scripts/repo-tags.mjs` | `docs/TAG_VOCABULARY.md`<br>`docs/REPO_TAGS.md`<br>`.github/workflows/ci.yml` | `how is the tag index generated`<br>`what does the audit reject`<br>`why is a link reported missing` |
| `scripts/triad_unify_audit.py` | `docs/TRIAD_V34_MERGE_MAP.md`<br>`triad/sync_manager.py` | `does the vendored copy match this tree`<br>`what drifts between triad and packages/triad` |
| `scripts/verify.ps1` | `scripts/install.ps1`<br>`triad/cli/doctor.py` | `how do I check the install is healthy`<br>`what does verify run` |
| `triad/bench/docker_harness.py` | `triad/bench/swebench_runner.py`<br>`scripts/prepare_bench_env.py` | `how is a repo-native test run in docker`<br>`what is the cache key`<br>`which mounts are allowed` |
| `triad/bench/run_bench.py` | `triad/bench/swebench_runner.py`<br>`triad/triad_engine.py` | `how do I run the benchmark`<br>`what counts as a pass`<br>`how is cost reported` |
| `triad/bench/swebench_runner.py` | `triad/bench/docker_harness.py`<br>`triad/bench/swebench_instances.json` | `how is a SWE-bench instance checked out`<br>`which instances are verified` |
| `triad/capability_probe.py` | `triad/advisor_manager.py`<br>`triad/router.py`<br>`triad/paths.py` | `how are CLI flags and models probed`<br>`where are capability probe results cached`<br>`what happens when a capability probe fails` |
| `triad/cli/gate.py` | `triad/notifier.py`<br>`triad/competition.py` | `what does the ground-truth gate verify`<br>`when is a phone notified`<br>`what blocks a commit` |
| `triad/cli/hook.py` | `triad/worktree.py`<br>`triad/cli/mesh.py` | `how do I install the pre-commit hook`<br>`what does the hook run`<br>`how does self-healing apply a fix` |
| `triad/dispatcher.py` | `triad/router.py`<br>`triad/strikes.py`<br>`triad/blind_review.py`<br>`triad/worktree.py`<br>`triad/patching.py`<br>`triad/docker_runner.py` | `how does triad dispatch builders safely in isolated worktrees`<br>`how does apply-verified promote worktree diffs` |
| `triad/docker_runner.py` | `triad/morphogenetic.py`<br>`triad/bench/docker_harness.py` | `how is a test run inside a container`<br>`what limits does the container get` |
| `triad/morpho.py` | `triad/morphogenetic.py`<br>`triad/docker_runner.py` | `how does SH-0 intake a failing check`<br>`how is a morpho branch created` |
| `triad/morphogenetic.py` | `triad/docker_runner.py`<br>`triad/worktree.py` | `what does the morphogenetic engine rewrite`<br>`what gates guard a self-edit`<br>`how is a reproduction test required` |
| `triad/patching.py` | `triad/worktree.py`<br>`triad/triad_engine.py` | `how is a patch applied and rolled back`<br>`what is a tree snapshot`<br>`how is the working tree fingerprinted` |
| `triad/tests/__init__.py` | `pyproject.toml` | `how is the test suite run` |
| `triad/tests/test_decision_log.py` | `triad/decision_log.py` | `how is the decision log writer lock tested` |
| `triad/tests/test_docker_harness.py` | `triad/bench/docker_harness.py` | `how is the harness cache key built`<br>`does this test start docker` |
| `triad/tests/test_docker_runner.py` | `triad/docker_runner.py` | `how is the container-backed runner tested`<br>`what mounts are asserted` |
| `triad/tests/test_gitar_findings.py` | `triad/verdicts.py`<br>`triad/dispatcher.py`<br>`triad/triad_engine.py` | `which builder bypass flags are banned`<br>`which paths count as auth risk` |
| `triad/tests/test_hook.py` | `triad/cli/hook.py`<br>`triad/worktree.py`<br>`triad/triad_engine.py` | `how are git hooks and isolated worktrees tested` |
| `triad/tests/test_lazy_connectors.py` | `triad/paths.py`<br>`triad/advisor_manager.py`<br>`triad/triad_engine.py`<br>`triad/cli/doctor.py` | `are connectors lazy loaded`<br>`does load_config cache by mtime`<br>`does doctor warn on OPENAI_API_KEY` |
| `triad/tests/test_morpho_sh0.py` | `triad/morpho.py`<br>`triad/morphogenetic.py`<br>`triad/ts_verify/__init__.py` | `how are SH-0 gates and TypeScript verification tested` |
| `triad/tests/test_morphogenetic_gates.py` | `triad/morphogenetic.py`<br>`triad/docker_runner.py` | `is the engine flag default off`<br>`what is the diff-size cap`<br>`is a reproduction test required` |
| `triad/tests/test_phase1_guard_and_profiles.py` | `triad/guard.py`<br>`triad/profiles.py`<br>`triad/cli/doctor.py`<br>`triad/cli/profiles.py`<br>`triad/advisor_manager.py` | `are all metered API keys and base URLs stripped`<br>`does doctor --strict flag unknown billing`<br>`does profiles --check exit 2 on drift` |
| `triad/tests/test_phase2_routing_preview.py` | `triad/router.py`<br>`triad/capability_probe.py`<br>`triad/cli/dispatch.py`<br>`triad/advisors.json` | `do the §5.4 prompts land in canonical lanes`<br>`does probe failure fall back to CLI default`<br>`are disabled CLIs never selected` |
| `triad/tests/test_phase3_builder_dispatch.py` | `triad/dispatcher.py`<br>`triad/blind_review.py`<br>`triad/strikes.py`<br>`triad/cli/dispatch.py` | `how does builder containment ban --yolo`<br>`when does strike 2 stop tasks and log to decision_log` |
| `triad/tests/test_phase4_measurement_and_brief.py` | `triad/efficiency.py`<br>`triad/cli/efficiency.py`<br>`triad/cli/ledger.py`<br>`triad/prompt_rewriter.py`<br>`triad/advisor_manager.py` | `how do efficiency totals match the ledger`<br>`how are token sources labeled` |
| `triad/tests/test_phase5_pwa_integration.py` | `triad/server.py`<br>`triad/pwa/__init__.py`<br>`triad/pwa/index.html`<br>`triad/pwa/manifest.json` | `does the Triad server serve the installable PWA shell with strict CSP` |
| `triad/tests/test_verdicts.py` | `triad/verdicts.py`<br>`triad/blind_review.py`<br>`triad/server.py` | `how are risk classification, coverage manifests, and verdicts tested` |
| `triad/triad_engine.py` | `triad/advisor_manager.py`<br>`triad/intent_engine.py`<br>`bin/triad` | `where is the command surface defined`<br>`how does review dispatch to advisors`<br>`what does the engine do with a gate result` |
| `triad/ts_verify/__init__.py` | `triad/docker_runner.py`<br>`triad/ts_verify/Dockerfile`<br>`triad/ts_verify/verify-ts` | `how is TypeScript verified in a container`<br>`how is the exocortex-verify image tagged` |
| `triad/ts_verify/Dockerfile` | `triad/ts_verify/__init__.py`<br>`triad/ts_verify/verify-ts` | `what is inside the exocortex-verify image` |
| `triad/ts_verify/verify-ts` | `triad/ts_verify/__init__.py`<br>`triad/ts_verify/Dockerfile` | `how does verify-ts stage /work into tmpfs` |
| `triad/verdicts.py` | `docs/adr/0002-deterministic-risk-and-coverage-verdicts.md`<br>`triad/procutil.py`<br>`triad/blind_review.py`<br>`triad/protected_paths.txt` | `how are high-risk paths classified`<br>`how is a coverage limit manifest built`<br>`how are review verdicts resolved and persisted` |
| `triad/worktree.py` | `triad/patching.py`<br>`triad/cli/hook.py` | `how is an ephemeral worktree created`<br>`who cleans it up`<br>`why isolate rather than edit in place` |

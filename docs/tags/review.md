# Tag: `review`

[← index](../REPO_TAGS.md) · 26 files

| File | Links | Queries |
| --- | --- | --- |
| `docs/adr/0002-deterministic-risk-and-coverage-verdicts.md` | `GLOSSARY.md`<br>`triad/blind_review.py`<br>`triad/procutil.py`<br>`triad/protected_paths.txt` | `how are high-risk changes classified`<br>`what do verdict states mean`<br>`how are verdicts bound to code` |
| `docs/adr/0004-proof-based-adversarial-council.md` | `GLOSSARY.md`<br>`docs/adr/0002-deterministic-risk-and-coverage-verdicts.md`<br>`docs/adr/0003-execution-sandbox-boundary.md` | `how does the challenger and judge proof loop work`<br>`when is a defect proven` |
| `docs/ARCHITECTURE.md` | `GLOSSARY.md`<br>`docs/OPERATING_PARAMETERS.md`<br>`docs/adr/0001-split-decision-run-usage-records.md`<br>`triad/triad_engine.py`<br>`triad/guard.py`<br>`triad/server.py`<br>`docs/BLUEPRINT.md` | `how do the advisors talk to each other`<br>`what are the invariant rules`<br>`how is a prompt classified` |
| `docs/BLUEPRINT.md` | `docs/ARCHITECTURE.md`<br>`triad/competition.py`<br>`triad/circuit.py` | `what is the zero-token marginal cost design`<br>`how does dual-advisor consensus work`<br>`what is an ephemeral execution` |
| `docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md` | `GLOSSARY.md`<br>`docs/ZERO_PAYG_ROUTER_PROPOSAL.md`<br>`docs/ARCHITECTURE.md`<br>`docs/adr/0001-split-decision-run-usage-records.md`<br>`docs/adr/0002-deterministic-risk-and-coverage-verdicts.md`<br>`triad/procutil.py`<br>`triad/advisor_manager.py`<br>`triad/agent/runtime.py`<br>`triad/decision_log.py`<br>`triad/guard.py` | `what would make triad competitive`<br>`how are tokens measured and estimated`<br>`what are the known limits of context compaction` |
| `docs/TRIAD_UPGRADE_SPEC.md` | `docs/TRIAD_V34_UNIFICATION_SPEC.md`<br>`triad/cli/review.py` | `what does v3.4 change about reviews`<br>`how much are tokens meant to drop`<br>`what is the phase order` |
| `docs/TRIAD_V34_UNIFICATION_SPEC.md` | `docs/TRIAD_UPGRADE_SPEC.md`<br>`scripts/triad_unify_audit.py`<br>`docs/TRIAD_V34_MERGE_MAP.md` | `which spec wins when the two disagree`<br>`what evidence backs the plan`<br>`how do the two trees get unified` |
| `docs/ZERO_PAYG_ROUTER_PROPOSAL.md` | `triad/advisors.json`<br>`triad/advisor_manager.py`<br>`triad/cli/doctor.py`<br>`docs/TRIAD_V34_UNIFICATION_SPEC.md` | `how would zero-PAYG routing be enforced`<br>`what is the phased plan for adding new agent CLIs`<br>`what must be fixed before the router work starts` |
| `GLOSSARY.md` | `AGENTS.md`<br>`docs/OPERATING_PARAMETERS.md`<br>`docs/adr/0001-split-decision-run-usage-records.md`<br>`docs/adr/0002-deterministic-risk-and-coverage-verdicts.md` | `what do triad domain terms mean`<br>`difference between provider and role`<br>`what is a verdict or run journal` |
| `triad/blind_review.py` | `triad/dispatcher.py`<br>`triad/advisor_manager.py`<br>`triad/guard.py` | `how are blind cross-vendor reviewers selected`<br>`how is builder identity stripped from review prompts` |
| `triad/cli/gate.py` | `triad/notifier.py`<br>`triad/competition.py` | `what does the ground-truth gate verify`<br>`when is a phone notified`<br>`what blocks a commit` |
| `triad/cli/review.py` | `triad/intent_engine.py`<br>`triad/competition.py` | `what review modes exist`<br>`how do I consult an advisor from the shell`<br>`what does triage decide` |
| `triad/competition.py` | `triad/advisor_manager.py`<br>`triad/triad_engine.py` | `how do two advisors run at once`<br>`how is a structured synthesis built`<br>`what happens when both agree` |
| `triad/diff_paths.py` | `triad/verdicts.py`<br>`triad/egress.py` | `how are quoted git diff paths decoded`<br>`what happens to a diff header that cannot be parsed` |
| `triad/dispatcher.py` | `triad/router.py`<br>`triad/strikes.py`<br>`triad/blind_review.py`<br>`triad/worktree.py`<br>`triad/patching.py`<br>`triad/docker_runner.py` | `how does triad dispatch builders safely in isolated worktrees`<br>`how does apply-verified promote worktree diffs` |
| `triad/intent_engine.py` | `triad/cli/review.py`<br>`triad/triad_engine.py`<br>`docs/ARCHITECTURE.md` | `how is a prompt classified`<br>`what makes a task high stakes`<br>`when is it auto-adjudicated` |
| `triad/prompt_rewriter.py` | `triad/intent_engine.py`<br>`triad/prw.py` | `how is a rough prompt expanded`<br>`what does the rewriter add before a review` |
| `triad/tests/test_competition.py` | `triad/competition.py` | `how is concurrent dual-advisor output synthesised`<br>`what if one advisor fails` |
| `triad/tests/test_diff_bloat.py` | `triad/advisor_manager.py`<br>`triad/patching.py` | `how is diff bloat stripped`<br>`is stripping idempotent`<br>`how are docs classified` |
| `triad/tests/test_gitar_findings.py` | `triad/verdicts.py`<br>`triad/dispatcher.py`<br>`triad/triad_engine.py` | `which builder bypass flags are banned`<br>`which paths count as auth risk` |
| `triad/tests/test_phase3_builder_dispatch.py` | `triad/dispatcher.py`<br>`triad/blind_review.py`<br>`triad/strikes.py`<br>`triad/cli/dispatch.py` | `how does builder containment ban --yolo`<br>`when does strike 2 stop tasks and log to decision_log` |
| `triad/tests/test_prompt_rewriter.py` | `triad/prompt_rewriter.py` | `what does the rewriter add`<br>`are short prompts expanded` |
| `triad/tests/test_synthesis_trim.py` | `triad/competition.py` | `how are cited hunks extracted`<br>`what is trimmed from synthesis`<br>`what counts as unanimous` |
| `triad/tests/test_verdicts.py` | `triad/verdicts.py`<br>`triad/blind_review.py`<br>`triad/server.py` | `how are risk classification, coverage manifests, and verdicts tested` |
| `triad/triad_engine.py` | `triad/advisor_manager.py`<br>`triad/intent_engine.py`<br>`bin/triad` | `where is the command surface defined`<br>`how does review dispatch to advisors`<br>`what does the engine do with a gate result` |
| `triad/verdicts.py` | `docs/adr/0002-deterministic-risk-and-coverage-verdicts.md`<br>`triad/procutil.py`<br>`triad/blind_review.py`<br>`triad/protected_paths.txt` | `how are high-risk paths classified`<br>`how is a coverage limit manifest built`<br>`how are review verdicts resolved and persisted` |

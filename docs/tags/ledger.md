# Tag: `ledger`

[← index](../REPO_TAGS.md) · 13 files

| File | Links | Queries |
| --- | --- | --- |
| `docs/adr/0001-split-decision-run-usage-records.md` | `GLOSSARY.md`<br>`triad/decision_log.py`<br>`triad/efficiency.py` | `why are decision records separate from run journal and usage records`<br>`how does triad preserve foundry ledger interop` |
| `docs/TRIAD_HARNESS_ASSESSMENT_2026-12-08.md` | `GLOSSARY.md`<br>`docs/ZERO_PAYG_ROUTER_PROPOSAL.md`<br>`docs/ARCHITECTURE.md`<br>`docs/adr/0001-split-decision-run-usage-records.md`<br>`docs/adr/0002-deterministic-risk-and-coverage-verdicts.md`<br>`triad/procutil.py`<br>`triad/advisor_manager.py`<br>`triad/agent/runtime.py`<br>`triad/decision_log.py`<br>`triad/guard.py` | `what would make triad competitive`<br>`how are tokens measured and estimated`<br>`what are the known limits of context compaction` |
| `docs/ZERO_PAYG_ROUTER_PROPOSAL.md` | `triad/advisors.json`<br>`triad/advisor_manager.py`<br>`triad/cli/doctor.py`<br>`docs/TRIAD_V34_UNIFICATION_SPEC.md` | `how would zero-PAYG routing be enforced`<br>`what is the phased plan for adding new agent CLIs`<br>`what must be fixed before the router work starts` |
| `GLOSSARY.md` | `AGENTS.md`<br>`docs/OPERATING_PARAMETERS.md`<br>`docs/adr/0001-split-decision-run-usage-records.md`<br>`docs/adr/0002-deterministic-risk-and-coverage-verdicts.md` | `what do triad domain terms mean`<br>`difference between provider and role`<br>`what is a verdict or run journal` |
| `triad/cli/efficiency.py` | `triad/efficiency.py`<br>`triad/triad_engine.py` | `how do I inspect calls, success rate, strikes, cache hits, and tokens by advisor and lane` |
| `triad/cli/ledger.py` | `triad/efficiency.py`<br>`triad/triad_engine.py` | `how do I export state-dir JSONL call telemetry to LEDGER.md format` |
| `triad/decision_log.py` | `AGENTS.md`<br>`triad/claims.py` | `what was decided for this project and when`<br>`how do I append a decision`<br>`how do I read the last ten decisions` |
| `triad/efficiency.py` | `triad/advisor_manager.py`<br>`triad/strikes.py`<br>`triad/cli/efficiency.py`<br>`triad/cli/ledger.py` | `how does triad compute efficiency and token source breakdowns`<br>`how does triad export ledger entries` |
| `triad/strikes.py` | `triad/dispatcher.py`<br>`triad/decision_log.py`<br>`triad/paths.py` | `how are builder task strikes tracked`<br>`when does strike 2 write to decision log` |
| `triad/tests/test_decision_log.py` | `triad/decision_log.py` | `how is the decision log writer lock tested` |
| `triad/tests/test_phase3_builder_dispatch.py` | `triad/dispatcher.py`<br>`triad/blind_review.py`<br>`triad/strikes.py`<br>`triad/cli/dispatch.py` | `how does builder containment ban --yolo`<br>`when does strike 2 stop tasks and log to decision_log` |
| `triad/tests/test_phase4_measurement_and_brief.py` | `triad/efficiency.py`<br>`triad/cli/efficiency.py`<br>`triad/cli/ledger.py`<br>`triad/prompt_rewriter.py`<br>`triad/advisor_manager.py` | `how do efficiency totals match the ledger`<br>`how are token sources labeled` |
| `triad/tests/test_phase5_pwa_integration.py` | `triad/server.py`<br>`triad/pwa/__init__.py`<br>`triad/pwa/index.html`<br>`triad/pwa/manifest.json` | `does the Triad server serve the installable PWA shell with strict CSP` |

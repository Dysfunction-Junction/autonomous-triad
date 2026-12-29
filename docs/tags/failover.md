# Tag: `failover`

[← index](../REPO_TAGS.md) · 12 files

| File | Links | Queries |
| --- | --- | --- |
| `docs/archive/2026-12-21-multi-host-claude-routing-note.md` | `triad/advisors.json`<br>`triad/advisor_manager.py`<br>`triad/circuit.py`<br>`triad/guard.py`<br>`triad/competition.py`<br>`triad/procutil.py`<br>`docs/ZERO_PAYG_ROUTER_PROPOSAL.md`<br>`skills/claude-advisor/advisor.py` | `how to route Claude across multiple subscription hosts before cross-family failover`<br>`how to separate model family from host CLI seat`<br>`why multi-host Claude routing still fails on shared quota pools or breaker granularity`<br>`why advisor.py hangs on --diff-file in non-TTY shell` |
| `docs/archive/HERMES_HANDOFF_2026-10-02.md` | `triad/circuit.py`<br>`docs/ARCHITECTURE.md` | `what shipped in the circuit breaker and bench env work`<br>`which branch landed it` |
| `docs/BLUEPRINT.md` | `docs/ARCHITECTURE.md`<br>`triad/competition.py`<br>`triad/circuit.py` | `what is the zero-token marginal cost design`<br>`how does dual-advisor consensus work`<br>`what is an ephemeral execution` |
| `skills/claude-advisor/advisor.py` | `triad/advisor_manager.py`<br>`triad/competition.py`<br>`skills/claude-advisor/SKILL.md` | `how does the bridge pick claude or codex`<br>`what happens at the claude session limit`<br>`how is the failover made free` |
| `triad/advisor_manager.py` | `triad/advisors.json`<br>`triad/circuit.py`<br>`triad/triad_engine.py` | `which advisor runs for this task`<br>`how does the cascade order work`<br>`what happens when an advisor is unhealthy`<br>`how is a free tier preferred` |
| `triad/agent/runtime.py` | `triad/agent/router.py`<br>`triad/agent/tools.py` | `how does the waterfall fall through`<br>`what happens when a tier is exhausted`<br>`how is a turn executed` |
| `triad/circuit.py` | `triad/advisor_manager.py` | `when is an advisor marked unhealthy`<br>`how long does the breaker stay open`<br>`what does auto-failover skip` |
| `triad/cli/doctor.py` | `triad/circuit.py`<br>`triad/nous_bridge.py`<br>`scripts/verify.ps1` | `what does triad doctor check`<br>`how do I see projected cost`<br>`which advisors are unhealthy` |
| `triad/strikes.py` | `triad/dispatcher.py`<br>`triad/decision_log.py`<br>`triad/paths.py` | `how are builder task strikes tracked`<br>`when does strike 2 write to decision log` |
| `triad/tests/test_advisor_manager.py` | `triad/advisor_manager.py` | `what does the advisor manager guarantee`<br>`which failover paths are covered` |
| `triad/tests/test_circuit.py` | `triad/circuit.py` | `when does the breaker open and close`<br>`what is skipped while open` |
| `triad/tests/test_multihost_routing.py` | `triad/advisor_manager.py`<br>`triad/circuit.py`<br>`triad/competition.py`<br>`triad/guard.py` | `where are multi-host routing acceptance tests` |

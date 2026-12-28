# Tag: `agent`

[← index](../REPO_TAGS.md) · 11 files

| File | Links | Queries |
| --- | --- | --- |
| `bin/tr.cmd` | `bin/tr.ps1`<br>`triad/agent/cli.py` | `how do I start the agent from cmd`<br>`what happens when the engine is missing` |
| `bin/tr.ps1` | `triad/agent/cli.py`<br>`bin/triad.ps1` | `how do I start the agent REPL on windows`<br>`how does it resolve the repo` |
| `docs/adr/0005-hybrid-compaction-checkpoints.md` | `GLOSSARY.md`<br>`triad/agent/runtime.py`<br>`docs/OPERATING_PARAMETERS.md` | `how does long-chat compaction work without losing rules`<br>`what is a hybrid checkpoint` |
| `docs/archive/HERMES_HANDOFF_2026-10-27.md` | `triad/agent/router.py`<br>`triad/agent/runtime.py`<br>`docs/ARCHITECTURE.md` | `when did the agent stop using ollama`<br>`what does RouteLLM classify`<br>`which advisor signed off` |
| `triad/agent/__init__.py` | `triad/agent/cli.py`<br>`triad/agent/router.py` | `what is the agent waterfall`<br>`which tiers are available with no spend` |
| `triad/agent/cli.py` | `triad/agent/runtime.py`<br>`bin/tr.cmd` | `how do I start the agent REPL`<br>`what does a single-shot run do` |
| `triad/agent/router.py` | `triad/agent/tracker.py`<br>`triad/agent/runtime.py` | `how is a model chosen for this turn`<br>`what is the adaptive threshold`<br>`how is difficulty classified` |
| `triad/agent/runtime.py` | `triad/agent/router.py`<br>`triad/agent/tools.py` | `how does the waterfall fall through`<br>`what happens when a tier is exhausted`<br>`how is a turn executed` |
| `triad/agent/tools.py` | `triad/agent/runtime.py` | `which workspace tools can the agent call`<br>`what does the shell tool refuse to do` |
| `triad/agent/tracker.py` | `triad/agent/router.py` | `how is the quota window tracked`<br>`when does a tier count as used up` |
| `triad/tests/test_agent.py` | `triad/agent/router.py`<br>`triad/agent/runtime.py` | `how is routing tested`<br>`is quota tracking covered` |

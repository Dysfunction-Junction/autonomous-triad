# Tag: `worktree`

[← index](../REPO_TAGS.md) · 12 files

| File | Links | Queries |
| --- | --- | --- |
| `docs/adr/0003-execution-sandbox-boundary.md` | `triad/worktree.py`<br>`triad/dispatcher.py`<br>`docs/adr/0004-proof-based-adversarial-council.md` | `why is a git worktree not a security sandbox`<br>`what is required before running challenger snippets` |
| `docs/ENGINEERING_STANDARD.md` | `docs/OPERATING_PARAMETERS.md`<br>`docs/adr/0001-split-decision-run-usage-records.md`<br>`AGENTS.md` | `what must every repository have`<br>`when is a change done`<br>`where do decisions and handoffs go`<br>`when do I delete a worktree` |
| `triad/agent/tools.py` | `triad/agent/runtime.py` | `which workspace tools can the agent call`<br>`what does the shell tool refuse to do` |
| `triad/cli/hook.py` | `triad/worktree.py`<br>`triad/cli/mesh.py` | `how do I install the pre-commit hook`<br>`what does the hook run`<br>`how does self-healing apply a fix` |
| `triad/dispatcher.py` | `triad/router.py`<br>`triad/strikes.py`<br>`triad/blind_review.py`<br>`triad/worktree.py`<br>`triad/patching.py`<br>`triad/docker_runner.py` | `how does triad dispatch builders safely in isolated worktrees`<br>`how does apply-verified promote worktree diffs` |
| `triad/gc.py` | `triad/worktree.py` | `how are stale temp artifacts cleaned`<br>`how are dead worktrees pruned` |
| `triad/patching.py` | `triad/worktree.py`<br>`triad/triad_engine.py` | `how is a patch applied and rolled back`<br>`what is a tree snapshot`<br>`how is the working tree fingerprinted` |
| `triad/tests/_isolated_repo.py` | `triad/tests/test_worktree.py`<br>`triad/worktree.py` | `which repository do worktree tests run against`<br>`why do the tests use a throwaway git repo`<br>`how are test worktrees kept off the developer checkout` |
| `triad/tests/test_hook.py` | `triad/cli/hook.py`<br>`triad/worktree.py`<br>`triad/triad_engine.py` | `how are git hooks and isolated worktrees tested` |
| `triad/tests/test_phase3_builder_dispatch.py` | `triad/dispatcher.py`<br>`triad/blind_review.py`<br>`triad/strikes.py`<br>`triad/cli/dispatch.py` | `how does builder containment ban --yolo`<br>`when does strike 2 stop tasks and log to decision_log` |
| `triad/tests/test_worktree.py` | `triad/worktree.py` | `how is isolation tested`<br>`is cleanup asserted` |
| `triad/worktree.py` | `triad/patching.py`<br>`triad/cli/hook.py` | `how is an ephemeral worktree created`<br>`who cleans it up`<br>`why isolate rather than edit in place` |

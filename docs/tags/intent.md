# Tag: `intent`

[← index](../REPO_TAGS.md) · 6 files

| File | Links | Queries |
| --- | --- | --- |
| `triad/intent_engine.py` | `triad/cli/review.py`<br>`triad/triad_engine.py`<br>`docs/ARCHITECTURE.md` | `how is a prompt classified`<br>`what makes a task high stakes`<br>`when is it auto-adjudicated` |
| `triad/prompt_rewriter.py` | `triad/intent_engine.py`<br>`triad/prw.py` | `how is a rough prompt expanded`<br>`what does the rewriter add before a review` |
| `triad/prw.py` | `triad/prompt_rewriter.py` | `what does prw do`<br>`how do I expand a rough prompt from the shell` |
| `triad/router.py` | `triad/intent_engine.py`<br>`triad/advisor_manager.py`<br>`triad/capability_probe.py`<br>`triad/guard.py` | `how does canonical lane routing work`<br>`how is Claude quota preserved`<br>`how does triad dispatch select a route` |
| `triad/tests/test_intent_engine.py` | `triad/intent_engine.py` | `which classifications are covered`<br>`how are high-stakes prompts detected` |
| `triad/tests/test_prompt_rewriter.py` | `triad/prompt_rewriter.py` | `what does the rewriter add`<br>`are short prompts expanded` |

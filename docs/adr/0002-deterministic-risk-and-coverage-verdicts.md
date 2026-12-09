# 0002. Deterministic Risk Classification and Coverage-Bound Verdicts

**Tags:** review, verification, protocol-contract, routing
**Links:** GLOSSARY.md, triad/blind_review.py, triad/procutil.py, triad/protected_paths.txt
**Queries:** "how are high-risk changes classified", "what do verdict states mean", "how are verdicts bound to code"

Status: proposed (depends on ADR 0003 for HMAC key isolation)

LLMs cannot reliably self-certify risk or claim "100% inspected" when diffs are truncated. The harness itself must own risk classification deterministically by path and pattern (auth, migrations, CI, hooks, `triad/advisors.json`, and `triad/protected_paths.txt` are always high-risk) and build the coverage inventory.

**Verdict** states are explicit: `APPROVED`, `APPROVED_WITH_LIMITS` (persisted for routine truncated reviews with a **Coverage Limit** manifest covering deletions, modes, binaries, generated files, and submodules), `INCONCLUSIVE` (never approve when coverage or budget fails on high-risk work), and `REJECTED`. High-risk Verdicts bind to repo, base SHA, full candidate tree (`git write-tree` including untracked files and modes), requirement/policy revision, coverage manifest, and proof artifact, stored outside the worktree with HMAC protection and re-verified at apply time.

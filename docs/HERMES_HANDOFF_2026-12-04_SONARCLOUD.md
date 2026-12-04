# Autonomous Triad SonarCloud audit handoff
**Tags:** verification, triage
**Links:** README.md, docs/REPO_KNOWLEDGE.md
**Queries:** "what did SonarCloud find in Autonomous Triad", "which Triad SonarCloud issues are highest priority"

Snapshot from 2026-12-04T07:09:34+0000 for canonical `master` at `9bd399a415db`. [Open the SonarCloud issues](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad).

Reviewed 67 open issues across 19 rules. SonarCloud reports 37 vulnerability findings, 5 bugs, 25 code smells, and 0 security hotspots. The quality gate API returned `NONE`.

Priority uses Sonar impact labels. Legacy labels are 8 Blocker, 2 Critical, 54 Major, and 3 Minor. Eight legacy Major CLI path findings have High impact.

The Exocortex vendor commit touches the same eight Triad blocker locations. Each canonical finding is still open at the scan revision above. The issue inventory below records the audit baseline. [Exocortex vendor diff](https://github.com/Dysfunction-Junction/sovereign-exocortex/commit/44e50190bfc6f149d300ff91aa760bd650a70cb2).

## Blocker (8)

### Validate teardown paths at the filesystem boundary (4)

The manifest paths already receive lexical containment and linked-ancestor checks. Preserve the behavior that unlinks a junction itself, validate the resolved parent under the dependency root before every mutation, and keep the path on native filesystem APIs. Review ancestor replacement during teardown. The vendor change is a starting point.

- [`triad/worktree.py:918`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/worktree.py#L918) · `pythonsecurity:S2083` · [`AaI_49JLPrHEDciaKWxv`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JLPrHEDciaKWxv)
- [`triad/worktree.py:922`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/worktree.py#L922) · `pythonsecurity:S2083` · [`AaI_49JLPrHEDciaKWxw`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JLPrHEDciaKWxw)
- [`triad/worktree.py:927`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/worktree.py#L927) · `pythonsecurity:S2083` · [`AaI_49JLPrHEDciaKWxx`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JLPrHEDciaKWxx)
- [`triad/worktree.py:932`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/worktree.py#L932) · `pythonsecurity:S2083` · [`AaI_49JLPrHEDciaKWxy`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JLPrHEDciaKWxy)

### Authenticate the saved hook target (1)

A backup sidecar supplies the symlink target. The vendor change checks control characters and the temporary link parent. Verify the sidecar is a trusted regular file and protect its target against tampering while preserving supported external hook targets.

- [`triad/cli/hook.py:467`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/cli/hook.py#L467) · `pythonsecurity:S2083` · [`AaI_49IqPrHEDciaKWxh`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IqPrHEDciaKWxh)

### Harden JSON responses (1)

The handler already sends a JSON content type. Carry over JSON-safe escaping and the nosniff header, and verify the parsed response and Content-Length stay compatible.

- [`triad/server.py:675`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/server.py#L675) · `pythonsecurity:S5131` · [`AaI_49I9PrHEDciaKWxq`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49I9PrHEDciaKWxq)

### Consolidate successful CLI exits (2)

Both handlers print different messages and always exit successfully. Use one success return and preserve output in both branches.

- [`triad/claims.py:569`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/claims.py#L569) · `python:S3516` · [`AaI_49JfPrHEDciaKWx7`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JfPrHEDciaKWx7)
- [`triad/decision_log.py:360`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/decision_log.py#L360) · `python:S3516` · [`AaI_49IYPrHEDciaKWxa`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IYPrHEDciaKWxa)


## High (10)

### Enforce allowed paths where automation supplies CLI arguments (8)

These eight findings share explicit caller-selected inputs and outputs. Preserve operator CLI behavior. Validate and scope agent-provided paths at the automation boundary. For output paths, protect existing files and account for symlinks and junctions.

- [`skills/claude-advisor/advisor.py:352`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/skills/claude-advisor/advisor.py#L352) · `pythonsecurity:S8707` · [`AaI_49JpPrHEDciaKWyH`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JpPrHEDciaKWyH)
- [`triad/bench/run_bench.py:320`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/bench/run_bench.py#L320) · `pythonsecurity:S8707` · [`AaI_49GnPrHEDciaKWxO`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49GnPrHEDciaKWxO)
- [`triad/bench/swebench_runner.py:81`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/bench/swebench_runner.py#L81) · `pythonsecurity:S8707` · [`AaI_49H-PrHEDciaKWxV`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49H-PrHEDciaKWxV)
- [`triad/bench/swebench_runner.py:1354`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/bench/swebench_runner.py#L1354) · `pythonsecurity:S8707` · [`AaI_49H-PrHEDciaKWxW`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49H-PrHEDciaKWxW)
- [`triad/prw.py:73`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/prw.py#L73) · `pythonsecurity:S8707` · [`AaI_49IjPrHEDciaKWxf`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IjPrHEDciaKWxf)
- [`triad/repo_index.py:416`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/repo_index.py#L416) · `pythonsecurity:S8707` · [`AaI_49IzPrHEDciaKWxk`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IzPrHEDciaKWxk)
- [`triad/repo_index.py:440`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/repo_index.py#L440) · `pythonsecurity:S8707` · [`AaI_49IzPrHEDciaKWxl`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IzPrHEDciaKWxl)
- [`triad/repo_index.py:445`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/repo_index.py#L445) · `pythonsecurity:S8707` · [`AaI_49IzPrHEDciaKWxm`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IzPrHEDciaKWxm)

### Use Git to compute blob IDs (1)

The digest is used for Git object lookup, with original bytes and an LF-normalized variant. Preserve object-format compatibility with Git hash-object or record why this is a Git identifier.

- [`scripts/triad_unify_audit.py:284`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/scripts/triad_unify_audit.py#L284) · `python:S4790` · [`AaI_49JhPrHEDciaKWx8`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JhPrHEDciaKWx8)

### Make slug sort order explicit (1)

The sort operates on string slugs. Preserve the current deterministic string order with an explicit string comparator if resolving the alert.

- [`scripts/repo-tags.mjs:169`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/scripts/repo-tags.mjs#L169) · `javascript:S2871` · [`AaI_49JmPrHEDciaKWyD`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JmPrHEDciaKWyD)


## Medium (46)

### Remove the shell fallback in teardown (1)

The Windows fallback passes a manifest-derived path to cmd.exe. Use native removal and preserve the existing fail-closed behavior when a junction remains.

- [`triad/worktree.py:920`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/worktree.py#L920) · `pythonsecurity:S6350` · [`AaI_49JLPrHEDciaKWxz`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JLPrHEDciaKWxz)

### Apply teardown containment before filesystem probes (6)

Five findings trace manifest data to filesystem probes. Handle them together with the blocker teardown changes and verify junction-aware containment.

- [`triad/worktree.py:230`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/worktree.py#L230) · `pythonsecurity:S6549` · [`AaI_49JLPrHEDciaKWx5`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JLPrHEDciaKWx5)
- [`triad/worktree.py:235`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/worktree.py#L235) · `pythonsecurity:S6549` · [`AaI_49JLPrHEDciaKWx4`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JLPrHEDciaKWx4)
- [`triad/worktree.py:893`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/worktree.py#L893) · `pythonsecurity:S6549` · [`AaI_49JLPrHEDciaKWx0`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JLPrHEDciaKWx0)
- [`triad/worktree.py:916`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/worktree.py#L916) · `pythonsecurity:S6549` · [`AaI_49JLPrHEDciaKWx1`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JLPrHEDciaKWx1)
- [`triad/worktree.py:926`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/worktree.py#L926) · `pythonsecurity:S6549` · [`AaI_49JLPrHEDciaKWx2`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JLPrHEDciaKWx2)
- [`triad/worktree.py:928`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/worktree.py#L928) · `pythonsecurity:S6549` · [`AaI_49JLPrHEDciaKWx3`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JLPrHEDciaKWx3)

### Verify the repo allowlist at the HTTP boundary (1)

The handler checks allowed roots before isdir and checks the Git root again afterward. Canonicalization precedes the initial check. Verify outside paths and aliases produce consistent responses, then reassess the scanner trace.

- [`triad/server.py:164`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/server.py#L164) · `pythonsecurity:S6549` · [`AaI_49I9PrHEDciaKWxr`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49I9PrHEDciaKWxr)

### Validate dataset identifiers used by Git (1)

The runner builds a Git invocation from a fixture repository, revision, and relative path. Validate dataset identifiers before lookup, preserving the local bare-cache-first behavior.

- [`triad/bench/swebench_runner.py:511`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/bench/swebench_runner.py#L511) · `pythonsecurity:S6350` · [`AaI_49H-PrHEDciaKWxT`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49H-PrHEDciaKWxT)

### Constrain benchmark file fetches (1)

The fallback uses a fixed GitHub host with dataset-derived URL path parts. Validate the repository and revision, encode path segments, and keep cache hits hermetic.

- [`triad/bench/swebench_runner.py:535`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/bench/swebench_runner.py#L535) · `pythonsecurity:S7044` · [`AaI_49H-PrHEDciaKWxU`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49H-PrHEDciaKWxU)

### Review uv source builds in CI (5)

One locked sync and four run steps are flagged. Determine which dependencies need a source build, then make the source-build policy explicit without breaking the local project install.

- [`.github/workflows/ci.yml:35`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/.github/workflows/ci.yml#L35) · `githubactions:S8541` · [`AaI_49JrPrHEDciaKWyI`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JrPrHEDciaKWyI)
- [`.github/workflows/ci.yml:38`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/.github/workflows/ci.yml#L38) · `githubactions:S8541` · [`AaI_49JrPrHEDciaKWyJ`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JrPrHEDciaKWyJ)
- [`.github/workflows/ci.yml:41`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/.github/workflows/ci.yml#L41) · `githubactions:S8541` · [`AaI_49JrPrHEDciaKWyL`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JrPrHEDciaKWyL)
- [`.github/workflows/ci.yml:44`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/.github/workflows/ci.yml#L44) · `githubactions:S8541` · [`AaI_49JrPrHEDciaKWyN`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JrPrHEDciaKWyN)
- [`.github/workflows/ci.yml:47`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/.github/workflows/ci.yml#L47) · `githubactions:S8541` · [`AaI_49JrPrHEDciaKWyP`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JrPrHEDciaKWyP)

### Reuse the locked CI environment (4)

uv sync already uses --locked. Run the four installed tools without re-syncing or use locked execution so the environment cannot be silently re-resolved.

- [`.github/workflows/ci.yml:38`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/.github/workflows/ci.yml#L38) · `githubactions:S8544` · [`AaI_49JrPrHEDciaKWyK`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JrPrHEDciaKWyK)
- [`.github/workflows/ci.yml:41`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/.github/workflows/ci.yml#L41) · `githubactions:S8544` · [`AaI_49JrPrHEDciaKWyM`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JrPrHEDciaKWyM)
- [`.github/workflows/ci.yml:44`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/.github/workflows/ci.yml#L44) · `githubactions:S8544` · [`AaI_49JrPrHEDciaKWyO`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JrPrHEDciaKWyO)
- [`.github/workflows/ci.yml:47`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/.github/workflows/ci.yml#L47) · `githubactions:S8544` · [`AaI_49JrPrHEDciaKWyQ`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JrPrHEDciaKWyQ)

### Clarify verdict-section boundary precedence (1)

Keep both next-section and end-of-input behavior covered when restructuring the expression.

- [`triad/competition.py:338`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/competition.py#L338) · `python:S5850` · [`AaI_49JCPrHEDciaKWxs`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JCPrHEDciaKWxs)

### Simplify redundant diff header branches (2)

Both a/ and b/ literal branches are covered by the non-whitespace token alternative. Keep valid diff paths and /dev/null behavior.

- [`triad/intent_engine.py:51`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/intent_engine.py#L51) · `python:S5855` · [`AaI_49IiPrHEDciaKWxd`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IiPrHEDciaKWxd)
- [`triad/intent_engine.py:51`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/intent_engine.py#L51) · `python:S5855` · [`AaI_49IiPrHEDciaKWxe`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IiPrHEDciaKWxe)

### Remove the identical conditional branches (1)

Both branches return target. Preserve the existing path scope handling.

- [`scripts/repo-tags.mjs:229`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/scripts/repo-tags.mjs#L229) · `javascript:S3923` · [`AaI_49JmPrHEDciaKWyE`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JmPrHEDciaKWyE)

### Make the 23 flagged regex call sites linear (23)

Handle Python and JavaScript by parser family. Prioritize model-output parsing, secret redaction, and generated diffs. Use bounded, line-oriented parsing where practical and verify existing accepted formats and long-input behavior.

- [`scripts/repo-tags.mjs:67`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/scripts/repo-tags.mjs#L67) · `javascript:S8786` · [`AaI_49JmPrHEDciaKWx9`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JmPrHEDciaKWx9)
- [`scripts/repo-tags.mjs:82`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/scripts/repo-tags.mjs#L82) · `javascript:S8786` · [`AaI_49JmPrHEDciaKWx_`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JmPrHEDciaKWx_)
- [`scripts/repo-tags.mjs:84`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/scripts/repo-tags.mjs#L84) · `javascript:S8786` · [`AaI_49JmPrHEDciaKWyA`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JmPrHEDciaKWyA)
- [`scripts/repo-tags.mjs:91`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/scripts/repo-tags.mjs#L91) · `javascript:S8786` · [`AaI_49JmPrHEDciaKWyB`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JmPrHEDciaKWyB)
- [`scripts/repo-tags.mjs:116`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/scripts/repo-tags.mjs#L116) · `javascript:S8786` · [`AaI_49JmPrHEDciaKWyC`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JmPrHEDciaKWyC)
- [`scripts/repo-tags.mjs:233`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/scripts/repo-tags.mjs#L233) · `javascript:S8786` · [`AaI_49JmPrHEDciaKWyF`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JmPrHEDciaKWyF)
- [`scripts/repo-tags.mjs:382`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/scripts/repo-tags.mjs#L382) · `javascript:S8786` · [`AaI_49JmPrHEDciaKWyG`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JmPrHEDciaKWyG)
- [`triad/agent/runtime.py:335`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/agent/runtime.py#L335) · `python:S8786` · [`AaI_49IcPrHEDciaKWxb`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IcPrHEDciaKWxb)
- [`triad/bench/swebench_runner.py:182`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/bench/swebench_runner.py#L182) · `python:S8786` · [`AaI_49H-PrHEDciaKWxP`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49H-PrHEDciaKWxP)
- [`triad/bench/swebench_runner.py:391`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/bench/swebench_runner.py#L391) · `python:S8786` · [`AaI_49H-PrHEDciaKWxQ`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49H-PrHEDciaKWxQ)
- [`triad/bench/swebench_runner.py:402`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/bench/swebench_runner.py#L402) · `python:S8786` · [`AaI_49H-PrHEDciaKWxR`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49H-PrHEDciaKWxR)
- [`triad/bench/swebench_runner.py:447`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/bench/swebench_runner.py#L447) · `python:S8786` · [`AaI_49H-PrHEDciaKWxS`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49H-PrHEDciaKWxS)
- [`triad/cli/review.py:94`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/cli/review.py#L94) · `python:S8786` · [`AaI_49ImPrHEDciaKWxg`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49ImPrHEDciaKWxg)
- [`triad/competition.py:346`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/competition.py#L346) · `python:S8786` · [`AaI_49JDPrHEDciaKWxt`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JDPrHEDciaKWxt)
- [`triad/competition.py:372`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/competition.py#L372) · `python:S8786` · [`AaI_49JDPrHEDciaKWxu`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JDPrHEDciaKWxu)
- [`triad/egress.py:77`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/egress.py#L77) · `python:S8786` · [`AaI_49I0PrHEDciaKWxn`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49I0PrHEDciaKWxn)
- [`triad/egress.py:85`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/egress.py#L85) · `python:S8786` · [`AaI_49I0PrHEDciaKWxo`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49I0PrHEDciaKWxo)
- [`triad/intent_engine.py:49`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/intent_engine.py#L49) · `python:S8786` · [`AaI_49IiPrHEDciaKWxc`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IiPrHEDciaKWxc)
- [`triad/patching.py:54`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/patching.py#L54) · `python:S8786` · [`AaI_49JaPrHEDciaKWx6`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JaPrHEDciaKWx6)
- [`triad/prompt_rewriter.py:135`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/prompt_rewriter.py#L135) · `python:S8786` · [`AaI_49IvPrHEDciaKWxi`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IvPrHEDciaKWxi)
- [`triad/repo_index.py:50`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/repo_index.py#L50) · `python:S8786` · [`AaI_49IzPrHEDciaKWxj`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IzPrHEDciaKWxj)
- [`triad/triad_engine.py:1321`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/triad_engine.py#L1321) · `python:S8786` · [`AaI_49IWPrHEDciaKWxY`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IWPrHEDciaKWxY)
- [`triad/triad_engine.py:1401`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/triad_engine.py#L1401) · `python:S8786` · [`AaI_49IWPrHEDciaKWxZ`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IWPrHEDciaKWxZ)


## Low (3)

### Review the verifier container user (1)

The image defaults to root. Run unprivileged where feasible, verifying installed dependencies, the runtime worktree mount, and tmpfs access.

- [`triad/ts_verify/Dockerfile:12`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/ts_verify/Dockerfile#L12) · `docker:S6471` · [`AaI_49IEPrHEDciaKWxX`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49IEPrHEDciaKWxX)

### Use a trusted Git executable for the tags script (1)

The script invokes git via PATH. Pin executable resolution if this script runs in an automation context with untrusted PATH entries.

- [`scripts/repo-tags.mjs:74`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/scripts/repo-tags.mjs#L74) · `javascript:S4036` · [`AaI_49JmPrHEDciaKWx-`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49JmPrHEDciaKWx-)

### Verify Triad HTTP deployment boundaries (1)

The server defaults to loopback and requires a token unless insecure dev is enabled. Verify listeners and terminate TLS for any non-loopback network exposure.

- [`triad/server.py:1500`](https://github.com/Dysfunction-Junction/autonomous-triad/blob/9bd399a415dbf50a7b7d034e75f6178cb440682a/triad/server.py#L1500) · `python:S5332` · [`AaI_49I9PrHEDciaKWxp`](https://sonarcloud.io/project/issues?id=Dysfunction-Junction_autonomous-triad&open=AaI_49I9PrHEDciaKWxp)

## Verification

- Confirmed the analysis revision matches local `HEAD` and each issue identifies a tracked source location in that revision.
- Matched all 67 unique issue IDs against the SonarCloud response and ordered them by impact severity.
- Started remediation planning with the worktree and hook trust boundaries. The next scan is the source of truth for closures.

## Remediation

- [x] Applied the blocker, high, medium, and low rule fixes to canonical Triad, preserving the baseline inventory above.
- [x] Ran the full suite with a fresh temporary directory. All 678 tests and 90 subtests passed, with 12 skips.
- [x] Reran 31 focused tests after the advisory corrections to the hook, worktree, and server.
- [x] Verified the tag audit and compared every touched Python file against baseline Ruff findings. No new Ruff findings were introduced.
- [x] Matched the first rescan at 9b87a98 against all 67 original issue IDs. It closed 62 and surfaced 282 additional findings.
- [x] Followed up on the original hook, JSON, tag parser, and egress alerts and passed 35 focused tests.
- [x] Verified SonarCloud at ea1a233. It closed both remaining Blockers and 66 of the original 67 issues. The only original open issue is S5332 (Low), for the IPv4 loopback HTTP listener. Remote access uses a TLS reverse proxy.
- [ ] The refreshed report contains 281 other findings and the quality gate remains red.
- [ ] A separate baseline problem remains in the repo-wide lint and compile checks. `triad/metrics.py` contains unfenced prose at the scanned revision.

Automation callers can set `TRIAD_CLI_PATH_ROOT` to constrain their CLI file arguments. For non-default Git installations, set `TRIAD_GIT_PATH` to the absolute Git executable. External access to the loopback-only Triad HTTP listener requires a TLS reverse proxy.

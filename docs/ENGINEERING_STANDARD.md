# Engineering Standard

**Tags:** ops-runbook, verification, worktree
**Links:** docs/OPERATING_PARAMETERS.md, docs/adr/0001-split-decision-run-usage-records.md, AGENTS.md
**Queries:** "what must every repository have", "when is a change done", "where do decisions and handoffs go", "when do I delete a worktree"

**Adopted:** 2026-12-25
**Applies to:** every active repository in this ecosystem, and every agent that changes one.

`OPERATING_PARAMETERS.md` says how an agent behaves. This file says what good work leaves behind. It is short on purpose: a rule that nobody checks is not a standard.

---

## 1. Every active repository has

1. **A README that is true today.** It says what the project is, its status, how to run it and how to test it. A stranger can follow it. When behavior changes, the README changes in the same pull request.
2. **One command that proves it works.** Type check, lint and tests, written in the README. It passes on the default branch.
3. **An automatic run of that command** on every pull request, where the hosting plan allows it. Where it does not, the same command runs locally before every merge, and the pull request says so with the result.
4. **`AGENTS.md`** with the few rules that are special to that repository. Shared rules are linked, not copied.
5. **No secrets in history.** Example settings live in `.env.example`. Secret scanning and push protection are on for public repositories.
6. **An honest state.** A repository is active, retired or archived, and its README says which. Retired repositories are archived on the host, so nobody mistakes them for live ones.

## 2. Every change

1. **Solves one problem**, on its own branch, in a pull request small enough to review in one sitting.
2. **Explains why.** The code shows what changed. The commit message says why.
3. **Carries its proof.** Changed behavior has a test that fails without the change. The pull request lists what was run, and what was not.
4. **Can be undone.** Anything that touches stored data, permissions, payments or production names its rollback step before it ships.
5. **Is watched after release.** Merged code can still be undeployed, and deployed code can still be broken. One real check in production closes the work.

## 3. One home for each kind of knowledge

| Knowledge | Home |
| --- | --- |
| What it is and how to use it | `README.md` |
| How it is built, and what must never break | `docs/ARCHITECTURE.md` |
| A decision that is expensive to reverse | `docs/adr/NNNN-title.md`: context, decision, consequences |
| Who changed what, and why | the decision ledger and the commit |
| Work in progress | the issue or the queue file, never both |
| A dated handoff, audit or plan | `docs/`, then `docs/archive/` once its work is finished |

The root of a repository holds only what tools require there, plus the README, the license and the agent rules. Dated reports do not live in the root.

## 4. Finish and clean up

1. **Finish before you start.** Few open fronts, each one closed completely.
2. **A merged branch is deleted**, together with its worktree. Check the worktree for uncommitted and untracked files first.
3. **A failing or switched-off check on the default branch is the first job**, because it hides every later failure.
4. **A repeated mistake becomes a check.** The second time something goes wrong, add a test or a script. Do not add another reminder.

## 5. What not to add

Add process only when it prevents a real problem that has happened. For a repository with one owner, a changelog, a code-owners file, a contribution guide and issue templates are usually decoration. Prefer fewer moving parts, clear evidence and an easy way back.

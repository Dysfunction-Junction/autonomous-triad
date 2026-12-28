# Engineering Standard

**Tags:** ops-runbook, verification, worktree
**Links:** docs/OPERATING_PARAMETERS.md, docs/adr/0001-split-decision-run-usage-records.md, AGENTS.md
**Queries:** "what must every repository have", "when is a change done", "where do decisions and handoffs go", "when do I delete a worktree"

**Adopted:** 2026-12-25
**Applies to:** every active repository in this ecosystem, and every agent that changes one.

`OPERATING_PARAMETERS.md` says how an agent behaves. This file says what good work leaves behind. It is short on purpose: a rule that nobody checks is not a standard.

This is the default for all work since 2026-12-27; nobody has to ask for it. It never grants approval: merging to `main`/`master`, deploying, deleting data and archiving a repository still need the owner's yes. A repository's own `AGENTS.md` and the owner's direct rules win where they are stricter or more specific. Apply it to what the task touches; do not start a cleanup nobody asked for.

---

## 1. Every active repository has

1. **A README that is true today.** It says what the project is, its status, how to run it and how to test it. A stranger can follow it. When behavior changes, the README changes in the same pull request.
2. **One command that proves it works.** Type check, lint and tests, written in the README. It passes on the default branch.
3. **An automatic run of that command** on every pull request, where the hosting plan allows it. Where it does not, the same command runs locally before every merge, and the pull request says so with the result. The workflow has read-only permissions, actions pinned to a commit, a time limit, and also runs on the default branch.
4. **`AGENTS.md`** with the few rules that are special to that repository. Shared rules are linked, not copied.
5. **No secrets in history.** Example settings live in `.env.example`. Secret scanning and push protection are on for public repositories.
6. **An honest state.** A repository is active, retired or archived, and its README says which. Retired repositories are archived on the host, so nobody mistakes them for live ones.

## 2. Every change

1. **Solves one problem**, on its own branch, in a pull request small enough to review in one sitting.
2. **Explains why.** The code shows what changed. The commit message says why.
3. **Carries its proof.** Changed behavior has a test that fails without the change. A test for a safety check is shown to fail when the check is removed. The pull request lists what was checked, what was not checked, and how to undo it.
4. **Can be undone.** Anything that touches stored data, permissions, payments or production names its rollback step before it ships.
5. **Is watched after release.** Merged code can still be undeployed, and deployed code can still be broken. One real check in production closes the work.
6. **Keeps tests away from real data.** Tests use a temporary home folder and made-up tokens, never the owner's files or live services.
7. **Never claims what did not happen.** Code returns an error, not "delivered", when nothing was sent. The same holds for reports.
8. **Removes safely.** Before something is retired, find what still calls it, and record how to bring it back.

## 3. One home for each kind of knowledge

| Knowledge | Home |
| --- | --- |
| What it is and how to use it | `README.md` |
| How it is built, and what must never break | `docs/ARCHITECTURE.md` |
| A decision that is expensive to reverse | `docs/adr/NNNN-title.md`: context, decision, consequences |
| Who changed what, and why | the decision ledger and the commit |
| Work in progress | the issue or the queue file, never both (exception: `sovereign-exocortex` keeps both of its checklists, by owner rule) |
| A dated handoff, audit or plan | `docs/`, then `docs/archive/` once its work is finished |

The root of a repository holds only what tools require there, plus the README, the license and the agent rules. Dated reports do not live in the root.

## 4. Finish and clean up

1. **Finish before you start.** Few open fronts, each one closed completely.
2. **A merged branch is deleted**, together with its worktree. First check that its content really landed (squash merges hide this), and look for uncommitted, untracked and ignored files. If anything would be lost, ask.
3. **A failing or switched-off check on the default branch is the first job**, because it hides every later failure.
4. **A repeated mistake becomes a check.** The second time something goes wrong, add a test or a script. Do not add another reminder.

## 5. What not to add

Add process only when it prevents a real problem that has happened. For a repository with one owner, a changelog, a code-owners file, a contribution guide and issue templates are usually decoration. Prefer fewer moving parts, clear evidence and an easy way back.

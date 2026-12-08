---
class: engineering
subject: the lessons from merged work that become code standards when seen three times
owns: []
---

# Lessons from merged work

What merged work got wrong, and the rule that would have caught it. Read it
before changing code, next to the [code standards](code-standards.md).

## How a lesson is kept

A **lesson** is one rule, then why, then the evidence: the PRs or commits
where it bit and the one that fixed it. **Seen** is the dates a review found
it, one per separate day.

- **When.** A lesson is written when a PR fixes something an earlier merge got
  wrong, or when a process failure causes the work to stall. The PR
  writes it at resolve (`nora-work/references/lifecycle.md`). A review of recent merges,
  started by the operator or the orchestrator, adds the ones that were missed.
  No scheduled job writes here.
- **Seen again.** A repeat sighting adds its date and evidence to the
  existing lesson, never a second lesson for the same rule.
- **Promotion.** A lesson seen on three separate days becomes a row in the
  code standards, in the section of the axis it belongs to: cross-cutting, or
  the stack it is about. The row names what holds it: a test if one can, else
  *review*. Its evidence moves to the
  [conventions rationale](conventions-rationale.md), and the lesson leaves
  this file in the same PR.
- **Retirement.** A lesson is removed when a test now enforces its rule and
  that test is cited in the code standards.

## Open lessons

### Measure SQL statements inside each backfill page

Count database statements for a populated page of each expensive family. A page
limit and transaction pacing bound when writes run, while a live writer called
inside the page can still issue a query for every row.

**Evidence:** the persisted rollup path from `9af884060` fetched stays and home
places once per rollup. The E6 template build surfaced the repeated reads after
PR #1188. The regression test counts one read per input table for five rollups
on the same page and checks that each still inherits the input restrictions.

**Seen:** 2026-12-09.

### Search every lane before filing or building

Before opening an issue, a brief or a PR, search the open PRs, every Linear
project and the running orchestrator threads for an owner of the same
subject. Two lanes fixing one gate set means one of them rebases onto the
other's reconciliation.

**Evidence:** PR #815 (manual full-suite acceptance) overlapped PR #818
(architecture-gate fixes, NOR-16) and PR #819 (`docs/engineering/review.md` consolidation) in
five files. It merged after a rebase to reconcile them.

**Seen:** 2026-11-19.

### A layer joins its native stack, and the procedure names the command

A dependent PR of an integrated outcome joins the outcome's GitHub-native
stack through the REST stacks API (`nora-land/reference.md` «Stacked
delivery»). A base branch pointing at the layer below is not stack
membership. Read the stack back after every create or extend.

**Evidence:** the Cognitive Graph layers #764–#821 form stack #824, and the
operator linked it by hand. The procedure required a native stack but named
no command, `gh stack` was not installed, and the plan's `base` field read as
a branch chain. PR #827 added the `gh api` commands and the stack field.

**Seen:** 2026-11-19.

### A brief's pre-flight names tests by full id and finds its write set by search

Confirm every existing test a Done-when item names with an exact `def <name>(`
search, never a prefix, and build a unit's write set from `git grep` for the
names it removes or renames, run against the unit's own list. For each hosted
acceptance test, check that the named workflow job exists and runs that test.
The reviewer repeats the pre-flight; a gap there is the author's miss.

**Evidence:** the first brief review of the browser replacement (NOR-21,
PR #806) returned three blockers that the author's own searches would have
caught: two revocation tests named by prefix did not exist, ten files naming the
removed tool sat outside every unit's write set, and one clause of an item had no
check. The first WhatsApp reconnect brief (NOR-117) named three Node tests
without checking that hosted CI had a job that ran them.

**Seen:** 2026-11-19, 2026-12-02.

### A design names a tool-result status only after reading its declaration

Before a design, brief or note names a tool-result status, read its entry in
`nora/agent/ports.py`'s declared vocabulary. Use the status whose declared
meaning matches the case, or declare a new extension. Matching a status's
spelling to one tool's existing use is not enough: a status carrying two
senses has made the model misread results before.

**Evidence:** #920's design returned `queued` for a call handed over at its
wait window. `ports.py` declares `queued` as waiting behind a running task
and excludes running work by name. The hand-over is `started`. The phase 6
owner caught it before the build, and PR #922 fixed the wording.

**Seen:** 2026-11-25.

### A PR merges only after its CodeQL check is read

Before merging, read the PR's CodeQL check, not only the test results. A merge
state of `UNSTABLE` means the PR is mergeable but a status check is not
passing.

**Evidence:** #1010's CodeQL check flagged a `py/polynomial-redos` in
`tests/integration/subject/eval_runner_support.py` before merge; its first fix
was still quadratic until timed. #1028 merged while `UNSTABLE`, with its CodeQL
check failed on a `py/polynomial-redos` in
`tests/integration/subject/test_eval_seed.py`. #1030 fixed it by excluding the
delimiters from the character classes: 150 ms to 0.2 ms on 4,000 repeated
prefixes.

**Seen:** 2026-11-30, 2026-12-02.

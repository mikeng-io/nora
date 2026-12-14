---
class: engineering
subject: examples of failures found after merge
owns: []
---

# Lessons from merged work

## Measure SQL statements inside each backfill page

Count database statements for a populated page of each expensive family. A page
limit and transaction pacing bound when writes run, while a live writer called
inside the page can still issue a query for every row.

**Evidence:** the persisted rollup path from `9af884060` fetched stays and home
places once per rollup. The E6 template build surfaced the repeated reads after
PR #1188. The regression test counts one read per input table for five rollups
on the same page and checks that each still inherits the input restrictions.

## Check for overlapping work

Check for work on the same files before assigning a second writer.

**Evidence:** PR #815 (manual full-suite acceptance) overlapped PR #818
(architecture-gate fixes, NOR-16) and PR #819 (`docs/engineering/review.md` consolidation) in
five files. It merged after a rebase to reconcile them.

## A design names a tool-result status only after reading its declaration

Before a design, brief or note names a tool-result status, read its entry in
`nora/agent/ports.py`'s declared vocabulary. Use the status whose declared
meaning matches the case, or declare a new extension. Matching a status's
spelling to one tool's existing use is not enough: a status carrying two
senses has made the model misread results before.

**Evidence:** #920's design returned `queued` for a call handed over at its
wait window. `ports.py` declares `queued` as waiting behind a running task
and excludes running work by name. The hand-over is `started`. The phase 6
owner caught it before the build, and PR #922 fixed the wording.

## A PR merges only after its security scans are read

Before merging, read the outcome of every security scan the PR's CI selected,
not only the test results, and name any analysis that did not run: Python
CodeQL runs only on a manual CI dispatch ([test selection](test-selection.md)),
so a PR without that dispatch has no Python scan result. A merge state of
`UNSTABLE` means the PR is mergeable but a status check is not passing.

**Evidence:** #1010's CodeQL check flagged a `py/polynomial-redos` in
`tests/integration/subject/eval_runner_support.py` before merge; its first fix
was still quadratic until timed. #1028 merged while `UNSTABLE`, with its CodeQL
check failed on a `py/polynomial-redos` in
`tests/integration/subject/test_eval_seed.py`. #1030 fixed it by excluding the
delimiters from the character classes: 150 ms to 0.2 ms on 4,000 repeated
prefixes.

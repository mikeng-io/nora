---
class: engineering
subject: examples of failures found after merge
owns: []
---

# Lessons from merged work

Each lesson is a rule a merged change broke without a standard catching it, and the change that
showed it.

## Measure SQL statements inside each backfill page

Count database statements for a populated page of each expensive family. A page limit and
transaction pacing bound when writes run, while a live writer called inside the page can still
issue a query for every row.

Seen in: PR #1188.

## Check for overlapping work

Check for work on the same files before assigning a second writer.

Seen in: PRs #815, #818 and #819.

## A design names a tool-result status only after reading its declaration

Before a design, brief or note names a tool-result status, read its entry in
`nora/agent/ports.py`'s declared vocabulary. Use the status whose declared meaning matches the
case, or declare a new extension. Matching a status's spelling to one tool's existing use is not
enough: a status carrying two senses has made the model misread results before.

Seen in: PRs #920 and #922.

## A PR merges only after its security scans are read

Before merging, read the outcome of every security scan the PR's CI selected, not only the test
results, and name any analysis that did not run: Python CodeQL runs only on a manual CI dispatch
([test selection](test-selection.md)), so a PR without that dispatch has no Python scan result. A
merge state of `UNSTABLE` means the PR is mergeable but a status check is not passing.

Seen in: PRs #1010, #1028 and #1030.

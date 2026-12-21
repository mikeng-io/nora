# nora-land: reference

Runtime quirks (sandboxed git, output-compressing hooks, commit footers) are in
[.agents/runtimes/](../../runtimes/README.md). Verify the prepared branch and
assigned base before editing; create a new branch only if the assignment calls
for it. Install dependencies only for selected checks.

## Hosted-only test failure

Start with the exact failed node ID from the hosted CI report. A node is
admitted only from the CI ledger or a failure in a completed trusted run of the
last 30 days (CI on the branch or master, Complete on master, Affected on the
branch); otherwise the dispatch refuses with `No eligible hosted failure`.
Dispatch on the branch under investigation and read the per-ID outcomes and the
`evidence` source run from the `named-acceptance-*` artifact's `report.json` after
each rung. Record when that source run is not the failure you started from.

```bash
gh workflow run ci.yml --ref "$BRANCH" -f level=named -f tests="$NODE" \
  -f context=node -f repeat=20 -f stress=off
```

If the node passes all twenty repeats, rerun with `context=file` and
`repeat=1`. If the file passes, change to `context=worker` to replay the
recorded predecessors and the failed node in order; this needs a selected report
with recorded worker order. If that passes, repeat under load with `stress=on`.
Record the first rung that reproduces the failure and its run ID. If worker order
is unavailable, record the gap.
Never dispatch a complete run to chase this failure.

## Pre-merge scanner findings

Before merging, or enabling auto-merge, inspect the latest pushed head's checks,
PR conversation comments, submitted reviews and inline review threads. Green CI
alone does not clear bot findings (including secret scanners such as Gitleaks or
GitGuardian). Read the actual finding and its current disposition, including
findings reported only in comments or check annotations.

- Triage each actionable finding against the current diff: fix it, or record
  evidence that it is a false positive, superseded or outside this change.
  Unresolved credible secret/security findings block merge; an inaccessible
  report is unavailable evidence, never a clean result. Never copy secret values
  into replies, logs or the PR body.
- Re-read findings and check results after the final push and immediately before
  merge/auto-merge. Do not resolve a thread merely to make the merge button green.
  Record the disposition in the PR's existing gate section; no extra reviewer is
  required merely to read scanner output.
- GitHub required status checks and required conversation resolution provide
  mechanical enforcement where configured. Conversation resolution covers review
  threads, not every ordinary bot comment; the agent still reads both. Do not
  enable auto-merge while actionable findings remain, or bypass required checks.

## When master moved

Master does not require an up-to-date branch, and a push to a ready PR starts up to
24 of the 40 jobs GitHub runs at once. So a green, reviewed head is refreshed only when:

- GitHub reports a conflict; or
- both sides add a migration, or a decision number both sides took.

Otherwise the head stays as reviewed. When master changed a file the PR also changes,
or one its code imports, test the merged tree here instead of on GitHub:

```bash
git fetch origin && git worktree add --detach "$SCRATCH" origin/master
git -C "$SCRATCH" merge --no-ff --no-edit "$FINAL_SHA"
cd "$SCRATCH" && make lint typecheck imports && uv run python -m scripts.pytest_gate <tests>
```

`<tests>` are the tests either side changed and those of the shared files. Green: merge
the PR at `FINAL_SHA`. Red: the refresh is real, so fix it on the branch and push once.
Complete then tests the merged master, and no release leaves while it is red.

## One train for several PRs

Several approved PRs land as one when they share files, conflict, or one needs
another. They cost one CI run and one merge instead of one of each per PR.

1. Keep every member a draft while it is built and reviewed: a draft skips the Affected
   shards. A member joins once its own review passed. A tripped breaker or an open
   BLOCKER keeps it out. Five members at most.
2. Branch `ci/train-<slug>` from `origin/master`. Merge each approved head with
   `--no-ff`, in dependency order, and resolve conflicts there. Never squash or rebase:
   GitHub marks a member merged because its own head reaches master.
3. Read each conflict resolution with `git show --remerge-diff`. One that changes
   behaviour goes to that member's reviewer; one that only keeps both sides does not.
4. Open one PR. It names each member and its approved SHA, cites their `NOR-n`, carries
   their producer rows, and leads `### Review` with each effort's own tally.
5. Red: find the member at fault, rebuild without it, and leave it a draft. Green: merge
   as above, then confirm every member reads `MERGED`.

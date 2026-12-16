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

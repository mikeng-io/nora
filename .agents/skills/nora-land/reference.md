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
28 of the 40 jobs GitHub runs at once. A reviewed PR whose every job on its head is
green merges while behind master, with no new push, when:

- GitHub reports no conflict; and
- master's new commits touch none of the PR's files, no migration and no shared wiring:
  `nora/app/api.py`, `.github/workflows/`, `.github/actions/`, `scripts/ci_plan.py` or an
  allowlist under `tests/architecture/`.

A PR with no product code (tests, scripts, CI, docs and agent files: every path matches
`NOT_PRODUCT_PATH` in `scripts/check_contribution_content.py`) ignores master's migrations
and `nora/app/api.py`. Its own files and the other shared wiring still count.

```bash
comm -12 <(git diff --name-only "$FINAL_SHA...origin/master" | sort) \
         <(git diff --name-only "origin/master...$FINAL_SHA" | sort)   # shared files: expect none
git diff --name-only "$FINAL_SHA...origin/master"                      # migrations, shared wiring
```

When shared files are the only miss, test the merged tree on this machine instead of
rerunning CI. In the PR's own worktree, on `FINAL_SHA` with nothing uncommitted:

```bash
git merge --no-ff --no-commit origin/master
T=$(uv run python scripts/affected_tests.py --base origin/master --include-worktree)
N=$(echo "$T" | wc -w); RC=ci
if [ -n "$T" ] && [ "$T" != ALL ] && [ "$N" -le 40 ]; then             # spares the disk
  make lint typecheck imports && make test-affected BASE=origin/master; RC=$?
fi
git merge --abort; echo "RC=$RC files=$N"                              # nothing is pushed
```

`RC=0` merges the PR: record master's SHA and the counts in its gate section. Any other `RC`
goes to CI; `ci` means the selection was the whole suite or over 40 files. One PR at a time.

Otherwise merge master in once, when the PR is next to land, and let CI run again.
Never refresh a PR that is still waiting for a review or for another PR.

## One train for several PRs

Several approved PRs land as one when they share files, conflict, or one needs
another. They cost one CI run and one merge instead of one of each per PR.

1. Keep every member a draft while it is built and reviewed: a draft skips the Affected
   shards. A member joins once its own review passed. A tripped breaker or an open
   BLOCKER keeps it out. Five members at most, and workflow rules never ride with
   product code.
2. Branch `ci/train-<slug>` from `origin/master` and merge each approved head in
   dependency order, resolving conflicts there. Git's default merge subject fails the
   commit check, so author each one, ending in the provenance trailers. Never squash or
   rebase: GitHub marks a member merged because its own head reaches master.

   ```bash
   git merge --no-ff --no-commit "$MEMBER_SHA"   # then resolve any conflict
   git commit -F "$LOG/member.md"                # merge: <summary> (#<member>)
   ```
3. Read each conflict resolution with `git show --remerge-diff`. One that changes
   behaviour goes to that member's reviewer; one that only keeps both sides does not.
4. Open one PR. It names each member and its approved SHA, cites their work issues, carries
   their producer rows, and leads `### Review` with each effort's own tally.
5. Red: find the member at fault, rebuild without it, and leave it a draft. Green: merge
   as above, then confirm every member reads `MERGED`.

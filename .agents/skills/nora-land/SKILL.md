---
name: nora-land
description: Work on Nora's active branch, run focused checks, commit, use the draft PR for CI and merge the reviewed result. Use nora-deploy for production.
---

# Landing a change

Follow the [workflow](../../../docs/engineering/orchestration.md) and the
assigned stopping point. The orchestrator owns the effort's branch and PR.

## Checkout

Check `pwd`, `git status -sb`, `git rev-parse HEAD` and the assigned base.
Resume in the prepared worktree. Preserve existing changes and never restart
dependent work from master. Only for a new independent effort without a checkout:

```bash
git fetch origin
git worktree add -b "$BRANCH" "$WT" origin/master
cd "$WT" || exit 1
```

Check `git config core.hooksPath` ends in `.githooks` (use `make hooks` if unset).
Set `LOG` to a temporary directory outside the worktree for logs and messages.

## Iterate

Run the affected file or node directly, for example
`uv run python -m scripts.pytest_gate <file-or-node>`. For documents, check
the changed content, links and relevant readers. Capture the exit code before
reading logs. Report skipped or unavailable checks explicitly. Reserve
`make full-gate` for a local run at the end of a phase.

Use [Conventional Commits](../../../CONTRIBUTING.md#commit-messages) and
[provenance trailers](../../../docs/engineering/documents.md#provenance).
The subject becomes the release note. Explain what changed, why, what you
measured and the limits. Stage named paths, inspect the diff and commit.

```bash
git diff --cached --check
git commit -F "$LOG/msg.txt"
git log -1 --format='%H %B'
git push -u origin HEAD
```

## Try it

Before the PR opens, run the change for real and see it work, as
[the workflow](../../../docs/engineering/orchestration.md#run-the-real-thing-first)
sets out. If it does not work, go back to Iterate. Keep what you ran and saw
for the PR's gate section.

## Hosted checks

Look up the working branch with `gh pr view "$BRANCH"`. If the effort has no
PR yet, fill in the [template](../../../.github/pull_request_template.md)
and open the draft once against the agreed target. Commit first: the check also
judges the branch name and every commit.

```bash
git fetch origin
uv run python -m scripts.check_pr_text "$LOG/pr.md" --title "$TITLE" --base "origin/$BASE" &&
  gh pr create --draft --base "$BASE" --head "$BRANCH" --title "$TITLE" --body-file "$LOG/pr.md"
gh pr view "$BRANCH" --json baseRefName,headRefOid,isDraft
```

Run the same check before every later change of the title or body, by you or a
subagent. A miss on a ready PR fails `pr-metadata` and emails the owner; a draft only
reports it. Keep to the template's `##` headings: review rounds go under `### Review` at the end of the
gate section, led by the
[circuit breaker](../../../docs/engineering/orchestration.md#circuit-breaker)'s tally.

```bash
uv run python -m scripts.check_pr_text "$LOG/pr.md" --title "$TITLE" --base "origin/$BASE" &&
  gh pr edit "$BRANCH" --title "$TITLE" --body-file "$LOG/pr.md"
```

Keep pushing to that branch. For the full suite, dispatch CI on the candidate
and check the run's head SHA and results. The automatic checks cover the fast
baseline. For a hosted-only failure, use the [named rerun](reference.md#hosted-only-test-failure).

```bash
gh workflow run ci.yml --ref "$BRANCH"
gh run list --workflow ci.yml --branch "$BRANCH" --event workflow_dispatch --json databaseId,headSha,status,conclusion
```

## Finish

Inspect upstream changes for interactions. Resolve conflicts before final
review, run affected checks and push the candidate. After that, master moving is
not by itself a reason to push again: see [when master moved](reference.md#when-master-moved).
Approved PRs that share files or need each other land as
[one train](reference.md#one-train-for-several-prs). Use `nora-review` on the
whole effort. Verify any repairs and state which revision and changes the
review covered. Update the PR with actual evidence and author/reviewer details.
- A fix reports its mutation result (`docs/engineering/conventions.md` Proving a fix).
- A recurring SQL read or repair brings generated history-size scaling and
  background/foreground probes under the normal lease before final review
  ([Postgres standards](../../../docs/engineering/code-standards.md#postgres-and-alembic)).

Confirm the target, final SHA and merge authority. Set `PR` to the existing PR
number and `FINAL_SHA` to the reviewed commit. Check
[scanner findings](reference.md#pre-merge-scanner-findings) on it, then mark the
draft ready: the Affected checks start only on a non-draft PR, so required checks
are read after this, never before. First run `scripts.check_pr_text` with
`--ready`: a ready PR must name its reviewer and lead `### Review` with the tally.
A draft reports as `pr-metadata on a draft`: read `RC` only after the run that
`ready_for_review` starts has finished.

```bash
gh pr ready "$PR" && gh pr checks "$PR" --required; RC=$?; echo "RC=$RC"   # 0 pass, 8 pending
```

`RC=8`: resume when the checks complete and read them again. Any other nonzero
`RC`: stop and fix. `acceptance`, the verdict on the affected tests, is required and appears
only after its shards finish: until the list shows it, treat `RC=0` as pending. Then read
every job with `gh pr checks "$PR"`; none may be red or pending.
On `RC=0`, confirm the head is still `FINAL_SHA` and the
scanner dispositions still hold, then merge with an authored merge commit. The
merge body ends in the [provenance trailers](../../../docs/engineering/documents.md#provenance)
(Environment, Agent, Model). Read back only after the merge succeeds:

```bash
[ "$(gh pr view "$PR" --json headRefOid -q .headRefOid)" = "$FINAL_SHA" ] && \
gh pr merge "$PR" --merge --match-head-commit "$FINAL_SHA" \
  --subject "merge: $SUMMARY (#$PR)" --body-file "$LOG/merge-body.md"; MERGE_RC=$?; echo "MERGE_RC=$MERGE_RC"
if [ "$MERGE_RC" = 0 ]; then
  read -r STATE MERGE_SHA < <(gh pr view "$PR" --json state,mergeCommit --jq '.state + " " + (.mergeCommit.oid // "")')
  echo "STATE=$STATE MERGE_SHA=$MERGE_SHA"
  [ "$STATE" = MERGED ] && [ -n "$MERGE_SHA" ] && git fetch origin && \
    git merge-base --is-ancestor "$MERGE_SHA" "origin/$BASE" && git log -1 --format='%p | %s' "$MERGE_SHA"
fi
```

Confirm `STATE=MERGED`, a non-empty merge SHA, target ancestry and two parents.
For migration or decision changes, check `make heads` or `make decision-numbers`
on the landed tree. Follow [cleanup](../../../docs/engineering/conventions.md#cleanup)
for settled work and `nora-release` for publication.

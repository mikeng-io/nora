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

## Hosted checks

Look up the working branch with `gh pr view "$BRANCH"`. If the effort has no
PR yet, fill in the [template](../../../.github/pull_request_template.md)
and open the draft once against the agreed target.

```bash
gh pr create --draft --base "$BASE" --head "$BRANCH" --title "$TITLE" --body-file "$LOG/pr.md"
gh pr view "$BRANCH" --json baseRefName,headRefOid,isDraft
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
review, run affected checks and push the candidate. Use `nora-review` on the
whole effort. Verify any repairs and state which revision and changes the
review covered. Update the PR with actual evidence and author/reviewer details.
- A fix reports its mutation result (`docs/engineering/conventions.md` Proving a fix).

Check [scanner findings](reference.md#pre-merge-scanner-findings) and required
checks on the final head. Mark the existing draft ready and use an authored
merge commit. Confirm the target, final SHA and merge authority first. Set
`PR` to the existing PR number and `FINAL_SHA` to the verified commit.

```bash
gh pr ready "$PR"
gh pr checks "$PR" --required && \
gh pr merge "$PR" --merge --match-head-commit "$FINAL_SHA" \
  --subject "merge: $SUMMARY" --body-file "$LOG/merge-body.md"
gh pr view "$PR" --json state,mergeCommit
MERGE_SHA=$(gh pr view "$PR" --json mergeCommit --jq '.mergeCommit.oid')
git fetch origin && git merge-base --is-ancestor "$MERGE_SHA" "origin/$BASE"
git log -1 --format='%p | %s' "$MERGE_SHA"
```

Use the returned merge SHA. Confirm MERGED, target ancestry and two parents.
For migration or decision changes, check `make heads` or `make decision-numbers`
on the landed tree. Follow [cleanup](../../../docs/engineering/conventions.md#cleanup)
for settled work and `nora-release` for publication.

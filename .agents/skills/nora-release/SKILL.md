---
name: nora-release
description: Follows Nora's automatic patch release pipeline, or prepares an owner-selected minor or major milestone at an exact source SHA. Use for release PRs, version bumps, tags, changelogs or publication. Not for an ordinary deploy (nora-deploy).
---

# Nora releases

Check [authority](../../../docs/engineering/orchestration.md#escalation) before manual intervention.

Every ordinary master push starts `release-please.yml`. The workflow publishes
merged pending metadata first through release-please, then plans the complete
remaining git-reachable range. The release PR opens at once, says that it is
early, and merges only after the release verdict: on the newest executed Complete run at or before the release source,
both the CI and the Complete push runs at that commit succeeded and Complete
executed its shards. The workflow maintains one generated release PR and then
enables GitHub auto-merge on its exact head, with an authored merge subject. Required
checks govern the merge; the App has no bypass. This standing authority covers
generated metadata only, never application or implementation PRs. There is no
daily wait, paid agent or AI release evaluator: never invoke or enable Devin
release automation. App and repository setup:
[automatic releases](../../../docs/operations/github.md#automatic-releases).

## 1. The version convention

Nora is an application that deploys itself, not a library, so a version is a
build counter with named milestones:

| part | means | moved by |
|---|---|---|
| patch | every releasable master push | automatic: its PR opens at once and merges after a passing release verdict |
| minor | a milestone Mike names (a cutover, a capability landing) | Mike, by owner dispatch at an exact SHA |
| major | a product generation | Mike only, by owner dispatch |

No commit type, footer or breaking marker selects minor or major, and none stops
the pipeline. Docs, tests, CI, agent tooling and repository-only maintenance
paths do not trigger a release; unknown paths still qualify, and runtime
Markdown remains eligible. Commit subjects are the changelog lines; internal-only
releases list their subjects under Maintenance. Old-dated commits merged later
remain included. `Release-As:` is unsupported. Existing versions and tags stay.

A change that needs the host to change marks it with `!` or a
`BREAKING CHANGE:` footer that says what the host must do. The release lists it
under ⚠ BREAKING CHANGES, linked to that commit, and ships as a patch. Readiness is the deploy's check,
not the version's: a missing required setting refuses the deploy before any
container is replaced (`docker-compose.yml` `${VAR:?…}` interpolation and Nora's
config validation, `nora-deploy`), so an unready host blocks only its own deploy.

## 2. Follow automatic preparation and publication

```bash
gh run list --workflow release-please.yml -L 5 --json databaseId,status,conclusion,headSha
gh pr list --label 'autorelease: pending' --json number,title,headRefName,headRefOid
gh pr view <N> --json headRefOid,baseRefOid,body,commits,mergeable,files,statusCheckRollup,autoMergeRequest
```

Report the CI and Complete run IDs from the preparing run's
`release verdict on <sha>: CI=<id> Complete=<id>` log line. The generated PR has
`chore(master): release X.Y.Z`, one `Release-Candidate: <full sha>` line in the
body, and exactly `CHANGELOG.md`, `.release-please-manifest.json`,
`pyproject.toml`, `nora/__init__.py`, `uv.lock`. It must be one metadata commit
(`commits` has length 1) whose parent (`git rev-parse <headRefOid>^` after a fetch)
is that candidate, on the selected base. The required contribution
check refuses a changed base, a changed head or added Update branch commit.
Never edit the generated branch or use Update branch. When master advances,
its push run re-prepares the whole range. The merge rules do not need an
up-to-date branch, so a merge that lands during the wait can ship without its
changelog line. Actions serializes runs and each run reads latest master,
so coalesced pushes do not omit changes. Concurrent changes may collect into one
pending release. The workflow also starts
whenever a master run of CI or Complete ends, and looks once: `verdict=pending` ends it green with
the PR open and its merge off. Never merge that PR by hand. If master advances before both runs end, the newer push
is judged on its own runs.

Missing release App setup fails closed. Release writes use its repository-scoped
installation token; the verdict reads Actions with the job token. A metadata merge triggers publication and no next bump by itself. If publication
fails, rerun that workflow: publication comes first, and manifest/tag mismatch
blocks planning a duplicate version until the existing release is published.

## 3. Owner-only milestone and recovery dispatch

The original and rerun actor must both be the repository owner, on master.
Select the exact full current master SHA; drift is refused, never silently
reinterpreted as a new owner decision:

```bash
gh workflow run release-please.yml --ref master -f action=prepare -f bump=<patch|minor|major> -f candidate=<full-master-sha>
```

The generated metadata follows the same required checks and exact-head
auto-merge. Its master push lets release-please publish the owner's selection.
Owner prepare skips the verdict and can recover a patch held by a flaky
test. An open minor or major stays until it merges or is closed, and holds
automatic releases back meanwhile. A patch counts for the commit it was prepared
on: when master moves first, the verdict decides again, so dispatch again. A merged but unpublished PR can be resumed without preparing again:

```bash
gh workflow run release-please.yml --ref master -f action=publish -f candidate=<full-current-master-sha>
```

Publish alone does not prepare another PR. No hand tags, release fragments,
room announcements or publication from the deployment host.

## 4. Read publication and deployment separately

```bash
gh release view vX.Y.Z --json tagName,isDraft,targetCommitish,body
git fetch origin --tags
git rev-list -n 1 vX.Y.Z
```

Require a successful publisher run, a non-draft Release and a tag resolving to
the generated metadata merge. The operator's standing release and deployment
authority includes this normal patch path and owner-dispatched milestones. A
published Release feeds deployment; follow `nora-deploy` for the bundle, the
master-snapshot entry and live readback. A tag or build alone proves no
deployment. This release policy enables no flag, adds no RC/nightly channel and
changes no deploy mechanism or selective build policy.

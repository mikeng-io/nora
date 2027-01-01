---
class: operations
subject: "how the GitHub repository, its Actions, security features and review bots are run"
owns: []
---

# GitHub maintenance

Nora uses GitHub Free features for a public repository: standard Ubuntu-hosted
Actions runners, dependency review, Dependabot alerts/security updates,
secret scanning/push protection, private vulnerability reports, branch protection
and tag rules. No paid Advanced Security subscription, larger runner, external
scanner subscription or deployment runner is required. Standard public runner
minutes are free; Actions artifacts/cache and larger runners have separate billing.
No custom dependency caches are uploaded. GitGuardian is an existing
optional integration, not a required paid dependency.

References: [Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions),
[repository security](https://docs.github.com/en/code-security/getting-started/quickstart-for-securing-your-repository),
[dependency review](https://docs.github.com/en/code-security/concepts/supply-chain-security/dependency-review).

## Activation after publication

Publishing is a separate owner action. This command refuses private repositories
and never changes visibility, enables a paid license or changes billing:

```bash
python3 scripts/configure_public_github.py
python3 scripts/configure_public_github.py --apply
```

Run it with an owner/admin `gh` login, after these workflows are merged. It enables
native secret scanning/push protection, Dependabot security updates and private
vulnerability reporting; restricts Actions to GitHub-owned actions plus the two
named external actions; and keeps workflow tokens read-only by default. The merge
rules (required checks, no force-push, immutable release tags) are separate and
work while private: [Merge rules](#merge-rules) own the required names. The check
names are bound to the GitHub Actions App, rather than arbitrary status producers.
The release App has no branch-rule bypass.

The CI workflow's final `checks` job reports on every PR. On a PR, one full git
merge-base diff (including both sides of renames and deleted paths, without the
API file cap) selects work once; the final join uses that same plan and rejects
failed, cancelled, missing or unexpectedly skipped jobs. Unknown inputs select
every component. Selection errors broaden work and fail the final result.
Engineering dispatch consumes the CI workflow.

On a PR, ordinary docs use `scripts/affected_tests.py` to discover actual test
readers, without Python static checks or CodeQL. Runtime Markdown under `nora/`
selects Python checks; scanning runs when source or analysis inputs change.
Executable MDX follows its component. `portal-static` runs the web app's npm check and
build, and `browser` Nora's own browsing in a real Chromium. The Ory, browser and graph-reader jobs run when
[their paths](../engineering/test-selection.md#what-a-path-reaches) are hit; the Go bridge runs vet/test with its module
toolchain, and `aws` tests the template `deploy/aws/` writes, with no AWS account. Manifest changes also require dependency review, blocking
high/critical vulnerable dependency introductions on PRs. A master push or
manual dispatch selects every component, docs-only pushes included; graph-reader
pins run on PRs only.

[Test selection](../engineering/test-selection.md) owns the automatic backend
baseline, Affected and Complete. Failure, cancellation or a missing result fails
`checks`.

CodeQL advanced setup runs JS/TS, Go and Actions analysis automatically for selected
inputs. Python analysis runs on manual CI dispatch and on the nightly CodeQL-only
schedule (not on PRs or pushes, because its hosted run exceeds the automatic budget).
All scans retain full-language analysis. Default-branch pushes refresh the selected
language baselines; manual and scheduled runs refresh all four. GitHub-owned
actions are SHA pinned and allowed by the existing GitHub-owned action policy;
only scan jobs have security-events write permission. No PR administration token
is passed to source-executing jobs.

CodeQL scan jobs also read their SARIF output and fail on high/critical security
findings (security severity at least 7) or error-level findings whose primary
location overlaps an added PR line in the analyzed merge tree. The gate compares
that merge to its first parent, preserving line numbers when master has moved.
The full-language analysis and upload still
run; baseline events report historical alerts without blocking on existing debt.
Absent or malformed SARIF and unsuccessful analysis fail closed. This is a
changed-line gate, not a promise that all pre-existing vulnerabilities are fixed.
GitHub's separate code-scanning results remain visible; repository settings and
the required check names are unchanged. Dependency review enforces its high
threshold inside the same required result.
Accepted ADRs describing earlier private-repository behavior remain historical.

The trusted-base contribution workflow now handles triage and metadata in one
checkout. Label events validate metadata but do not rerun triage, preserving
manual/release labels without a labeling feedback loop. It retains issue feedback,
manual PR/issue dispatch and no cancellation group for required metadata results.
Triage is advisory, so a label race or API error does not replace the required
content verdict. It executes only `master` code, never a PR ref; permissions are
job scoped. Only PR CI runs cancel earlier runs in their PR's group. Pushes use
distinct commit groups, and schedules/manual runs use separate event groups, so
unrelated events cannot cancel a language baseline.

Official references verified for this implementation:
[advanced setup](https://docs.github.com/en/code-security/how-tos/find-and-fix-code-vulnerabilities/configure-code-scanning/configuring-advanced-setup-for-code-scanning),
[workflow languages, permissions and baseline configuration](https://docs.github.com/en/code-security/reference/code-scanning/workflow-configuration-options),
[analysis versus vulnerability results](https://docs.github.com/en/code-security/how-tos/manage-security-alerts/manage-code-scanning-alerts/triage-alerts-in-pull-requests),
[CodeQL Action v4](https://github.com/github/codeql-action).
Select local checks by impact; do not run the full local suite before a PR.

Native scanning detects supported credential patterns. The completed private PII
scrub and local identifier gate remain separate; never upload the private denylist
to Actions. Keep outside PRs on hosted runners, with no deployment credentials or
host access. In Actions settings, require approval for **all outside collaborators**
before their workflows run; never give fork PR workflows write tokens or secrets.

## Automatic releases

Install a **free GitHub App**, restricted to this repository. Give it repository
Contents: read/write and Pull requests: read/write.
Administration is not requested: generated release metadata uses native GitHub
auto-merge under the existing required checks and strict branch rules. Store its App ID as Actions variable
`RELEASE_APP_ID` and its PEM private key as Actions secret `RELEASE_APP_PRIVATE_KEY`.
Use GitHub Settings or `gh secret set` interactively; never paste the key into an
issue, chat, tracked file or workflow log. No personal token is needed.

Also pin the App bot's numeric GitHub **user** ID as Actions variable
`RELEASE_APP_BOT_USER_ID` for contribution metadata checks. Verify the App ID
and slug in its owner settings, then read `gh api 'users/APP-SLUG[bot]' --jq .id`.
This is a separate identifier from the App ID. The metadata job checks the live
PR author's user ID; it receives no App key or installation token. Private Apps
cannot be discovered through `/apps/{slug}` using that job's repository token.

The `release-please` workflow runs on every master push and whenever a master run of CI or
Complete ends. It looks once and waits for nothing, so a release starts when its tests end. It first lets
release-please publish merged pending metadata, then fetches the new tags and
plans the complete reachable range on latest master. Shipped changes qualify; docs, tests, CI, agent tooling and repository-only
maintenance paths are excluded. Unknown paths and runtime Markdown qualify, and
breaking declarations remain visible. Generated metadata is
excluded to avoid loops. A range whose two ends differ in no shipped file prepares nothing, whatever
its commits are called; only a breaking declaration still does. Internal types can stay hidden in the changelog.
Existing tags and version history remain unchanged.

Every releasable master push opens or renews the patch's PR at once, so that its own checks run
while CI and Complete do. The PR says that it is early, its auto-merge is off, and nobody merges it
by hand. The release verdict on the commit under it, once green, switches auto-merge on. When
master moves, auto-merge goes off first and the PR is made again from the new commit. A red verdict
leaves the PR open. When the CI or Complete run it judged ended red, `release-please` warns and ends
green, for that run is reported by itself. A verdict that is no for another reason, or cannot be
read, fails `release-please`.
The verdict walks master's first parents back from the release source, past
pushes where Complete intentionally skipped, to the newest push where it
executed; there both that push's CI and Complete runs must have succeeded, with
Complete's shards requested. A push whose Complete run was cancelled for a newer push
releases nothing: the newer push's own run does. On master one CI run works and the newest
waits; for a push whose CI run was cancelled between them, the source's own CI run counts. A failed CI run stops preparation even when
Complete passed. Minor and major
are owner milestones, selected by owner dispatch at an
exact full master SHA. While such a PR is open, no push and no run replaces it, and nothing else is released. `!` / `BREAKING CHANGE:` markers list a host change under
⚠ BREAKING CHANGES and never stop automatic processing; the deploy refuses a
host that is not ready (`nora-release` «The version convention»).

The repository has native auto-merge enabled. Only the generated release PR on
`release-please--branches--master--components--nora` gets `gh pr merge --auto
--merge --match-head-commit`, with an authored `merge:` subject. GitHub waits for
required checks, not for an up-to-date base: a merge that lands between the last look at master and
the release's own merge ships in the release without its changelog line. The checks of an early PR
have usually ended by then, so that is seconds. The contribution check binds one metadata
commit to its recorded full `Release-Candidate` and current base. Never use Update
branch: another master push re-prepares the range in the same PR. Actions
concurrency serializes work. A coalesced run reads latest master and checks that
source's verdict, so concurrent merges may collect into one release. If master
advances before both runs end, the newer push owns auto-merge. The workflow resumes
a merged-but-unpublished PR before planning another version. A manifest/tag mismatch fails
closed. Never merge application/implementation PRs through this authority.

Owner prepare dispatch skips the verdict and can recover from a red
verdict caused by a flaky test. A patch prepared so counts for its commit alone: when master moves
before it merges, the verdict decides again. Owner dispatch also selects milestones and
recovers publication. Both actor identities and the exact current master SHA
are checked:

```bash
gh workflow run release-please.yml --ref master -f action=prepare -f bump=<patch|minor|major> -f candidate=<full-master-sha>
# For a merged but unpublished release; does not prepare another version:
gh workflow run release-please.yml --ref master -f action=publish -f candidate=<full-current-master-sha>
```

The App is mandatory, scoped to this repository, with no branch bypass or token
fallback. Its PR writes trigger checks and its published Release triggers the
complete release-image bundle → `deployments` → Komodo path, under the existing
release-image control. This is standing release/deployment authority for automatic
patches and owner-dispatched milestones. Read actual publication, image
and deployed state separately; a tag alone proves no deployment.

Devin release automation is stopped by operator ruling. Do not invoke or
re-enable it. There is no daily assessment procedure, AI release evaluator or
paid agent.

The additional owner-only [Deploy master entry](../../deploy/komodo/README.md#manual-deploy-master)
stays default-off behind `MASTER_DEPLOY_ENABLED` until installed-wrapper readiness
is verified. This ruling enables no flags, adds no selective builds and introduces
no new deployment mechanism or RC/nightly channel. See
[nora-release](../../.agents/skills/nora-release/SKILL.md) for authoring and recovery.

The App is required for unattended PR checks: PRs created with `GITHUB_TOKEN`
can await workflow approval, and its pushes normally do not trigger another
workflow. [GitHub token behavior](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow).

## Release notifications

`.github/workflows/release-notify.yml` posts one Discord message when a GitHub Release is
published: a notice line carrying the link, then the release notes in a fixed embed (tag,
stable or pre-release, body). It is a separate workflow from
`.github/workflows/release-images.yml` on purpose — a notification that shares a failure
domain with the build is silent exactly when the build is broken, the rule
`docs/operations/observability.md` states for alerts.

It takes one secret and one variable, both set by an owner/admin:

```bash
# Discord: Channel → Integrations → Webhooks → New Webhook → Copy URL.
gh secret set DISCORD_RELEASE_WEBHOOK
gh variable set RELEASE_NOTIFY_ENABLED --body true
```

The variable is the opt-in, so this workflow can merge before the webhook exists: it skips
rather than fails on every release until an operator turns it on. Enabled with the secret
missing is a hard failure, never a quiet success for a message nobody sent.

`release: published` also fires for pre-releases; the job labels them (amber,
`Type: pre-release`) rather than dropping them. Like `.github/workflows/release-images.yml`
it depends on the release App token: a release published with `GITHUB_TOKEN` triggers no
workflow run at all.

The message is one POST with `?wait=true`, so a Discord 400 fails the job instead of reading
as a successful 204. The body is truncated on a line boundary at 4000 characters with a link
to the full notes, `#` headings become bold because Discord renders no headings, and
`allowed_mentions` is empty so changelog text cannot ping. Re-send a past release from
Actions → release-notify → Run workflow.

`.github/workflows/release-alert.yml` posts to the same channel when something keeps a release
back: a red `CI` or `Complete` run of a master push, a failed `release-please` run, or a failed image
build. A `CI` or `Complete` run started by hand or by schedule holds no release back and says
nothing. The message names the version, the commit, the red tests or the failed jobs, and links the
run; it carries no log text. A green run and one that was stopped say nothing, and a release step
that only refused a red run leaves the message to that run. To report a past run again: Actions →
release-alert → Run workflow, with the run's ID.

Both workflows use no third-party action — `gh` and `python3` only. That is also a constraint:
`scripts/configure_public_github.py` allows GitHub-owned actions plus `astral-sh/setup-uv`
and `googleapis/release-please-action`, so a marketplace Discord action would be refused at
run time.

## Command line publication

`.github/workflows/publish-cli.yml` puts the distribution `nora-cli` (`packages/nora-cli/`) of
each stable release on PyPI, then its formula into the Homebrew tap. It is apart from
`.github/workflows/release-images.yml`, so neither holds the other back. Every release is built
and tried. Nothing is published until an owner has done this once, with the variable last:

1. **The environment `pypi`** (Settings → Environments). Let only the branch `master` and tags
   `v*` deploy to it.
2. **PyPI's trust in it.** On PyPI, Publishing → Add a new pending publisher: project `nora-cli`,
   owner `mikeng-io`, repository `nora`, workflow `publish-cli.yml`, environment `pypi`. No PyPI
   token exists.
3. **The tap**, which may come later. Create the public repository `mikeng-io/homebrew-tap` with
   a first commit, and the environment `homebrew-tap` with the same limits as `pypi`. Give that
   environment the secret `HOMEBREW_TAP_TOKEN`, a fine-grained token that may write the contents
   of the tap alone. Without it the job says so, and leaves the formula in the artifact
   `homebrew-formula`.
4. **The switch**: `gh variable set NORA_PUBLISH_CLI --body true`.

To try a release and publish nothing: Actions → publish-cli → Run workflow, with its tag. To
publish one that was missed, run it from `master` with `dry_run` off. A run of a release that is
on PyPI already leaves a file with the same SHA-256 as it is and goes on to the tap, which only
the newest release changes. Other bytes under the same name end the run: PyPI never replaces a
file, so the way out is the next release. A later build can give other bytes when the runner's
Python compresses differently, and it ends so too.

It publishes with `uv`, because no other publishing action is on the list of
[allowed actions](#release-notifications).

## Merge rules

On a private repository these need GitHub Pro (or Team for an organisation); on a public one
they are free. Run with an owner/admin `gh` login:

```bash
python3 scripts/configure_github_rules.py            # show the policy
python3 scripts/configure_github_rules.py --apply    # write it, then read it all back
```

`master` needs a pull request, merge commits only, resolved conversations, GitGuardian's scan
and the `checks`, `acceptance` and `pr-metadata` jobs (the last runs the PR content check and fails
on a bad title, body or branch). It does not need an up-to-date branch. `acceptance` is Affected's
verdict; on a draft its skipped job carries another name, because GitHub counts a skip as a pass.
`pr-metadata` is renamed on a draft too, where it reports misses without failing.
Three names are easy to confuse: `CI` is the workflow and `checks` its required final job;
`Contribution content` is the workflow and `pr-metadata` its required job, which also publishes an informational `PR content`
check run on the PR head. Wait on `checks`, `acceptance` and `pr-metadata`. Force-push and
deletion are blocked, and `v*` tags
cannot be moved or deleted. There are no bypass actors, so the owner cannot merge a failing PR
either; the way out is editing the ruleset in the repository settings. Only checks that report
on every pull request may be required: selective dependency, CodeQL and portal jobs
feed the unconditional `checks` result instead of being required individually.
Add Aikido's PR check here only after
a PR shows the name it reports under.

## Dependabot

Security updates for Python, npm, Go and the base images, and monthly Actions and base-image
version updates, are proposed by `.github/dependabot.yml`. The WhatsApp and Instagram bridges also
get weekly version updates, because each speaks a platform's private protocol. Every PR is assigned
to the maintainer and labelled by that file, because a Dependabot-triggered job cannot label. The
language ecosystems commit as `security(deps)`, a user-visible type, so a patched
dependency cuts a release by itself; Actions bumps stay `build(deps)`. Every `FROM` is pinned
to a multi-arch digest and its directory must be listed under the `docker` ecosystem (a test
enforces both). `apt` packages are still fetched live at build time.

### CI image mirror

When a base image changes, including a Dependabot update, add or replace its tag
and exact multi-architecture digest in [the CI image inventory](../../.github/ci-images.txt).
Push the inventory update to a branch in this repository, then dispatch
**Mirror CI images** on that branch. With the GitHub CLI, run
`gh workflow run mirror-ci-images.yml --ref <branch>`. Confirm the mirror job
passed and reported the new digest before rerunning the consuming CI jobs.
The workflow also verifies the catalog weekly and when it changes on the default
branch.

## Deployment documentation

`nora-host` is a placeholder SSH alias defined by each operator; all paths and
access details are installation-specific. Public deployment documentation describes
the portable Compose procedure. Keep actual host inventory, account mappings,
network addresses and private installation notes outside the repository. The optional [Komodo release deployment](../../deploy/komodo/README.md) publishes
images and Git desired state without connecting Actions to a deployment host.
It requires `RELEASE_IMAGES_ENABLED=true` plus a separately installed and enabled
Komodo Stack/Procedure. Both activation and host readback are separate from release
publication; merging the implementation does not turn automatic deployment on.

## Contribution content checks

`Contribution content` validates PR/issue metadata with default-branch code. Its
`pr-metadata` job, required by [Merge rules](#merge-rules), publishes the `PR content`
check on the actual PR head, including after title/body edits. Issue completeness and spelling/style suggestions are advisory.
These use standard hosted runners and an offline spelling dictionary, with no
paid service, model calls or production secrets. See CONTRIBUTING.md for the rules.

For read-back or repair, dispatch the workflow with `kind=pr` or `kind=issue` and
the contribution number. This workflow must first exist on master; its initial
implementation PR is tested by the ordinary CI before merge, then dispatched to
verify the live check after merge. Keep manual dispatch on master.

## Engineering admission pilot

The pilot's board is retired. Do not use it to admit new work; a revival needs a
separately scoped decision, and git history holds its former admission procedure.
[Roadmap conventions](../engineering/conventions.md#roadmap) govern outcome planning.

The `Engineering dispatch` workflow remains and keeps these controls. It runs
only trusted `master` source, using API JSON. PR ready/synchronize/reopen events
are read-only review intake; completed CI events are notifications requiring
explicit owner admission. Neither launches paid work. Valid notifications return
`nothing_found` with rc 0; malformed/unsupported events and failed manual
measurements remain `unavailable` with rc 1. A notification is not an admission
or review result. There is no issue-comment command, Project event trigger,
PR-code execution, board writer, auto-enrollment, approval, merge or Done action.
No automatic repair or background retry follows a notification.

**Default-off flags.** `ENGINEERING_CI_ENABLED` gates session spending and
`ENGINEERING_REVIEW_SELECTOR_ENABLED` gates `action=review`; both are off unless
set to `true`. Keep them off, and leave any native CI Automation disabled so
there is only one dispatcher.

**Controller controls** (`scripts/engineering_dispatch.py`):

- dispatch and reruns are owner-only, on `master`: the actor, the triggering
  actor and the event sender must all be the owner;
- before claim and again before creation, the security profile must be
  mandatory, with read-only Devin MCP and git, the GitHub CLI token removed, an
  empty MCP server list, and a network policy allowing exactly `github.com` and
  `api.github.com`; a missing or weaker profile blocks spending;
- sessions are created with `max_acu_limit=1`, `bypass_approval=false`,
  `secret_ids: []` and that profile pinned;
- at most 2 reservations per rolling 24 hours across all actions; an
  action/PR/head never relaunches, and any unresolved claim blocks all launches;
- receipts are the controller's own marked comments; never forge, edit or
  delete one.

**Recovery.** For a pending or running receipt that holds a session ID,
owner-dispatch `action=reconcile` with `admission={"receipt_id": <comment-id>}`.
It resolves the receipt only when the session ended (`exit` or `error`) with no
child sessions; that establishes no acceptance. An ambiguous claim without a
session ID is never released automatically: it needs operator investigation of
the issue and run evidence. There is no automated relaunch.

**Devin Review** is supplemental: its vendor independence is unproven unless
separately evidenced, and it never auto-approves, auto-fixes, merges or marks
Done. `action=review` only selects a candidate. Manual Review API creation is
absent and no flag enables it. `docs/engineering/review.md` supplies context,
not enrollment control, and cannot cancel a paid review.

## Publication readiness

The private PII scrub is complete. Keep its private records outside GitHub.
Local commit/push hooks guard new additions; their results are separate from
GitHub's native credential scanning.

Before publication, check open Dependabot alerts against the current lockfiles.
The critical PyJWT PEM-detection advisory (GHSA-ffc3-869f-jxw9) is fixed in
2.14.0 and later. The critical node-tar parse/decompression advisory
(GHSA-23hp-3jrh-7fpw) is fixed in 7.5.19 and later. Nora pins patched releases;
the voice packages override only node-pre-gyp's tar dependency until its upstream
range accepts patched tar. Validate the native installer when changing it.
A passing dependency check does not establish live exploitability or that every
lower-severity advisory has been resolved.

Run the activation command immediately after the owner changes visibility, then
read back the settings and run the Security workflow. Complete the release App
setup above before automatic or owner-dispatched releases. The activation script refuses
private repositories and does not create an App or its private key. While private
on GitHub Free, branch protection cannot be enforced; publication or an eligible
paid plan is an owner decision.

The issue chooser offers Bug report and Feature request forms, the internal
freeform/design-anchored forms, and a SECURITY.md link for private disclosures.

Dependabot security updates are grouped per ecosystem across the manifest
directories in `.github/dependabot.yml`. Newly configured ecosystems have routine
version-update PRs disabled, except for the WhatsApp and Instagram bridges; security
updates remain enabled and are not delayed by the version-update schedule. The repository's grouped-security setting
also covers manifests outside explicit groups. GitHub cannot combine different
security-update ecosystems into one Dependabot PR; an integration PR can land
several reviewed groups together when needed.

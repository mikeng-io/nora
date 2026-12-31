---
class: engineering
subject: "the repository conventions for branches, commits, PRs and merges"
owns:
  - "injection: a word the code never uses for context assembly; a block is assembled, never injected"
---

# Maintainer conventions

Public setup and contribution rules are in [Contributing](../../CONTRIBUTING.md).
Agent procedures are in [AGENTS.md](../../AGENTS.md); the historical reasoning
is in [Conventions rationale](conventions-rationale.md).

## Merge strategy

A real merge commit — `git merge --no-ff`, or `gh pr merge --merge`. Never
squash, never rebase-merge.

Supply an authored subject and body; GitHub merge commits do not run local
hooks, so nothing checks them for you. The subject is `merge: <the arc> (#N)`
with the PR number, and the body ends with the
[provenance trailers](documents.md#provenance). The `nora-land` skill carries
the merge command in order.

The merge commit's message is **authored**, not GitHub's default *"Merge pull
request #N from …"*. Because the branch's own commits stay visible in
`master`'s history (unlike squash), the merge commit's job is to summarize the
arc: what the branch set out to fix, what was measured, what shipped. That is
what makes `git log master` readable without opening every PR.

**`merge: <the arc>` — the arc is the point.** The checker (see CONTRIBUTING.md §Commit
messages) requires a non-empty arc and rejects an authored-merge prefix worn by
a GitHub-default body: `merge: Merge pull request #1 from …` is the default
wearing the sanctioned prefix, not an authored message. If you have nothing to
say about the arc, the merge is not ready to land.

### PR ownership and tracking

PR triage assigns a person author automatically ([Contributing](../../CONTRIBUTING.md#pull-requests));
reassign the PR when someone else is responsible for following it through review. Request reviewers
who have agreed to review the relevant area. Do not guess maintainers or add
CODEOWNERS entries without confirmed ownership.

Use existing relevant labels when triaging. The issue-form labels below describe
issue shape, not a mandatory PR classification. A milestone represents an agreed
release or project scope: attach it only when that scope includes the change.
An unassigned, unlabelled or milestone-free draft is not a failing code check;
resolve ownership when taking it into review, rather than assigning everyone to
a nominal maintainer. Do not create releases or milestones just to fill fields.

### Automated checks

[Test selection](test-selection.md) owns which CI jobs run on a pull request or
master push; [Merge rules](../operations/github.md#merge-rules) name the required
jobs. CI uses hosted runners and no production secrets, and it does not deploy or
grant access to a deployment host.

The `Contribution content` workflow checks live PR titles and bodies on opening,
editing, new commits and label changes. Its PR content check runs in the required
`pr-metadata` job on the current PR head. Titles reuse the commit checker; bodies
require populated `What`, `Gate on the merged tree` and `Produced by` sections,
template heading order and no unfilled prompts. Comments and fenced examples are
ignored. This checks structure, not the truth of a claimed gate result. On a draft
the job is named `pr-metadata on a draft` and reports misses without failing.

Release Please and Dependabot PRs use their generated formats only when authored
by the recognized bot on a branch in this repository. A fork cannot claim that
exception. The release App identity is verified against `RELEASE_APP_ID`.

[Contributing](../../CONTRIBUTING.md#issues) owns the public issue forms and their
validation. For the freeform and design-anchored forms, the title already supplies
Area, so CLI/API users need not duplicate that field, and explicit uncertainty such
as `#TBD` in decisions/dependencies remains valid.

Common spelling mistakes (pinned local codespell) and long lines/trailing whitespace
produce advisory suggestions only. English-only writing and automatic grammar
judgements are not enforced. No text is sent to an external language service.
The privileged metadata jobs execute only reviewed `master` code, never PR source,
and never interpolate contribution text into shell commands.

## Proving a fix: mutation

A fix is not done when the gate is green: reverting the exact production line
must turn a named test RED. Report the result alongside the gate in the PR body.
This measures the guard independently of the implementation: a green suite
alone does not prove the repaired behaviour is guarded, because a weak selector,
assertion or fake stays green with the fix reverted.

`nora-prove-fix` owns the manual revert and restore procedure.

## Issues

This repository's GitHub Issues hold defect/problem reports and community requests.
They are not the engineering execution queue. GitHub Project owns roadmap;
[work issues](#work-issues) own execution priorities, dependencies and completion; a report can link its work issue without
copying the task description or status back and forth. Small direct changes
need no ticket: the PR records the operator's intent and result.

Follow the [workflow](orchestration.md) and use `nora-decision` for reports
or deferred work.

**Bug report** and **Feature request** follow [Contributing](../../CONTRIBUTING.md#issues):
a plain descriptive title, no internal design document, no private data, and
SECURITY.md for vulnerabilities.

The **freeform** and **design-anchored** forms remain supported for reports
and retained references. They do not create an execution plan or dispatch
authority. Internal work uses a work issue even when it links one of these reports.

**Title** (freeform and design-anchored forms) — `<Area>: <the gap>`, stated as a fact about what is wrong or
missing, not as a task: *"Note tier: discharge pipeline — route settled note
content on close"*, not *"Add discharge pipeline"*.

**Body** — two shapes are in use; pick the one that fits.

*Design-anchored*, when a design document already specified this:

```
**Design:** `docs/design/<topic>/<file>.md` (<what it covers>).

## The gap
<what is broken or missing today, with file:line references>

## What's specified (decided, not open)
<the design-anchored discrepancy and expected behavior, with its design link;
link the admitted work issue's acceptance rather than duplicating it>

## Not built
<what does not exist yet — "nothing" is a valid answer>

## Depends on / feeds
<related reports or admitted work issues, if any; no placeholder issues>
```

*Freeform*, when this issue is proposing the decision:

```
## What
## Why the current shape blocks it
## Shape
## Decisions to record
## Not in this issue
```

That last section matters more than it looks: it scopes out the adjacent thing
the next reader will suggest folding in.

**Issue-shape labels** — set by the issue forms:

| label | set by | means |
|---|---|---|
| `design-anchored` | the *design-anchored* form | a report of a discrepancy against already specified behavior |
| `freeform` | the *freeform* form | the issue itself proposes the decision |
| `bug` | the *Bug report* form | a reproducible problem |
| `enhancement` | the *Feature request* form | a proposed improvement |

These labels distinguish the four issue forms. Area classification follows
[Contributing](../../CONTRIBUTING.md#issues), using the same vocabulary as PR
triage; no classification grants dispatch or merge authority. Correct an
automatic classification by editing Area/title, not by overriding its
managed label. Additional PR labels should have a clear triage use;
labels and milestones on GitHub are repository metadata, not created by these
forms. Required form fields do not replace review of the issue's substance.


## The flow: work → branch → PR → merge

Follow the [workflow](orchestration.md) for the working branch, draft PR
and final review. Cite the work issue in the PR. The owner verifies
the result against the request after integration.

For a real GitHub report, use `Closes #N` only when the PR fully resolves that
report; otherwise link it without closing. Close superseded/not-planned reports
with their reason and successor when present. Do not close retained planning
issues during migration until roadmap/report identity and any work-issue
successors, obligations and active owners have been read back. Never delete issue/PR history to reset a board.

Branches follow [Contributing](../../CONTRIBUTING.md#branch-naming); cite the
work issue in the PR body rather than requiring a ticket-shaped branch name. ADRs link the relevant work/report; decision rows
link their enforcing tests. No new task database or status-sync daemon.

## Issue → ADR → decision row

These artifacts have different jobs; confusing them loses the intent:

| artifact | records | lives in |
|---|---|---|
| **work issue** | a proposed outcome and its completion boundary | `mikeng-io/nora-work` (private); older work in Linear |
| **GitHub issue** | a repository defect/problem report | `mikeng-io/nora` |
| **ADR** | a *decision with a cost* — an alternative rejected, a trade accepted | `docs/adr/NNNN-*.md` |
| **decision row** | a *landed* decision and the test that enforces it | `docs/design/decisions.md` |

An open work item or defect report is not a decision. A trivial decision gets
an index row and nothing more. An ADR is warranted when the decision will look wrong to someone
who does not know what it replaced — [Nygard
form](https://cognitect.com/blog/2011/11/15/documenting-architecture-decisions),
Context / Decision / Consequences, and **the consequences must include what got
worse**. `docs/adr/README.md` carries the full convention.

## Numbering discipline

Never take a DEC-, R-, ADR- or issue number from a chat agreement or from
memory — re-read `docs/design/decisions.md` (or `gh issue list`) at merge
time, not at claim time. Two sessions that carefully coordinate numbers can
still both be wrong. If a number you referenced as a placeholder turns out to
be taken, fix the reference, not the number.

## Cleanup

Artifact retirement is mechanical, not a judgement: `make gc` fetches origin
and lists worktrees before classifying every remote branch, local branch and
registered worktree as `remove`, `keep: <reason>` or `unknown: <error>`, and
exits nonzero while anything is unknown or a removal fails. `make gc APPLY=1`
performs the removals: remote branches by expected-SHA lease (`git push
--force-with-lease=<ref>:<sha> origin :<ref>`), local branches by `git
update-ref -d` against the classified SHA, worktrees by `git worktree remove`
after re-checking HEAD and clean status, and stale worktree registrations by
deleting only their own `worktrees/<id>` admin dir — never a global `git
worktree prune`. Each removed ref is appended with its SHA and custody (`pr=#N` or
`archive=<tag>`) to `${XDG_STATE_HOME:-~/.local/state}/nora/git-gc.log` so it
can be restored. The orchestrator retires settled work after merge or archive.

Work that does not merge is archived first: `make archive BRANCH=<b>
REASON="..."` pushes an annotated `archive/<branch>` tag on the committed
tip — the durable record holding the reason and source tip, verified on
origin. A dirty worktree is refused; its owner commits or discards the work
first, and `gc` retires the clean worktree. Ignored files go with it — they
are build output by definition. Merged work's record is its merged PR.

Kept by rule: `master`, `deployments` and `dependabot/*`; the head of any open
PR; branches checked out in a worktree; the primary checkout; locked
worktrees; `--keep <path>`. Merged means an ancestor of `origin/master`,
the ref's tip is the head of a merged PR — a commit GitHub keeps under
`refs/pull/N/head` — or an annotated `archive/<branch>` tag verified on
origin records that tip as its source and target; an open integration-PR
head is not custody. A worktree
leaves only when clean, merged and untouched for 24 hours — a branch carrying
uncommitted changes from minutes ago is somebody else's turn in progress, and
the recency check keeps it that way. A failed fetch, `gh` call, status check
or merge-base check makes the affected verdicts `unknown`, never a removal.

## Her art

The private `nora-assets` repository is the one source of how Nora looks, and its
`AGENTS.md` owns the rules for her art in every repository. Here:

- Her pictures, the emblem and her 3D model are copies. Never edit one in place
  or add an original: change the master there, then copy it here.
- An image names its master in `assets/visual-assets.json` as
  `nora-assets:<path>@<commit>`. Every copy also has a row in that repository's
  `assets/copies.json`, whose check reports a copy that is stale, changed,
  missing or unlisted.
- Never name a path on someone's machine as the source of a file.
- Which picture a surface shows is [appearance/identity](../design/appearance/identity.md)'s to say.

## Local comments and configuration sources

Follow the [comment and docstring standard](comments.md). Credential sources follow
the [configuration contract](../operations/configuration.md); `*_env` references keep their names.
Private `secret.toml` and generated delivery files never enter Git. Config and
secret changes require validated controlled recreation; identity/policy retain
their existing validated reload.


## Roadmap

GitHub Universal Roadmap owns capability outcomes and sequence. Each item keeps
only intent, a high-level success signal, product, horizon and work-issue
links. It contains no worker assignments, repair queue or copied task checklist.
Reuse existing outcome items; new outcomes may be Project draft items rather
than repository issues. Drafts need a product field and views that include them:
repository filters alone omit drafts. Verify this before any cutover.

Use the board's existing outcome states (Proposed, Planned, In progress,
Validating, Achieved, On hold) and Now/Next/Later horizons. They describe the
capability, not individual task status. Dates are optional committed dates.
An outcome links zero or more milestones or work issues; routine fixes need no
roadmap item. A milestone groups bounded delivery work, not portfolio intent;
do not mirror this board in the work repository.

Reconcile at execution start, a material blocker/scope change, delivery or
handoff. Keep outcome state unchanged unless new evidence changes it. Achieved
requires the roadmap success signal, not a count of Done tasks or merged PRs.
The orchestrator updates it through `nora-decision`; no status-sync daemon.

Existing issue-backed outcomes and Deliverable cards remain historical/current
anchors until their successor links and view visibility are verified. Do not
reset Universal Roadmap, close its backing issues, or import every bug/PR/task.
Retire only obsolete execution views after preserving owners, holds and evidence.

## Work issues

A work issue is an issue in the private repository `mikeng-io/nora-work`. It is
cited as `mikeng-io/nora-work#12`. Work opened before that repository existed is
in Linear, cited as `NOR-12`; its number always means the Linear issue. New work
never opens in Linear, sub-issues included. An open Linear issue stays valid until
its orchestrator moves it at the next stopping point: copy the brief, comments and
links, end the title with the old number, `(NOR-12)`, link the successor on the
Linear issue, then close that one.

One issue is one bounded executable outcome, not a roadmap capability or copied
GitHub report. Title the concrete result, not a phase or label. Its description
is the brief: Mike's request quoted verbatim, Done-when, boundaries, the stop
point and references. It exists before the first build. Mike's later changes are
added as comments in his words, so a widened scope shows who widened it. Link
the working PR. Only the operator changes the agreed outcome. A delegated unit
is a sub-issue whose description is the prompt as sent.

Use a milestone for several separately owned outcomes. Record actual dependencies
with blocked-by relations. The milestone's owner checks the integrated result. Only
the orchestrator writes work issues. See [handoffs](../../.agents/skills/nora-dispatch/SKILL.md).

| property | convention |
|---|---|
| owner | one accountable assignee; a delegate or session thread is the executor |
| status | GitHub's issue status. Backlog: deferred; Todo: bounded/ready; In progress: executing or blocked with cause; In review; Done: evidenced completion; Not planned/Duplicate: reason/canonical link |
| priority | one label on every open issue: `priority: urgent`, `high`, `medium` or `low`, distinct from roadmap horizon |
| type | one label on every issue: `type: bug`, `type: feature` or `type: improvement` |
| study | the label `study` beside the type, when the work is a [study](../research/README.md#the-record) |
| area | one `area: ` label from the repository's own list (`gh label list -R mikeng-io/nora-work`; each says what it covers); a new one only with a new code area |
| relations | sub-issues for delegated units, blocked-by for dependencies, a milestone for a split outcome |
| references | roadmap item and GitHub report when applicable; repository/base, session thread, PR and evidence as execution produces them |

Every runtime reads and writes them with `gh`, naming the repository, because
the checkout's default is this public one:

```bash
gh issue create -R mikeng-io/nora-work --title "<result>" --body-file <brief> \
  --label "type: <type>" --label "area: <area>" --label "priority: <priority>" \
  [--parent <n>] [--blocked-by <n>]
gh issue view <n> -R mikeng-io/nora-work              # the brief
gh issue view <n> -R mikeng-io/nora-work --comments   # the comments alone
gh issue list -R mikeng-io/nora-work --search 'status:"In progress"'
gh api repos/mikeng-io/nora-work/issues/<n> --jq .status.name
gh api -X PATCH repos/mikeng-io/nora-work/issues/<n> -f status="In progress"
```

Do not duplicate status, worker or roadmap horizon as labels. Record a blocker as
a concise next action, not an invented label. Issues in a milestone have
independently verifiable outcomes; do not ticket every test, commit or review
finding.

Deferred review work needs an accountable owner, a next action and a concrete
revisit trigger (for example, before the linked dependent task starts). That
owner or the orchestrator reads it when the trigger occurs and admits, revises
or cancels it. Without a consumer/trigger, keep a limitation in the review
receipt instead of creating a task; do not turn every finding into Backlog.

## Cross-service links

A GitHub report owns the problem/request, reproduction and public disposition.
A work issue owns implementation intent, acceptance, assignment and execution. Link
the report from the work issue when work is admitted; several reports may share work
and one report may require several work issues. Keep unselected reports as reports,
not in a bulk-copied backlog. Internal work need not create a GitHub report.

A PR cites its work issue and any actual GitHub report. The PR is public: cite the
number, never the brief's private content. Merging a PR that says
`Closes mikeng-io/nora-work#12` closes the issue, so write it only when the merge
completes Done-when; write `Part of mikeng-io/nora-work#12` when parts, a deploy or a
runtime read-back remain. Use `Related to NOR-123` for a Linear issue, and do not
treat `Refs NOR-123` as status-neutral. Reserve `Closes #N` for a fully resolved
GitHub report. A merge never satisfies runtime acceptance. Read back links after
writes. Configure no automation, label sync or trigger merely because these
conventions describe a relationship.

---
class: engineering
subject: how the agents that build Nora split, do and check work
owns: [orchestrator]
links:
  - {to: docs/engineering/review.md, rel: uses}
  - {to: docs/engineering/documents.md, rel: uses}
---

# Working on Nora

Start with Mike's request and the current state of the work. Check the branch,
commit and actual result before picking up a handoff. Keep the agreed outcome,
limits and outstanding work in view. Build the least that works, including
when changing this process.

## One branch per effort

Use one working branch and one draft PR per active effort. The draft is only
for CI checks. Push fixes to that branch and keep working between checks.
The eval host tracks the same branch. Verify its commit before using a result.
Production follows releases through [deployment](../../.agents/skills/nora-deploy/SKILL.md).

The orchestrator owns the whole outcome. Do small changes and unmapped work
(a hotfix, a debug-and-fix loop, a failing test or eval, no settled brief)
directly; delegate only mapped work whose brief settles Done-when. If others
help, give each a separate checkout and a clear boundary, then integrate their
work on the working branch. A fix loop adds a reviewer only on an architectural,
full or security trigger; otherwise the fix's test checks each round. Keep one writer per checkout. See
[handoffs](../../.agents/skills/nora-dispatch/SKILL.md).

## What a change carries

Governance scales with what a change touches; there are no routes to choose.

- A small fix (a few lines, a flake, a conflict) is done inline by the
  orchestrator. Its PR body is the record.
- Real code (over 50 changed lines outside tests and docs, or any migration)
  belongs to an effort with one [work issue](conventions.md#work-issues) whose
  description is the brief. The PR cites it.
- A new mechanism starts with a [discovery](../research/README.md#discovery). At the second repair in
  one area it comes once the cause is found and the harm stopped, before the area is built another way.
- Work whose result is an answer is a [study](../research/README.md): its issue
  carries the label `study`, what would refute it, and the answer.
- A change to auth, access, disclosure or egress takes a security round.
- Workflow rules (`AGENTS.md`, the lanes, this page, `review.md`,
  `conventions.md` and their skills) land in their own PR, never inside product
  code. Other engineering documents change with the code they describe.
- A ready PR names its reviewer and leads `### Review` with the breaker's tally.

The PR content check enforces these from the diff. The reviewer reads the
issue's brief, never the builder's account, and a finding outside the brief
becomes a follow-up issue, not a repair. At each handoff, and when Mike asks,
the orchestrator runs `uv run python -m scripts.governance_inventory` and closes
or explains work issues In progress whose PRs have all merged.

## Run the real thing first

See a change work before its PR opens. Run it where its result shows: the page
in a browser, the built service started with the new setting, a spare account or
app for an outside service, Nora's entry point on a copy. Use the live Nora for
it only when Mike says so. Tests and green checks do not replace this: they show
the code does what its author expected, not that the expectation is right. A PR,
its checks, a merge and a deploy are too slow a way to find out.

- The PR says what was run and what was seen.
- A later commit that changes what runs is tried again before the merge.
- When only production can show it, the PR says why and names what to look at
  after the deploy. A run that needs spend, an account or an authority you lack
  is not that case: ask for it before the PR.
- When a deployed fix does not work, reproduce the fault on a copy, or read the
  failing record when only production has it, before writing the next one.
- Tests, and documents that neither Nora nor a service reads, have nothing to
  run. A refactor still starts once and runs the path it moved.

For Nora's own behavior, run the actual entry point on real data in an
authorized, isolated copy. Read what Nora received and what she produced.

Show Mike the output before building any harness, answer key or scorer. Keep
private data on the host and share only what is safe to disclose. Build only
what the run shows is missing.

Of the tests, a small fix runs only those for what it touched; hosted runs cover the
rest. [Test selection](test-selection.md) owns which hosted run covers what, and
[nora-land](../../.agents/skills/nora-land/SKILL.md) dispatches the full run for
complete results. Run the full suite locally only at the end of a phase.

## Review once before merging

At the end, review the whole change once against the request and the evidence.
Use a reviewer in its own session, separate from the builder, from a
different vendor than every author, including any orchestrator who committed.
When no lane of another vendor is available, the lanes' same-vendor last
resort applies to this review and the PR says so; it never applies to the
circuit breaker's architecture review.
The builder that implemented the change fixes its findings and the same
reviewer re-checks the whole repair delta, each in its running conversation,
within the [circuit breaker](#circuit-breaker); a
new agent starts only when that conversation is gone or broken, or a different
model or setting is needed. How a session host continues a conversation is in
`.agents/runtimes/`. Choose the reviewer and any qualifying fallback
from [lanes](../../.agents/lanes.md). A lane row selects who fills a role when
this workflow calls for it; it does not add a review round.

Security review is adaptive. The orchestrator triages each change first. A
separate security review round runs only when triage finds the change touches a
security surface: egress, disclosure or exposure, credentials or secrets, auth, or
another trust boundary. Otherwise the review above covers security. The
security-reviewer lane names who takes that round when triage calls for it.

Check the [findings](review.md), fix blockers and verify repairs. Merge the
same PR once the review and required checks pass. Report what was verified
and what remains unknown.
Keep merge, release, deployment and observed runtime behavior distinct.

## Circuit breaker

Review rounds converge, or they show the design is wrong. A BLOCKER is first
a signal, then a fix.

- An **effort** is the request Mike approved and every PR stacked on it or
  continuing its unfinished acceptance. A later request on the same design
  starts a new count; a new PR, lane, reviewer or vendor does not.
- A **round** is a completed code-review verdict at one head, with any
  security review of that head. A review that ends without a verdict is
  recorded and not counted.
- A BLOCKER's **class** is the requirement, standard or boundary it breaks;
  its **root** is the one seam its reviewer names as the cause. Both are
  recorded verbatim, and the conditions below compare those labels.

Two rounds at most; no third round is asked for. The breaker trips when
any of these holds:

- the second round ends with a BLOCKER still open;
- a re-check finds a BLOCKER of a class no earlier round recorded;
- three BLOCKERs across the effort share one root, such as a path left
  unfollowed or a row judged by its absence;
- after the first review, the reviewed approach is replaced or its design
  takes an [architecture change](../../AGENTS.md#design-documents-and-comments);
- Mike pauses the effort or doubts its architecture.

When it trips, stop: no repair commit and no review round on any of the
effort's branches. Tell Mike the same turn, with the tally. An independent
architecture review follows
([nora-diagnose](../../.agents/skills/nora-diagnose/SKILL.md#architecture-verdict)):
a fresh session at high effort from a vendor other than every author's and
none of the effort's reviewers, given the request, the design and the tally,
never the builder's account. It may conclude keep, simplify or replace. Mike
rules before any more code; only his ruling restarts the count, and a second
trip goes straight to him. He is asked for that ruling, never for another
round.

Before each repair commit and each review request, the builder checks the
conditions against the tally and records the result in it. Each round's
reviewer verifies that record, adds its round and leads its return with the
breaker's state. The builder never rules that the breaker does not apply.
The tally leads the PR's `### Review` and every report to Mike:

```
Rounds <n> on this effort (<PRs>). BLOCKERs <n> in <k> classes; <m> share <root>.
Breaker: holds | tripped at round <n> (<condition>).
- round <n> BLOCKER: class <requirement>; root <seam>
```

Tries have a breaker of their own: [after two failures](../research/README.md#after-two-failures).

## Escalation

Proceed within the [standing authorities](../../.agents/lanes.md). Ask Mike
only to settle intent or authority, authorize spend, approve a deploy or
authorize a destructive host operation, or rule on a tripped
[circuit breaker](#circuit-breaker). Never stop for a yes or no, a
"continue?" or a merge: a PR whose required review passed merges once
every job on its head is green, and the report says so after. `nora-land` says
when a moved master needs a new run and how several PRs land together. Honor existing
limits and continue independent work while a decision is pending.

The repo owns the rules. When a ruling changes, edit or delete the old rule
in place the same day. Git keeps the history.

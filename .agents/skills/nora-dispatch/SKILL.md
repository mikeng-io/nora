---
name: nora-dispatch
description: Delegate a bounded part of a Nora effort, integrate its result or hand over unfinished work.
---

# Delegation and handoff

Follow the [workflow](../../../docs/engineering/orchestration.md). For work in
Linear, use the [existing issue](../../../docs/engineering/conventions.md#linear-execution).

## Assign work

- A hotfix or debug-and-fix loop without a settled brief is done by the
  orchestrator, not delegated ([workflow](../../../docs/engineering/orchestration.md)).
- Give the builder the request, what will prove it, the base commit, permitted
  changes and where to stop. Include any holds, spending limits and checks.
  Paste that prompt, as sent, into a sub-issue of the effort's Linear issue.
- For shared code, check who is already editing it and sequence overlapping
  changes. Use the prepared checkout and preserve any required unpublished work.
- Pick a [lane](../../lanes.md) and confirm the actual worker and checkout.
  Return the change to the orchestrator for integration without a separate PR.

## Take the result back

Read the diff and check results at the reported commit. Integrate the change
on the working branch, check affected interactions and compare the result with
the original request. Continue any authorized work that remains. A missing
measurement leaves that claim open. Send review findings to the builder's
running conversation and the re-check to the same reviewer's
([workflow](../../../docs/engineering/orchestration.md#review-once-before-merging)).

On handoff, give the next owner the branch and commit, evidence, outstanding
work, next action and any active holds. A delegated worker returns this payload
to the orchestrator; only the orchestrator updates the existing Linear issue.
On resume, verify the checkout and current result against the handoff.

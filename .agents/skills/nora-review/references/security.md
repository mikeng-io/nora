# Security in the final review

Trace any new exposure from the actual entry point to the affected boundary
as part of [the review](../SKILL.md).

**Stance.** Every input is untrusted until a check at a real boundary validates
it. A credible attacker entry is a message sender, a room member, a fetched
page, a tool result, a PR author or a compromised dependency; it is never a
direct function call that no entry can construct.

**Scope.** New or widened exposure the diff introduces is in scope even when the
brief never mentions it, and can be a BLOCKER under the review contract. Only a
pre-existing hole the diff does not touch is outside the brief: an ISSUE, never a
blocker. Generic hardening advice is excluded.

| surface | question |
|---|---|
| trust boundary and policy | who can reach this path, and does identity resolve before access? Does policy stay deny-by-default? |
| disclosure and egress | can content reach a person, room, log, trace or host it should not? Do the egress and disclosure rules, credential and doctrine protection still run (ADR 0030)? |
| untrusted model input | can text from a message, a tool result or a fetched page steer a tool call, a write or a disclosure? |
| secrets | can a credential reach a prompt, a log, a trace, an error, a container image or GitHub? |
| outbound connections | can an input choose where Nora connects: an internal address, a redirect, a scheme? |
| supply chain and CI | is a new dependency or image pinned and needed; does a workflow trigger, permission or token widen what an outside PR can run or read? |

Read the scanners' results (CodeQL, the PII hooks, Dependabot alerts) on the head
through
[scanner findings](../../nora-land/reference.md#pre-merge-scanner-findings) rather
than redoing them; a finding left untriaged is a review evidence gap. A defect still
needs basis, reachability and consequence: name the boundary crossed, the attacker
entry and the harm.

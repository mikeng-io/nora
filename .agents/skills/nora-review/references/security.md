# Security review

A security review answers: **what new way in does this change open, and can a
real attacker reach it?** It runs when triage records a security trigger
(`nora-work/references/lifecycle.md` «Security triggers»), as its own member
beside the code review on the same head, or alone on a change that earns no
code review ([council.md](council.md) «Standing roles»). It follows
`nora-review`'s steps, finding bar and return format; only the question, the
stance and the surfaces below differ.

**Stance.** Every input is untrusted until a check at a real boundary validates
it. A credible attacker entry is a message sender, a room member, a fetched
page, a tool result, a PR author or a compromised dependency; it is never a
direct function call that no entry can construct.

**Scope.** New or widened exposure the diff introduces is in scope even when the
brief never mentions it. A pre-existing hole the diff does not touch is an
ISSUE, never a blocker. Generic hardening advice is excluded.

| surface | question |
|---|---|
| trust boundary and policy | who can reach this path, and does identity resolve before access? Does policy stay deny-by-default? |
| disclosure and egress | can content reach a person, room, log, trace or host it should not? Do the egress and disclosure rules, credential and doctrine protection still run (ADR 0030)? |
| untrusted model input | can text from a message, a tool result or a fetched page steer a tool call, a write or a disclosure? |
| secrets | can a credential reach a prompt, a log, a trace, an error, a container image or GitHub? |
| outbound connections | can an input choose where Nora connects: an internal address, a redirect, a scheme? |
| supply chain and CI | is a new dependency or image pinned and needed; does a workflow trigger, permission or token widen what an outside PR can run or read? |

Read the scanners' results (CodeQL, the PII hooks, Dependabot alerts) on the
head rather than redoing them; a scanner finding left untriaged is a review
evidence gap. A defect still needs basis, reachability and consequence: name
the boundary crossed, the attacker entry and the harm.

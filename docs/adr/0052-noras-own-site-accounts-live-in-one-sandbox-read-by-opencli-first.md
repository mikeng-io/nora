---
class: adr
subject: Nora's own site accounts live in one sandbox of their own, read by OpenCLI first and by a free public reader second
owns: []
---

# 0052 · Nora's own site accounts live in one sandbox, read by OpenCLI first

- **Status:** accepted (operator, 2026-12-26)
- **Date:** 2026-12-26
- **Supersedes in part:** decisions 2, 3, 4 and 6 of
  [0022](0022-noras-browser-is-headed-chrome-with-a-vault-fill-broker.md), in what they say of
  logged-in profiles: their network, their credentials, their place and who sees their screen
- **Design:** [own site accounts](../design/social/accounts.md)
- **Index:** none until the behaviour lands
- **Work:** mikeng-io/nora-work#243

## Context

Nora reads X and LinkedIn, and gets her Instagram session, through a Chrome that runs on the host as
the deployment user. That user can use the container daemon and read `secret.toml`, so a page that
broke out of the browser would hold everything. Nothing had gone wrong; the loss would be total.

0022 had planned logged-in profiles inside her computer, apart by Unix user, with OpenBao as the vault,
and declined a second sandbox for its memory. Neither the profiles nor the vault was built, and her
computer has since become one machine for each unit, so there is no single one for her accounts.

Read on the host on 2026-12-26: X and Instagram had needed no sign-in since the middle of October. The
health check had visited X about 1,900 times since the end of September, while the log held six
successful reads of X by Nora since August. The check called X signed out for a day because one link had
left its page; OpenCLI had repaired that in 2.0.3, in November.

The operator asked for one way for all sites, isolated, free, able to read a private account, signed in
by Nora herself and repairing itself, and then for less machinery than the first draft had.

## Decision

1. **One sandbox of its own** holds the signed-in browser for all her site accounts. It is neither the
   host nor her computer.
2. **OpenCLI reads every site.** Monid's free endpoints are the fallback, where they have the site and
   the content is public. Nothing paid. Instagram has no fallback.
3. **The existing social bridge stays the only caller**, and moves into the release. It takes the
   credentials from `secret.toml`, which the operator fills, and does the sign-in in fixed code.
4. **Nora signs in herself on every site, once for each lost session.** A captcha, a checkpoint, a proof
   of identity or a code sent to a person goes to the operator, who opens the browser's screen.
5. **Three repairs, in order:** start the sandbox again, sign in, use the fallback. Then the operator.
6. **Instagram's reads stay on its bridge.** Only the origin of its session moves.

## Consequences

**Better**

- A page that breaks out reaches the site sessions, and not the host, the secrets or her memory.
- One way for every site; a new one brings no reader of our own.
- The bridge and its check come with each release. On the host they had stood still since October.

**Worse**

- More memory on a host that is short of it. The step that tries it stops above 1 GB more than today.
- One more sandbox under sbx, with its known fault of a start that hangs.
- One break-out reaches the sessions of all the sites, because a sandbox for each costs too much.
- Password and authenticator secret lie in one store, so together they are one secret.
- A sign-in by code can be challenged or cost the account. LinkedIn can ask for a government ID, which
  Nora has not. Reading these sites by automation is against their terms, before this and after.
- Reading depends on OpenCLI's authors; when a site changes, X has no fallback.
- What is asked of the fallback is seen by an outside company.

## Rejected

- **Keep the browser on the host and repair the check:** enough for the sign-ins, and leaves the
  exposure.
- **A separate host user without the daemon:** cheap, but on the same kernel and network. It is the way
  to take if the memory does not suffice.
- **X's paid interface:** allowed by the terms, but it costs money and reads no private account.
- **OpenBao with a fill broker:** a second secret store to run, for three accounts.
- **Site readers of our own, a copy of the sessions each day, a service of its own for the accounts:** in
  the first draft, and dropped as more than the faults seen so far ask for.

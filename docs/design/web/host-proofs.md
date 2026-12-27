---
class: design
subject: "strong proofs at the host: what whoever runs Nora does with a person's passkeys that the portal cannot do safely"
owns:
  - host code: "a one-time code the operator makes at the host and hands over in person, with which somebody who manages and holds no strong proof sets one up"
area: web
links:
  - {to: docs/design/web/sign-in.md, rel: uses}
  - {to: docs/design/identity/access.md, rel: uses}
---

# Strong proofs at the host

A person adds and removes their own [strong proofs](sign-in.md#passkeys-and-the-second-factor) in the portal.
Two things cannot be done there: giving the first one to somebody who already manages, and helping somebody
who lost every one. The first person of a new instance needs neither: their [set-up
link](../system/connections.md#set-up-from-nothing) makes one.

Whoever runs Nora can reach her database, so the host is the last word on who somebody is. There the
operator does what the portal cannot do safely, for one named person at a time:

- **See their strong proofs**, by kind, name and time, and **remove one**: a lost one, or one added from
  a borrowed phone. Here the last one of somebody who manages may go too, because the operator is there
  to help them set up the next.
- **Give them a host code.** It is shown to the operator once, who hands it over in person or in a call,
  never through a chat that a borrowed phone receives. Nora keeps only its digest.

The person signs in as always and types the host code where the portal says that a proof is set up at the
host. It then counts as a fresh proof with a strong one, in that session alone and for as long as any
other, and they add their passkey with it.

- **Only for somebody who may manage and holds none.** Whoever manages nothing needs only the code of a
  sign-in. Whoever still has a strong proof uses that, so a code never stands
  in for one that is only out of reach: the operator removes the lost one first.
- **Once, for that person, for ten minutes.** A new code or a removal ends the one before. Each takes a few
  tries and no more.
- **Removing one or giving a code ends every sign-in of the person**, and is recorded as done at the host
  with who did it and how it ended. One that stopped halfway says so, and the same act again finishes it.

---
class: design
subject: "sign-in to the portal: the ways in, the session, fresh proof and what an outage does"
owns:
  - sign-in: "proving to the portal which registered person this is"
  - sign-in code: "a one-time code Nora delivers to a person's own chat account, which signs in that person and nobody else"
  - fresh proof: "a proof of control made moments ago, required before an act that a borrowed device must not perform"
area: web
links:
  - {to: docs/design/identity/identity.md, rel: uses}
  - {to: docs/design/identity/linking.md, rel: uses}
  - {to: docs/design/security/README.md, rel: uses}
---

# Sign-in

Ory Kratos, which already holds the [identity record](../identity/identity.md#where-each-fact-is-held),
holds the credentials and the session too. The portal has no login of its own.

## Only people Nora already knows

Nobody registers. An identity exists because it was admitted, and sign-in proves
that a visitor is one. A provider account that no identity holds is refused, with
the same answer whoever it belongs to.

| way in | proves control of |
|---|---|
| **Discord**, **Telegram** | that account, at its provider |
| **a sign-in code** | a chat account Nora can write to privately, such as Signal or WhatsApp; she delivers the code there herself |
| **a passkey** | a device the person added after signing in another way |

- Nora provides Kratos with the accounts her [binding store](../identity/identity.md#where-each-fact-is-held)
  holds. A binding that ends takes its way in with it, and ends the sessions it
  opened.
- A request for a code answers the same, at the same pace, whether or not the
  account is known, so the roster cannot be probed. A code is short-lived, used
  once, limited in attempts and sent only to an account already bound. Sending one
  is a deterministic notification, and it never appears in a transcript a pass
  reads.
- Nora records which account each session was opened with. Where an act needs proof
  of one exact account, as [linking](../identity/linking.md) does, a session opened
  another way is not that proof.

## What people can reach of it

The portal exposes only the steps it uses: signing in, signing out, adding and
removing a passkey, ending a session. Everything else Kratos offers a person,
including registering, editing the record and attaching a provider account, is
closed. Attaching an account is a [link](../identity/linking.md), which needs both
holders; a settings page that could do it alone would go around that consent.

## The session

- It is checked on every request, with the identity's state. Suspending someone,
  or ending a session from You, takes effect on the next request.
- It belongs to the browser and is never readable by the page. Another client of Nora's
  API, such as the [command line](../api/callers.md#the-command-line), holds a session of
  its own, opened by signing in through the browser and ended in the same place.
- A session says who a person is. It grants nothing: what they may see or do is
  asked of [access](../identity/access.md) each time.

## Fresh proof

Some acts must not be possible on a phone left on a table: every management
operation a person makes, forgetting, unlinking, adding a passkey. They need a proof made moments
ago, by any way in the person holds. A missing or old proof asks for one; it is
never waived because the check could not be made.

## When it is down

An identity service that cannot answer is **unavailable**, not signed out. The
portal says it cannot check who you are and keeps what you typed. It never falls
back to an older answer or another list of people.

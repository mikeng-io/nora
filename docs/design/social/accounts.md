---
class: design
subject: how the site accounts that are Nora's own are kept, signed in, read through and repaired
owns:
  - own site account: "an account of Nora's on a site she reads, held by a signed-in browser and not by a messaging bridge"
  - accounts sandbox: "the one virtual machine that holds the signed-in browser of Nora's own site accounts and nothing else"
area: social
links:
  - {to: docs/design/social/README.md, rel: uses}
  - {to: docs/design/computer/README.md, rel: uses}
  - {to: docs/design/platform/instagram.md, rel: uses}
  - {to: docs/design/security/README.md, rel: uses}
---

# Nora's own site accounts

Nora reads X and LinkedIn as herself, because only an account its owner accepted can read a private
one. All her site accounts live in one accounts sandbox, are read in one way and are signed in by her.
A messaging account stays with its [bridge](../platform/README.md).

## Parts

| part | responsibility |
|---|---|
| **social bridge** | the service Nora asks for a read. It holds the read-only allowlist, chooses the reader, judges whether a session lives, signs in and reports health. No model runs in it |
| **accounts sandbox** | OpenCLI and one Chrome profile with the sessions. It reaches the listed sites and nothing of Nora's. It answers the social bridge alone, and shows its screen to the operator alone, over the private network |
| **sandbox service** | on the host, starts the sandbox and starts it again, as it does for [her computer](../computer/sandbox.md#runtime). Only it may |
| **free public reader** | Monid's free endpoints, the fallback |

## Reading

- **OpenCLI first, for every site.** It carries the site's own reading code. A site is added by its
  allowed reads, its addresses and its sign-in, never by a reader written here.
- **The free public reader second, and only when the first cannot answer.** Private, refused and not
  found are answers and are not asked again elsewhere, as for a [page](public-web.md#fetch-backends).
  It serves public content on the sites it offers for free, and never Instagram, whose bridge is
  its only source.
- **Free means free.** Code calls only the provider's free endpoints, because past their daily limit
  the provider goes on to paid ones, and the account there holds no money.
- **What goes outside obeys the egress rules** ([boundaries](../cognition/boundaries.md)): a private
  person's name or handle is not sent to the fallback.
- **The result names its reader**, and both share one result shape.

## Sessions

- **Signed out is what the site says.** The session cookie is gone or expired, or the site itself
  answers that nobody is signed in, twice and some minutes apart. A missing button, an error, a
  timeout or a refusal for too many requests means that it cannot be told, which is never reported as
  signed out and never starts a sign-in.
- **A read that worked is the proof of a session.** A check of its own visits a site only when no read
  has shown it for a day, because each visit is automated traffic on the account.
- **Nora signs in, once.** The attempt is recorded before anything is typed, so a restart cannot make a
  second. Another needs a session that worked in between, or the operator's word. None starts while
  the account's [halt](actions.md#1-isolated-write-bridge-independent-authorisation-and-durable-halt)
  stands.
- **A person is asked for what only a person can give:** a captcha, a checkpoint, a proof of identity,
  or a code sent by message or e-mail. The operator is told once for each change, opens
  the browser's screen and does it there. A code of an
  authenticator is made by the social bridge.

## Repair

| fault | repair |
|---|---|
| the sandbox does not answer | it is started again, once, by the sandbox service |
| signed out | one sign-in |
| still no answer, or the site changed its page | the free public reader where it can; corrected reading code comes with a release |

Repairs go in this order and each is proved by a real read. Until one is, the answer is unavailable.
After the last, the operator is told. The social bridge finds a sandbox that hangs by asking it for an
answer within a time limit; that a connection opens proves nothing.

## Boundaries

- **Every caller proves itself.** Nora, the Instagram bridge and the operator each hold a
  [credential of their own](../api/callers.md#her-services) at the social bridge, and it holds one at the sandbox.
- **The credentials are the social bridge's.** They reach the sandbox only while a sign-in is typed,
  into that site's own sign-in page, and are not kept there. No answer, health report, log, trace or
  picture carries a credential or a session. A credential is never an argument of a command, because
  other processes can read those and a tool may print them back.
- **No model drives this browser.** The model asks for a read and gets a result. `computer_run` and
  `web_browse` run in [other machines](../computer/README.md) that are never signed in.
- **The sandbox holds no mailbox.** Whoever holds a mailbox can reset every other password, so
  Nora's Google account is not signed in there.
- **One sandbox for all sites.** A page that breaks out of the browser reaches every session in it, and
  not the host.
- **Instagram is read through its [bridge](../platform/instagram.md)**, which already holds Nora's
  messages there. Its session is born in this sandbox, and the social bridge hands it to that
  bridge alone, by the credential it calls with.

## Why this shape

- **A sandbox apart from the host** because the browser of a site account runs pages of strangers. As a
  user of the host it stood beside every secret and the container daemon.
- **Apart from her computer** because there a model's commands run, in one machine for each unit.
- **OpenCLI and no reader of our own** because sites change their pages often and its authors follow.
- **Few repairs** because each repair is code that can fail as well, and a sign-in that repeats is what
  gets an account locked.
- **Reading a site this way is against the terms of X, LinkedIn and Instagram.** The operator accepts
  that an account can be lost.

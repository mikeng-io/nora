---
class: design
subject: "people Nora knows of who are not registered: how one is held, who may know it, and what happens when they join"
owns:
  - acquaintance: "a person Nora knows of only from what others told her: an entity of one unit with no account, never an identity"
  - acquaintance link: "the belief that an acquaintance is a registered identity, or an account nobody registered yet; it joins what is held of both without making them one"
area: cognition
links:
  - {to: docs/design/principles.md, rel: uses}
  - {to: docs/design/system/read-path.md, rel: uses}
  - {to: docs/design/cognition/graph.md, rel: uses}
  - {to: docs/design/cognition/claims.md, rel: uses}
  - {to: docs/design/identity/identity.md, rel: uses}
---

# Acquaintances

Much of what people tell concerns somebody Nora never meets: a colleague, a sister, a client. Such a person is an
**acquaintance**. She knows *of* them, and they are nobody to [access](../identity/access.md): they can say, see
and allow nothing. The examples are invented; Paul is a former colleague of Anna's.

| | identity | acquaintance |
|---|---|---|
| is known by | an account that was proven | what others said |
| is held in | the identity records, with a pointer in each unit's graph | one unit's graph, and nowhere else |
| can sign in, be in a room, hold a permission | yes | no |
| is written by | code | the reflection loop, from what was said |

## How one is held

- **An acquaintance is an inferred [entity](graph.md#five-kinds)**, admitted like any other with a claim about it that
  cites who told her. It has names, a profile and [relations](relations.md) to others as every person has.
- **It keeps the sources it was told with, its name included.** So the [one check](../principles.md#one-check) covers it
  as it stands: Paul told of in Anna's private chat or call is known there alone, and nobody else learns that she knows a Paul.
- **Told in two places is two acquaintances** wherever they may not be shown to the same people. She may believe that they
  are one person and says so in a claim, which has the sources of both. They are never merged, for that would carry
  what was private into the group.
- **Whoever may be a member is no acquaintance.** While she cannot tell whether *Paul* is somebody registered, it stays
  an open question at low confidence.

## When they join

Paul gets an identity like anybody else, by [registration](../identity/registration.md). What was known of him plays no
part in it: it lets nobody in, proves no account and fills in nothing.

- **She works out by herself that he is the one she knew of**, from the name, who brought him and what is said. The
  result is an **acquaintance link**, a belief that can be revised. The word of whoever told her of him settles it for
  what they told.
- **Each acquaintance has its own link**, inside its unit. Nothing links across units.
- **What she learns from then on is about his identity.** What was held before stays where it was and is read
  through the link by those who may know both.
- **A wrong link is taken back** and leaves nothing to untangle, because nothing was moved.

## What was said of them before

Whoever joins a room gains what came from it. For what was held *about themselves* that would be wrong: it was
said to people who did not expect them to hear it. The [principle](../principles.md#what-is-held-of-somebody-who-was-not-there)
closes it to them, and [Clearance](../system/read-path.md) decides it like everything else.

| from before Paul joined *Friends* | in *Friends*, Paul among its people | Paul's private chat and pages | Anna's private chat |
|---|---|---|---|
| that he was known of, and by what names | no | no | yes |
| a note that tells something of him, also one about somebody else (*Anna worries about Paul*) | no | no | yes |
| the messages such a note cites | no | no | yes |
| what was made from such a note | no | no | yes |
| a plan he is only part of | yes | yes | yes |
| any other message, or a summary of the talk, that speaks of him | **yes** | **yes** | yes |
| what Anna told in her private chat | no | no | yes |

- **The record says it.** A note that *tells something of* an acquaintance carries that among its sources, so what is made
  from the note is limited too. It needs no date: what is learned after he joined is about his identity.
- **A plan is no exception, it tells nothing of him.** That he comes to dinner on Saturday is the plan; that he is
  newly divorced is a note of its own. It stays open because it is often why he was brought in.
- **A cited message is closed by itself and passes nothing on.** A message says only which room it is from, so it is closed by
  its id, which is read [together with the links](../system/read-path.md#four-clearances). A plan from the same message stays open.
- **A link closes as soon as she thinks it likely**, and whoever it was learned from: a closed record reads as one that
  does not exist, so closing tells nothing. To *speak* of the link takes readers who may know its sources.
- **He may be there before he is registered.** A link can therefore point at an account nobody registered yet. It
  closes what is held of that one acquaintance, and an account she connects with nobody closes nothing here.
- **When links cannot be read**, what tells of acquaintances is unavailable, never *nothing*, and all else still answers.
- **What he asks her to forget about himself** reaches the linked notes of the rooms he is in. The answer never says whether
  there were any.

**Limits, known and accepted**

- Nobody can say surely of an old message whom it means: a nickname is missed and a namesake is hit. So a message that no
  closed note cites, and a summary of the talk it was in, can still be used with him there.
- Until she connects a newcomer with the acquaintance, nothing is closed to them.
- She cannot tell a surprise planned for him from a dinner he is invited to.

## In a live call

*This is Paul*, said aloud, is a line of the call like any other, from which the reflection loop learns of him
afterwards. That a **face** in the picture is his takes the caller's press, and holds
[until the call ends](../voice/live-call.md#who-is-in-the-picture). No face of an acquaintance is ever kept: they have no
way to say [yes or no](../media/consent.md) to it.

## Why this shape

- **Not an identity without an account.** Identities carry access, and a name that somebody said proves nothing.
- **No list of its own.** It would be a second memory with a second answer to who may know what.
- **A link and no merge.** A merge cannot be undone, and gives the joined whole to whoever could see one half.
- **Not everything from before he joined.** That is the only complete rule, and with each newcomer the
  group would lose its memory.

**The reading that would reopen this**: links that are often wrong; people who find out in ordinary use what was said of them
before they came; or groups in which she falls silent about what everybody there knows.

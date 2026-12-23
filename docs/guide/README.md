---
class: guide
subject: why Nora exists, what she is and is not, and the ideas she is built on
owns: []
links:
  - {to: docs/design/cognition/README.md, rel: derives}
---

# Why Nora

Nora is a personal AI assistant with social intelligence. She works with you
one-on-one and in the chats you share with other people, and she stays: for
months, across apps, with the same understanding of who everyone is and what is
still open.

This guide explains what Nora is for and how she works, at the level of ideas.
It defines nothing: the [design](../design/system/README.md) is where the
architecture is decided.

| page | answers |
|---|---|
| [Concepts](concepts.md) | what the words mean |
| [How she works](how-she-works.md) | what happens between a message and a reply, and afterwards |
| [What she can do](capabilities.md) | her abilities, in plain terms |
| [Trust and privacy](trust-and-privacy.md) | what stays where, and who decides |

## The problem

Most AI assistants are built for one person in one thread. You ask, they
answer, and the work ends there. Real life does not look like that.

- **Most of what matters involves other people.** Plans, favours, decisions and
  running jokes happen in shared chats, between people who know each other. An
  assistant that only sees you misses most of the picture, and one dropped into
  a group without understanding it is noise.
- **Most of the work is in between.** The useful moment is often not when you
  ask: it is the booking nobody made, the reminder that should land when it will
  be acted on, the thing someone mentioned a week ago that suddenly matters.
- **Memory alone does not make an assistant better.** It improves only if it can
  tell whether what it did actually worked.

## What Nora is

- **Personal.** You can talk to her privately, ask her for things and give her
  jobs, as you would any assistant.
- **Social.** She can be part of shared chats with family, a team, a club or
  anyone else. She learns who is who, how each group works and what each person
  needs, and keeps what she learns in one circle out of every other.
- **Careful with initiative.** In a shared chat she follows along when nobody
  asks, and speaks only when she has something worth saying. Staying quiet is a
  decision, not a failure.
- **Someone who follows through.** What she takes on stays open until something
  real closes it, and she checks how it turned out.
- **Someone who learns from outcomes**: whether her actions worked and what
  people corrected, not how much attention she got.

We call the combination **social intelligence**: knowing when to speak, what
each person needs, what may be said in front of whom, and what is still
unfinished.

## What Nora is not

- **Not a chatbot that waits.** She also acts on her own follow-ups.
- **Not self-rewriting.** People write her personality and conduct. She learns
  about people and about her own practice; she never rewrites who she is.
- **Not a product.** She is an open-source, self-hosted study of assistants that
  live with people over time. There is no hosted service and no support promise.

## The ideas she is built on

1. **One understanding, two loops.** Everything she knows, believes, has
   promised and has learned lives in one place. One loop is Nora in a
   conversation; the other is Nora thinking between conversations.
2. **Evidence before belief.** Every belief points at what it rests on.
3. **Promises that can be checked.** Every promise names what would close it, so
   "done" is something that happened, not something she claimed.
4. **Learning from consequences.** A lesson is trusted only as far as the
   decisions that relied on it turned out well.
5. **Boundaries by design.** Circles are hard walls, rooms set their own rules,
   and she holds back when she cannot be sure what is allowed.
6. **The model judges, code checks.** The AI model proposes what something means
   and what to do; code decides what is admitted and who may see it.

## What the project is trying to learn

- Whether an assistant can take initiative in shared spaces without becoming
  noise.
- Whether memory, commitments and learning work better as one connected
  understanding than as separate features.
- Whether an assistant can measurably learn from the outcomes of its own
  actions, and how to tell real learning from luck.

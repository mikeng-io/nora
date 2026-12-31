---
class: adr
subject: The portal is rebuilt as a static app that calls Nora's own API; every installation signs in through Ory
owns: []
---

# 0044 · The portal is a static app over Nora's own API, and every installation runs Ory

- **Status:** accepted (operator, 2026-12-20); where its controls start from is superseded by
  [0047](0047-the-portals-controls-are-its-own-and-its-conversation-runs-on-assistant-ui.md), and Keto
  in Decision 4 by [0056](0056-nora-answers-who-may-do-what-from-her-own-record-and-keto-goes.md)
- **Date:** 2026-12-20
- **Extends:** [0020](0020-documents-are-json-specs-the-portal-renders.md): its catalogue also
  serves the cards in Nora's messages.
- **Index:** none until built

## Context

The portal was made when Nora held transcripts and a few kinds of note. She now holds a graph of
intentions, situations and claims with their sources, and only engagement speaks. Most of the old
pages show things that no longer exist, and none shows what she holds open.

The old portal is a Next.js server that decides who is signed in, then calls an internal Nora API
on that person's behalf. With files, that API believes the person it is told. With Ory, the server
signs each request and Nora verifies it, so identity is settled twice and the signing key sits in
the process that faces the internet. Everything but the privacy and terms pages is behind sign-in,
and those two are fixed text, so server rendering serves no visitor.

Identity has two backends, files or Ory, each with its own sign-in, management and evaluator, and
a contract suite that holds the two to the same answers. The operator ruled on 2026-12-20 that the
portal is built new, that its conversation is the person's existing private one, and that Ory is
required for every installation.

## Decision

1. **The portal is a static app.** It is built to files and served from a small container behind
   the existing tunnel: Vite, React, TanStack Router and Query, installable as a PWA. The same
   files could be served by Cloudflare without a change to them.
2. **It calls Nora directly, on its own origin**, as one caller of Nora's one API
   ([0045](0045-nora-has-one-api-and-every-client-derives-from-it.md)), through a door that
   establishes the person from the Kratos session on every request and serves nothing else.
3. **Pages are code; only cards and documents are composed by Nora**, through one closed
   catalogue and `@json-render/core` and `/react`. The app's controls start from shadcn source,
   owned and themed in this repository. `@json-render/shadcn` stays rejected, for 0020's reasons.
4. **Every installation runs Ory.** Kratos holds identity, credentials and sessions, Keto the
   grants. Auth.js goes. An installation on files is converted once, after every question of who
   may do what has been asked before and after and answered the same. The file backend goes in a
   later release than the conversion, when the evals and the import no longer run on it.
5. **Nora's words are not streamed.** The portal shows which step she is at, then the whole
   guarded message.

## Consequences

- One place decides who is asking, and it is the place that answers.
- A page needs no second server, session store or secret.
- One way to hold identity and access: one evaluator, one management path, one set of tests.

**Worse**

- **A small installation runs two more services**, with their databases and upgrades. Kratos must be
  backed up with Nora, because a passkey is held nowhere else; Keto is rebuilt from her record.
- **Until the file backend goes, both are kept working**, so that there is a way back.
- **An Ory outage reaches further than sign-in.** Access checks become unavailable, so Nora
  stops acting wherever she must check one, rooms included. With files she kept answering.
  What arrives meanwhile waits and is recorded late.
- **Nora's process faces the internet** through the new listener, where the old portal stood in
  front. Its size and its tests are what limit a fault there.
- **A long reply feels slower** than in an assistant that streams.
- **The old portal's pages are all rewritten**, including the ones that worked, and its shared
  media shelf has no successor.

## Rejected

- **Keep Next.js and replace the pages.** It keeps a second place that settles identity, and a key
  that can speak for anyone, for rendering nobody needs.
- **A server between browser and Nora, on Cloudflare Workers.** It would hold a credential for
  Nora and repeat each access decision, away from the stores that answer it.
- **Let Nora compose whole pages.** Each visit would wait on a model and cost a call, and a page
  that moves cannot be learned.
- **Keep files for small installations.** Every identity rule would be built and tested twice.
- **Stream, and guard sentence by sentence.** The guard judges a message whole, and what has been
  shown cannot be withdrawn.

Reopen the static app if a page must be readable without signing in. Reopen streaming if the guard
can judge a prefix safely and the measured wait keeps people from using the conversation.

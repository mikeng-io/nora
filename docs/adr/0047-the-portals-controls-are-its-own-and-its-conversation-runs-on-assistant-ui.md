---
class: adr
subject: The portal's controls are plain elements in Nora's own look, and its conversation runs on assistant-ui's unstyled parts
owns: []
---

# 0047 · The portal's controls are its own, and its conversation runs on assistant-ui

- **Status:** accepted (operator, 2026-12-22); decision 1 is superseded by
  [0051](0051-the-web-apps-controls-come-from-the-official-shadcn-set-on-base-ui.md)
- **Date:** 2026-12-22
- **Supersedes in part:** [0044](0044-the-portal-is-a-static-app-over-noras-own-api-and-every-install-runs-ory.md):
  only the sentence of its decision 3 that has controls start from shadcn source. The rest of 0044
  stands, `@json-render/core` and `/react` for cards and documents included.
- **Index:** none until the portal is served

## Context

0044 had the portal's controls start from shadcn source. shadcn's source is written in Tailwind
classes, and the portal was built without Tailwind: one stylesheet over the tokens of the
[appearance design](../design/appearance/README.md). By the time its pages stood, the controls they
need were native buttons, inputs, a dialog and lists, each a few lines of that stylesheet.

The conversation was also built by hand, and lacked what a person expects of one: it did not hold
its place when earlier lines came in, had no way back to the latest, and no way to answer one line
or to point at a record while typing. Each is behaviour, not look, and each is easy to get subtly
wrong with a keyboard, a touch screen or a screen reader.

## Decision

1. **The portal's controls are its own**: native elements in its one stylesheet. No shadcn source
   and no Tailwind.
2. **The conversation runs on `@assistant-ui/react`'s primitives**, which bring behaviour and no
   look: the message list and its scrolling, the message box, `@`, quoting, copying, suggestions
   and earlier lines. The lines and what waits to be sent stay the portal's own; the library is
   handed them and keeps nothing.
3. **What it offers against the design stays off**: streaming, showing reasoning, editing or
   branching a message, a list of conversations, its cloud, and its own way of drawing what a model
   composes, which is the document catalogue's job.
4. **Voice typing and reading aloud stay off** while they rest on the browser's own speech service,
   because some browsers send what is said to their maker.

## Consequences

- One look has one source, and no class vocabulary beside it.
- The parts of a conversation that are hard to get right are maintained elsewhere.

**Worse**

- **The portal downloads more**: about 115 kB compressed for the conversation, which therefore
  loads after the page it sits beside.
- **A dependency before its 1.0** sits under the conversation, and its `@` list is among the
  parts it still changes. It is pinned exactly and wrapped in three files.
- **A control shadcn would have given**, such as a combobox or a date picker, is written here when
  one is needed, with its keyboard behaviour.

## Rejected

- **shadcn source with Tailwind beside the stylesheet.** Two ways to say every colour and size, to
  replace controls that already work.
- **assistant-ui's styled components.** They are shadcn source.
- **Keep the conversation by hand.** It sits beside every page, and each missing behaviour would
  be written and tested here for the keyboard, touch and a screen reader.

Reopen the first decision if the portal needs several complex controls at once. Reopen the fourth
when speech is recognised on Nora's own machine or on the device.

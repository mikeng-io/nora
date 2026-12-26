---
class: adr
subject: the web app's controls and common patterns come from the official shadcn/ui set on Base UI, in Nora's look
owns: []
---

# 0051 · The web app's controls come from the official shadcn set on Base UI

- **Status:** accepted (operator, 2026-12-26)
- **Date:** 2026-12-26
- **Supersedes in part:** decision 1 of
  [0047](0047-the-portals-controls-are-its-own-and-its-conversation-runs-on-assistant-ui.md), and
  decision 2 of [0048](0048-the-portals-glass-and-the-controls-on-it-come-from-glisse.md) for
  switches and a choice among a few
- **Index:** none: this governs how the web app is built, not how Nora behaves

## Context

0047 had each control written here as a plain element, and said to look again once several complex
controls were needed at once. They are: a large view for pictures and films, a row of several of
them, lists to choose from, tables, and dates. Each control made here took rounds of design and of
review for its keyboard, its touch and its screen reader. The operator does not want that time
spent: a ready set decides what a control is and how it behaves.

## Decision

1. **A control or a common pattern comes from the official shadcn/ui set on Base UI.** Nobody
   designs one here. Only what the set does not have is made here: the map, the graph, the weave
   and Nora herself.
2. **Its source stays as it was fetched**, in `portal/src/ui`. Tailwind reads class names there and
   in the pages that use the set, and nowhere else.
3. **One file gives the set Nora's look**, `portal/src/ui/ui.css`: its names for colour, size,
   corner and type take the values of Nora's own, so light, black and navy follow by themselves.
   What looks wrong everywhere is put right there.
4. **Glisse keeps the glass**: the material of what floats, its buttons on the map and the graph,
   the button that opens the conversation, and its menu. Its switch, its choice among a few, its two
   kinds of window and its spinner go, each with the page or the shared part it stands in. The menu
   beside every page had such a choice, so two kinds stood beside each other until that part had
   moved, and with both kept for good they always would.
5. **Pages move one at a time**, each when it is changed anyway and the rest together. A rule of the
   old stylesheet goes with its last user.

The conversation stays on assistant-ui, and cards and documents on json-render.

## Consequences

- A builder looks a control up and does not draw it, and a reviewer does not judge one.
- The keyboard, focus and screen reader behaviour of controls is maintained elsewhere.
- The set can be fetched again without losing Nora's look.

**Worse**

- **Two ways to style stand side by side** until the last page has moved: the old stylesheet and
  the set's class names.
- **More is downloaded.** The stylesheet every page needs grew from 47 to 54 kB compressed, and a page
  that uses the set also loads the parts of it that it uses: Manage, the first, 28 kB compressed, and
  36 kB more where somebody has a longer list of units to choose from. On a line of 1.6 Mbit/s and a
  processor slowed four times a first visit to Manage stood 0.6 s later for it. The opened page's own
  code is asked for at once since then, which leaves less than 0.1 s; at 10 Mbit/s there is no
  difference. A page that moves is measured the same way:
  Settings stood 0.15 s later at 1.6 Mbit/s, and the choice of light or dark in the menu comes 0.7 to
  0.9 s after the first page there, which itself is no later.
- **Firefox before 128 is no longer served**, because Tailwind's rules need what came with it.
- **The set's names are English words such as `grid` and `flex`.** An old class of the same name
  would get the set's rule once its page is read for class names.
- **A look of the set's own remains** in what the variables do not reach, such as the size of a
  switch.

## Rejected

- **shadcn.io and other collections.** They are other people's work, and some ask for an account
  or a token to install, which a public repository cannot rest on.
- **The set over Radix.** The set offers both. Base UI is what the operator chose.
- **Putting the old stylesheet in a layer under the set.** It would have changed which rule wins on
  every page at once, over Glisse's own styles too.
- **Keep both kinds of switch.** One page would then answer one gesture in two ways.

Reopen this if the set stops being maintained or cannot take Nora's look on a real page.

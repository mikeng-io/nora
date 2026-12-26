---
class: adr
subject: What floats over the portal's pages is glass, drawn with its switches and choices by the Glisse library
owns: []
---

# 0048 · The portal's glass, and the controls on it, come from Glisse

- **Status:** accepted (operator, 2026-12-22); decision 2 is superseded for switches and a choice among a few by
  [0051](0051-the-web-apps-controls-come-from-the-official-shadcn-set-on-base-ui.md)
- **Date:** 2026-12-22
- **Supersedes in part:** [0047](0047-the-portals-controls-are-its-own-and-its-conversation-runs-on-assistant-ui.md):
  its decision 1, for switches, a choice among a few, the phone's bar, and the buttons on the map and to open the conversation.
  No shadcn source and no Tailwind stands, and so does the rest of 0047.
- **Amended:** 2026-12-23 (operator): on a phone the places are behind one round `Menu`, not a bar, and decisions 1 and 2 say so
- **Index:** none until the portal is served

## Context

The operator asked for the glass of Apple's latest systems and pointed at
[Glisse](https://glisse.kelvinzhang.com/). Frost alone is one line of a stylesheet. Glass that bends
what lies behind it is not: Chrome and Safari need different ways to draw it, and a switch or a
choice in that material has to follow a finger, a keyboard and a screen reader as it does so.

## Decision

1. **What floats over something that moves or scrolls is glass**: the menu, the conversation, what
   lies on the map, the phone's button and the lists that open over a page. A page's own content is not.
2. **The material and its controls are Glisse's**, coloured from the portal's tokens: `Glass`,
   `Button` on the map and to open the conversation, `Switch`, `SegmentedControl` and `Menu`. Every other control stays a native
   element in the one stylesheet.
3. **Only small controls bend what is behind them.** Large panes are frosted (`src/shell/Glaze.tsx`).
4. **Glass gives way.** It is solid where the system asks for less transparency or more contrast,
   and on a device that falls behind while it is drawn.

## Consequences

- The map runs edge to edge, and the menu and the conversation lie on it.
- Dragging the map on a fast machine stays at about 160 frames a second. With large panes bending
  too it was about 85, which is why they do not.

**Worse**

- **A young dependency** that one person maintains draws every switch. It is MIT, has no
  dependencies of its own, and is pinned exactly.
- **A slow device pays for the frost** until it is found to be slow: about a third of the map's
  frames with the processor slowed six times.

## Rejected

- **Write the glass here.** One way to bend light for each browser, and a switch that follows a
  finger, to write and keep for a look a small library already has.
- **React Bits and similar collections.** Their licence does not allow their source to be passed on
  in a public repository.

Reopen this if Glisse stops being maintained or a browser gives the material itself.

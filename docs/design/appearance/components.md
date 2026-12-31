---
class: design
subject: interface components and how Nora appears in them
owns:
  - Nora in the interface: "where and how Nora herself, her words and her presence are shown among people in the portal"
area: appearance
links:
  - {to: docs/design/appearance/README.md, rel: uses}
  - {to: docs/design/appearance/colour.md, rel: uses}
---

# Components

## Buttons

- **Primary:** a copper pill, 44px, `on-action` text. One primary per view.
- **Quiet:** ink text, transparent, a paper 4 fill on hover.
- **Outline:** border 7, ink text.
- **Destructive:** danger text with an icon; a filled danger button only inside
  a confirmation.
- **Third-party sign-in** shows the third party's own mark in its own colour, on an
  outline button.
- Touch targets are at least 44px.

## Inputs and panels

Inputs: raised fill, border 9, 44px, 10px radius, a 2px copper focus ring,
labels above in sentence case. Panels: surface fill, hairline border, 16px
radius, 16 to 24px padding, no eyebrow labels.

## Glass

- **What floats over something that moves or scrolls is glass**: the menu, the
  conversation, the panels and controls on the map, the phone's button and its list, the lists that
  open over a page. What a page says is never on glass of its own.
- **Glass never lies over words inside glass.** A list that opens within a pane, such as
  what @ finds in the conversation, is solid: the inner one could not blur them.
- Large panes are frosted and tinted raised, so words on them read as on a panel.
  Only small controls bend what is behind them.
- It turns solid for a person who asks for less transparency or more contrast, and on
  a device that cannot keep up. Nothing is said by seeing through it.

## Nora in the interface

- One icon stands for her everywhere in the interface: [the clasp emblem](identity.md#the-clasp-emblem).
  It is beside the wordmark, the favicon, the app icon and her avatar.
- Among other people's round avatars (a transcript, a member list) it sits on a
  petal-wash disc, with a 2px petal ring while she is active.
- Where the interface speaks of her alone (the rail, the head of the conversation, her
  own page) the emblem stands in [her rosette](motion.md), which shows what she is doing.
- The [World](../web/world.md) is the one place of the interface where she herself is pictured. Her state there is
  the rosette's, in the same words.
- Her words sit on petal wash; everyone else's on surface. Her presence dot is
  petal; other people's are their person hue.

## Navigation

- **Stage:** a thin top bar over the scene, her mark and the NORA wordmark on
  the left, the language on the right. The public site is an introduction, so
  it carries no sign-in. A scene indicator is a list of real links to each
  scene.
- **Desk, desktop:** a left rail of glass, icon plus
  label, the active item in copper text on paper 4.
- **Desk, mobile:** on a phone, held either way, one round button of glass at the bottom right, which grows into a
  list of every place with Nora nearest the thumb. In the [control panel](../web/control-panel.md#on-a-phone) it stands in
  a solid bar at the foot, which keeps its own place. The conversation with her opens as a
  sheet over any page, and beside it on a desktop.

## Map

The city as a paper model, never a provider's default: warm paper in the light
theme and navy in the dark one, with hills and buildings standing up and shadows
from where the sun is at the moment shown. People and their one route take their
person hue, the route dotted along rail; events are copper flags, solid when
settled and outlined while a place is open; places are indigo or paper marks;
Nora is petal. The live-position pulse is the map's only loop.

## Data and states

- **Charts:** a single series is indigo, and so is every amount; people take their
  person hue; other series step through indigo 9, paper 9 and copper 9, which stand at
  3:1 on a card in every lighting and each beside one that is lighter or darker. What
  was left out is hollow and a fault is hatched in danger; petal only for Nora.
  Gridlines are hairline, axis text ink-soft, values mono.
- **State** is never colour alone: success and danger carry an icon and a word.
- **Empty:** what will stand here and what brings it there. A whole page says it in a
  heading and a sentence, beside a large drawing of its own made of the thread, in which
  the [ribbon](motion.md) behind the page begins. A part of a page has one sentence in
  ink-soft. Mini Nora may appear small; never a generic illustration.

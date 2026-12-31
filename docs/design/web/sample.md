---
class: design
subject: "the sample: the web app with invented people in it and no Nora behind it"
owns:
  - sample: "the web app built to answer itself with invented people, rooms and matters, with no way to any Nora"
area: web
links:
  - {to: docs/design/web/README.md, rel: uses}
  - {to: docs/design/web/conventions.md, rel: uses}
  - {to: docs/design/web/world.md, rel: uses}
---

# The sample

The sample is the web app itself, with invented people in it. It is where a page is built and tested before Nora serves
it, and where somebody who has no Nora can see what living with her is like: on a stage, in a film or by themselves.

It is **the same app at the same release**, never a demo made beside it. What is shown there is what a person with a
Nora gets.

## Invariants

- **It has no way to a Nora.** Which of the two a build is, is settled when it is built. Neither can turn into the other
  while it runs, and there is no switch, so invented and real things never stand on one page.
- **It always says what it is**: that its people are invented and that what Nora says there was written beforehand.
  Nothing in it passes for a model at work.
- **Nothing leaves the tab.** What a visitor types or presses changes the sample in front of them, is sent nowhere and is gone
  with the tab. It asks for no name, opens no microphone and no camera, and offers no
  way to a service outside, such as a map elsewhere.
- **It invents everybody.** No person, message, place of somebody or picture in it comes from a real group.
- **It is as untidy as she is.** It answers in the [shape of the real API](conventions.md#words), also where it tells a story: a
  story is more rows, never tidier ones.

## What it tells

It holds one story that goes from place to place: a matter seen in the [World](world.md), its thread, how it came about in
the [graph](graph.md#ways-through-it), and what changes when somebody says something new. A visitor brings the next thing
about by a press that says what will happen, and sees it arrive as it would arrive from her.

Open to the public, it needs no sign-in, stands at an address of its own and opens on the World. Everywhere else
it opens as the web app does.

## Why this shape

- **The app, not a film of it.** A demo built apart shows what somebody wished for and drifts from what there is.
- **Chosen by the build.** A mode inside the real app would be one fault away from showing a real group on a stage.

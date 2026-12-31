---
class: design
subject: motion, how the desk confirms and its one thread lives, and how the stage lives
owns:
  - picture place: "a place of the desk that is a picture of what was read and fills the window: the map, the graph, the World and a call"
  - scroll is the timeline: "each stage scene is scrubbed by scroll position, plays backwards on scroll up, and never traps the wheel, the keyboard or find-in-page"
area: appearance
links:
  - {to: docs/design/appearance/README.md, rel: uses}
---

# Motion

## Desk: motion confirms, and one thread lives

- Durations: 100ms under the pointer, 160ms by default, 240ms for popovers and
  sheets, 320ms for route changes.
- Easing `cubic-bezier(0.2, 0, 0, 1)` in and `cubic-bezier(0.4, 0, 1, 1)` out.
- `transform` and `opacity` only. Only live state and the thread loop: a presence
  pulse, Nora's rosette, an open-ended spinner, the ribbon behind the page, the flames of
  the [World](../web/world.md), and her picture in a call.
- **One ribbon of thread lies behind the pages.** It drifts, parts around the
  pointer and moves to a new lie when the page changes, so going somewhere is
  following the thread. On the sign-in page it leaves the last knot of the story
  and opens out; on Nora's own page it leaves her clasp; on an empty page it
  begins in what is drawn there, which is drawn once and then stands still. It runs
  through no words, and lies where the page leaves it room: under the last line or the shorter
  column, in the corner beside the title where a page is longer than the window, at the free side
  of the list of threads, and behind the card that You begins with. It says nothing the page does not say, and
  it is put away where the page [is a picture](#places-that-are-a-picture).
- **Nora's rosette is her live state.** Her thread is wound about the clasp in five
  petals. It turns slowly while she is awake, opens as someone types to her, gathers
  into a swell that runs round while she works, ripples when her words arrive, and lies grey and still
  when she cannot answer or [nobody can say](../web/status.md#how-she-is). Words beside it say the same.
- **In a [live call](../voice/live-call.md) she is there in person, drawn in light**: her five petals as a
  body, and round them the net of her mind. It fills the window
  only while the call lasts, and is always night, in the dark that the device has. Her petals move with the sound of her
  real voice and with nothing invented in its place. She turns to the person while they speak, gives them the word
  when they speak over her, and gathers while she looks something up, when the words of that look that the page may
  show stand in the net and what she found goes into her as she says it. Her gestures follow her own words and end
  within three seconds. A word beside her says the same as her mood.
- **What is touched answers.** The thread beside a row leans to the hand and springs
  back, a length of time is pulled between two knots, a tool on her thread swings, a
  figure rolls to its value, a document grows out of its sheet. An answer ends when
  the hand leaves or within a second, and nothing waits for it.
- **What is still read has its shape at once:** a skeleton as high as what takes its place, or a turning
  mark where nobody knows the shape, as on a map. Both are ready-made parts, and one component places them.

### Places that are a picture

The [map](../web/map.md), the [graph](../web/graph.md), the [World](../web/world.md) and a call fill the window. They are
the desk's, and keep the same rules; in a call she herself moves as told above:

- **The view moves only for a hand, a telling or somebody who was chosen to be followed** on the map, and else comes
  to rest within two or three seconds. Words that are being told stand still meanwhile.
- **At rest almost nothing moves**: a live position's pulse on the map, what is still open in the graph,
  the flames in the World, her light in a call.
- **In the graph and the World a thing is plucked**, and rings out within a second: a thread by the hand that
  touches it, a matter in the World once when it changed. Only a difference this reader may see plucks anything, and what is
  gone leaves without a sign.
- **The same is there in words**, as a list, for whoever cannot or will not use the picture.
- **From one to the next a thing keeps its name.** What was pressed is carried on as the title of what opens. The strands behind the
  last page unwind into the threads of the graph, and her clasp opens into the petals of a call when it was begun from
  the World. Two pictures of her never stand at once.

## Stage: the world moves, Nora lives

- **Scroll is the timeline.** Each scene is scrubbed by scroll position and
  plays backwards when you scroll up. The camera travels through the world; fog,
  water and light move with it. Nothing traps the wheel, the keyboard or
  find-in-page, and every scene can be passed with an ordinary scroll.
- **The world may move on its own** while it is on screen: fog drift, water,
  lantern flame, wind in the trees. Off screen, it stops.
- **Nora is alive, not animated.** She breathes, blinks, follows the pointer or
  what the story wants her to look at, speaks her recorded lines with lip sync,
  and her hair and coat answer the same wind as the fog. Her timings are a
  body's: a breath about four seconds, a blink a quarter of a second.
- **She moves between scenes by hopping.** Each scene has its own pose; she
  crouches, leaves and lands in the next through the camera's move. Her
  performance per scene is fixed to scroll position, so it plays the same way
  every time.
- **Interaction teaches.** The one or two gestures a scene asks for (hold,
  drag, poke) act out what the scene says. None is required to read on.
- **Sound is asked for.** Nothing is heard until the visitor turns sound on;
  her voice plays only on request, and its words are always written beside it.

## Reduced motion and fallbacks

With reduced motion, no script, a data saver or no WebGL2, every scene shows
its key frame as a still with its full text, and scenes cross-fade. Live state
keeps going; everything else stops. The whole story reads without the world. On the
desk the ribbon and the rosette lie still where the page wants them, in a call she is one still picture
for each mood with the mood in words, and a person can
ask for that on their device whatever its own setting is.

## Performance

The stage is measured, not assumed: the first scene interactive within 2.5 s on
a mid-range phone over 4G, later assets loaded as the visitor approaches them,
60 fps on desktop with no long frames on a mid-range phone, and the renderer
paused while hidden. A scene that misses its budget is cut down, not shipped
slow.

The desk never makes a person wait for what it draws. When frames come late it draws
fewer dots, then holds still, and while nobody touches it, it draws only as often as a
drift needs. Her picture in a call is loaded when one begins and is drawn less sharply
when frames come late; the sound never waits for it.

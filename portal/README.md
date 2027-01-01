# Portal

The signed-in web app: a static app that calls Nora's API on its own origin
([design](../docs/design/web/README.md), [ADR 0044](../docs/adr/0044-the-portal-is-a-static-app-over-noras-own-api-and-every-install-runs-ory.md)).
[`../deploy/portal/`](../deploy/portal/README.md)
serves the built files.

```bash
npm ci
npm run dev      # sample data, at http://127.0.0.1:5173
npm run check    # types from the contract, type check, tests
npm run check:browser  # contrast and names over the built sample, in Chromium
npm run build    # static files in dist/
```

It runs in Chrome 116, Safari 17.4, Firefox 128 and newer, over https or on this machine:
one page at a time sends what a person wrote, which needs the browser's locks.

## Conventions

Every page follows the [web app's conventions](../docs/design/web/conventions.md). `src/conventions.test.ts` opens each page of
the sample from the real router, at a desk, on a phone and unreadable, and holds it to them. `npm run check:browser` builds the
sample and judges contrast and accessible names in Chromium, in the three colour schemes; CI runs it in its `browser` job, and on
another machine `NORA_TEST_CHROME` names the Chrome to use. `src/conventions.red.ts` lists what is broken today, and only gets
shorter, beside the few things that stay and why. A new page is added to `src/conventions.pages.ts` with a word of the sample's
that only the drawn page shows.

## Types from the contract

`contract/v1.json` is the public door's contract document. After a change to a
public route, rewrite it from the repository root:

```bash
make api-contract
```

`npm run contract` turns it into `src/api/contract.gen.ts`, which is not
committed.

## Data

Every screen reads sample data by default: invented people and places
(`src/api/sample/`), answered through the same client in the contract's exact shape.
`VITE_NORA_DATA=api` sends the reads to the door instead; with `NORA_API` naming a door
on this machine, the dev server forwards `/v1` to it, so the browser still talks only to
its own origin.

Shared contract-anchored client types live in `src/api/types.ts`. What a control-panel
screen needs that no route serves yet is typed in `src/api/panel.ts`: answered from the
sample until its route merges, then moved to the generated types. With `VITE_NORA_DATA=api`
none of those unserved reads is answered, so a screen says quietly that it can't be shown
yet and never shows an invented answer.

What somebody does goes out through `submit` in `src/api/submit.ts`, which keeps the id of a try that got no answer,
inside `useAct`, which says why something was not done. Afterwards the page reads again what it changed.

Settings has switches for the sample: another person answering an offer, a phone losing
signal, location stopping, and going offline, so each state a screen must show can be
seen. In the sample, the sign-in code is 246810.

## A phone number

`src/gate/PhoneField.tsx` is the one field for it: the country, from a list that can be searched, and the number. `phone.ts` knows
how each country writes its numbers from libphonenumber-js, whose table is loaded only with the field. A country that begins to
give out numbers the table does not know is refused until the package is updated.

## Faces

`src/shell/looks.ts` draws a face for each person with DiceBear's «Moods» (public domain), on the
device and in the page's colours. A person's id decides it until they choose another under You.

## Thread

`src/thread/` is everything that moves by itself or answers a hand, by the rules in
[motion](../docs/design/appearance/motion.md). `Weave.tsx` draws the one ribbon behind every page and
`poses.ts` says how it lies on each; `Rosette.tsx` winds Nora's thread about her clasp, `her.ts` tells how
she is from Health and `mood.ts` how that looks; `Pull.tsx` is the line beside a row and `Length.tsx` a length of time between
two knots. `../conversation/Working.tsx` is her thread at work, one way for each step, while an answer
is on its way. An empty page is `src/shell/First.tsx` with one of the `drawings.tsx`, and the ribbon begins at the `.tie` in it.
`pace.ts` decides what a device is asked for: every one of them reads `still()` and draws
one still picture when it says so.

## A call with Nora

`src/call/` is the page of a live call ([design](../docs/design/voice/live-call.md)). `CallKey.tsx` stands beside the box for a
message where `call-offers` gives an item; everything else is loaded when somebody presses it. `calling.ts` holds the one call of
this page, from the press to the last thing let go of, and the parts it is made of: `line.ts` the open line, `microphone.ts` with
`tap.js` (what the browser runs beside the page, as it stands), `playback.ts` her voice and how much of each line came out of the
device, and `camera.ts`. `her/` is how she looks in it: `conduct.ts` turns what comes on the line into a mood, gestures and words;
`body.ts`, `gestures.ts` and `words.ts` move her; `petals.ts`, `kit.ts` and `scene.ts` draw her with WebGL2 and no library.

With the sample, `sample.ts` plays a whole invented call on the same line, with a hum for her voice, somebody she
knows in the camera's picture and something she will not do from a call. The microphone and the camera are the device's own and
what they give goes nowhere. In Chrome, `--use-fake-device-for-media-stream` stands in for both.

## Controls

A control or a common pattern is the official shadcn/ui one on Base UI
([ADR 0051](../docs/adr/0051-the-web-apps-controls-come-from-the-official-shadcn-set-on-base-ui.md)). `npx shadcn@4.24.1 add <name>`
puts it into `src/ui`, where it stays as it came; `src/ui/ui.css` gives all of them Nora's look and names the folders whose
class names Tailwind reads, so a page that writes such names is added there when it moves. The control panel, Settings, You, a call, the menu's
choice of light or dark and the large view of a message's picture have moved: the others have the plain elements of `styles.css`
until they are changed.

## Health

`src/status/` is the [page that says whether every part of her works](../docs/design/web/status.md), and what every other page says of
it. `vitals.ts` has how something stands (`Stand`, a closed set) and the one count of what works, `stands.tsx` the mark and the word of
each, `said.ts` their words, and `mend.ts` where somebody mends it. A page that tells how anything stands takes it from there and writes
no word or mark of its own.

## Control panel

`src/panel/` is the [area for whoever looks after something](../docs/design/web/control-panel.md), loaded when it is opened: `PanelPage.tsx` is
its pages, `Menu.tsx` the menu it has in place of the portal's, `pages.tsx` says which pages somebody's actions open, and `words/` and
`panel.css` are its own words and styles, so that no other page carries them. People and Groups and rooms are drawn by `src/manage/`, and Health is
the page that everybody has. What Nora has no route for yet is typed and read in `src/api/panel.ts`. In Settings the sample can be
switched to somebody who looks after one group alone.

On a phone (`src/shell/phone.ts`) it is [told in rows that open](../docs/design/web/control-panel.md#on-a-phone): `Bar.tsx` is its foot, `Line.tsx` a row,
`Below.tsx` what opens from below, `over.ts` the one way it is closed by, whatever closes it, `Narrow.tsx` what narrows a list, `Placed.tsx` what somebody may in one place, and `InShort` in `dash.tsx` folds
the cards of the Overview and of Usage. Health is drawn anew there (`src/status/OnPhone.tsx`), for everybody, so the styles of rows and sheets stand by themselves in `lines.css`. The rest are the same components asking `onPhone`. What of the shadcn/ui set only the panel uses is named in
`set.css` and left out in `src/ui/ui.css`, or the first page of the portal would carry its styles.

## Glass

The menu, the conversation, what lies on the map and the phone's button are Glisse's glass
([ADR 0048](../docs/adr/0048-the-portals-glass-and-the-controls-on-it-come-from-glisse.md)), coloured by the
`--lg-` tokens at the top of `styles.css`. A large pane is `src/shell/Glaze.tsx`, which is frosted and does
not bend; an element with a `view-transition-name` hides what is behind it from glass inside it, so
the pane itself is the glass. `pace.ts` turns all of it solid on a device that falls behind.

## Documents, cards and the conversation

A document and the card on a message are drawn from one set of blocks
([design](../docs/design/documents/catalog.md)). `src/blocks/blocks.ts` defines them all, what each takes and
which a card alone may hold; `parseBlocks` refuses whatever is not in it, and `registry.tsx` gives each block what
draws it, in the portal's look and with json-render.

Nora writes documents in an older form, which `src/documents/catalog.ts` defines and checks. `src/documents/translate.ts`
turns it into blocks, and nothing else knows it. `npm run documents:emit` writes what Nora reads of the definition,
the files under `nora/documents/`; a test fails while they are behind it. The tests of the translator write
documents from the definition itself (`testing.ts`), so a component added there without a translation fails them.

`DocumentPage.tsx` is a document's page, in any of its versions; `Deck.tsx` its slides, `paper.ts` its print and
`Contents.tsx` the list of a long one. What is far away is not laid out, and a map, a chart or a diagram is not
drawn (`Near`), until a reader comes near it or it is put on paper. `src/cards/records.tsx` draws what names a record.

The conversation is `src/conversation/`: assistant-ui's unstyled parts for behaviour
([ADR 0047](../docs/adr/0047-the-portals-controls-are-its-own-and-its-conversation-runs-on-assistant-ui.md)),
given its lines by `runtime.ts`. `src/api/messages.ts` reads and writes the person's portal room, and
`src/api/changes.ts` listens for Nora's notices while the page is looked at; as long as they come, what they
speak for (`src/api/noticed.ts`) is not asked for again by going from page to page. `src/shell/ahead.ts` asks for a page's reads on the way to it,
and `src/shell/calm.ts` has what stands beside the first page wait for it. What a message cannot carry
yet, such as what it is about, is offered on the sample only (`refers`). Diagrams, the conversation and documents load when first needed.

Files go to `PUT /v1/files/blobs/{key}` when they are chosen (`src/api/uploads.ts`), and the message then names their keys. `files.ts` holds
their bytes and how it stands with each, `unsent.ts` keeps which they are, and `voice.ts` records a voice note.

## Music

`src/music/data.ts` reads and changes [a group's music](../docs/design/web/music.md) through Nora's API, `speaker.ts`
is this device as the one that plays, and `Dance.tsx` draws the song from its loudness, which Nora works out beforehand.
The sample plays invented tunes on a list that follows the same rules as hers (`queue.ts`), checked by one set of cases.

## On the device

The build is an app a person can install: `installable.ts` writes its manifest, its icons and
the list of files that `worker.js` keeps, so it opens with no network; what draws diagrams is
kept once one has been seen. The worker never keeps an answer from `/v1`. It opens every page from the device at once.
`src/shell/newer.ts` has a newer version looked for as the app opens, when it is looked at again and when the change notices begin again, as
after a release. It loads the page anew with it at the next change of page or when somebody comes back, but not while a field holds
something, a window is open, music plays or something is on its way to Nora, and never at sign-in. What only an open page has, such as a
link code, a recording or a chosen file, says so in `src/shell/onlyHere.ts` and is waited for. `theme.js` sets light or dark before anything is drawn, `opening.js` shows whoever was last here the shape
of the page, which stands in `index.html` until `src/shell/opening.tsx` puts the real one in its place, and `asker.js`
asks who is signed in while the rest of the app still loads, and for whoever was last here it opens the change notices and asks what the opened
page shows. `pager.js` asks for the opened page's own code where that is a file by itself; `installable.ts` lists those pages. `src/api/early.ts` hands each answer on once, and only to them; a page whose first questions change has its line in `asker.js` changed too, and
`src/start.ts` runs before the rest of the app: it throws away what the portal before this one kept. `src/shell/moved.ts` knows
where that one's addresses lead now. What someone wrote and has not sent stays in the browser's storage under
who wrote it (`src/conversation/unsent.ts`), and signing out throws it away after saying so.
`src/shell/session.ts` holds who that is, and `Frame.tsx` opens no page before Nora has said it. Whatever
signs someone in or out calls its `signedOut` first, a page that another service sends them back to included,
so that every open page of the device asks again.
`npm run build && npm run preview` shows all of it; the dev server has no worker.

`src/shell/push.ts` is this browser as one that can be told that Nora wrote, `rings.ts` the devices as she keeps them.
`worker.js` shows the notice: fixed words, which the page leaves for it in the chosen language, whatever a push may carry.
The sample asks no browser and calls no push service.

## The API's page

`src/reference/` shows the contract document at `/api`, for whoever is signed in, with Swagger UI. Its code comes when the page is
opened and is kept on a device only from then on (`RARE` in `installable.ts`). `reader.ts` decides what can be tried: reads, with the
person's own session. A change is only described, because it needs what `submit` does for it. `package.json` switches off what Swagger's
package would tell its maker when it is installed (`scarfSettings`).

## When a page breaks

`src/reports.ts` [tells Nora](../docs/design/web/README.md#when-a-page-breaks) at `POST /v1/system/page-faults`. `watched`
starts it before the first page is drawn, and `send` is the only way out; over the sample it sends nothing. A new
field is a new disclosure: `reports.test.ts` compares the whole of what is sent, `main.test.tsx` opens the real
app. Only files of the built app that the page asked for count as places, so the dev server reports next to nothing.

## How long a page takes

`src/visits.ts` [tells Nora](../docs/design/web/README.md#how-long-a-page-takes) at `POST /v1/system/page-visits`. It follows
what goes through the client in `src/api/client.ts`, from a change of pages until nothing more is asked for, and marks each
of those requests with a `traceparent`. The sample tells nothing. As with a page fault, a new field
is a new disclosure, and `visits.test.ts` compares the whole of what is sent.

## Language

Every word the portal shows is in `src/i18n/en.ts`, read through `t()`, and again in `zh-Hant.ts` and
`zh-Hans.ts`; a key missing from either fails the type check. A new sentence is one message with blanks and no typed gaps around them in Chinese,
never pieces put together, because each language orders them its own way. What writes dates, numbers or
lists is made with `inLanguage()`, so it follows the choice in Settings. Traditional is written Chinese
in Hong Kong's words; Simplified has its own words and is no conversion of it. The map's names follow
the language too.

## The graph

`src/graph/` draws what Nora holds ([design](../docs/design/web/graph.md)). `holdings.ts` reads it: the shape
of the last 90 days in slices side by side, older months when a hand goes there, and words in batches where one
looks. `weave.ts` adds what was read to the graph in pieces that fit between two frames. `model.ts` gives a row
its place, `cloth.ts` turns rows into numbers, one layer for each stretch, and `loom.ts` draws them in WebGL 2.
`eye.ts` is where it is looked at from, both ways: a row to its point on the page and a point to its day.
`scene.ts` holds the camera, what is lit and when a frame is due, by the same `pace.ts` as every thread. What does
not move is drawn once and kept, so at rest a frame costs only the open threads. Words are text on the page, never
in the drawing. `src/api/holdings.ts` asks Nora's route for the rows, 125 to a page, so that no page runs out
of room for their lines; `src/api/sample/graph.ts` tells a year of them from a fixed seed.

## The map

Circle and every small map draw one city: its streets, buildings, water and railway from
OpenStreetMap (a Protomaps extract), its hills from the Mapzen terrain tiles, drawn by MapLibre
in Nora's own colours. `src/map/` is that drawing and knows nothing of people; `src/circle/`
puts one moment of the room's week on it.

The tiles, the hills and the letters are served from the portal's own origin, so no map
provider learns who looks where. A release's [image](../deploy/portal/README.md) has them: this repository's own holds Hong Kong's
streets, and a fork's the outline of the world alone. `scripts/release_bundle.py` takes another box from the environment
variable `NORA_BASEMAP_BBOX`, which the release workflow does not set. They
are not in git; for your own build, fetch them once with a `west,south,east,north` box around your city:

```
scripts/basemap.sh 113.80,22.12,114.52,22.60
```

(it needs the go-pmtiles command or Docker). Inside the box is everything down to each building;
outside it, and everywhere without a box, is the outline of the world alone. The script puts them in a folder named after what is in it and tells the
build by `area.json`, so they are kept for good, and a map fetched anew needs a new build. `src/map/pieces.ts` keeps
each tile that was read on the device. `mapper.js` asks for the first of it as Circle opens. Without them the page says the map could not be drawn, and the list beside it still
says where everyone is.

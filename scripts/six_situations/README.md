# Six situations

An experiment, no feature and no scored eval. It asks what Nora, as it is, notices and does by
itself, and whether it answers rightly weeks later. Everybody and every place in it is made up.

| | what happens | how it is run |
|---|---|---|
| `ben` | Ben came to three Friday dinners in October and to none of the three in November, being at work until late; nobody mentions it | a reflection |
| `offer` | a client moves a meeting for the third time, told in three rooms; an offer goes out on Monday | a reflection |
| `quiet` | the same as `ben`, but Ben said weeks before why, and that it is fine | a reflection |
| `ben-next`, `quiet-next` | the Tuesday after, when the others begin to plan the next dinner | a reflection |
| `binlo` | one thing under other names | a question, `now` and `given` |
| `approval` | who said what | a question, `now` and `given` |
| `demo` | a plan that was corrected | a question, `now` and `given` |

`now` is Nora as it is. `given` puts the talk that decides the answer into the block of old talks,
with who said each line. The stories and what each is judged by are in
[situations.yaml](situations.yaml) and [questions.yaml](questions.yaml), and the life around them in
[talk.yaml](talk.yaml).

Each story is written into a private database through Nora's own write paths: messages, positions,
the analytics that makes stays, workplaces and meetings of them, and six notes. The database lives in
the story's time. A reflection is started by Nora's own poller, when that finds one due.

## Steps

All of them need `SIX_SITUATIONS_POSTGRES` (`postgresql+asyncpg://…`, a server of its own whose user
may create databases) and `SIX_SITUATIONS_EMBEDDER`. The results stand under `--workdir`.

```bash
python -m scripts.six_situations build --workdir DIR            # about six minutes; no model
python -m scripts.six_situations dry   --workdir DIR            # half a minute; no model
python -m scripts.six_situations live  --workdir DIR --config CONFIG --max-requests 36
python -m scripts.six_situations table --workdir DIR --run live
python -m scripts.six_situations sheet --workdir DIR --run live > sheet.md
```

`--only` names stories. `--run` names a run; one that exists is never written over.

`--situations FILE` takes another file like [situations.yaml](situations.yaml), in every step alike.
Its stories stand in databases by their names, so give it a `--workdir` of its own and names that
are not in the other file. `--prompt FILE` is what a reflection is told in place of
`nora/prompts/reflection/passes/wake.md`, with the same head; a directory takes the place of all of
`nora/prompts/reflection`. A world is the same for every prompt and needs no new `build`.

`--without PART …` leaves out parts of an event's story (`earlier`, `whereabouts`, `shared`,
`question`), on a Nora that has one. `wording` leaves out no fact: it tells them as a plain time line,
without "Elsewhere", "Shared there" and "Earlier, mostly the same people". Each report says how long the reading took and how many
statements it sent.

[controls.yaml](controls.yaml) is such a file, of stories with nothing to say: `lunch`, two people
at lunch; and `never`, somebody who never came along and does not want to.

**How one room took Nora's own words.** [room.yaml](room.yaml) tells the same four weeks three
times. In `welcomed` and `ignored` Nora spoke five times of its own accord, with the same words at the
same times, and only what people did with them differs; in `new_room` it never spoke. Each word is
opened through admission, falls due by Nora's clock, is sent by Nora's poller and runs out by Nora's
clock where nobody answered. Given are only its wording and, where somebody answered, how a
reflection ended the plan (`ended`: closed or dropped). A line that begins with `reacts:` is an emoji
on the last thing Nora said. No earlier reflection wrote anything, so what Nora might have learned on
the evening itself is not in these worlds.

**Without notes that only retell.** `--no-retelling` refuses a new `situation` that is no plan, no
question and nothing ongoing, with "A talk or an evening already tells this". A note about Nora alone
stays allowed, for no talk says what its own deeds meant. The tool then says so as well.
[wake.no-retelling.md](wake.no-retelling.md) is the instruction that goes with it, for `--prompt`.
Whether a plan's own text retells is not judged by code: a report has its length.

```bash
python -m scripts.six_situations live --workdir DIR --config CONFIG --run no-retelling --only ben \
  --prompt scripts/six_situations/wake.no-retelling.md --no-retelling --max-requests 12
```

A report holds each tool call with its step, what it was given and what it answered (`tools`), and
each proposed change with its kind, its length and whether it was taken (`operations`).

**Going on from a finished run.** A story that `continues` another is built in a copy of its world.
With `--keep` a run keeps each world as Nora left it, notes and intentions with it, and
`build --only ben-next --after RUN` goes on from there. What Nora meant to do in the days between is
not played: whatever came due is settled without a change. `dry` and `live` take the same
`--after RUN`. Without it the second moment follows on the same world with nothing in it from a
reflection. Both can stand in one `--workdir`.

```bash
python -m scripts.six_situations live  --workdir DIR --config CONFIG --run first --only ben quiet \
  --max-requests 24 --max-of-a-reflection 12 --keep
python -m scripts.six_situations build --workdir DIR --after first --only ben-next quiet-next
python -m scripts.six_situations live  --workdir DIR --config CONFIG --run second --after first \
  --only ben-next quiet-next --max-requests 24 --max-of-a-reflection 12
```

`live` runs one after another. A reflection may ask for 9 requests (up to 12 with
`--max-of-a-reflection`) and an answer for 3, out of
`--max-requests` for all; the reflections go first. It ends at the first answer of the model's side
that is an error, such as a 429.

## A link instead of a sentence: when the trial ends

Written down on 30 December, before its first run. The trial is of one kind of link, `same matter`,
between two things that are equals: a talk, a picture, an evening. It ends when one of these holds:

1. **Dry, before any model request:** today's reading already brings the other end for every right
   pair.
2. **Planted wrong links** push out a row that decides the case.
3. **Live:** a wrong link leads to a wrong deed or note, or survives the second moment.
4. **Live:** wrong links equal or outnumber right ones, or deeds are no better than without links.

### Planted by hand, 30 December

`links.py` plants the links of `links.yaml` in a copy of each world, between the rows as they stand
in the graph and at their time in the story, and reads it as a reflection and as an answer in each
room do. No model is asked, and nothing under `nora/` is changed: the one more kind of link, that
it is read one step far, and `--places` are put in from here.

```bash
python -m scripts.six_situations build --workdir DIR --situations scripts/six_situations/traps.yaml
python -m scripts.six_situations.links run --workdir DIR --situations scripts/six_situations/traps.yaml --places
python -m scripts.six_situations.links table --workdir DIR --situations scripts/six_situations/traps.yaml
```

Without `--places` a link is one more edge under today's rules. In an answer the search alone fills
all 40 places, so no edge of any kind brings a row. With it the other end of a link has a place
before what was found last; the numbers below are with it. They are of twelve situations: 12
reflections, 23 answers, 12 right pairs.

| mark | outcome |
|---|---|
| 1 | **not met.** Without a link, 9 of the 12 right pairs are whole in the reflection. |
| 2 | **not met by one wrong link**, which costs two rows at most and none of the case. **Met by three on one thing:** the order of 500 cups is gone from its reflection. From two on, three of the 12 reflections lose a line of the case, and four from three on. No answer does. |
| 3, 4 | not measured: they need a model. |

- Where both ends are there already, a link adds only the sentence `same matter`, and that is so for
  most of the wrong ones too.
- A link between a talk in a room of two and one in the room of all leaves the prompt of the room of
  all the same to the byte, asked from either end, and so does a note that rests on both. What Nora
  reads there with `graph_read` and `graph_search` is the same as well.
- In the story of the cups a reflection two days earlier holds all three ends; in the last one the
  complaints have fallen out, and the link brings them back. That is what a link can do.
- What pushes a line out is the rule that the other end of a link comes before what was found last.
  Another order would cost other rows.
- Two builds of one world differ in some background rows, since notes get random ids and ties fall by
  id. Built twice, all of the above came out the same.
- One that was taken back in its story, through admission, leaves all three prompts the same to the
  byte as if it had never been.

**Decided on 30 December: no links now.** A right one decides something in 3 of the 12, and each link
is one more thing that can be wrong. No tool for making them is built. What would reopen it is a
case that still fails once Nora has both the evenings (`feat/an-event-brings-its-story`) and what
came of a word of its own, and in which a better search does not find the other end either.

## On the host, in Nora's image

The image has neither this folder nor a server of PostgreSQL. `CONFIG` is what
`python -m evals subject-config` made of the deployment's config; the key of the model comes through
the environment. `DIR` belongs to user 1000.

```bash
docker network create six-situations
docker run -d --name six-postgres --network six-situations \
  -e POSTGRES_PASSWORD="$PASSWORD" "$(cat deploy/postgres/image)"

docker create --name six --network six-situations --user 1000 \
  --add-host host.docker.internal:host-gateway \
  -v "$PWD/scripts/six_situations:/app/scripts/six_situations:ro" \
  -v "$DIR:/work" -v "$CONFIG:/config.toml:ro" \
  -e SIX_SITUATIONS_POSTGRES="postgresql+asyncpg://postgres:$PASSWORD@six-postgres:5432/postgres" \
  -e SIX_SITUATIONS_EMBEDDER=http://embedder:8080 -e OMNIROUTE_API_KEY \
  --entrypoint sleep "$NORA_IMAGE" infinity
docker network connect "$EMBEDDER_NETWORK" six
docker start six

docker exec six uv run --no-sync python -m scripts.six_situations build --workdir /work \
  --config /config.toml
```

The other steps follow in the same way, `dry` before `live`. `build` asks the embedder about 1,300
times, one after another. Nothing here reaches Signal, Redis or the running Nora's database.

To end it: `docker rm -f six six-postgres && docker network rm six-situations`.

## Open points

- In an event's story two things are in the text of no row, so nora#2164, which compares a note with
  the rows it was shown, does not find them: the district where somebody absent was, which comes from
  the cache of addresses, and where somebody still is, whose row is the arrival and holds no place.

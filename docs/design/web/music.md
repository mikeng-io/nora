---
class: design
subject: "the group's music in the portal: one device plays it aloud and everyone adds to it"
owns:
  - group music: "the one list of songs a group plays together from the portal: what sounds now, what comes next and what was played"
  - playing device: "the one device a group's music sounds on; every other device is a remote"
area: web
links:
  - {to: docs/design/web/README.md, rel: uses}
  - {to: docs/design/voice/music.md, rel: uses}
  - {to: docs/design/api/conventions.md, rel: uses}
---

# Music

A few people are together and one phone is connected to the speaker. Whoever holds that phone
should not have to be asked for every song. They open Music and let it play; the others add,
skip and pause from their own phones, and the one that plays is not touched again.

## Parts

| part | does | never does |
|---|---|---|
| **the group's music** | holds the list and decides what sounds now and next; held by Nora, one for a unit | make a sound |
| **the playing device** | sounds the current song, says where it is, and does what it hears back | decide the order |
| **a remote** | shows the music and asks for changes: any signed-in page of a person in the unit, a granted [MCP client](../api/clients.md#mcp) for list changes alone, or Nora when [a person asks her in a chat](#asked-for-in-a-chat) | sound anything |
| **[track source](../voice/music.md#sources-and-streams)** | finds songs and gives their sound | keep a library |

Discord's [music](../voice/music.md) is a player of its own on a voice connection. The two share
the track source and no list.

## The list

- A person's songs play in the order they were added. Anyone in the unit may add, skip, pause,
  put a song next or remove one.
- **When nobody has added what comes next, Nora picks one like the current song.** A person's
  song always goes before a pick, and a pick is marked as hers. No model runs for it.
- Going on names the song that is left, so two people who skip at once skip one song, and a
  song's end reported twice ends it once.
- What was played is kept as the group's songs, each once with who last added it, and can be added
  again.
- Only the people of the unit see or change it, and access is asked each time. To anyone else
  there is no such list, song or sound.
- A song is known by an id of Nora's own. A person adds a song she found, never an address.

## Asked for in a chat

A person can ask Nora for a change where they already talk to her. She makes it in their name, by the
same operations and the same checks as the page.

- **The chat decides which player it is.** In a Discord room the music tools control
  [the voice channel's player](../voice/music.md); in every other chat they control the list of the
  chat's unit. So a pass never has two players to choose from.
- A private chat, and a room that belongs to no unit, stand for the only unit the person is in. When
  there are several, nothing is changed and she says to ask in the group's own chat.
- **Changing and telling are two questions.** [Access](../system/read-path.md) says who may change the list: anybody of
  the unit, whoever else is in the chat. What she says of it is heard by everybody there, so
  [Clearance](../system/read-path.md#four-clearances) says whether she may tell what plays, what comes next and who chose it.
- While a [guest](../principles.md) is there, or nobody could tell who is, a change is made all the same. She
  says only what the asker did, such as the song they named and that it was added, and never
  what was playing or what follows. Asked what is on, she tells nothing.
- She does it only when a person asks in that turn, never on her own.
- What she adds is that person's song. Asked to stop, she pauses, so nobody's songs are lost.
- **She cannot make a device sound.** While none plays, a song is still put on the list, and she says
  that somebody has to start the music on the device it should come from.
- How loud it is belongs to the device that plays.
- Each change is an [act](../cognition/acts.md#the-envelope) of hers.

## The playing device

- **One device plays at a time.** Choosing another moves the music there from where it was, and
  the first falls silent. Devices are never played in step: two speakers in one place are heard
  as an echo.
- It starts by a touch on that device. Nothing else may make a person's phone sound.
- **Its keys are heard at once.** A pause or a skip made on it changes the sound first and tells Nora
  after, until she answers; what she refuses goes back. Until then it shows what sounds there.
  One skip waits at a time, and the page says that it waits, never that nothing is left.
- **It can be told from every page.** While it sounds, the menu says so on its Music entry, and the
  wide menu has a key beside that entry to pause and resume.
- **It is expected to be locked, in a pocket.** So it knows the next song before the current one
  ends, holds it whole, and starts it in the same moment, without waiting for an answer. It hears
  of changes in the answer to its own [report](../api/conventions.md#operations) of where it is,
  because a page that is not looked at is sent no [notices](../api/conventions.md#live-changes).
- Starting to play on a device begins one **playing**, and only the person who began it reports for
  it. When another begins, the first one's next report is refused with how things stand, and it
  falls silent.
- A device that should be playing and is not heard from is said to be quiet, and the song goes no
  further than it was heard. Any other device may take over from there.
- A sound that is not there yet, or Nora out of reach, is tried again from where it was. Only a song
  that is no longer on the list is passed over.
- The sound belongs to the person who started it: it ends when they sign out.

## The sound

Nora sends the sound; the device never asks a music service for it, so none learns who listens.
She fetches what sounds now and what comes next when the list changes, never because somebody asked
to hear it. Until it is there the sound is unavailable, and the page says the song is on its way. A song that can never be had is marked so and
passed over. While the music service gives nothing at all, no song is lost: she asks ever less often, and
a song that is already here sounds first while the one that has not come stays next. She then tries a few
songs further down too. One that does not come though others do is gone past, and is not said to have
been played.
A song has a longest length.
A sound that every phone can play is sent as it came; any other is converted first.
She also works out where it is first and last heard, and the silence at its two ends is not played.
Nothing is kept once it is played.

She sends the small picture the music service has of a song in the same way, to the people of the
unit it was found for, and only when it is shown. Without one, the song is known by its cloth.

## How it is drawn

Nora's [clasp](../appearance/identity.md#the-clasp-emblem) stands in her thread in a loose cloud of
its pollen, moved by the song, rocked a little and never spun: low notes push what lies near her, high ones shake the
rim, and each band bends the thread. How loud the song is from low to high is worked out from
its sound beforehand and sent beside it. The device's own sound is never passed through an
analyser, which can silence a locked phone; and so a remote, which has no sound, shows the same.
It lies still for [reduced motion](../appearance/motion.md#reduced-motion-and-fallbacks).
On a short window it gives way, so that playing, pausing and skipping stay in sight.

**Every song is a piece of cloth**, woven from its name as on a loom, with the music service's picture
laid over it, because people know a song by sight; so it looks the same wherever it is shown. The face
of whoever added it lies on its corner. Where there is no picture the cloth is seen: ink while the song
is only found, then in the person-hue of whoever added it, and petal where Nora picked it. What comes next hangs on one thread, and what was played lies
on shelves, newest first and all of it in sight. How far a song has come is shown on a thread as
thick as the song is loud.

What a search finds opens over the page and moves nothing on it. A song that is added is
carried from there to the list.

## Why this shape

- **A remote, not a broadcast.** One stream to every phone would lag behind each skip and help
  nobody who stands beside the speaker.
- **The device reports, the list decides.** If the phone decided, its battery would take the
  music with it.

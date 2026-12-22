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
| **a remote** | shows the music and asks for changes: any signed-in page of a person in the unit | sound anything |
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
- What was played stays on the list as played, with who added it, and can be added again.

## The playing device

- **One device plays at a time.** Choosing another moves the music there from where it was, and
  the first falls silent. Devices are never played in step: two speakers in one place are heard
  as an echo.
- It starts by a touch on that device. Nothing else may make a person's phone sound.
- **It is expected to be locked, in a pocket.** So it knows the next song before the current one
  ends, holds it whole, and starts it in the same moment, without waiting for an answer; and it hears of changes
  in the answer to its own report of where it is, because a page that is not looked at is sent no
  [notices](../api/conventions.md#live-changes).
- A device that should be playing and is not heard from is said to be quiet, and the song goes no
  further than it was heard. Any other device may take over from there.
- A song that cannot be had is passed over. When it is Nora who cannot be reached, the device
  tries the same song again from where it was.
- The sound belongs to the person who started it: it ends when they sign out.

## The sound

Nora sends the sound; the device never asks a music service for it, so none learns who listens.
Nothing is kept once it is played.

## How it is drawn

Nora's [clasp](../appearance/identity.md#the-clasp-emblem) stands in her thread in a loose cloud of
its pollen, moved by the song, rocked a little and never spun: low notes push what lies near her, high ones shake the
rim, and each band bends the thread. How loud the song is from low to high is worked out from
its sound beforehand and sent beside it. The device's own sound is never passed through an
analyser, which can silence a locked phone; and so a remote, which has no sound, shows the same.
It lies still for [reduced motion](../appearance/motion.md#reduced-motion-and-fallbacks).

## Why this shape

- **A remote, not a broadcast.** One stream to every phone would lag behind each skip and help
  nobody who stands beside the speaker.
- **The device reports, the list decides.** If the phone decided, its battery would take the
  music with it.

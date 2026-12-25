---
class: design
subject: media custody, how held bytes are named, promised and scoped
owns:
  - custody completes before the record promises bytes: "a handle exists only for bytes Nora holds"
  - media handle: "the short prefix of an item's hash that a transcript cites it by"
  - small copy: "a small upright picture, or a video's still, made once from held bytes, that lives and is seen only as long as its original may be"
  - clean film: "a copy of a video sent in a shared room, with the same pictures and sound and nothing its camera wrote beside them, that lives and is seen only as long as its original may be"
  - sent file: "a held file that a person's message carried, other than a picture or a video, as whoever may see that message now finds it"
  - media label: "the kind of an item (image, voice note, audio, video, document) drawn from its registered media type"
area: media
links:
  - {to: docs/design/media/README.md, rel: uses}
  - {to: docs/design/cognition/observation.md, rel: uses}
  - {to: docs/design/cognition/storage.md, rel: uses}
---

# Custody

## Why Nora holds the bytes

A platform's own process downloads attachments into its own store, under its
own retention. If the record only pointed there, pruning or re-linking that
process would leave a row claiming an image that nothing can produce. So the
bytes are copied at arrival into a store Nora owns, and the item's row is
written with the hash that names them. The record is the record for media
as it is for words.

## Naming

- **The key is the hash of the bytes**, never of the metadata. The same meme
  forwarded five times is one blob; a blob can be checked against the key that
  names it; a rename moves nothing.
- Type, size and the sender's filename ride beside the key and never produce it.
- The **handle** is a short prefix of the hash, a name to cite an item by. It
  is not an identity: the full hash is what a lookup resolves.
- The **label** comes from the registered media type, never from a prefix test.
  Nora can tell a voice note, which a human spoke, from other audio, and a
  video from a spreadsheet.
- A **filename is sender text of unbounded shape**: it may hold a number, an
  identifier or an instruction. It is recorded beside the hash and never
  rendered to a model. [Somebody who may see the file](#files-people-sent) is shown it, screened
  as the words around it are.
- Custody produces a type and a key and puts no bytes in a prompt. Learning
  what an item shows is a [reading](comprehension.md).

## Custody completes before the record promises bytes

A handle in a transcript is a promise that its bytes can be produced. Custody
therefore runs inline, between identity resolution and the record write, and
its result lands in the same write as the row. Spawning the copy would write
the promise first and keep it second.

The cost is that ingest from one source waits while bytes move. It is bounded:
one short call, a ceiling on size, and no blocking of delivery or health.

An attachment whose bytes do not arrive leaves the body as the platform wrote
it, bare label and no handle, and the message is recorded in full. Every
outcome is counted by kind: stored, no store wired, nothing to fetch, gone at
the source, source unreachable, unreadable answer, over the ceiling (a policy,
not a failure) and store refused. Attachments seen are counted separately from
attachments stored, so a count of zero tells custody being off apart from
nothing having arrived.

Bytes come from the platform adapter's own fetch, never from mounting the
platform's store into Nora: she stays out of the account's identity keys
([platform](../platform/README.md)).

## Sent in through the portal

In the portal no platform holds a file before Nora does, so the bytes come first and the
message that names them after.

- A file is **taken in as it comes**, a piece at a time, up to one ceiling, with the hash
  its sender promised. It is held whole or not at all: cut short, too large or other than
  promised, it leaves nothing.
- Its **type is told from its bytes**, never from its name or from what its sender says.
  What a browser would run, a page or a drawing with a script, is a file of no type, and
  is only ever saved.
- It waits, recorded as its sender's, for the message that takes it. **What no message
  takes within a day is let go**, unless something else names the same bytes. Whatever is
  stored is recorded first, her own pictures for the portal too, so nothing is ever held
  that the cleaning would not find; a step of it that fails leaves the others done.
- **A photo is kept as it was taken**, with the place its camera wrote into it, for its
  sender alone: they see it and save it, and nobody else is given it. Nora has a **copy
  written again from the pixels**, without any of that. It is made once, as the photo comes
  in, and is a file of its own with a hash of its own; everything she does, from reading it
  to sending it on or putting it into a document of that room, is done with the copy, and no
  handle of hers names the original.
- A moving picture keeps its movement in the copy. **A picture no copy can be made of is one
  she does not have**, as an attachment that never arrived: a photo in a format the library
  cannot write, one that is damaged, or one too large to hold uncompressed.
- **A video keeps its place.** What a camera writes into a video is not taken out of what is
  stored, neither here nor when one comes from a platform. A shared room is shown a
  [copy](#the-store) without it.
- Nothing that comes from a platform changes by this: it is read as it is stored.

## The store

Custody sits behind a put-and-get port keyed by hash. A filesystem implements
it beside the record, so a row and the blob it names are backed up and removed
together. Swapping the implementation changes no stage, no schema and no
recorded key, because the key is the content.

Retention is [storage's](../cognition/storage.md): past an item source's
horizon the content is deleted and the row becomes a tombstone. Bytes that no
row names are not kept.

A **small copy** of each picture and video in a recorded post, and of each that somebody sent in a
room and that whoever may view it can still be shown, is made for a list, which need not send the originals. Nora has each made in a process of its own, which holds nothing of hers and is
stopped at a limit on time and memory, never by the public door. It is upright, a still for a video, and
carries nothing the original says about itself, such as where it was taken. It goes with its
original, whatever ends that: expiry, removal at the source, forgetting or revocation; and it stays
while any post or room still shows the same picture. Whoever may see the original may see it, and
nobody else.

A **clean film** of each video that a shared room shows is made, kept and let go in the same way.

- **Nothing is encoded anew.** It holds the first track of pictures and the first of sound as they
  were, stands upright, and has only what a player needs to show them. The notes an encoder or a
  camera put between the pictures are gone too.
- **It is read back before it is kept**, against a list of what may be in it, not of what may not.
  Whatever is unknown there gives no film, as does one that could not be played right without what
  was taken out. The video then stays a still.
- **Only H.264 or HEVC, alone or with AAC sound,** gives one. Whether it plays is up to the browser.
- **What was cut away is never handed on.** Many apps cut a video by marking what to pass over and
  leave it in the file. Such a video stays a still.
- What an encoder wrote inside the coded sound itself is not looked for.
- It takes about as much room as the original, which Nora keeps for herself: in a shared room its
  sender, too, is given the clean film.

## Scope

Custody stays with the source room. A held item resolves only in the room it
was born in; a room cannot reach another room's media by guessing a handle. One
narrow exception, Nora's canonical self image, is in [generation](generation.md).

## Files people sent

A file that somebody sent in a room, other than a picture or a video, can be found again and
downloaded in the portal, with its name, who sent it and when.

- **The room decides who sees it, now.** A group room's files are seen by whoever may view the
  room, what was sent before they joined too, and one sent in a direct room by the person who held that room when it was sent, and by
  nobody else. A room is always named with its platform: two platforms may use one id.
- **A direct room's file is its line's.** What the conversation shows its holder of a line decides
  whether a file of it is listed, and the file is opened there alone, under one key and in the way
  a [message's files](../web/chat.md#pictures-files-and-voice) are. What follows on how a file
  leaves is of shared rooms.
- **It goes with its message.** A message that was removed, forgotten or expired, or a file
  revoked in the unit, has no file.
- **What its sender meant to vanish is not among them**: the files of a message with a timer, or
  of one that opens a single time, are not listed, nor sent from a shared room, though the record
  holds them. The message's own envelope says so. WhatsApp's from before its bridge passed this on
  do not, and Telegram's never carry such a mark: their files stay listed. The holder of a direct
  room may still open such a file from the message itself.
- **One its sender took off by editing the message is gone.** Only Discord lets an edit take a
  file away: there the newest edit's files are compared with the original's, and where the two
  cannot settle which were kept, none of them is shown and the list says it is not complete. An
  edit on Signal, WhatsApp or Instagram changes the words alone and leaves every file. Nora takes
  in no edits from Telegram.
- **One odd row takes nothing else away.** What cannot be read is passed over, and the page that
  passed it over says it is not complete.
- **Who hears that something changed** follows who may see it: a group room's, whoever may view
  the room; a direct room's, its holder. The notice never holds a direct room's address. A message is
  written whether or not anybody could be told.
- **Its name is shown as text, never trusted.** One that holds a phone number or a key is left out,
  wherever in it that stands. The type its sender's app gave is shown only when it is a plain type.
- **From a shared room it leaves only as a download**, typed by its own beginning and never by what its sender said. A
  page or a drawing that could run in a browser has no type at all.
- **Pictures and videos are not among them** but in the [gallery](../web/gallery.md#what-it-shows), under
  these same rules of who sees one and when it goes. There WhatsApp's from before its bridge passed on
  what was meant to vanish are left out, because a picture is what is most often sent to be seen once.
  A shared room's picture is given whole only when its bytes hold no notes of a camera's, and of a shared
  room's video only the [clean film](#the-store), never the original: whoever joined later did not have them
  from the app, and they may say where it was taken. Whoever opens one that is held back is told that this
  is why. The holder of a direct room has their own as it is stored.
- A picture or video sent under another type is not handed out: the original may still say where it was taken. Its own bytes tell which it is: a file whose
  tracks are all sound leaves, one that has a picture track does not.

## The evaluation harness reads, and nothing more

The evaluation harness is a narrow consumer of a source deployment's custody. It
fetches bytes by hash and does nothing else: it never stores, deletes or lists.

- Revocation and room scope are applied by the harness's own restore before any
  hash reaches custody, so a revoked or out-of-scope item is never fetched.
- Custody answers with the bytes or with their absence. Any other answer closes
  the measurement: a partial index is never graded.
- Bytes that arrive but name their own fault, such as a truncated file, are
  reported as unusable and never counted as covered. A failure of the measuring
  host stays counted against the measurement.

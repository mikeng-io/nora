---
class: guide
subject: what stays where, who decides and what is not guaranteed, for the people Nora talks with
owns: []
links:
  - {to: docs/design/cognition/boundaries.md, rel: derives}
  - {to: docs/design/cognition/claims.md, rel: derives}
  - {to: docs/design/identity/direct-messages.md, rel: derives}
  - {to: docs/design/media/recognition.md, rel: derives}
  - {to: docs/design/media/custody.md, rel: derives}
---

# Trust and privacy

An assistant that lives in shared chats hears a great deal. This page says what
bounds it, and is plain about what is a rule she follows rather than something
code can enforce.

## Whoever installs her runs her

- **Self-hosted.** Nora and every store she uses run where the operator installs
  them. The AI model and connected services, such as search or maps, can be
  outside services the operator chooses, and what is sent to them leaves.
- **A plan's place is looked up by itself.** Where the operator has a map search for it, that
  service gets the name and the town of the place a plan names, once: never who goes, when,
  or anything that names somebody Nora knows.
- **One operator.** Each installation has one operator, who writes her
  personality, sets the rules and decides who she knows. There is no central
  service and no shared account.
- **Crash reports of the web app are off.** The operator can have them sent to Sentry, an
  outside service. When a page breaks, Sentry then gets the kind of error, how it was
  noticed, the places in the web app's own code, which kind of page it was, the app's
  version and language, the browser with its version, and whether the device was online.
  It is not told who you are, whose page or document was open, your network address or
  anything you wrote: the report comes from Nora, not from your browser. In a small
  group, the browser and the language together may still point to somebody.

## Rooms and circles

- **Nothing is allowed until the operator allows it.** With no room allowed, she
  answers nobody. If rooms were allowed before and the list is suddenly empty, she
  refuses to start.
- **Each room has its own rules**: what she may hear, what may be said there and
  whether she may speak unasked.
- **Circles are hard walls.** What she learns in one is never read in another. A
  person in two circles is known separately in each.
- **Within a circle she keeps no secrets from its members.** What was said in one
  room may come up in another room of the circle only where the same people were
  party to it. The operator can set a circle, such as a workplace, so that she may tell
  all of its members what was said in any of its rooms. Something that must be kept from a member of a circle does not
  belong with her there.

## Private conversations

Your private conversation with Nora belongs to her home circle, and is yours.

- Through Nora, nobody else is shown the messages or manages that room. **Whoever runs
  the installation holds its database and can read them**, and the AI model is given
  what she reads.
- What she comes to believe from it can inform her in the home circle's other
  rooms, marked as not to be shared. **That last part is a rule she follows, not
  something code can guarantee**: code limits what the model is shown, never how
  it might paraphrase.
- Other circles never see any of it.
- **A photo you send her in the portal is kept as you took it, for you alone.** She works
  with a copy without what your camera wrote into it, such as the place. A video keeps
  what the camera wrote, so whoever she passes it on to could read where it was taken.
- **Whoever may view a chat in the portal finds the pictures and files sent there**, those from
  before they joined too. What was sent to vanish is left out, wherever the app says so, and a
  shared chat's video is shown only as a still, because the file may say where it was filmed.

## Notices on your devices

You can let a browser tell you that Nora wrote in the portal, where the operator turned that on.
The notice says only that she wrote. It passes through the push service of the browser's maker,
which learns that your device got a notice from your portal's address and when, and never what she
said. You see your own devices and can remove each. Signing out ends the notices of that sign-in; if you signed in twice in
one browser, the older sign-in's notices can go on until you remove its device or it ends too.

## What she believes about you

- **You can see much of it, not all.** Not shown: what someone else told her in
  private, what came from a room that can no longer be shown to be shared, and what
  she keeps to herself, such as some beliefs drawn from location.
- **You can dispute what you can see, or ask her to forget it.** Either hides it at
  once.
- **She is held to evidence.** Being in a photo, at a gathering or part of a group
  decision is never taken as proof of what you personally like.
- **You decide whether she recognises you in pictures.** Where the operator turns
  this on, the web app asks you once, and not answering means no. Where nobody can
  sign in yet, you ask the operator. An operator may instead include every member
  until they say no: then she may have learned your face before you first sign in,
  where the web app tells you so once, with a way to turn it off. Once she may
  recognise you she learns your face from your own posts, and where she is sure it is
  you, she can name you to people who may see the picture. Where the operator switched
  it on, that includes pictures sent in group chats, never in private ones nor in
  a group that just anyone can see or write in; from those
  she learns nobody's face. In a group chat she names nobody from a picture or a post
  while somebody she does not know is in the chat. To find those she may
  recognise she has to measure every face in the
  pictures she holds, yours too, and compare it with theirs, and while learning she
  compares all the faces in their posts with each other, in memory. Of any other face
  she keeps nothing, with two exceptions: somebody she may recognise marks it as their own,
  or she takes it for theirs by mistake. It is then kept under their name, and a no
  from the person whose face it is does not remove it. Tell her to stop recognising
  you, and the face she keeps under your name is erased.
- **Somebody in a call's picture can be named by the person who calls.** In a call with the camera
  on they can press a face she does not know and say who it is. She then knows that face by that
  name until the call ends, and keeps neither the face nor its name; what the two of them say
  aloud stays as text, as in every call. A member's name is refused there. She has no face of a
  member who said no, so she cannot tell when it is theirs that gets another name.

## Who can change what

| | who changes it |
|---|---|
| her values, personality and default conduct | the operator, in plain text |
| who people are and the rules for each room | the operator, and those given that right |
| her beliefs about people and rooms | evidence, disputes and requests to forget |
| her lessons about how to act | outcomes and corrections |

What she learns sits below what people wrote. A lesson that would loosen her
written rules is refused by an independent check.

## When she is unsure, she holds back

- A lookup that failed is "unknown", never "nothing".
- If a safety check cannot complete, nothing is sent.
- An action that may or may not have happened is checked, never blindly repeated.
- Protection against leaking credentials and her written rules always runs.
  Further filters, which screen names, identifiers and places, are off unless the
  operator turns them on.

The [boundaries](../design/cognition/boundaries.md) hold the exact rules, and the
[threat model](../design/security/README.md) says what is defended against and
which risks are accepted. Report a security problem through
[Security](../../SECURITY.md).

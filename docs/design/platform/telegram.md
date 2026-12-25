---
class: design
subject: how Telegram joins Nora through a bot account and the telegram bridge
owns:
  - telegram bridge: the only reader of Nora's Telegram bot account, which owns its capture, queueing and the platform contract for Telegram
  - telegram receiver: "the process that records what Telegram posts and starts Nora for it, where nothing runs between messages"
area: platform
links:
  - {to: docs/design/platform/README.md, rel: uses}
  - {to: docs/design/platform/liveness.md, rel: uses}
---

# Telegram

## Account and service boundary

Nora is a Telegram **bot**, never a person's own account. The bridge speaks the
Bot API over outbound HTTPS and holds the bot's token, which is the whole
credential: whoever has it is Nora on Telegram. The Bot API carries the token
in the request address, so neither an address nor an error that quotes one
reaches a log, trace, metric, fixture or answer.

The bridge **asks** for updates and holds the request open until one arrives.
It is as prompt as being called, and it needs no public entry point, so
[no bridge publishes a port](README.md#trust-boundary) stays true. Telegram
serves one reader for each bot: a bot belongs to one installation, and two
copies of the bridge never read together.

### Where nothing runs between messages

An installation whose Nora is [asked instead of waiting](../cognition/execution.md#asked-instead-of-waiting)
keeps no process that could ask Telegram. There **Telegram calls**: it posts each update to one
address, and that earns the one public entry point a bridge can have.

- The bridge is the same one, and so is what admits, captures and sends. It runs inside the
  process that uses it. The main process can do all of it. Where a quiet room's first message would
  wait for its start, the **Telegram receiver** takes the calls instead: it admits and records and
  loads nothing else of Nora, and the main process then only sends. No other process holds the
  bot's token.
- Each call carries a secret that was given to Telegram with the address. Without it nothing of
  the call is read, and the answer says nothing.
- Telegram is the journal. An update is answered with success only once Nora's record of it is
  durable, or when it leaves no trace as it would at home. Anything else is an error, and Telegram
  sends the update again, for up to a day.
- Admission is brought up to date before each update.
- The receiver starts the main process by the same nudge as any recorded work, after the commit.
  Without a queue to send it by, the receiver refuses to start.
- When the main process works it asks Telegram anew who the bot is, and records whether Telegram
  answered. No loop does, and the [status place](../web/status.md) tells of Telegram by that record.
- The action API stays on the process's own loopback. What a send must remember, repeats and
  uncertain sends, is in Nora's database.

Telegram either is asked or calls, never both, so moving a bot from one to the other is a
deliberate step.

## Identity and admission inputs

A room is one audience, so a Telegram chat is one room however it is divided:

| on Telegram | in Nora |
|---|---|
| private chat with the bot, with or without topics | the sender's [account room](../identity/direct-messages.md) |
| group or supergroup | one group room, keyed on the chat's id |
| forum topic, or a thread of replies | a part of its group's room, because every member of the group can read it |
| channel | no room: it is a broadcast with no person speaking, and it is refused |
| discussion group linked to a channel | a group room like any other; the channel's posts arrive in it as the channel's |
| community, or a channel's direct messages chat | no room, and belonging to one admits nothing |

- A person's numeric user id is their identity. A username or display name can
  change hands and resolves nobody.
- A message sent on behalf of a chat, by an anonymous administrator or a linked
  channel, names no person. Telegram fills in a stand-in sender there, and that
  stand-in is never resolved to an identity.
- Telegram gives a group a new id when it becomes a supergroup. The two ids are one room,
  and that is never guessed: policy declares the old id as an alias for a declared room, and
  for a room registered from a chat the [registry
  records](../identity/resources.md#declared-registered-from-a-chat-and-discovered)
  Telegram's own notice of the move.
- An answer returns to the topic of the message it answers.
- A bot cannot open a private chat: a person writes first, and until then a send
  there is rejected.
- What a bot is shown in a group is Telegram's setting. With privacy mode on it
  receives only what is addressed to it, so the bridge reports that state and
  the room's record is never taken as complete.
- **A bot cannot list a group's members.** The roster of a Telegram group is
  always unavailable, never the administrators alone, and everything that needs
  the full audience [fails closed](README.md#outbound) there. A private chat's
  roster is its one person. The read still tells what the group is called.
- Other bots' messages are not delivered to a bot. Their absence is no evidence
  that they were silent.

## Inbound events and durable capture

Asking for the next update confirms every one before it. The bridge therefore
asks past an update only when it is journaled, or when admission refused it and
it left no trace. While access is unknown it asks no further. The [same rule](#where-nothing-runs-between-messages) holds where Telegram
calls. A crash in between delivers the update again, and its stable
key recognises the repeat. Telegram keeps unread updates for a day; a longer
stop is a [gap](liveness.md#gaps-and-visibility).

A message is captured with its text, its mentions, the message it answers and
its topic. Nora is addressed by a mention of her username, a reply to her or a
command that names her, read from Telegram's own marks and never from the text.
A forwarded message is marked as one and calls nobody: the person who passed it
on did not write it.

## Outbound effects and receipts

Nora sends text, as an answer to a message where one is quoted. A text longer
than Telegram allows is several posts of one act, and every confirmed post's
handle is kept in order. A refusal by Telegram is a rejection, and a rate limit
is one that may be retried after the time Telegram names. A send whose answer
never arrived is uncertain and is not repeated. An effect the bridge does not
offer is unsupported, before any call.

## Media and native observations

Media the bridge does not hold is recorded as sent and unavailable, with its
caption. An update of a kind the bridge does not capture is counted and leaves
nothing else. Telegram does not tell a bot that a message was deleted, so a
deletion there is never observed.

## Liveness and recovery

The bot's identity is read from Telegram before anything is captured. A refused
token is misconfiguration; an unreachable Telegram is a lost connection and is
retried. A second reader, or a webhook set on the bot, stops a bridge that asks: it
reports the other holder and removes neither, because the other holder may be the rightful
one. Health tells the token, the reading, the journal and the queue apart.

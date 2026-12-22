---
class: design
subject: how Telegram joins Nora through a bot account and the telegram bridge
owns:
  - telegram bridge: the only reader of Nora's Telegram bot account, which owns its capture, queueing and the platform contract for Telegram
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

A webhook would deliver the same update to the same capture. It earns a public
entry point only for an installation that runs no process between messages.

## Identity and admission inputs

- A person's numeric user id is their identity. A username or display name can
  change hands and resolves nobody.
- A group room is the chat's id. Telegram gives a group a new id when it becomes
  a supergroup; the old one is an alias that policy declares, never guessed.
- A forum topic belongs to its group's room. A reply returns to the topic it
  answers.
- A private chat resolves through its sender to that identity's
  [account room](../identity/direct-messages.md). A bot cannot open a private
  chat: a person writes first, and until then a send there is rejected.
- What a bot is shown in a group is Telegram's setting. With privacy mode on it
  receives only what is addressed to it, so the bridge reports that state and
  the room's record is never taken as complete.
- **A bot cannot list a group's members.** The roster of a Telegram group is
  always unavailable, never the administrators alone, and everything that needs
  the full audience [fails closed](README.md#outbound) there. A private chat's
  roster is its one person.
- Other bots' messages are not delivered to a bot. Their absence is no evidence
  that they were silent.

## Inbound events and durable capture

Asking for the next update confirms every one before it. The bridge therefore
asks past an update only when it is journaled, or when admission refused it and
it left no trace. A crash in between delivers the update again, and its stable
key recognises the repeat. Telegram keeps unread updates for a day; a longer
stop is a [gap](liveness.md#gaps-and-visibility).

A message is captured with its text, its mentions, the message it answers and
its topic. Nora is addressed by a mention of her username, a reply to her or a
command that names her, read from Telegram's own marks and never from the text.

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
retried. A second reader, or a webhook set on the bot, stops capture: the bridge
reports it and removes neither, because the other holder may be the rightful
one. Health tells the token, the reading, the journal and the queue apart.

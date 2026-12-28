---
class: operations
subject: how to run Nora so that she waits for nothing and works only when asked
owns: []
links:
  - {to: docs/design/cognition/execution.md, rel: uses}
  - {to: docs/operations/exposure.md, rel: uses}
---

# Nora without her clocks

`nora work-door` starts Nora with no loop of her own. She does one piece of
recorded work for each `POST /work`, answers, and can then be frozen or
stopped. It is for a place where something else holds the clock, such as a
queue and a scheduler that start her when there is work. At home `nora run` is
the command to use: it has the clocks.

On AWS, [`[work_queue]`](configuration.md#the-queue-that-starts-her-work-on-aws)
names the queue she sends her own nudges to.

## Try it

Use a database that no other Nora works on, with Telegram enabled and
`[subagent]` off. `[computer]` is off too, or
[rented on AWS](../../deploy/aws/README.md#her-computer). It needs no Redis address.

```bash
uv run nora --config config.toml work-door

curl -s http://127.0.0.1:9112/live
curl -s http://127.0.0.1:9112/work -H 'Content-Type: application/json' \
  -d '{"kind": "room", "key": "telegram:-1009000000001"}'
curl -s http://127.0.0.1:9112/work -H 'Content-Type: application/json' \
  -d '{"kind": "sweep"}'
```

| `kind` | `key` | what one call does |
|---|---|---|
| `room` | `platform:room` | takes the room's waiting messages in order and at most one turn |
| `due_time` | the unit | publishes what has fallen due |
| `reminder` | the unit | says a published reminder; needs `[heartbeat] enabled` |
| `reflection` | the unit | one reflection, if one is owed; no review |
| `job_result` | the job | delivers finished jobs |
| `sign_in_code` | the challenge | sends the codes that wait |
| `sweep` | none | every kind once, for work whose nudge was lost, then the [upkeep](#what-it-leaves-out) |

## Let Telegram call her

At home a [bridge](runbook.md#4b-2-telegram-telegram-bridge) asks Telegram for
messages, and has to run all the time for it. Here Telegram can call Nora
instead, and no bridge runs. She takes text and answers with text.

1. Make the bot and name its group in `policy.toml`, as in steps 1 to 3 of the
   [runbook](runbook.md#4b-2-telegram-telegram-bridge).
2. In `config.toml`:

   ```toml
   [platforms.telegram]
   enabled = true
   webhook = true
   account_key = "ANY-NAME"               # not "default"; keep it once chosen
   base_url = "http://127.0.0.1:18094"    # her own bridge, inside this process
   ```

3. In `secret.toml`: `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_WEBHOOK_SECRET` and
   `NORA_BRIDGE_CORRELATION_KEY`, each a value of its own from `openssl rand -hex 32`, and
   `TELEGRAM_BRIDGE_CREDENTIAL`, the credential that `nora auth service` prints. The
   correlation key makes the ids by which a repeated message is known: keep it.
4. Put a public HTTPS address in front of `127.0.0.1:9113`, and of
   [nothing else](exposure.md#entry-points-and-who-can-reach-them).
   `GET /live` there says that she is ready.
5. Give Telegram the address and the secret, with both values in the shell's
   environment. Read from standard input, they are not in the list of processes:

   ```bash
   curl -sS --config - <<EOF
   url = "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/setWebhook"
   data-urlencode = "url=https://YOUR-ADDRESS/telegram"
   data-urlencode = "secret_token=$TELEGRAM_WEBHOOK_SECRET"
   data-urlencode = "max_connections=1"
   data-urlencode = "allowed_updates=[\"message\"]"
   EOF
   ```

   `max_connections=1` keeps the messages in order. With `deleteWebhook` for
   `setWebhook`, and only the `url` line, Telegram stops calling, and a bridge
   can ask again. With `getWebhookInfo` it says what went wrong last.

Where `[work_queue]` is set, `python -m nora.app.telegram_receiver --config config.toml`
can take the calls instead, in a process of its own at the same `127.0.0.1:9113`. It starts
sooner than the work door, because it loads only what records a message, and the queue
then starts the work door for the answer. Run it on another machine or in another
container than the work door, which holds that address too.

She answers Telegram 200 once the message is recorded, or when it is not for
her to keep, such as one from a room that policy does not name. With 503 she could
not record it, and Telegram sends it again, for up to a day. The answer itself
is work for `room`, so something must ask for it: the queue, or a `POST /work`.

## What it answers

- `{"state": "done"}`: nothing is left under that key.
- `{"state": "later", "at": "…"}`: something is left and can be taken at that time.
- HTTP 503 with `{"state": "unavailable"}`: it is not known what is left. The
  work stays recorded; ask again.

It answers only when everything the call started has ended, so a call can take
as long as a turn. Work that falls due within five seconds is waited for in the
call. Two calls for one room are safe: one works, the other answers `later`.
After a kill, the next call that comes once the lease and the room's hold have
ended takes the work up.

## What it leaves out

Computer, sub-agents, music, voice, presence and social reading are off. A
bridge hands its events over through
[`intake`](exposure.md#entry-points-and-who-can-reach-them), on the private door
this command opens as `nora run` does.

A sweep also does one pass of the upkeep that nobody records as work: what the
settings let end by its age or number, files no message took, old drafts, and
with managed identity half-finished changes, link notices, where somebody who
claims a [first account](../design/identity/linking.md#the-first-account) can write to her,
and the accounts people sign in with at another platform. A pass that fails is logged and
counted, does not change the answer, and has its next turn at the next sweep.

The sweep alone also reviews what Nora guessed and has fallen due. A review that
fails is a paid run and nothing records it, so its next try comes with the next
sweep: at most one try a sweep for each unit, for as long as it fails.

After a call, at most once a minute, she records how each platform is. The
[page on her health](../design/web/status.md) shows Telegram as working for up to four hours after the
last good record: ask for a `sweep` at least once an hour.

Nothing here does the rest of what the loops of `nora run` do: approved drafts,
unread media, small copies of pictures and search embeddings.

**Leave video and other jobs off.** At home a loop renews a finished job's lease
while it is delivered. Here nothing does, so a delivery that takes more than a
minute can be taken for lost by a second call, and a clip can be dropped.

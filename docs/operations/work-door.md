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
`[subagent]` and `[computer]` off. It needs no Redis address.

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
with managed identity half-finished changes, link notices and the accounts
people sign in with at another platform. A pass that fails is logged and
counted, does not change the answer, and has its next turn at the next sweep.

The sweep alone also reviews what Nora guessed and has fallen due. A review that
fails is a paid run and nothing records it, so its next try comes with the next
sweep: at most one try a sweep for each unit, for as long as it fails.

Nothing here does the rest of what the loops of `nora run` do: approved drafts,
unread media, small copies of pictures and search embeddings.

**Leave video and other jobs off.** At home a loop renews a finished job's lease
while it is delivered. Here nothing does, so a delivery that takes more than a
minute can be taken for lost by a second call, and a clip can be dropped.

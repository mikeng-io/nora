# Every phone plays together: a parked test

One device plays today ([music.md](../../../docs/design/web/music.md): "a remote, not a broadcast").
This test asked whether every phone in a room can play the same song in step, and whether a
microphone can take out how late each one's speaker is. It can. Nothing here ships.

## What was measured, 2026-12-23

Two iPhones and a MacBook in one room, one iPhone listening:

| | MacBook | listening iPhone | other iPhone | apart |
| --- | ---: | ---: | ---: | ---: |
| before | 51.9 ms | 69.1 ms | 78.6 ms | 26.7 ms |
| after one correction | 52.7 ms | 51.9 ms | 52.0 ms | 0.8 ms |

By their own reckoning they stayed within about 1 ms of the shared clock while clicks played, and
within 2.6 ms over four minutes of a song. Sound takes about 3 ms for each metre, so the timing is
exact only where the listening phone was.

## How it works

1. **One clock.** Each device asks the server the time over a WebSocket and keeps the quickest answer
   of the last minute.
2. **One schedule.** The server says when a song starts. Each device starts it at that moment on its
   sound engine's own clock, and leads its speed by at most 0.2 % to stay there.
3. **One ear.** Each device plays five chirps in a turn of its own. One device listens, finds them, and
   the server tells each how far to run ahead.

## What was learned

- iOS refuses the microphone while `navigator.audioSession.type` is `playback`. The listening phone
  has to be in `play-and-record`, and it stays there, because the mode may change its delay.
- Safari's `<audio>` stalls when its speed is changed; Web Audio does not.
- One device may listen at a time, and there must be at least two that play.
- A press has to show at once, and a second press must not begin the song again.

## Not known yet

- Whether phones keep playing with a locked screen. Open the page with `?stream` to try it.
- A Bluetooth speaker, whose delay is far larger and may change by itself.
- How it sounds to people walking around during a whole song.
- Android, more than three devices, and a phone that joins after the listening.

## Run it

Private network only: it asks nobody who they are. The microphone needs https.

```bash
uv run python serve.py 5304        # in this folder; put any song beside it as song.m4a
node room.mjs                      # a pretend room, one speaker 180 ms late; needs port 5314 and playwright-core
```

## To pick it up again

Design first: it changes what `music.md` says one device does. Then the names of the two modes, who
may ask for the listening, and where the clock lives in Nora's API.

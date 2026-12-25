"""Judge audio progress from transport readings because a playback id can survive a stalled
stream.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

#: Arbiter states in which a slot exists and NO audio is reaching the room.
#: `paused` is deliberately absent: a paused track is not playing, but it is
#: not broken either, and nothing should advance the queue for it.
_SILENT_STATES = frozenset({"starting", "resuming", "suspended"})


class PlaybackVerdict(StrEnum):
    OK = "ok"            # audio is moving
    WEDGED = "wedged"    # believed playing, provably producing no sound
    ENDED = "ended"      # the controller finished and nora never heard
    CUT = "cut"          # its connection ended under it, and there is another one now
    GONE = "gone"        # there is no connection to hear it on
    PAUSED = "paused"    # intentionally not playing
    UNKNOWN = "unknown"  # the controller could not be read — NEVER "not playing"


@dataclass(frozen=True)
class PlaybackReading:
    """Preserve failures as reachable=False because an unreadable player may still be playing."""

    reachable: bool
    status: str | None = None          # idle|starting|playing|paused|suspended|resuming
    position_ms: int | None = None
    autopaused: bool | None = None
    subscribers: int | None = None
    playback_id: str | None = None
    since: datetime | None = None      # when the connection it was read of began
    connected: bool = True

    @classmethod
    def unreachable(cls) -> PlaybackReading:
        return cls(reachable=False)


def judge_playback(
    *,
    previous: PlaybackReading | None,
    current: PlaybackReading,
    believed_playing: bool,
    believed_paused: bool = False,
    started_on: datetime | None = None,
) -> PlaybackVerdict:
    """None for the previous sample prevents a stall verdict because one position gives no
    delta. End and autopause can still be detected immediately. `started_on` is when the
    connection began that the sound was started on.
    """
    earlier = previous
    if previous is not None and previous.playback_id != current.playback_id:
        # Compare positions only within one playback because autoplay resets the clock and can
        # look like a stall.
        previous = None
    if not believed_playing:
        # No claim, so nothing to falsify — not even an unreachable
        # controller is a problem when nora is not asserting anything.
        return PlaybackVerdict.OK
    if not current.reachable:
        return PlaybackVerdict.UNKNOWN

    if not current.connected:
        # A controller that has just started is about to join its room again.
        return (PlaybackVerdict.GONE if earlier is not None and not earlier.connected
                else PlaybackVerdict.UNKNOWN)

    status = current.status
    if status is None:
        # Reachable but shapeless: the controller answered something nora
        # cannot read. That is not evidence of silence.
        return PlaybackVerdict.UNKNOWN
    if status == "paused" or believed_paused:
        # Also when nothing is there any more: what was paused never starts by itself.
        return PlaybackVerdict.PAUSED
    if status == "idle":
        return (PlaybackVerdict.CUT if None not in (started_on, current.since)
                and started_on != current.since else PlaybackVerdict.ENDED)
    if current.autopaused:
        # The player is up, the decoder is fed, and nothing is subscribed:
        # silence with every other field green.
        return PlaybackVerdict.WEDGED
    if status in _SILENT_STATES:
        # A slot that never started, or one parked behind speech. The
        # controller's own start deadline reports these; nora only needs to
        # avoid believing they are audible.
        if previous is not None and previous.status == status:
            return PlaybackVerdict.WEDGED
        return PlaybackVerdict.OK
    if status != "playing":
        return PlaybackVerdict.UNKNOWN  # a state this rule does not know
    if previous is None or previous.position_ms is None or current.position_ms is None:
        return PlaybackVerdict.OK  # no delta available yet — not evidence
    if current.position_ms > previous.position_ms:
        return PlaybackVerdict.OK  # frames were consumed: audio moved
    return PlaybackVerdict.WEDGED

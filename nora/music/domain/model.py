"""What a group's music holds beside its rules: songs Nora found, the playing, a report's mark,
operation records, and what a change to the list sets going: history, sounds and a pick.

A song's id, a list entry's id and a sound's key are Nora's own; the source's address of a song
stays in `StoredSong.locator` and never crosses the API.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, get_args

from nora.music.domain.rules import Found, GroupMusic, Player, Song, Sounding

#: The longest song Nora fetches: a mix of hours would be fetched whole.
LONGEST_SECONDS = 15 * 60
#: How many songs may wait to be played; the list item shows them all.
NEXT_MAX = 100
#: How many songs one search answers with.
FOUND_MAX = 8
WORDS_MAX = 200
#: The middle of each loudness band in hertz, and how many times a second it is measured.
BANDS = (60, 130, 260, 520, 1000, 2000, 3800, 7000)
RATE = 25
#: Quieter than its own loud moments by this, a song's start or end is silence, heard as a gap.
SILENCE_DB = -45.0

OperationKind = Literal[
    "add", "go_past", "pause", "resume", "put_next", "remove", "play_on", "stop_on", "report",
]
OPERATION_KINDS: tuple[str, ...] = get_args(OperationKind)
StoredReason = Literal["no_such_song", "list_full"]
STORED_REASONS: tuple[str, ...] = get_args(StoredReason)
Reason = Literal[
    "no_such_song", "list_full", "no_such_list", "operation_conflict", "stale_report",
    "ended_playing",
]
Outcome = Literal["complete", "rejected"]
WorkKind = Literal["sound", "pick", "drop"]


@dataclass(frozen=True, slots=True)
class StoredSong:
    """A song Nora found for a unit. `played_at` is set once it was played, `failed_at` when the
    list last went on without it because its sound did not come."""

    id: str
    unit: str
    locator: str
    title: str
    by: str | None
    seconds: int
    played_at: datetime | None = None
    last_added_by: str | None = None
    unplayable: bool = False
    failed_at: datetime | None = None

    def found(self) -> Found:
        """The song as the rules know it: asked for by Nora's own id."""
        return Found(track=self.id, title=self.title, by=self.by, seconds=self.seconds)


@dataclass(frozen=True, slots=True)
class FoundTrack:
    """What the track source answered with, before Nora gives it an id."""

    locator: str
    title: str
    by: str | None
    seconds: int


@dataclass(frozen=True, slots=True)
class ReportMark:
    """The latest report of the current playing; only it is kept."""

    actor: str
    id: str
    number: int
    digest: str
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class Held:
    """A unit's music as stored: its rules' state, which playing it is and its latest report."""

    music: GroupMusic
    playing: str | None = None
    report: ReportMark | None = None


@dataclass(frozen=True, slots=True)
class OperationRecord:
    """One recorded operation: whose, of what kind, on which unit, and how it ended."""

    actor: str
    id: str
    kind: OperationKind
    unit: str
    digest: str
    outcome: Outcome
    reason: Reason | None
    revision: int
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class Sound:
    """A song's sound held in the blob store, with its hash, size and loudness, and the seconds
    where it is first and last heard."""

    key: str
    sha256: str
    size: int
    levels: bytes
    sounds_from: float
    sounds_to: float


#: The detail of work on a song further down the list than the next one.
AHEAD = "ahead"


@dataclass(frozen=True, slots=True)
class Work:
    """One piece of recorded work, failing since `failing_since`, claimed by `owner` until its claim
    expires."""

    kind: WorkKind
    subject: str
    unit: str | None
    detail: str | None
    attempts: int
    owner: str
    failing_since: datetime | None


@dataclass(frozen=True, slots=True)
class Effects:
    """What a change sets going: songs that became history, the sounds now wanted, the song that
    became the current one, songs no longer on the list, and the entry a pick should follow."""

    played: tuple[Song, ...]
    wanted: tuple[str, ...]
    current: str | None
    released: frozenset[str]
    seed: str | None


def tracks(music: GroupMusic) -> set[str]:
    """Every song on the list, the current one included."""
    listed = (music.now.song,) if music.now else ()
    return {s.found.track for s in (*listed, *music.next)}


def effects(before: GroupMusic, after: GroupMusic) -> Effects:
    """`after` came from `before`, which was loaded with no history, so its history is what
    this change played."""
    wanted = tuple(dict.fromkeys(
        s.found.track for s in ((after.now.song,) if after.now else ()) + after.next[:1]
    ))
    was = before.now.song.found.track if before.now else None
    current = after.now.song.found.track if after.now else None
    seed = after.now.song.id if after.wants_more and after.now else None
    return Effects(
        played=after.before, wanted=wanted, current=current if current != was else None,
        released=frozenset(tracks(before) - tracks(after)), seed=seed,
    )


def _entry(song: Song) -> dict[str, Any]:
    f = song.found
    return {"id": song.id, "song": f.track, "title": f.title, "by": f.by, "seconds": f.seconds,
            "added_by": song.added_by}


def _song(raw: Mapping[str, Any]) -> Song:
    found = Found(str(raw["song"]), str(raw["title"]), raw.get("by"), int(raw["seconds"]))
    return Song(str(raw["id"]), found, raw.get("added_by"))


@dataclass(frozen=True, slots=True)
class Position:
    """The parts a report moves, kept apart so a report rewrites only them."""

    at: float
    as_of: datetime | None
    heard: datetime | None


def to_state(held: Held) -> tuple[dict[str, Any], Position]:
    """The list as stored: the rules' state without its history, and its position."""
    m = held.music
    state: dict[str, Any] = {
        "now": {**_entry(m.now.song), "paused": m.now.paused} if m.now else None,
        "next": [_entry(s) for s in m.next],
        "player": ({"device": m.player.device, "person": m.player.person,
                    "playing": held.playing} if m.player else None),
    }
    position = Position(
        at=m.now.at if m.now else 0.0, as_of=m.now.as_of if m.now else None,
        heard=m.player.heard if m.player else None,
    )
    return state, position


def from_state(
    turn: int, state: Mapping[str, Any], position: Position, report: ReportMark | None,
) -> Held:
    """The list as the rules know it, from what `to_state` stored."""
    now_raw, player_raw = state.get("now"), state.get("player")
    now = None
    if now_raw is not None and position.as_of is not None:
        now = Sounding(_song(now_raw), position.at, position.as_of, bool(now_raw["paused"]))
    player = None
    if player_raw is not None and position.heard is not None:
        player = Player(str(player_raw["device"]), str(player_raw["person"]), position.heard)
    music = GroupMusic(turn=turn, now=now, next=tuple(_song(s) for s in state.get("next", ())),
                       player=player)
    playing = str(player_raw["playing"]) if player_raw is not None else None
    return Held(music=music, playing=playing, report=report)


def levels(power: Sequence[Sequence[float]], per_second: int) -> bytes:
    """How loud a song is in each band, one byte per band RATE times a second, from each band's
    mean power `per_second` times a second; each band is measured against its own loud moments."""
    hop = per_second // RATE
    if hop < 1 or len(power) != len(BANDS):
        raise ValueError("the power is measured too rarely or for other bands")
    frames = min(len(series) for series in power) // hop
    out = bytearray(frames * len(BANDS))
    for b, series in enumerate(power):
        loud = [math.sqrt(max(0.0, sum(series[f * hop:(f + 1) * hop]) / hop))
                for f in range(frames)]
        full = sorted(loud)[math.floor(frames * 0.98)] if frames else 0.0
        # What is far below anything one could hear stays at nothing.
        if full > 1e-4:
            for f, value in enumerate(loud):
                out[f * len(BANDS) + b] = min(255, int(value / full * 255))
    return bytes(out)


def heard(power: Sequence[float], per_second: int) -> tuple[float, float]:
    """Where a sound is first and last heard, in seconds, from its mean power `per_second` times
    a second: a frame is heard above its own loud moments less SILENCE_DB. Only the two ends can
    be silence; a sound silent throughout keeps its whole length."""
    hop = per_second // RATE
    if hop < 1:
        raise ValueError("the power is measured too rarely")
    frames, whole = len(power) // hop, len(power) / per_second
    loud = [math.sqrt(max(0.0, sum(power[f * hop:(f + 1) * hop]) / hop)) for f in range(frames)]
    full = sorted(loud)[math.floor(frames * 0.98)] if frames else 0.0
    floor = full * 10 ** (SILENCE_DB / 20)
    on = [f for f, value in enumerate(loud) if value > floor]
    if not on:
        return 0.0, whole
    return on[0] / RATE, min(whole, (on[-1] + 1) / RATE)

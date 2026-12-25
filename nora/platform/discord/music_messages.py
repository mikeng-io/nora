"""Share user-facing music messages across commands, agent tools and lifecycle events.
Announcements are fixed English; Nora's own tag-path reply is never rendered here."""

from __future__ import annotations

from nora.domain.music import QueuedTrack


def now_playing_line(track: QueuedTrack, *, paused: bool = False) -> str:
    """`Now playing: {title} — {url}`, with the URL always present so a
    listener can click through. Every surface shows the exact same line."""
    suffix = " (paused)" if paused else ""
    return f"Now playing: {track.title} — {track.url}{suffix}"


def autoplay_now_playing_line(track: QueuedTrack) -> str:
    """The autoplay variant of the now-playing line — tells apart a track
    someone actually queued from one the Mix picked."""
    return f"Autoplaying: {track.title} — {track.url}"


def queued_line(track: QueuedTrack, queued_count: int) -> str:
    """`Queued: {title} — {url}`, naming the playlist total when a playlist
    link expanded into more than one track — queuing fifty tracks must not
    read as queuing one."""
    if queued_count <= 1:
        return f"Queued: {track.title} — {track.url}"
    rest = queued_count - 1
    return f"Queued: {track.title} — {track.url} (+{rest} more from the playlist)"


def skipped_line(track: QueuedTrack) -> str:
    """`Skipped: {title} — {url}`."""
    return f"Skipped: {track.title} — {track.url}"


def next_line(track: QueuedTrack) -> str:
    """`Now next: {title} — {url}` — same URL rule as every other
    track-naming line."""
    return f"Now next: {track.title} — {track.url}"


def nothing_playing_line() -> str:
    return "Nothing is playing."


def nothing_queued_at_position_line() -> str:
    return "Nothing queued at that position."


def not_paused_line() -> str:
    return "Not paused."


def paused_line() -> str:
    return "Paused."


def resumed_line() -> str:
    return "Resumed."


def cannot_pause_now_line() -> str:
    """The controller's `pause_during_speech` refusal: speech holds the connection, so neither
    pause nor resume can act — the one arbiter-state refusal a music command can
    surface."""
    return "Can't pause or resume right now — a reply is playing."


def stopped_line() -> str:
    return "Stopped."


def controller_unavailable_line() -> str:
    """Explain controller loss during a deferred command separately from player state."""
    return "Lost contact with the voice controller — try again in a moment."


def connection_lost_line() -> str:
    """Announced when the voice connection died and the session was torn
    down — a transition that would otherwise end playback with ZERO
    notification. The line tells the room to re-invoke `/music play` to start again."""
    return "Music stopped — voice connection lost. Use /music play to restart."


def volume_line(percent: int) -> str:
    return f"Volume set to {percent}%."


def volume_out_of_range_line() -> str:
    return "Volume must be between 0 and 200."


def nothing_found_line() -> str:
    return "Couldn't find that."


def join_voice_channel_line() -> str:
    return "Join a voice channel first, then try again."


def music_not_in_server_line() -> str:
    return "Music only works in a server, not a DM."


def join_failed_line() -> str:
    return "Couldn't join the voice channel — try again in a moment."


def not_in_voice_note() -> str:
    """Model-facing note for the agent tools: the requester isn't in a voice
    channel, so a FIRST track can't start."""
    return "You need to be in a voice channel first."


def not_in_allowed_guild_line() -> str:
    """The join gate's refusal: the caller IS in a voice channel, but this SERVER is not on
    the configured allow-list. The user-facing wording stays about the
    channel they are standing in, because that is the thing they can see."""
    return "I can't join that voice channel — this isn't a server I'm allowed in."


def not_in_allowed_guild_note() -> str:
    """Model-facing note for the agent tools: same refusal as the line
    above."""
    return "This server isn't one I'm allowed to join voice in."


def room_not_admitted_line() -> str:
    """Distinguish projection denial for the room or sender from guild voice admission."""
    return "I can't do that here — this isn't a channel I'm admitted to."


def joined_voice_line() -> str:
    return "Joined the voice channel."


def already_in_voice_line() -> str:
    return "I'm already in the voice channel."


def left_voice_line() -> str:
    return "Left the voice channel."


def not_in_voice_channel_line() -> str:
    """`/discord exit` when there is no connection to leave — distinct from
    `join_voice_channel_line`, which tells the CALLER to join one."""
    return "I'm not in a voice channel."


def disconnected_note() -> str:
    """Model-facing note: no live Discord connection right now."""
    return "Discord isn't connected right now."


def join_failed_note() -> str:
    """Model-facing note: the voice join itself failed."""
    return "Couldn't join the voice channel."


#: Why the player did not do what it was asked, in the API's words, each with the note Nora reads.
#: A bridge gives the word and the app the note, so both tell her the same.
MUSIC_REASONS = {
    "not_connected": disconnected_note(),
    "nobody_in_voice": not_in_voice_note(),
    "server_not_allowed": not_in_allowed_guild_note(),
    "join_failed": join_failed_note(),
    "nothing_found": nothing_found_line(),
    "nothing_playing": nothing_playing_line(),
    "nothing_there": nothing_queued_at_position_line(),
    "out_of_range": volume_out_of_range_line(),
}
#: Those that say there is nothing, rather than that it could not be done.
NOTHING_REASONS = frozenset({"nothing_found", "nothing_playing", "nothing_there"})

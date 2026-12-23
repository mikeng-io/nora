"""Resolve YouTube tracks and search terms with yt-dlp. Expand only explicit playlist links
because a shared video can carry incidental playlist parameters.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections.abc import Callable, Sequence
from typing import Any, Protocol
from urllib.parse import SplitResult, parse_qs, urlencode, urlsplit

from nora.domain.ports import ResolvedTrack
from nora.infra.blocking import NoThreadFreeError, RunBlocking

log = logging.getLogger("nora.music")

# The allowlist is enforced HERE, before the extractor is ever called — a
# pasted URL is untrusted input, and this must not become "whatever yt-dlp's
# extractor set happens to accept".
_ALLOWED_HOSTS = frozenset(
    {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be"}
)
# Where the source serves a track's bytes from; the only hosts its stream addresses may name.
_STREAM_HOST_SUFFIX = ".googlevideo.com"
# Where it keeps a small picture of each track, 320 by 180.
_PICTURE_URL = "https://i.ytimg.com/vi/{}/mqdefault.jpg"
# Its results for words, videos of 4 to 20 minutes only.
_SHORT_SEARCH = "https://www.youtube.com/results?sp=EgQQARgD&"

# A link shared out of a 500-track "Mix" or someone's personal playlist must
# not flood a guild's queue from one /music play call.
_MAX_PLAYLIST_TRACKS = 50

_EXTRACTORS = [r"youtube(:.*)?$"]

# What names one video or playlist in a link.
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


class _Silent:
    """Takes yt-dlp's own output, which repeats words, links and ids even when it is quiet."""

    def _nothing(self, _message: str) -> None: ...

    debug = info = warning = error = _nothing


# Select one audio format to obtain a playable URL. Decide playlist expansion from link shape.
_YDL_OPTS: dict[str, Any] = {
    "format": "bestaudio/best",
    "logger": _Silent(),
    # A link is only ever YouTube's; without this a redirect may lead to any address.
    "allowed_extractors": _EXTRACTORS,
    "playlistend": 1,
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    "socket_timeout": 20,
}

# The best audio that is AAC-LC in stereo and one file, which every phone plays as it is; else the
# best of any kind. In more channels it would weigh three times as much.
_AAC_FIRST = (
    "bestaudio[acodec=mp4a.40.2][audio_channels<=?2][protocol^=http]/bestaudio/best"
)

# List flat entries because resolving each stream upfront adds a network round trip per track.
_FLAT_YDL_OPTS: dict[str, Any] = {
    "extract_flat": True,
    "logger": _Silent(),
    "allowed_extractors": _EXTRACTORS,
    # A Mix goes on for hundreds of tracks, a request for every few: read no more than is used.
    "playlistend": _MAX_PLAYLIST_TRACKS,
    "quiet": True,
    "no_warnings": True,
    "skip_download": True,
    # Bound network waits because coroutine cancellation cannot interrupt a running extractor
    # thread.
    "socket_timeout": 20,
}


class _Extractor(Protocol):
    def extract_info(self, url: str, *, download: bool) -> Any: ...


# Rotate within fifteen minutes because locators depend on the visitor session and the shortest
# cookie lasts thirty minutes.
_EXTRACTOR_TTL_SECONDS = 900.0


class _RotatingExtractor:
    """Retire expired visitor sessions before resolving tracks so stale credentials cannot
    produce unplayable URLs.
    """

    def __init__(
        self,
        build: Callable[[], _Extractor],
        *,
        ttl_seconds: float = _EXTRACTOR_TTL_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._build = build
        self._ttl_seconds = ttl_seconds
        self._monotonic = monotonic
        # Lock the swap because parallel worker threads can both observe expiration.
        # Construction does no network work.
        self._lock = threading.Lock()
        self._delegate: _Extractor | None = None
        self._built_at = 0.0

    def _current(self) -> _Extractor:
        with self._lock:
            now = self._monotonic()
            if self._delegate is None or now - self._built_at >= self._ttl_seconds:
                # Drop the old reference without closing because an in-flight resolver may still
                # use its opener.
                self._delegate = self._build()
                self._built_at = now
            return self._delegate

    def invalidate(self) -> None:
        """Invalidate an unplayable visitor session immediately because its remaining lifetime
        cannot guarantee valid locators.
        """
        with self._lock:
            self._delegate = None

    def extract_info(self, url: str, *, download: bool) -> Any:
        return self._current().extract_info(url, download=download)


def _youtube(options: dict[str, Any]) -> _Extractor:
    # Loaded with the first track asked for: it is large, and most processes ask for none.
    import yt_dlp

    # The option dictionary follows yt-dlp's public API because the stub requires an exact
    # private parameter shape.
    return yt_dlp.YoutubeDL(options)  # type: ignore[arg-type]


def _default_extractor(*, aac_first: bool) -> _Extractor:
    opts = {**_YDL_OPTS, "format": _AAC_FIRST} if aac_first else _YDL_OPTS
    return _RotatingExtractor(lambda: _youtube(opts))


def _default_flat_extractor() -> _Extractor:
    return _RotatingExtractor(lambda: _youtube(_FLAT_YDL_OPTS))


class YtDlpSource:
    """Satisfies `nora.domain.ports.TrackSource`. Raises only `NoThreadFreeError`, when `run` has
    no thread for it: it was not asked, so its answer is not «no tracks»."""

    def __init__(
        self, *, extractor: _Extractor | None = None, flat_extractor: _Extractor | None = None,
        run: RunBlocking = asyncio.to_thread, aac_first: bool = False,
    ) -> None:
        self._run = run
        self._extractor = (
            extractor if extractor is not None else _default_extractor(aac_first=aac_first)
        )
        self._flat_extractor = (
            flat_extractor if flat_extractor is not None else _default_flat_extractor()
        )

    async def resolve(self, *, query_or_url: str) -> Sequence[ResolvedTrack]:
        target = _target_for(query_or_url)
        if target is None:
            return ()
        is_playlist = _is_playlist_page(urlsplit(target))
        extractor = self._flat_extractor if is_playlist else self._extractor
        try:
            info = await self._run(extractor.extract_info, target, download=False)
        except NoThreadFreeError:
            raise
        except Exception as exc:  # noqa: BLE001 — never raises; its text may hold the words
            log.warning("yt-dlp could not resolve a track: %s", type(exc).__name__)
            return ()
        if is_playlist:
            return _tracks_from_flat_playlist(info)
        track = _track_from_resolved_info(_unwrap_search_result(info))
        return (track,) if track is not None else ()

    async def related(self, *, locator: str) -> Sequence[ResolvedTrack]:
        video_id = _video_id_from_locator(locator)
        if video_id is None:
            return ()
        # Use a flat seeded Mix because the player can skip unavailable tracks at playback time.
        target = f"{_watch_url(video_id)}&list=RD{video_id}"
        try:
            info = await self._run(
                self._flat_extractor.extract_info, target, download=False,
            )
        except NoThreadFreeError:
            raise
        except Exception as exc:  # noqa: BLE001 — never raises; its text may hold the address
            log.warning("yt-dlp could not resolve related tracks: %s", type(exc).__name__)
            return ()
        tracks = _tracks_from_flat_playlist(info)
        # A Mix always lists its own seed video first -- autoplay must offer
        # something NEW, never re-queue the track that just finished.
        return tuple(t for t in tracks if t.source_id != video_id)

    async def search(
        self, *, words: str, limit: int, short: bool = False,
    ) -> Sequence[ResolvedTrack]:
        """Up to `limit` tracks for words, listed flat: never an address, whatever they say.
        `short` leaves out what is under 4 or over 20 minutes, as the source counts them."""
        most = max(1, min(limit, _MAX_PLAYLIST_TRACKS))
        target = f"ytsearch{most}:{words}"
        if short:
            target = _SHORT_SEARCH + urlencode({"search_query": words})
        try:
            info = await self._run(
                self._flat_extractor.extract_info, target, download=False,
            )
        except NoThreadFreeError:
            raise
        except Exception as exc:  # noqa: BLE001 — never raises; its text may hold the words
            log.warning("yt-dlp could not search: %s", type(exc).__name__)
            return ()
        return _tracks_from_flat_playlist(info)[:most]

    def streams_from(self, url: str) -> bool:
        """Whether `url` is an https address this source serves a track or its bytes from."""
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and (
            host in _ALLOWED_HOSTS or host.endswith(_STREAM_HOST_SUFFIX)
        )

    def picture_at(self, locator: str) -> str | None:
        """Where the track's small picture is, always on this source's one picture host."""
        video_id = _video_id_from_locator(locator)
        return _PICTURE_URL.format(video_id) if video_id and _ID.match(video_id) else None

    async def refresh_session(self) -> None:
        """Rotate both owned extractors together so later locators use fresh visitor sessions.
        Leave injected extractors under caller control.
        """
        for extractor in (self._extractor, self._flat_extractor):
            if isinstance(extractor, _RotatingExtractor):
                extractor.invalidate()


def _is_playlist_page(parsed: SplitResult) -> bool:
    """Expand only explicit playlist pages because video links can carry incidental list ids."""
    return parsed.path.rstrip("/").endswith("/playlist") and "list" in parse_qs(parsed.query)


def _target_for(query_or_url: str) -> str | None:
    """Words are a search; a link is used only by the one video or playlist it names."""
    # A channel or a page of results would be resolved entry by entry.
    parsed = urlsplit(query_or_url)
    if parsed.scheme not in ("http", "https"):
        return f"ytsearch1:{query_or_url}"
    host = (parsed.hostname or "").lower()
    if host not in _ALLOWED_HOSTS:
        return None
    named = parse_qs(parsed.query)
    if _is_playlist_page(parsed):
        playlist = named["list"][0]
        return f"https://www.youtube.com/playlist?list={playlist}" if _ID.match(playlist) else None
    parts = parsed.path.strip("/").split("/")
    if host == "youtu.be":
        video = parts[0] if len(parts) == 1 else ""
    elif parts == ["watch"]:
        video = named.get("v", [""])[0]
    else:
        video = parts[1] if len(parts) == 2 and parts[0] in ("shorts", "live", "embed") else ""
    return _watch_url(video) if _ID.match(video) else None


def _watch_url(video_id: str) -> str:
    return f"https://www.youtube.com/watch?v={video_id}"


def _video_id_from_locator(locator: str) -> str | None:
    """The canonical YouTube watch locator stores the resolved video id in v."""
    values = parse_qs(urlsplit(locator).query).get("v")
    return values[0] if values else None


def _unwrap_search_result(raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """Unwrap the playlist-shaped result because a single-result search is still one track."""
    if raw is not None and raw.get("_type") == "playlist":
        entries = raw.get("entries") or []
        return entries[0] if entries else None
    return raw


def _tracks_from_flat_playlist(raw: dict[str, Any] | None) -> Sequence[ResolvedTrack]:
    if raw is None:
        return ()
    entries = raw.get("entries") or []
    tracks = []
    for entry in entries[:_MAX_PLAYLIST_TRACKS]:
        track = _track_from_flat_entry(entry)
        if track is not None:
            tracks.append(track)
    return tuple(tracks)


def _track_from_flat_entry(entry: dict[str, Any] | None) -> ResolvedTrack | None:
    """Leave stream_url empty because flat entries resolve only when playback reaches them."""
    if entry is None:
        return None
    video_id = entry.get("id")
    if not video_id:
        return None
    video_id = str(video_id)
    return ResolvedTrack(
        title=entry.get("title") or video_id,
        stream_url="",
        duration_seconds=entry.get("duration"),
        source="youtube",
        source_id=video_id,
        locator=_watch_url(video_id),
        by=_maker(entry),
    )


def _track_from_resolved_info(info: dict[str, Any] | None) -> ResolvedTrack | None:
    if info is None:
        return None
    stream_url = info.get("url")
    if not stream_url:
        # Missing playable URLs are expected for some live or incomplete extractor results.
        return None
    video_id = str(info.get("id") or "")
    # Persist the selected video id because repeating a search could return a different track.
    locator = _watch_url(video_id) if video_id else stream_url
    return ResolvedTrack(
        title=info.get("title") or info.get("id") or "unknown",
        stream_url=stream_url,
        duration_seconds=info.get("duration"),
        source="youtube",
        source_id=video_id,
        locator=locator,
        by=_maker(info),
    )


def _maker(info: dict[str, Any]) -> str | None:
    """Who made a track; YouTube names an artist's own channel `<name> - Topic`."""
    name = str(info.get("channel") or info.get("uploader") or "").removesuffix(" - Topic")
    return name or None

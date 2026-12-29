"""How an animation reaches each platform. Nora makes, finds and keeps an animation as a GIF, and
no tool knows more than that. What a platform plays in its place is decided and made here."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import PurePath
from typing import Literal

from nora.domain.media import parse_media_type, sniff_media_type
from nora.domain.ports import OutboundAttachment
from nora.infra.animation import GIF, LOOP_VIDEO, gif_kind, loop_video

log = logging.getLogger("nora.platform.bridge.animation")

#: What a platform plays by itself and over again: a GIF as it is, or only a silent video that is
#: marked as an animation. None where its bridge takes no files; a platform without a row has none.
ANIMATIONS: Mapping[str, Literal["gif", "loop_video"] | None] = {
    "signal": "gif", "discord": "gif", "instagram": "gif", "whatsapp": "loop_video",
    "telegram": None,
}


def _is_gif(file: OutboundAttachment) -> bool:
    return GIF in ("/".join(parse_media_type(file.media_type)), sniff_media_type(file.content))


async def _played(form: str | None, file: OutboundAttachment) -> OutboundAttachment | str:
    """The GIF `file` in the form asked for, or the word for why it cannot be."""
    if form != "loop_video":
        return "unsupported"
    kind = await gif_kind(file.content)
    if kind != "animated":
        return file if kind == "still" else f"gif_{kind}"
    video = await loop_video(file.content)
    if video is None:
        return "not_made"
    # A name may be empty, or dots alone.
    name = PurePath(file.filename).stem.strip(".") or "animation"
    return replace(file, content=video, media_type=LOOP_VIDEO, animated=True,
                   filename=f"{name}.mp4")


async def as_played(
    platform: str, files: Iterable[OutboundAttachment],
) -> tuple[OutboundAttachment, ...] | None:
    """`files` with each GIF in the form `platform` plays, or None when one cannot be: then nothing
    may be sent, because a still picture would pass for the animation."""
    form, ready = ANIMATIONS.get(platform), []
    for file in files:
        played = await _played(form, file) if form != "gif" and _is_gif(file) else file
        if isinstance(played, str):
            log.warning("an animation cannot be shown; nothing sent (platform=%s, reason=%s)",
                        platform, played)
            return None
        ready.append(played)
    return tuple(ready)

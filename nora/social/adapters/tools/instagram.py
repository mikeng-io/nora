from __future__ import annotations

import logging
import urllib.parse
import uuid
from types import SimpleNamespace
from typing import Any, cast

from nora.agent.egress import scan_outside
from nora.agent.room import who_is_meant
from nora.agent.security import looks_like_coordinate as _looks_like_coordinate
from nora.agent.toolkit.media import media_look
from nora.agent.toolkit.results import _record
from nora.agent.toolkit.rooms import _asked_about
from nora.domain.instagram_links import STORY_FRAME_CODE_PREFIX
from nora.domain.instagram_links import is_handle as _is_instagram_handle
from nora.domain.lineage import ROW, SOCIAL, Lineage, LineageEntry
from nora.infra.social.readings import TurnLook
from nora.memory import note_sources
from nora.social.adapters.tools.shared import (
    _INSTAGRAM_FAILED,
    _INSTAGRAM_LINK_READS,
    _INSTAGRAM_OFF,
    _INSTAGRAM_READ_WHATS,
    _INSTAGRAM_SEARCH_MAX_ACCOUNTS,
    _INSTAGRAM_SEARCH_QUERY_MAX_BYTES,
    _INSTAGRAM_TARGET_KINDS,
    _SOCIAL_LIMIT_MAX,
)

log = logging.getLogger("nora.tools")


def _make__instagram_look(deps):
    _instagram_slots = deps._instagram_slots
    frames: dict[str, str] = deps._instagram_story_frames
    import nora.media as _w_media

    media_fetch = _w_media.wire.media_fetch_impl(deps)

    def _frame_code(url: str) -> str:
        """The turn's code for a story frame, one per link, so the link stays here."""
        for code, known in frames.items():
            if known == url:
                return code
        code = STORY_FRAME_CODE_PREFIX + uuid.uuid4().hex[:10]
        frames[code] = url
        return code

    def _instagram_look(*, story: bool) -> TurnLook:
        return media_look(
            media_fetch,
            caller="social_fetch",
            persist=not story,
            story=story,
            slots=_instagram_slots,
            frame_code=_frame_code if story else None,
        )

    return _instagram_look


def _make__instagram_posts_page(deps):
    metrics = deps.metrics
    _instagram_pages = deps._instagram_pages

    def _instagram_posts_page(
        subject: tuple[str, str],
        entries: list[dict],
        after: str | None,
        limit: int,
        name: str,
    ) -> dict:
        shown, remaining = entries[:limit], entries[limit:]
        token = None
        if remaining or after is not None:
            token = "igpage-" + uuid.uuid4().hex
            _instagram_pages[token] = (subject, remaining, after)
        _record(metrics, "social_fetch", "ok", platform="instagram", what="posts", input=subject[0])
        return {
            "posts": shown,
            "next_cursor": token,
            **({"person": name} if name else {}),
        }

    return _instagram_posts_page


def _make_instagram_fetch(deps, social_source):
    async def _instagram_fetch(
        what: str | None = None,
        person: str | None = None,
        handle: str | None = None,
        link: str | None = None,
        claim=None,
        limit: int = 5,
        cursor: str | None = None,
    ) -> dict:
        c = SimpleNamespace(
            what=what,
            person=person,
            handle=handle,
            link=link,
            parsed=claim,
            limit=limit,
            cursor=cursor,
            content_checks=deps.content_checks,
            dream_adaptor=deps.dream_adaptor,
            fire_turn=deps.fire_turn,
            metrics=deps.metrics,
            room=deps.room,
            social_source=social_source,
            _instagram_look=_make__instagram_look(deps),
            _instagram_pages=deps._instagram_pages,
            _instagram_posts_page=_make__instagram_posts_page(deps),
        )
        k_, _, v_ = await _instagram_fetch__resolve_link(c)
        if k_:
            return v_
        k_, _, v_ = await _instagram_fetch__guard_unasked(c)
        if k_:
            return v_
        k_, _, v_ = await _instagram_fetch__read(c)
        if k_:
            return v_
        k_, _, v_ = await _instagram_fetch__record_story(c)
        if k_:
            return v_
        return None  # type: ignore[return-value]

    return _instagram_fetch


def _make_instagram_lookup(deps, social_source):
    content_checks = deps.content_checks
    metrics = deps.metrics

    async def _instagram_lookup(query: str) -> dict:
        # Trimmed first, then measured the way the bridge measures it.
        text = query.strip() if isinstance(query, str) else ""
        if not text or len(text.encode("utf-8")) > _INSTAGRAM_SEARCH_QUERY_MAX_BYTES:
            # Reject invalid searches locally to avoid a bridge 400. Return unavailable because no
            # search established absence.
            _record(metrics, "social_search", "unavailable", platform="instagram", reason="query")
            return {
                "status": "unavailable",
                "note": "I need a shorter name or handle to search for. Ask what to search.",
            }
        # The egress screen, the same one the X tools
        # apply to what they send: a phone number or ID, or a raw coordinate,
        # must not leave in a search. `refused`: a boundary, not a failure.
        decoded = urllib.parse.unquote(text)
        if scan_outside(decoded, content_checks=content_checks) is not None or (
            content_checks and _looks_like_coordinate(decoded)
        ):
            _record(metrics, "social_search", "refused", platform="instagram", reason="egress")
            return {
                "status": "refused",
                "note": "I won't put a phone number, ID or coordinate into a "
                "search. Ask for a name or handle instead.",
            }
        if social_source is None:
            _record(metrics, "social_search", "unavailable", platform="instagram")
            return dict(_INSTAGRAM_OFF)
        try:
            out = await social_source.read(
                platform="instagram",
                what="search",
                target=text,
                limit=_INSTAGRAM_SEARCH_MAX_ACCOUNTS,
            )
        except Exception:
            # The router is documented never to raise; this is the belt for
            # those braces, landing on `unavailable`.
            log.exception("social_search failed", extra={"platform": "instagram"})
            out = dict(_INSTAGRAM_FAILED)
        # The query is on no log line here: it is a name typed about a
        # person. It is NOT absent everywhere: tool spans and the ToolCallLog
        # carry a tool's arguments, this one's like every tool's.
        _record(metrics, "social_search", out["status"], platform="instagram")
        return out

    return _instagram_lookup


async def _instagram_fetch__resolve_link(c):
    c.given = [
        name
        for name, value in (("person", c.person), ("handle", c.handle), ("link", c.link))
        if isinstance(value, str) and value.strip()
    ]
    if len(c.given) != 1:
        _record(c.metrics, "social_fetch", "unavailable", platform="instagram", reason="input")
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": ("Give exactly one of person, handle or link, then ask again."),
            },
        )
    (c.source,) = c.given
    c.target = ""
    if c.source == "link":
        c.read = _INSTAGRAM_LINK_READS[c.parsed.kind]
        if c.parsed.kind == "profile" and c.what in ("story", "posts"):
            c.read = c.what
        elif c.what is not None and (c.what not in _INSTAGRAM_READ_WHATS or c.what != c.read):
            _record(c.metrics, "social_fetch", "unavailable", platform="instagram", reason="what")
            return (
                True,
                None,
                {
                    "status": "unavailable",
                    "note": (
                        "The link already says what to "
                        "read. Call again with the link alone, without what."
                    ),
                },
            )
        c.target = c.parsed.key
    else:
        if c.what not in _INSTAGRAM_READ_WHATS:
            _record(c.metrics, "social_fetch", "unavailable", platform="instagram", reason="what")
            return (
                True,
                None,
                {
                    "status": "unavailable",
                    "note": (
                        "By name or handle I can read "
                        "someone's Instagram profile or their current story. Say which, or say "
                        "you can't."
                    ),
                },
            )
        c.read = c.what
    return (False, None, None)


async def _instagram_fetch__guard_unasked(c):
    if c.read in ("story", "post", "posts") and (c.fire_turn or c.dream_adaptor):
        _record(
            c.metrics, "social_fetch", "refused", platform="instagram",
            reason="unasked", what=c.read,
        )
        return (
            True,
            None,
            {
                "status": "refused",
                "note": (
                    "I only open someone's story, or a post "
                    "or reel, when a person here asks me to. Don't open it on your own."
                ),
            },
        )
    c.subject = (
        c.source,
        cast(str, {"person": c.person, "handle": c.handle, "link": c.link}[c.source])
        .strip()
        .casefold(),
    )
    c.page = c._instagram_pages.get(c.cursor) if isinstance(c.cursor, str) else None
    if (
        c.read == "posts"
        and (isinstance(c.limit, bool) or not isinstance(c.limit, int) or (not 1 <= c.limit <= 20))
    ) or (
        c.cursor is not None and (c.read != ("posts") or c.page is None or c.page[0] != c.subject)
    ):
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": (
                    "Use a limit from 1 to 20 and a "
                    "cursor returned for this same subject in this turn. Otherwise start without "
                    "a cursor."
                ),
            },
        )
    c.kind = _INSTAGRAM_TARGET_KINDS[c.source, c.read]
    if c.source == "handle":
        c.username = cast(str, c.handle).strip().removeprefix("@")
        if not _is_instagram_handle(c.username):
            _record(c.metrics, "social_fetch", "unavailable", platform="instagram", reason="handle")
            return (
                True,
                None,
                {
                    "status": "unavailable",
                    "note": (
                        "That doesn't look like an "
                        "Instagram username (letters, digits, dots and underscores). Ask for it "
                        "again."
                    ),
                },
            )
        c.target = c.username
    if (
        scan_outside(urllib.parse.unquote(c.link or ""), content_checks=c.content_checks)
        or scan_outside(c.target, content_checks=c.content_checks)
    ):
        _record(c.metrics, "social_fetch", "refused", platform="instagram", reason="egress")
        return (
            True,
            None,
            {
                "status": "refused",
                "note": (
                    "I won't send something that looks like "
                    "a phone number or ID as a username. Ask for the handle."
                ),
            },
        )
    c.room_people: frozenset[str] | None = None
    if c.kind == "handle" and c.read == "story":
        c.story_view = await c.room.scope()
        if c.story_view.available and (not c.story_view.degraded):
            c.room_people = frozenset(p.person_id for p in c.story_view.people)
    c.name = ""
    return (False, None, None)


async def _instagram_fetch__read(c):
    if c.source == "person":
        c.view = await c.room.scope()
        if not c.view.available:
            _record(c.metrics, "social_fetch", "unavailable", platform="instagram", reason="room")
            return (
                True,
                None,
                {
                    "status": "unavailable",
                    "note": (
                        "I can't work out who that is "
                        "right now. Say you can't check. Don't answer as if you had."
                    ),
                },
            )
        c.spoken = cast(str, c.person)
        c.matches = who_is_meant(c.view.people, c.spoken)
        if not c.matches:
            if c.view.degraded:
                _record(
                    c.metrics, "social_fetch", "unavailable", platform="instagram", reason="room",
                )
                return (
                    True,
                    None,
                    {
                        "status": "unavailable",
                        **_asked_about(c.spoken, content_checks=c.content_checks),
                        (
                            "note"
                        ): "I can't check who is in this group right now, so I can't tell whose "
                        "Instagram that is. Say so.",
                    },
                )
            _record(
                c.metrics, "social_fetch", "nothing_found", platform="instagram", reason="person",
            )
            return (
                True,
                None,
                {
                    "status": "nothing_found",
                    **_asked_about(c.spoken, content_checks=c.content_checks),
                    (
                        "note"
                    ): "Nobody in this conversation goes by that. Say you're not sure who they "
                    "mean. Do not guess an account.",
                },
            )
        if len(c.matches) > 1:
            _record(c.metrics, "social_fetch", "ambiguous", platform="instagram", reason="person")
            return (
                True,
                None,
                {
                    "status": "ambiguous",
                    **_asked_about(c.spoken, content_checks=c.content_checks),
                    ("could_be"): [p.name for p in c.matches],
                    "note": "More than one person here goes by that. Ask which one.",
                },
            )
        c.target, c.name = (c.matches[0].person_id, c.matches[0].name)
    if c.social_source is None:
        _record(c.metrics, "social_fetch", "unavailable", platform="instagram")
        return (True, None, dict(_INSTAGRAM_OFF))
    # A member's posts are the unit's. Whose another account is, or who may see it, is not known.
    note_sources(Lineage.of({ROW: (LineageEntry(SOCIAL, c.target),)})
                 if c.source == "person" else None)
    try:
        if c.read == "posts" and c.page is not None and c.page[1]:
            c.out: dict[str, Any] = {
                "status": "ok",
                "posts": list(c.page[1]),
                "next_cursor": c.page[2],
                ("note"): "Caption summaries only; the media has not been read.",
            }
        else:
            c.paging = {"cursor": c.page[2]} if c.read == "posts" and c.page is not None else {}
            c.out = await c.social_source.read(
                platform="instagram",
                what=c.read,
                target=c.target,
                limit=_SOCIAL_LIMIT_MAX,
                target_kind=c.kind,
                room_people=c.room_people,
                look=c._instagram_look(story=c.read == ("story"))
                if c.read in ("story", "post")
                else None,
                **c.paging,
            )
    except Exception:
        log.exception("social_fetch failed", extra={"platform": "instagram"})
        c.out = dict(_INSTAGRAM_FAILED)
    if c.read == "posts" and c.out.get("status") == "ok":
        return (
            True,
            None,
            {
                **c._instagram_posts_page(
                    c.subject, c.out.get("posts", []), c.out.get("next_cursor"), c.limit, c.name
                ),
                "status": "ok",
                "note": "Caption summaries only; "
                "the media has not been read. Open a listed link with social_fetch to see it. "
                "Continue with this cursor and the same subject in this turn; null means the "
                "list ended.",
            },
        )
    return (False, None, None)


async def _instagram_fetch__record_story(c):
    _record(
        c.metrics, "social_fetch", c.out["status"], platform="instagram",
        what=c.read, input=c.source,
    )
    if c.name:
        return (True, None, {**c.out, "person": c.name})
    return (True, None, c.out)

from __future__ import annotations

import logging
import urllib.parse
from types import SimpleNamespace
from typing import cast

from nora.agent.egress import scan_outside
from nora.agent.security import looks_like_coordinate as _looks_like_coordinate
from nora.agent.toolkit.results import _record, _with_note
from nora.domain.linkedin_links import is_handle as _is_linkedin_handle
from nora.domain.x_links import is_handle as _is_x_handle
from nora.social.adapters.tools.shared import (
    _LINKEDIN_FAILED,
    _LINKEDIN_OFF,
    _LINKEDIN_PERSON_READS,
    _LINKEDIN_READ_NOTES,
    _LINKEDIN_SEARCH_LIMIT_MAX,
    _LINKEDIN_SEARCH_NOTES,
    _LINKEDIN_UNASKED,
    _SOCIAL_LIMIT_MAX,
    _SOCIAL_QUERY_MAX_CHARS,
    _X_LINK_READS,
    _X_NOTES,
    _X_OFF,
    _X_READ_WHATS,
)

log = logging.getLogger("nora.tools")


def _make_x_fetch(deps, social_source):
    async def _x_fetch(
        what: str | None = None,
        handle: str | None = None,
        link: str | None = None,
        claim=None,
        limit: int = 5,
    ) -> dict:
        c = SimpleNamespace(
            what=what,
            handle=handle,
            link=link,
            parsed=claim,
            limit=limit,
            content_checks=deps.content_checks,
            metrics=deps.metrics,
            social_source=social_source,
        )
        k_, _, v_ = await _x_fetch__resolve_link(c)
        if k_:
            return v_
        k_, _, v_ = await _x_fetch__guard_egress(c)
        if k_:
            return v_
        return None  # type: ignore[return-value]

    return _x_fetch


def _make_x_lookup(deps, social_source):
    content_checks = deps.content_checks
    metrics = deps.metrics

    async def _x_lookup(query: str, limit: int = 5) -> dict:
        text = query.strip() if isinstance(query, str) else ""
        # A leading dash is refused as the bridge refuses it: the query is a
        # bare command-line word on the host, where it would read as a flag.
        if not text or len(text) > _SOCIAL_QUERY_MAX_CHARS or text.startswith("-"):
            # Refused HERE, so nothing is sent. `unavailable` («I couldn't
            # search that»), never `nothing_found`, which would claim nothing
            # matched. The query is not echoed back.
            _record(metrics, "social_search", "unavailable", platform="x", reason="query")
            return {
                "status": "unavailable",
                "note": "I need a short search query in plain words. Ask what to search.",
            }
        # The egress screen: a phone number or ID, or a raw
        # coordinate, must not leave in a search. Decoded first, so a
        # percent-encoded identifier cannot ride past a raw-string match.
        decoded = urllib.parse.unquote(text)
        if scan_outside(decoded, content_checks=content_checks) is not None or (
            content_checks and _looks_like_coordinate(decoded)
        ):
            _record(metrics, "social_search", "refused", platform="x", reason="egress")
            return {
                "status": "refused",
                "note": "I won't put a phone number, ID or coordinate into a "
                "search. Ask what to search for in plain words.",
            }
        try:
            limit = max(1, min(int(limit), _SOCIAL_LIMIT_MAX))
        except (TypeError, ValueError):
            limit = 5
        if social_source is None:
            _record(metrics, "social_search", "unavailable", platform="x")
            return dict(_X_OFF)
        try:
            out = await social_source.read(
                platform="x",
                what="search",
                target=text,
                limit=limit,
            )
        except Exception:
            log.exception("social_search failed", extra={"platform": "x"})
            out = dict(_X_OFF)
        # The query is on no log line here, like every search's.
        _record(metrics, "social_search", out["status"], platform="x")
        return _with_note(out, _X_NOTES)

    return _x_lookup


def _make_linkedin_fetch(deps, social_source):
    async def _linkedin_fetch(
        what: str | None = None,
        handle: str | None = None,
        link: str | None = None,
        claim=None,
        limit: int = 5,
    ) -> dict:
        c = SimpleNamespace(
            what=what,
            handle=handle,
            link=link,
            parsed=claim,
            limit=limit,
            content_checks=deps.content_checks,
            dream_adaptor=deps.dream_adaptor,
            fire_turn=deps.fire_turn,
            social_source=social_source,
            metrics=deps.metrics,
        )
        k_, _, v_ = await _linkedin_fetch__guard_unasked(c)
        if k_:
            return v_
        k_, _, v_ = await _linkedin_fetch__resolve_target(c)
        if k_:
            return v_
        k_, _, v_ = await _linkedin_fetch__read(c)
        if k_:
            return v_
        return None  # type: ignore[return-value]

    return _linkedin_fetch


def _make_linkedin_lookup(deps, social_source):
    content_checks = deps.content_checks
    dream_adaptor = deps.dream_adaptor
    fire_turn = deps.fire_turn
    metrics = deps.metrics

    async def _linkedin_lookup(query: str, limit: int = 5) -> dict:
        if fire_turn or dream_adaptor:
            _record(metrics, "social_search", "refused", platform="linkedin", reason="unasked")
            return dict(_LINKEDIN_UNASKED)
        text = query.strip() if isinstance(query, str) else ""
        # A leading dash is refused as the bridge refuses it: the query is a
        # bare command-line word on the host, where it would read as a flag.
        if not text or len(text) > _SOCIAL_QUERY_MAX_CHARS or text.startswith("-"):
            _record(metrics, "social_search", "unavailable", platform="linkedin", reason="query")
            return {
                "status": "unavailable",
                "note": "I need a short name or keywords to search for. Ask who to search.",
            }
        # A phone number pasted into a PEOPLE search would be looked up
        # against real people, so the screen matters most here.
        decoded = urllib.parse.unquote(text)
        if scan_outside(decoded, content_checks=content_checks) is not None or (
            content_checks and _looks_like_coordinate(decoded)
        ):
            _record(metrics, "social_search", "refused", platform="linkedin", reason="egress")
            return {
                "status": "refused",
                "note": "I won't put a phone number, ID or coordinate into a "
                "search. Ask for a name instead.",
            }
        try:
            limit = max(1, min(int(limit), _LINKEDIN_SEARCH_LIMIT_MAX))
        except (TypeError, ValueError):
            limit = 5
        if social_source is None:
            _record(metrics, "social_search", "unavailable", platform="linkedin")
            return dict(_LINKEDIN_OFF)
        try:
            out = await social_source.read(
                platform="linkedin",
                what="search",
                target=text,
                limit=limit,
            )
        except Exception:
            log.exception("social_search failed", extra={"platform": "linkedin"})
            out = dict(_LINKEDIN_FAILED)
        _record(metrics, "social_search", out["status"], platform="linkedin")
        return _with_note(out, _LINKEDIN_SEARCH_NOTES)

    return _linkedin_lookup


async def _x_fetch__resolve_link(c):
    c.given = [
        name
        for name, value in (("handle", c.handle), ("link", c.link))
        if isinstance(value, str) and value.strip()
    ]
    if len(c.given) != 1:
        _record(c.metrics, "social_fetch", "unavailable", platform="x", reason="input")
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": ("Give exactly one of handle or link, then ask again."),
            },
        )
    (c.source,) = c.given
    if c.source == "link":
        c.read = _X_LINK_READS[c.parsed.kind]
        if c.parsed.kind == "profile" and c.what == "posts":
            c.read = "posts"
        elif c.what is not None and c.what != c.read:
            _record(c.metrics, "social_fetch", "unavailable", platform="x", reason="what")
            return (
                True,
                None,
                {
                    "status": "unavailable",
                    "note": (
                        "The link already says what to "
                        "read. Call again with the link alone, or what=posts with an account link."
                    ),
                },
            )
        c.target = c.parsed.key
    else:
        if c.what not in _X_READ_WHATS:
            _record(c.metrics, "social_fetch", "unavailable", platform="x", reason="what")
            return (
                True,
                None,
                {
                    "status": "unavailable",
                    "note": (
                        "With a handle, say what to "
                        "read: profile or posts. A single post is read from its link."
                    ),
                },
            )
        c.name = cast(str, c.handle).strip()
        if c.name.startswith("@"):
            c.name = c.name[1:]
        if not _is_x_handle(c.name):
            _record(c.metrics, "social_fetch", "unavailable", platform="x", reason="handle")
            return (
                True,
                None,
                {
                    "status": "unavailable",
                    "note": (
                        "That isn't an X username I can "
                        "look up (letters, digits and underscores, at most 15). Ask for it again."
                    ),
                },
            )
        c.read = c.what
        c.target = c.name
    return (False, None, None)


async def _x_fetch__guard_egress(c):
    if (
        scan_outside(urllib.parse.unquote(c.link or ""), content_checks=c.content_checks)
        or scan_outside(c.target, content_checks=c.content_checks)
        or (c.content_checks and _looks_like_coordinate(c.target))
    ):
        _record(c.metrics, "social_fetch", "refused", platform="x", reason="egress")
        return (
            True,
            None,
            {
                "status": "refused",
                "note": (
                    "I won't put a phone number, ID or "
                    "coordinate into a lookup. Ask for the account or the link instead."
                ),
            },
        )
    try:
        c.limit = max(1, min(int(c.limit), _SOCIAL_LIMIT_MAX))
    except (TypeError, ValueError):
        c.limit = 5
    if c.social_source is None:
        _record(c.metrics, "social_fetch", "unavailable", platform="x")
        return (True, None, dict(_X_OFF))
    try:
        c.out = await c.social_source.read(
            platform="x", what=c.read, target=c.target, limit=c.limit
        )
    except Exception:
        log.exception("social_fetch failed", extra={"platform": "x"})
        c.out = dict(_X_OFF)
    _record(c.metrics, "social_fetch", c.out["status"], platform="x", what=c.read)
    return (True, None, _with_note(c.out, _X_NOTES))


async def _linkedin_fetch__guard_unasked(c):
    if c.fire_turn or c.dream_adaptor:
        _record(c.metrics, "social_fetch", "refused", platform="linkedin", reason="unasked")
        return (True, None, dict(_LINKEDIN_UNASKED))
    c.given = [
        name
        for name, value in (("handle", c.handle), ("link", c.link))
        if isinstance(value, str) and value.strip()
    ]
    if len(c.given) != 1:
        _record(c.metrics, "social_fetch", "unavailable", platform="linkedin", reason="input")
        return (
            True,
            None,
            {
                "status": "unavailable",
                "note": ("Give exactly one of handle or link, then ask again."),
            },
        )
    (c.source,) = c.given
    return (False, None, None)


async def _linkedin_fetch__resolve_target(c):
    if c.source == "link":
        if c.parsed.kind == "company":
            if c.what not in (None, "company"):
                _record(
                    c.metrics, "social_fetch", "unavailable", platform="linkedin", reason="what",
                )
                return (
                    True,
                    None,
                    {
                        "status": "unavailable",
                        "note": (
                            "A company link reads the company page. Call again with the link alone."
                        ),
                    },
                )
            c.read = "company"
        else:
            c.read = c.what or "profile"
            if c.read not in _LINKEDIN_PERSON_READS:
                _record(
                    c.metrics, "social_fetch", "unavailable", platform="linkedin", reason="what",
                )
                return (
                    True,
                    None,
                    {
                        "status": "unavailable",
                        "note": (
                            "A person's link reads their profile, experience or posts. Say which."
                        ),
                    },
                )
        c.target = c.parsed.key
    else:
        if c.what not in _LINKEDIN_PERSON_READS:
            _record(c.metrics, "social_fetch", "unavailable", platform="linkedin", reason="what")
            return (
                True,
                None,
                {
                    "status": "unavailable",
                    "note": (
                        "With a handle, say what to "
                        "read: profile, experience or posts. A company is read from its link."
                    ),
                },
            )
        c.name = cast(str, c.handle).strip().removeprefix("@")
        if not _is_linkedin_handle(c.name):
            _record(c.metrics, "social_fetch", "unavailable", platform="linkedin", reason="handle")
            return (
                True,
                None,
                {
                    "status": "unavailable",
                    "note": (
                        "That isn't a LinkedIn profile "
                        "id I can look up (letters, digits and hyphens). Ask for their profile "
                        "link "
                        "instead."
                    ),
                },
            )
        c.read = c.what
        c.target = c.name
    return await _linkedin_fetch__fetch(c)


async def _linkedin_fetch__fetch(c):
    if (
        scan_outside(urllib.parse.unquote(c.link or ""), content_checks=c.content_checks)
        or scan_outside(c.target, content_checks=c.content_checks)
        or (c.content_checks and _looks_like_coordinate(c.target))
    ):
        _record(c.metrics, "social_fetch", "refused", platform="linkedin", reason="egress")
        return (
            True,
            None,
            {
                "status": "refused",
                "note": (
                    "I won't put a phone number, ID or "
                    "coordinate into a lookup. Ask for their profile link instead."
                ),
            },
        )
    try:
        c.limit = max(1, min(int(c.limit), _SOCIAL_LIMIT_MAX))
    except (TypeError, ValueError):
        c.limit = 5
    if c.social_source is None:
        _record(c.metrics, "social_fetch", "unavailable", platform="linkedin")
        return (True, None, dict(_LINKEDIN_OFF))
    return (False, None, None)


async def _linkedin_fetch__read(c):
    try:
        c.out = await c.social_source.read(
            platform="linkedin", what=c.read, target=c.target, limit=c.limit
        )
    except Exception:
        log.exception("social_fetch failed", extra={"platform": "linkedin"})
        c.out = dict(_LINKEDIN_FAILED)
    _record(c.metrics, "social_fetch", c.out["status"], platform="linkedin", what=c.read)
    return (True, None, _with_note(c.out, _LINKEDIN_READ_NOTES))

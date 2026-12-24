"""What a row that is no message and no sentence of hers says: the page that was read, the words of
a post, the question that was put, or the message a reaction, an edit, a pin or a count is of."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote, urlsplit

from nora.memory.domain.query_engine import GraphRow

#: So many of a conversation's first messages are looked at for one with words.
_LEAD = 3
#: The field that names the message a row is about, by its native id.
_ABOUT = {"message_reaction": "message_id", "message_edit": "message_id",
          "rollup_response": "message_id", "platform_observation": "target_message_id"}
#: Every source that may give words by id.
SOURCES_OF_WORDS = frozenset({
    "messages", "media_item", "graph_exchange", "fetched_pages", "social_item",
    "platform_object_state", *_ABOUT})


def about_of(row: GraphRow) -> int | None:
    """The native id of the one message a row is about, if it is about one."""
    name = _ABOUT.get(row.source)
    value = (row.image or {}).get(name) if name else None
    return value if isinstance(value, int) else None


def lead_ids(row: GraphRow) -> tuple[str, ...]:
    """The first messages of a conversation."""
    members = (row.image or {}).get("members") if row.source == "graph_exchange" else None
    return tuple(members[:_LEAD]) if isinstance(members, list | tuple) else ()


def what_of(row: GraphRow) -> str | None:
    """Which change or object a row is, in one word of a closed set."""
    image = row.image or {}
    kind = image.get("source_kind")
    if row.source == "platform_observation":
        if kind == "pin":
            return {"add": "pinned", "remove": "unpinned"}.get(str(image.get("operation")))
        return "room" if kind == "room" else None
    if row.source == "platform_object_state":
        return {"poll": "poll", "offer": "question"}.get(str(kind))
    return None


def own_words(row: GraphRow) -> str | None:
    """What a row says in its own fields, as they are stored."""
    image = row.image or {}
    if row.source == "fetched_pages":
        return _address(image.get("url"))
    if row.source == "social_item":
        return _text(image, "caption") or _text(image, "alt_text")
    if row.source == "platform_object_state":
        return _text(image.get("source_state"), "question")
    if row.source == "platform_observation":
        payload = image.get("payload")
        return _text(payload.get("fields"), "name") if isinstance(payload, Mapping) else None
    return None


def _text(held: Any, name: str) -> str | None:
    value = held.get(name) if isinstance(held, Mapping) else None
    return value if isinstance(value, str) and value.strip() else None


def _address(url: object) -> str | None:
    """Where a page is, without what may be a key to it: no query, name or password."""
    try:
        parts = urlsplit(url) if isinstance(url, str) else None
        host = parts.hostname if parts else None
    except ValueError:
        return None
    if parts is None or not host:
        return None
    return host.removeprefix("www.") + unquote(parts.path).rstrip("/")

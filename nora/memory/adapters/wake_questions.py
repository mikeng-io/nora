"""What a wake asks memory: the words of what came in, one question for each talk, picture or post.

A question has only what was said. The name of a person nears everything that person ever said, and
a link or the mark of a sticker nears nothing.
"""

import re
from collections.abc import Iterable, Mapping

from nora.domain.media import without_placeholders
from nora.domain.models import strip_mention_placeholders
from nora.memory.adapters.query_engine_matches import exchange_rows
from nora.memory.adapters.query_engine_session import SqlGraphRead
from nora.memory.app.member_reads import raw_text
from nora.memory.domain.exchanges import clip_exchange_text, exchanges
from nora.memory.domain.query_engine import GraphRow

#: Each question is one search by meaning. The embedder takes them one after another, in the
#: first half of the pass's time for reading.
MAX_QUESTIONS = 6
MAX_QUESTION_BYTES = 2048

_LINK = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_HANDLE = re.compile(r"(?<!\w)@[\w.]+")
_WORD = re.compile(r"\w")


def wake_questions(
    rows: Iterable[GraphRow], names: Iterable[str],
) -> tuple[tuple[str, ...], bool]:
    """The questions of what came in, talks before pictures and posts and the longest first, and
    whether some of the words are left out."""
    named = _named(names)
    said: dict[str, list[tuple[int, str]]] = {}
    seen: list[str] = []
    for row in rows:
        image = row.image or {}
        if row.deleted_source:
            continue
        if row.source == "messages":
            # A room's talk is parted where its exchanges are.
            at = image.get("ts")
            said.setdefault(row.origin_room or "", []).append((
                at if isinstance(at, int) else 0, _words(raw_text(row), named)))
        elif row.source == "media_item":
            seen.append(_words(_reading(image), named))
        elif row.source == "social_item":
            media = image.get("media")
            seen.append(_words(" ".join(filter(None, (
                *(str(image.get(key) or "") for key in ("caption", "alt_text")),
                *(_reading(item) for item in (media if isinstance(media, list) else ())),
            ))), named))
    talks = [" ".join(filter(None, talk)) for messages in said.values()
             for talk in exchanges(sorted(messages, key=lambda message: message[0]))]
    texts = [text for part in (talks, seen)
             for text in sorted(dict.fromkeys(filter(None, part)), key=len, reverse=True)]
    asked = tuple(clip_exchange_text(text, MAX_QUESTION_BYTES) for text in texts[:MAX_QUESTIONS])
    return asked, asked != tuple(texts)


async def asked_by(read: SqlGraphRead, rows: tuple[GraphRow, ...]) -> frozenset[str]:
    """What came in, the messages its pictures were sent with, and the talks these stand in."""
    messages = [row.graph_id for row in rows if row.source == "messages"]
    carriers = tuple(dict.fromkeys(
        native for row in rows if row.source == "media_item"
        and isinstance(native := (row.image or {}).get("message_id"), int)))
    messages += [key.graph_id for key in (await read.message_keys(carriers)).values]
    talks = await exchange_rows(read, tuple(dict.fromkeys(messages)))
    return frozenset((*(row.graph_id for row in rows), *messages,
                      *(talk.graph_id for talk in talks.values())))


def _reading(image: Mapping[str, object]) -> str:
    """What a picture or a film shows, without what its reading could not cover."""
    return " ".join(str(image[key]) for key in ("title", "summary") if image.get(key))


def _named(names: Iterable[str]) -> re.Pattern[str] | None:
    # A name in letters that part their words is one only as a whole word.
    parts = [rf"(?<!\w){re.escape(name)}(?!\w)" if name.isascii() else re.escape(name)
             for name in sorted(set(names), key=len, reverse=True) if name.strip()]
    return re.compile(f"@?(?:{'|'.join(parts)})", re.IGNORECASE) if parts else None


def _words(text: str | None, named: re.Pattern[str] | None) -> str:
    said = _LINK.sub(" ", without_placeholders(strip_mention_placeholders(text or "")))
    said = _HANDLE.sub(" ", named.sub(" ", said) if named else said)
    return " ".join(said.split()) if _WORD.search(said) else ""

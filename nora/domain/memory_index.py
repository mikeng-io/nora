"""What the search index of the memory embeds, and what comes of it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal, Protocol, get_args

__all__ = [
    "EMBED_OUTCOMES",
    "EmbedOutcome",
    "QueryEmbedder",
    "nothing_to_embed",
    "social_label",
]


#: An unavailable provider stops the tick. Failures back off the node and also count given_up at
#: the retry limit. Only changed input or cleared vectors can revive it.
EmbedOutcome = Literal["ok", "unavailable", "rejected", "empty", "error", "given_up"]
EMBED_OUTCOMES: tuple[str, ...] = get_args(EmbedOutcome)


#: How a social item's kind is said (instagram-adoption/social.md: «a story must be
#: SAID to be a story»).
_SOCIAL_KIND_WORDS: Mapping[str, str] = {
    "story_frame": "story", "post": "post", "reel": "reel", "thread_post": "post",
}


def nothing_to_embed(kind: str, text: str) -> bool:
    """Skip generic placeholders because identical vectors would crowd dense search. Keep them
    lexically searchable.
    """
    if not text.strip():
        return True
    return kind == "social" and not text.partition("\n")[2].strip()


def social_label(network: str, kind: str, *, collab: bool = False) -> str:
    """What a social item is, in a few words: `Instagram story`, `Instagram
    post, co-authored`. The first line of its node's text, so a search on
    «story» finds one and the answer says what it is."""
    label = f"{network.capitalize()} {_SOCIAL_KIND_WORDS.get(kind, kind.replace('_', ' '))}"
    return f"{label}, co-authored" if collab else label


class QueryEmbedder(Protocol):
    """Embed queries as unit vectors with the model's search instruction. Raise on failure so
    lexical fallback can report partial results.
    """

    async def embed_query(self, text: str) -> list[float]:
        ...

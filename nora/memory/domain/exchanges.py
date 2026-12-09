"""Deterministic boundaries for the messages that form an exchange."""

from collections.abc import Iterable, Iterator
from typing import TypeVar

# E6 exchange boundaries: https://github.com/mikeng-io/nora/pull/1204#issuecomment-7546189672
EXCHANGE_GAP_MS = 10 * 60 * 1000
MAX_EXCHANGE_MESSAGES = 24
MAX_EXCHANGE_TEXT_BYTES = 4096


def clip_exchange_text(text: str, limit: int = MAX_EXCHANGE_TEXT_BYTES) -> str:
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")

_Message = TypeVar("_Message")


def exchanges(
    ordered: Iterable[tuple[int, _Message]],
) -> Iterator[list[_Message]]:
    """Fold one room's messages in event order at the caller's watermark."""
    episode: list[_Message] = []
    previous = 0
    for at, message in ordered:
        if episode and (
            at - previous > EXCHANGE_GAP_MS or len(episode) == MAX_EXCHANGE_MESSAGES
        ):
            yield episode
            episode = []
        episode.append(message)
        previous = at
    if episode:
        yield episode

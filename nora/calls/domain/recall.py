"""What of a spoken sentence is worth asking her memory for."""

from __future__ import annotations

import re

_MOST = 5
_HAN = "\u3400-\u9fff"
#: Words of spoken Cantonese that carry no subject, and punctuation: a sentence is cut at them.
_BETWEEN = re.compile(
    r"[\s\u3000-\u303f\uff00-\uffef,.!?"
    r"我你佢哋係喺嘅咗呀啊啦呢嗰個想同大家去有冇唔好就都日搵緊吓嚟到會要俾畀同埋仲又先咩點邊今聽尋晚朝]+")
_SPACED_HAN = re.compile(f"(?<=[{_HAN}]) (?=[{_HAN}])")
_SMALL = frozenset({
    "the", "and", "you", "your", "for", "are", "was", "were", "have", "has", "had", "just",
    "some", "that", "this", "with", "what", "when", "who", "how", "did", "does", "about",
    "been", "going", "want", "will", "can", "could", "would", "there", "here", "they", "them",
    "then", "now", "not", "but", "all", "let", "get", "got", "yes", "okay", "really", "very",
    "today", "tonight", "tomorrow", "lately",
})


def worth_asking(said: str) -> tuple[str, ...]:
    """The words left between the small ones, in order; empty when nothing is worth a search."""
    kept = [word for word in _BETWEEN.split(_SPACED_HAN.sub("", said)) if _tells(word)]
    return tuple(dict.fromkeys(kept))[:_MOST]


def _tells(word: str) -> bool:
    if re.search(f"[{_HAN}]", word):
        return len(word) > 1
    return len(word) > 2 and word.lower() not in _SMALL

"""The language most of a group's messages are written in, told from the messages alone."""

import re
from collections.abc import Iterable

#: Fewer words than this tell nothing about a group.
ENOUGH_WORDS = 60
#: What a reader is told where the messages are in a language this module cannot name.
AS_WRITTEN = "the one most messages here are in"

#: Nobody's own words: code, links, handles, and what a platform puts in brackets, such as a shared
#: post's caption, whose own brackets are taken out where it is stored.
_NOT_SAID = re.compile(
    r"```.*?```|`[^`]*`|\[[^\[\]]*\]|https?://\S+|[@#][A-Za-z0-9_.]+", re.DOTALL)
_HAN = re.compile(r"[\u3400-\u9fff]")
_KANA = re.compile(r"[\u3040-\u30ff]")
_WORD = re.compile(r"[^\W\d_\u3040-\u30ff\u3400-\u9fff]{2,}")
_CANTONESE = re.compile(r"[嘅咗喺唔冇嚟啲咁哋嗰嘢佢乜咩啱畀諗攞睇瞓噉哂]|[聽尋琴]日|而家")
_MANDARIN = re.compile(r"[的了在不沒没這这那們们是什麼么給给]")
_SIMPLIFIED = re.compile(r"[们这说为时会对个来没过还给让问题点开关门车钱觉谁东见]")
_TRADITIONAL = re.compile(r"[們這說為時會對個來沒過還給讓問題點開關門車錢覺誰東見]")
_ENGLISH = re.compile(
    r"\b(?:the|and|you|that|this|with|have|what|are|not|but|your|was|will|they|can|just|get)\b",
    re.IGNORECASE)
_ENGLISH_FROM = 0.05
#: A Chinese character is about this much of a word. A message is Chinese from this share on, for
#: Chinese is often written with English words in it and English seldom with Chinese ones.
_WORDS_A_CHARACTER, _CHINESE_FROM = 2 / 3, 0.2
#: "ok", "haha" and a name are no language's; a long message is often somebody else's words.
_FEWEST_WORDS, _MOST_WORDS = 3, 40


def written_language(messages: Iterable[str]) -> str | None:
    """A language tag, `AS_WRITTEN`, or None when too little was written to tell."""
    chinese = other = 0.0
    spelt = english = 0
    in_chinese = []
    for message in messages:
        said = _NOT_SAID.sub(" ", message)
        han, kana = len(_HAN.findall(said)), len(_KANA.findall(said))
        words = len(_WORD.findall(said))
        size = (han + kana) * _WORDS_A_CHARACTER + words
        if han and kana <= han / 4 and han * _WORDS_A_CHARACTER >= size * _CHINESE_FROM:
            chinese += min(size, _MOST_WORDS)
            in_chinese.append(said)
        elif size >= _FEWEST_WORDS:
            other += min(size, _MOST_WORDS)
            spelt += words
            english += len(_ENGLISH.findall(said))
    if chinese + other < ENOUGH_WORDS:
        return None
    if chinese >= other:
        return _chinese("".join(in_chinese))
    return "en" if spelt and english >= spelt * _ENGLISH_FROM else AS_WRITTEN


def _chinese(said: str) -> str:
    def count(characters: re.Pattern[str]) -> int:
        return len(characters.findall(said))

    spoken = "yue" if count(_CANTONESE) > count(_MANDARIN) / 2 else "zh"
    return f"{spoken}-{'Hans' if count(_SIMPLIFIED) > count(_TRADITIONAL) else 'Hant'}"

"""What a stored message says it was sent with, told apart from its words."""

import pytest

from nora.domain.sent import SentThing, words_and_sent


@pytest.mark.parametrize(("body", "words", "sent"), [
    ("[image c97e2c]", "", (SentThing("image", None, "c97e2c"),)),
    ("look at this [image c97e2c]", "look at this", (SentThing("image", None, "c97e2c"),)),
    ("two\nlines [image c97e2c] [video 00aa11]", "two\nlines", (
        SentThing("image", None, "c97e2c"), SentThing("video", None, "00aa11"))),
    ("[voice note c97e2c]", "", (SentThing("voice", None, "c97e2c"),)),
    ("[sticker]", "", (SentThing("sticker"),)),
    ("[document c97e2c] [file]", "", (SentThing("document", None, "c97e2c"), SentThing("file"))),
    ("[cover image c97e2c]", "", (SentThing("image", None, "c97e2c"),)),
    ("[file c97e2c] (from your computer)", "", (SentThing("file", None, "c97e2c"),)),
    ("yay [GIF: a dancing cat]", "yay", (SentThing("gif", "a dancing cat"),)),
    ("the [draft] of image c97e2c", "the [draft] of image c97e2c", ()),
])
def test_words_and_what_came_with_them(body, words, sent):
    assert words_and_sent(body) == (words, sent)


def test_nora_reads_a_picture_as_she_does_in_a_transcript():
    assert SentThing("voice", None, "c97e2c").marker == "[voice note c97e2c]"
    assert SentThing("image", "a dog", "c97e2c").marker == "[image c97e2c: a dog]"

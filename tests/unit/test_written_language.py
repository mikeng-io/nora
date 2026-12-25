"""What a group writes in, told from its messages: generated ones, of every kind they come in."""

import pytest

from nora.domain.written_language import AS_WRITTEN, written_language

CANTONESE = "我哋聽日喺邊度食飯好呢，你有冇諗過？"
MIXED = "個 deploy 今晚要 rollback 咗先，下個 release 再試"
TAIWANESE = "我們明天要在哪裡吃飯？你有沒有想過這個問題"
SIMPLIFIED = "我们明天要在哪里吃饭？你有没有想过这个问题"
ENGLISH = "what time are we meeting tomorrow and where will you be"
FRENCH = "nous allons manger demain soir chez Paul avec toute la famille"
JAPANESE = "明日はどこでごはんを食べましょうか、考えておいてください"


@pytest.mark.parametrize(("messages", "language"), [
    ([CANTONESE] * 10, "yue-Hant"),
    ([MIXED] * 10, "yue-Hant"),
    ([TAIWANESE] * 10, "zh-Hant"),
    ([SIMPLIFIED] * 10, "zh-Hans"),
    ([ENGLISH] * 10, "en"),
    ([FRENCH] * 10, AS_WRITTEN),
    ([JAPANESE] * 10, AS_WRITTEN),
    ([CANTONESE] * 10 + [ENGLISH] * 8, "yue-Hant"),
    ([CANTONESE] * 8 + [ENGLISH] * 20, "en"),
    ([CANTONESE] * 8 + ["ok", "haha", "Alex Chan", "https://example.test/a/long/one"] * 60,
     "yue-Hant"),
    ([CANTONESE] * 10 + [" ".join([ENGLISH] * 60)], "yue-Hant"),
    ([CANTONESE] * 10 + [f"[shared reel by @cook https://example.test — {ENGLISH}]"] * 40,
     "yue-Hant"),
    (["@大廚你今晚去唔去食飯呀"] * 10, "yue-Hant"),
    (["好呀，聽日見啦"] * 20, "yue-Hant"),
    ([ENGLISH] * 10 + ["meet at 大家樂 tomorrow, the one next to the big station exit"], "en"),
    ([CANTONESE] * 2, None),
    ([], None),
], ids=["cantonese", "cantonese with english words", "mandarin", "simplified", "english", "french",
        "japanese", "more cantonese", "more english", "short words are nobody's language",
        "one long paste",
        "what others wrote and was shared", "to somebody by name", "cantonese in standard words",
        "a chinese name in english", "too little", "nothing"])
def test_the_language_is_the_one_most_is_written_in(messages, language):
    assert written_language(messages) == language

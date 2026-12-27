# ruff: noqa: RUF001 — Chinese is written with its own punctuation
"""What people are told of each declared setting, in the languages the web app has. A choice
without a word here is shown as it is."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

Language = Literal["en", "zh-Hant-HK", "zh-Hans"]


@dataclass(frozen=True)
class Words:
    """What it is called, what it does in a sentence, what its choices are called, and in what it
    is counted."""

    name: str
    about: str
    choices: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    unit: str | None = None


def _said(en: Words, hant: Words, hans: Words) -> Mapping[Language, Words]:
    return MappingProxyType({"en": en, "zh-Hant-HK": hant, "zh-Hans": hans})


def _efforts(*names: str) -> Mapping[str, str]:
    return MappingProxyType(dict(zip(
        ("none", "minimal", "low", "medium", "high", "xhigh", "max"), names, strict=True)))


WORDS: Mapping[str, Mapping[Language, Words]] = MappingProxyType({
    "llm.provider": _said(
        Words("Model provider", "Where her main model runs."),
        Words("模型供應商", "她的主要模型在哪裏運行。"),
        Words("模型供应商", "她的主要模型在哪里运行。")),
    "llm.model": _said(
        Words("Main model", "The model that answers people, by the name its provider gives it."),
        Words("主要模型", "回答大家的模型，以供應商所用的名稱填寫。"),
        Words("主要模型", "回答大家的模型，用供应商所用的名称填写。")),
    "llm.reasoning_effort": _said(
        Words("Effort", "How much she thinks before she answers. More is slower and costs more.",
              _efforts("None", "Minimal", "Low", "Medium", "High", "Very high", "Maximum")),
        Words("思考程度", "她回答前思考多少。越多越慢，費用也越高。",
              _efforts("不思考", "極少", "低", "中", "高", "很高", "最高")),
        Words("思考程度", "她回答前思考多少。越多越慢，费用也越高。",
              _efforts("不思考", "极少", "低", "中", "高", "很高", "最高"))),
    "media.describe.image.model": _said(
        Words("Looking at pictures", "The model that describes a picture to her."),
        Words("看圖片", "向她描述圖片的模型。"),
        Words("看图片", "向她描述图片的模型。")),
    "cognition.quiet_seconds": _said(
        Words("Quiet before she reflects",
              "How long a room is quiet before she looks back at what was said.",
              unit="seconds"),
        Words("反思前的安靜時間", "聊天室安靜多久之後，她才回看說過的話。", unit="秒"),
        Words("反思前的安静时间", "聊天室安静多久之后，她才回看说过的话。", unit="秒")),
    "cognition.timezone": _said(
        Words("Time zone", "The time zone she lives in: when her day begins and what today is."),
        Words("時區", "她生活的時區，決定她的一天何時開始、今天是哪一天。"),
        Words("时区", "她生活的时区，决定她的一天何时开始、今天是哪一天。")),
    "search.enabled": _said(
        Words("Search the web", "She may look something up while she answers."),
        Words("搜尋網頁", "她回答時可以上網查找。"),
        Words("搜索网页", "她回答时可以上网查找。")),
    "search.provider": _said(
        Words("Search service", "The service she searches the web with.",
              MappingProxyType({"tavily": "Tavily", "exa": "Exa"})),
        Words("搜尋服務", "她用來搜尋網頁的服務。",
              MappingProxyType({"tavily": "Tavily", "exa": "Exa"})),
        Words("搜索服务", "她用来搜索网页的服务。",
              MappingProxyType({"tavily": "Tavily", "exa": "Exa"}))),
    "image_gen.enabled": _said(
        Words("Make pictures", "She may make a picture. Each one costs extra."),
        Words("製作圖片", "她可以製作圖片，每張都會額外收費。"),
        Words("制作图片", "她可以制作图片，每张都会额外收费。")),
    "social.enabled": _said(
        Words("Read social networks", "She reads what members post on their linked accounts."),
        Words("閱讀社交網絡", "她會閱讀成員在已連結帳戶上發佈的內容。"),
        Words("阅读社交网络", "她会阅读成员在已关联账号上发布的内容。")),
    "presence.enabled": _said(
        Words("Follow where members are", "She keeps where members who share it are."),
        Words("留意成員的位置", "她會保存願意分享位置的成員身在何處。"),
        Words("留意成员的位置", "她会保存愿意分享位置的成员身在何处。")),
    "speech.stt.enabled": _said(
        Words("Listen to voice notes", "She turns voice notes into text, so that she can answer."),
        Words("聆聽語音訊息", "她會把語音訊息轉成文字，從而能夠回答。"),
        Words("聆听语音消息", "她会把语音消息转成文字，从而能够回答。")),
    "speech.tts.enabled": _said(
        Words("Speak in voice channels", "She answers aloud where people talk in a voice channel."),
        Words("在語音頻道說話", "大家在語音頻道交談時，她會開口回答。"),
        Words("在语音频道说话", "大家在语音频道交谈时，她会开口回答。")),
    "speech.tts.voice": _said(
        Words("Voice", "The voice she speaks with, by the name its service gives it."),
        Words("聲音", "她說話的聲音，以服務所用的名稱填寫。"),
        Words("声音", "她说话的声音，用服务所用的名称填写。")),
    "heartbeat.enabled": _said(
        Words("Speak without being asked", "She writes by herself when something is due."),
        Words("主動發言", "有事情到期時，她會自行寫訊息。"),
        Words("主动发言", "有事情到期时，她会自行写消息。")),
})

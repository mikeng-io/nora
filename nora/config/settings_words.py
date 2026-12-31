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
    "model_routes.lesson_check.provider": _said(
        Words("Second model's provider", "Where the model that checks what she learns runs. "
              "Another one than her main model's counts once the model is named too."),
        Words("第二個模型的供應商", "核對她所學的模型在哪裏運行。"
              "若與主要模型的供應商不同，填寫模型後才生效。"),
        Words("第二个模型的供应商", "核对她所学的模型在哪里运行。"
              "如果与主要模型的供应商不同，填写模型后才生效。")),
    "model_routes.lesson_check.model": _said(
        Words("Second model", "The model that checks what she learns before she keeps it. "
              "It can't be the one she reflects with."),
        Words("第二個模型", "她學到的事由它核對過才會留下。不可以是她用來反思的模型。"),
        Words("第二个模型", "她学到的事由它核对过才会留下。不能是她用来反思的模型。")),
    "model_routes.judge.provider": _said(
        Words("Judge's provider", "Where the judge runs. "
              "Another one than her main model's counts once the model is named too."),
        Words("評判模型的供應商", "評判模型在哪裏運行。"
              "若與主要模型的供應商不同，填寫模型後才生效。"),
        Words("评判模型的供应商", "评判模型在哪里运行。"
              "如果与主要模型的供应商不同，填写模型后才生效。")),
    "model_routes.judge.model": _said(
        Words("Judge", "The model that checks what she learns where no second model is named."),
        Words("評判模型", "沒有填寫第二個模型時，由它核對她學到的事。"),
        Words("评判模型", "没有填写第二个模型时，由它核对她学到的事。")),
    "model_routes.dreamer.provider": _said(
        Words("Reflection's provider", "Where the model she reflects with runs. "
              "Another one than her main model's counts once the model is named too."),
        Words("反思模型的供應商", "她用來反思的模型在哪裏運行。"
              "若與主要模型的供應商不同，填寫模型後才生效。"),
        Words("反思模型的供应商", "她用来反思的模型在哪里运行。"
              "如果与主要模型的供应商不同，填写模型后才生效。")),
    "model_routes.dreamer.model": _said(
        Words("Reflecting", "The model that looks back at what was said and keeps what matters. "
              "Without one it is her main model."),
        Words("反思", "回看說過的話並留下重要事情的模型。沒有填寫時使用主要模型。"),
        Words("反思", "回看说过的话并留下重要事情的模型。没有填写时使用主要模型。")),
    "model_routes.vision.provider": _said(
        Words("Provider for pictures and sound", "Where pictures are sent to be looked at, "
              "and sound and videos where she takes those. "
              "Another one than her main model's counts once the model is named too."),
        Words("圖片和聲音的供應商", "圖片會送到哪裏處理；已開啟的聲音和影片也一樣。"
              "若與主要模型的供應商不同，填寫模型後才生效。"),
        Words("图片和声音的供应商", "图片会送到哪里处理；已开启的声音和视频也一样。"
              "如果与主要模型的供应商不同，填写模型后才生效。")),
    "model_routes.vision.model": _said(
        Words("Pictures and sound", "One model for pictures, and for sound and videos where she "
              "takes those. It takes the place of the one for each."),
        Words("圖片和聲音", "用同一個模型處理圖片，以及已開啟的聲音和影片，取代各自的模型。"),
        Words("图片和声音", "用同一个模型处理图片，以及已开启的声音和视频，取代各自的模型。")),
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


def _in_each(en: str, hant: str, hans: str) -> Mapping[Language, str]:
    return MappingProxyType({"en": en, "zh-Hant-HK": hant, "zh-Hans": hans})


#: What each rule that a change can break is told as, by words the rule itself uses. Those words may
#: quote the file, so they are never told: a rule that is not here is one that nobody names.
RULES: tuple[tuple[str, Mapping[Language, str]], ...] = (
    ("unknown default model provider", _in_each(
        "There is no provider of this name.",
        "沒有這個名稱的供應商。",
        "没有这个名称的供应商。")),
    ("unknown model route provider", _in_each(
        "There is no provider of this name.",
        "沒有這個名稱的供應商。",
        "没有这个名称的供应商。")),
    ("llm requires provider or base_url", _in_each(
        "She needs a model provider.",
        "她需要一個模型供應商。",
        "她需要一个模型供应商。")),
    ("llm.model\n  Field required", _in_each(
        "She needs a main model.",
        "她需要一個主要模型。",
        "她需要一个主要模型。")),
    ("a changed provider requires an explicit model", _in_each(
        "The host's file sends one of her jobs to a provider without saying which model.",
        "主機的設定檔把她的一項工作交給某供應商，卻沒有說明用哪個模型。",
        "主机的配置文件把她的一项工作交给某供应商，却没有说明用哪个模型。")),
    ("a media provider requires an explicit model", _in_each(
        "Looking at pictures is switched on and needs a model.",
        "看圖片已開啟，需要一個模型。",
        "看图片已开启，需要一个模型。")),
    ("enabled image describer requires", _in_each(
        "Looking at pictures is switched on and needs a model.",
        "看圖片已開啟，需要一個模型。",
        "看图片已开启，需要一个模型。")),
    ("does not accept", _in_each(
        "The provider does not take the pictures, sound or videos it would get.",
        "供應商不接受將會收到的圖片、聲音或影片。",
        "供应商不接受将会收到的图片、声音或视频。")),
    ("provider: name an openai-chat-completions", _in_each(
        "Something that is switched on does not run at this kind of provider.",
        "有已開啟的功能不能在這類供應商運行。",
        "有已开启的功能不能在这类供应商运行。")),
    ("enabled needs [social] enabled", _in_each(
        "The host's file switches on a network that needs reading social networks.",
        "主機的設定檔開啟了一個需要閱讀社交網絡的平台。",
        "主机的配置文件开启了一个需要阅读社交网络的平台。")),
    ("other than the one writing lessons", _in_each(
        "A model may not check what it wrote itself.",
        "模型不可以檢查自己寫的內容。",
        "模型不能检查自己写的内容。")),
    ("requires an independent model from the wake", _in_each(
        "A model may not check what it wrote itself.",
        "模型不可以檢查自己寫的內容。",
        "模型不能检查自己写的内容。")),
    ("is not a Bedrock model", _in_each(
        "The provider has no model of this name.",
        "供應商沒有這個名稱的模型。",
        "供应商没有这个名称的模型。")),
    ("is called through an inference profile", _in_each(
        "The provider knows this model by a longer name.",
        "供應商用較長的名稱稱呼這個模型。",
        "供应商用更长的名称称呼这个模型。")),
    ("cannot be called from the Region", _in_each(
        "The provider does not offer this model in its Region.",
        "供應商在所用的區域沒有提供這個模型。",
        "供应商在所用的区域没有提供这个模型。")),
    ("does not run at reasoning_effort", _in_each(
        "The model does not think this much or this little.",
        "這個模型不支援這個思考程度。",
        "这个模型不支持这个思考程度。")),
    ("does not document a required tool", _in_each(
        "The model cannot think this much and use her tools.",
        "這個模型在這個思考程度下不能使用她的工具。",
        "这个模型在这个思考程度下不能使用她的工具。")),
    ("takes max_tokens from", _in_each(
        "The model does not take answers as long as the host's file allows.",
        "主機的設定檔容許的回答長度超出這個模型的範圍。",
        "主机的配置文件允许的回答长度超出这个模型的范围。")),
    ("takes a temperature from", _in_each(
        "The model does not take the temperature in the host's file.",
        "這個模型不接受主機設定檔中的溫度值。",
        "这个模型不接受主机配置文件中的温度值。")),
)

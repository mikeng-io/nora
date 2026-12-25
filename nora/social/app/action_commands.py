"""Read a direct command or a confirmation from the caller's own message.

The whole message must be the command. Negation, quotation, questions, "would like" and "Alice,
not Bob" authorise nothing because no part of the message may be left over.
"""

from __future__ import annotations

import re
from types import MappingProxyType

from nora.domain.instagram_links import instagram_handle_in, instagram_post_code
from nora.domain.social_actions import TIER1_CAPS, WriteCap
from nora.social.app.action_policy import ResolvedTarget

#: One leading address to Nora: a platform mention, or her whole name and no longer word.
_ADDRESS = re.compile(
    r"(?:(?P<mention>\ufffc|<@!?\d+>|@\d+(?!\w))|@?nora(?=[\s,:\uff0c\uff1a]|$))"
    r"\s*[,:\uff0c\uff1a]?\s*", re.IGNORECASE)
_ASK = re.compile(r"(?:can|could)\s+you\s+(?P<please>please\s+)?", re.IGNORECASE)
_POLITE = re.compile(
    r"(?:(?:please|pls|go(?:\s+and)?|help(?:\s+me)?)\s+"
    r"|(?:唔該|麻煩你?|麻烦你?|請|请|幫我|帮我|幫手)\s*)+", re.IGNORECASE)
_TAIL = re.compile(
    r"(?:\s*[,\uff0c]?\s*(?:(?<=\s)(?:please|pls|thanks|thank\s+you|thx|for\s+me)"
    r"|唔該|多謝|谢谢|啦|呀|吖))+$", re.IGNORECASE)

_VERBS: MappingProxyType[WriteCap, re.Pattern[str]] = MappingProxyType({
    cap: re.compile(rf"(?:(?:{latin})\s+|(?:{cjk})\s*)(?P<object>\S.*)", re.IGNORECASE)
    for cap, latin, cjk in (
        (WriteCap.LIKE, r"like|[畀俾比]個?\s*like", "讚好|讚|点赞"),
        (WriteCap.UNLIKE, "unlike", "取消讚好|取消讚|取消点赞"),
        (WriteCap.SAVE, "save", "儲存|收藏"),
        (WriteCap.UNSAVE, "unsave", "取消儲存|取消收藏"),
        (WriteCap.FOLLOW, "follow", "追蹤|關注|关注"),
        (WriteCap.UNFOLLOW, "unfollow", "取消追蹤|取消關注|取消关注"),
        (WriteCap.APPROVE_REQUEST, "approve|accept", "批准|接受"),
        (WriteCap.REJECT_REQUEST, "reject|decline|deny", "拒絕|拒绝"),
    )
})
_ITEM_LEAD = re.compile(
    r"(?:(?:this|that|the)\s+(?:post|reel|link)|this(?:\s+one)?|that(?:\s+one)?|it)\s*:?\s+"
    r"|(?:呢|這|这|嗰|那)(?:個|个|條|条|篇)\s*:?\s*", re.IGNORECASE)
#: A link said first, with the verb behind it: «<link> like this».
_LINK_FIRST = re.compile(
    r"(?P<link>https?://\S+)\s+(?P<verb>\S.*?)"
    r"(?:\s+(?:this|that|it)(?:\s+(?:one|post|reel))?|\s*(?:呢|這|这|嗰|那)(?:個|个|條|条|篇))?",
    re.IGNORECASE)
_ON_NETWORK = re.compile(r"\s+on\s+(?:instagram|insta|ig)$", re.IGNORECASE)
_REQUEST_OF = re.compile(
    r"(?:the\s+)?(?:follow\s+)?request\s+(?:from|by|of)\s+(?P<who>.+)"
    r"|(?P<owner>.+?)(?:['\u2019]s|嘅)\s*(?:follow(?:er)?\s+)?request", re.IGNORECASE)

#: The word a caller types with the code, so a confirmation names its own verb.
CONFIRM_WORDS: MappingProxyType[WriteCap, str] = MappingProxyType({
    cap: cap.value.removesuffix("_request") for cap in _VERBS
})
_CONFIRM = re.compile(
    r"(?:(?:yes|ok|okay|好|係)\s*[,\uff0c.]?\s*)?(?:please\s+)?(?:confirm|確認|确认)\s+"
    r"(?P<verb>[a-z]+)\s+(?P<code>[A-Z0-9]+)", re.IGNORECASE)


def _bare(text: str, mentions_nora: bool) -> str:
    """The message without one address to Nora and its closing full stop."""
    text = " ".join(text.split())
    # A mention in the text names nobody, so it counts only when the platform says it is hers.
    address = _ADDRESS.match(text)
    if address and (mentions_nora or address["mention"] is None):
        text = text[address.end():]
    return text.rstrip(" .!\u3002\uff01")


def commands(
    text: str, verb: WriteCap, target: ResolvedTarget, *, mentions_nora: bool = False,
) -> bool:
    """Whether the whole message is one direct command of this verb on this exact target."""
    body = _bare(text, mentions_nora)
    ask = _ASK.match(body)
    # A like is easily taken back, so «can you like …» is a request. A follow needs the «please».
    if ask and (ask["please"] or verb in TIER1_CAPS):
        body = body[ask.end():].rstrip(" ?\uff1f")
    else:
        if body.endswith(("?", "\uff1f")):
            return False
        if polite := _POLITE.match(body):
            body = body[polite.end():]
    trimmed = _TAIL.sub("", body).rstrip(" .!\u3002\uff01")
    if trimmed.endswith(("?", "\uff1f")):
        return False
    if verb in TIER1_CAPS and (first := _LINK_FIRST.fullmatch(trimmed)):
        trimmed = f"{first['verb']} {first['link']}"
    command = _VERBS[verb].fullmatch(trimmed)
    if command is None:
        return False
    named = command["object"].strip()
    if verb in TIER1_CAPS:
        code = instagram_post_code(_ITEM_LEAD.sub("", named, count=1))
        return code is not None and target.canonical_target_id == f"post:{code}"
    if verb in (WriteCap.APPROVE_REQUEST, WriteCap.REJECT_REQUEST):
        if request := _REQUEST_OF.fullmatch(named):
            named = request["who"] or request["owner"]
    else:
        named = _ON_NETWORK.sub("", named)
    handle = instagram_handle_in(named)
    if handle is not None:
        return handle == target.handle
    return named.casefold() in target.names


def confirms(text: str, verb: WriteCap, code: str, *, mentions_nora: bool = False) -> bool:
    """Whether the whole message is «confirm <verb> <code>» for this verb and code."""
    said = _CONFIRM.fullmatch(_bare(text, mentions_nora))
    return (
        said is not None
        and said["verb"].casefold() == CONFIRM_WORDS[verb]
        and said["code"].upper() == code
    )


__all__ = ["CONFIRM_WORDS", "commands", "confirms"]

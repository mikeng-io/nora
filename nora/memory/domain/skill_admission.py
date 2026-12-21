"""Pure form, evidence and budget checks for a learned skill, before the independent check."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from nora.domain.learned_skills import TOOL_RE, valid_name
from nora.memory.domain.admission_proposals import Link, RowFacts
from nora.memory.domain.lesson_admission import (
    LessonFormRefusal,
    about_nora,
    is_member_correction,
    lesson_form,
)

SKILL_PART = "skill"
#: The tool a pass loads a skill's body with; a load is how an answer comes to rest on a skill.
SKILLS_TOOL = "skills"
#: The parts learn writes and grading tallies.
LEARNED_PARTS = ("lesson", "skill")
SKILL_WHEN_MAX_CHARS = 240
SKILL_BODY_MAX_CHARS = 4000
_OK_STATUSES = frozenset({"ok", "success"})

SkillFormRefusal = Literal["skill_not_about_nora", "invalid_skill"]
SkillEvidenceRefusal = Literal[
    "not_deed_evidence", "deed_not_achieved", "tool_not_called", "thin_evidence",
    "unbacked_address",
]
SkillInventoryRefusal = Literal[
    "unknown_tool", "shadows_authored_skill", "skill_exists", "cap", "relearn",
]


@dataclass(frozen=True, slots=True)
class SkillContent:
    name: str
    when_to_load: str
    body: str
    tools: tuple[str, ...]

    def checked_text(self) -> str:
        """What the independent check reads: everything the skill would say."""
        head = ("name: " + self.name, "when to load: " + self.when_to_load,
                "tools: " + ", ".join(self.tools))
        return "\n".join((*head, "", self.body))


def stored_skill(name: object, when_to_load: object, body: str, tools: object) -> dict[str, object]:
    """The one shape a skill is stored in; `skill_content` reads it back typed or refuses it."""
    return {"name": name, "when_to_load": when_to_load, "body": body, "tools": tools}


def skill_content(value: object) -> SkillContent | None:
    """The stored or proposed content, or None when any part breaks the skill's form."""
    if not isinstance(value, Mapping) or set(value) != {"name", "when_to_load", "body", "tools"}:
        return None
    name, when, body, tools = (value[key] for key in ("name", "when_to_load", "body", "tools"))
    if not valid_name(name) or not isinstance(when, str) or not isinstance(body, str):
        return None
    if not when.strip() or len(when) > SKILL_WHEN_MAX_CHARS or "\n" in when.strip():
        return None
    if not body.strip() or len(body) > SKILL_BODY_MAX_CHARS:
        return None
    if not isinstance(tools, (list, tuple)) or not tools or any(
        not isinstance(tool, str) or not TOOL_RE.match(tool) for tool in tools
    ) or len(set(tools)) != len(tools):
        return None
    return SkillContent(name, when.strip(), body.strip(), tuple(tools))


@dataclass(frozen=True, slots=True)
class DeedCall:
    """One tool call a deed folds: its tool, whether it succeeded, and what its arguments named."""

    tool: str
    ok: bool
    urls: tuple[str, ...] = ()
    hosts: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class DeedRecord:
    id: str
    pass_id: str
    #: The deed got the result: its pass answered a request and nobody replied to the answer
    #: within a day, or it closed an achieve intention achieved.
    counts: bool
    #: What it got the result for, which two counted deeds may not share: the request item when
    #: it answered one, else the achieved intention.
    request: str | None = None
    #: The member's message that started its pass, which is never also its teaching.
    request_item: str | None = None
    calls: tuple[DeedCall, ...] = ()
    #: The person whose request it answered, when it counts as an answer that stood; admission
    #: counts it only when that person is an active member of the unit.
    requester: str | None = None
    #: The achieve intention it closed achieved, which counts whoever asked.
    achieved_for: str | None = None


@dataclass(frozen=True, slots=True)
class SkillInventory:
    live: tuple[tuple[str, str, tuple[str, ...]], ...] = ()  # (claim id, name, tools)
    retirements: tuple[datetime, ...] = ()  # the operator's, which hold for every skill
    retired_names: tuple[tuple[str, datetime], ...] = ()  # a pass's, which hold for that name


@dataclass(frozen=True, slots=True)
class SkillRules:
    registered_tools: frozenset[str]
    authored_names: frozenset[str]
    min_deeds: int = 3
    cap: int = 8


#: The tools whose successful call went out to an address, and the one argument naming where.
#: Only that argument backs an address in a skill: any other text in the call, or a message she
#: sent or a row she wrote, names an address without reaching it.
DESTINATIONS = {"web_fetch": "url", "web_browse": "start_url"}
FETCH_TOOLS = frozenset(DESTINATIONS)
_DEFAULT_PORTS = {"http": 80, "https": 443}

_URL_CHAR = r"[^\s<>\"'`()\[\]{}|\\^]"
#: A URL, its host a name or a bracketed IPv6 literal.
_URL = re.compile(
    r"https?://(?:\[[^\]\s]*\]?" + _URL_CHAR + "*|" + _URL_CHAR + "+)", re.IGNORECASE,
)
#: A dotted name followed by a path is a host under any top-level label, punycode included.
#: Without one, it is a host only under a country code or a listed generic label, so code names
#: such as `math.sqrt` or `response.status` and file names such as `report.csv` are not hosts.
_GENERIC_TLDS = frozenset({
    "com", "net", "org", "gov", "edu", "mil", "int", "info", "biz", "io", "ai", "app", "dev",
    "co", "me", "tv", "xyz", "site", "online", "tech", "cloud", "news", "page", "link", "top",
    "club", "shop", "store", "blog", "live", "website", "web", "zip", "mov", "tools", "cfd",
    "sbs", "icu", "cyou", "buzz", "lol", "bond", "digital",
})
_HOST = re.compile(
    r"(?<![\w@.-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,63}|xn--[a-z0-9-]+)"
    r"|\d{1,3}(?:\.\d{1,3}){3}|\[[0-9a-f]*:[0-9a-f:.]*\])(?![\w.-]*\w)(/)?",
    re.IGNORECASE,
)
_TRAILING = ".,;:!?'\"*_~>"
#: Where a skill's text splits into words: whitespace, quotes, backticks, brackets and commas.
_WORD_SPLIT = re.compile(r"[\s\"'`(){}<>\[\],]+")
_SENTENCE_END = ".,;:!?)*_"  # and markdown emphasis closing a word
#: The only word with a colon a skill may hold outside a URL: a clock time or a small ratio.
_CLOCK = re.compile(r"\d{1,2}(?::\d{1,2}){1,2}")
#: A bracketed IPv6 literal with a port, which splitting on brackets would break apart.
_IPV6_PORT = re.compile(r"\[[0-9a-f]*:[0-9a-f:.]*\]:", re.IGNORECASE)


def _url(raw: str) -> str | None:
    """`raw` with scheme, host case, default port and one trailing slash normalized, or None."""
    raw = raw.rstrip(_TRAILING)
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").rstrip(".")
    if not host:
        return None
    scheme = parts.scheme.lower()
    port = None if port == _DEFAULT_PORTS.get(scheme) else port
    netloc = (f"[{host}]" if ":" in host else host) + (f":{port}" if port else "")
    path = parts.path[:-1] if parts.path.endswith("/") else parts.path
    query = f"?{parts.query}" if parts.query else ""
    fragment = f"#{parts.fragment}" if parts.fragment else ""
    return f"{scheme}://{netloc}{path}{query}{fragment}"


def addresses(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The outside addresses `text` names: normalized URLs, and bare hosts outside any URL."""
    urls = tuple(dict.fromkeys(u for raw in _URL.findall(text) if (u := _url(raw))))
    rest = _URL.sub(" ", text)
    hosts = tuple(dict.fromkeys(
        m.group(1).lower().rstrip(".").strip("[]") for m in _HOST.finditer(rest)
        if not m.group(2) or m.group(3) or len(m.group(2)) == 2
        or m.group(2).lower() in _GENERIC_TLDS
    ))
    return urls, hosts


def unparsed_address(text: str) -> bool:
    """`text` names a destination in a form other than a URL that parses: another scheme, or a word
    with an `@`, or with a `:` that is not a clock time or ratio. A skill naming one is refused."""
    if any(_url(raw) is None for raw in _URL.findall(text)):
        return True
    rest = _URL.sub(" ", text)
    if _IPV6_PORT.search(rest):
        return True
    for word in _WORD_SPLIT.split(rest):
        word = word.rstrip(_SENTENCE_END)
        if "@" in word or (":" in word and not _CLOCK.fullmatch(word)):
            return True
    return False


def call_addresses(tool: str, arguments: object) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Where a call went: its destination argument, normalized, and that address's host. A tool
    with no destination, or one that does not parse, went nowhere a skill can name."""
    field = DESTINATIONS.get(tool)
    value = arguments.get(field) if field and isinstance(arguments, Mapping) else None
    url = _url(value.strip()) if isinstance(value, str) else None
    return ((url,), (_host(url),)) if url is not None else ((), ())


def is_ok(status: object) -> bool:
    return status in _OK_STATUSES


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").rstrip(".")


def learned_form(
    part: str | None, content: object, evidence: tuple[RowFacts, ...], links: tuple[Link, ...],
    rows: Mapping[str, RowFacts], id_: str,
) -> tuple[SkillFormRefusal | LessonFormRefusal, str] | None:
    """The form a lesson or a learned skill must have before its evidence is read."""
    if part != SKILL_PART:
        return lesson_form(content, evidence, links, rows, id_)
    if not about_nora(links, rows, id_):
        return "skill_not_about_nora", "about"
    if skill_content(content) is None:
        return "invalid_skill", "content"
    return None


def skill_evidence_refusal(
    skill: SkillContent, evidence: Sequence[RowFacts], deeds: Mapping[str, DeedRecord],
    *, min_deeds: int,
) -> tuple[SkillEvidenceRefusal, str, str | None] | None:
    """Every cited deed got the result through the skill's tools; enough of them answer distinct
    requests from distinct passes, or one does and a member taught it afterwards; every outside
    address the skill names was reached by a cited deed's successful call."""
    reached_urls: set[str] = set()
    reached_hosts: set[str] = set()
    passes: set[str] = set()
    requests: set[str] = set()
    for row in evidence:
        if row.table != "graph_deed":
            continue
        record = deeds.get(row.id)
        if record is None or not record.counts or row.state != "live":
            return "deed_not_achieved", "citations", row.id
        ok = [call for call in record.calls if call.ok]
        if set(skill.tools) - {call.tool for call in ok}:
            return "tool_not_called", "citations", row.id
        fetched = [call for call in ok if call.tool in skill.tools and call.tool in FETCH_TOOLS]
        if record.pass_id not in passes and record.request not in requests:
            passes.add(record.pass_id)
            requests.add(record.request or record.id)
        for call in fetched:
            reached_urls.update(call.urls)
            reached_hosts.update(call.hosts)
    asked = {record.request_item for record in deeds.values()}
    latest = max((row.evidence_at for row in evidence if row.table == "graph_deed"
                  and row.evidence_at is not None), default=None)
    taught = False
    for row in evidence:
        if row.table == "graph_deed":
            continue
        if not (is_member_correction(row) and row.id not in asked and latest is not None
                and row.evidence_at is not None and row.evidence_at > latest):
            return "not_deed_evidence", "citations", row.id
        taught = True
    if len(passes) < min_deeds and not (taught and passes):
        return "thin_evidence", "citations", None
    text = "\n".join((skill.when_to_load, skill.body))
    if unparsed_address(text):
        return "unbacked_address", "content", None
    urls, hosts = addresses(text)
    for url in urls:
        if url not in reached_urls:
            return "unbacked_address", "content", None
    for host in hosts:
        if host not in reached_hosts:
            return "unbacked_address", "content", None
    return None


def skill_inventory_refusal(
    skill: SkillContent, inventory: SkillInventory, rules: SkillRules, replacing: str | None,
    newest_evidence: datetime | None,
) -> SkillInventoryRefusal | None:
    if set(skill.tools) - rules.registered_tools:
        return "unknown_tool"
    if skill.name in rules.authored_names:
        return "shadows_authored_skill"
    others = [(name, tools) for id_, name, tools in inventory.live if id_ != replacing]
    if skill.name in (name for name, _ in others):
        return "skill_exists"
    floor = (*inventory.retirements,
             *(at for name, at in inventory.retired_names if name == skill.name))
    if replacing is None and floor and (
        newest_evidence is None or newest_evidence <= max(floor)
    ):
        return "relearn"
    # A skill whose tool is gone lists nowhere, so it holds no slot.
    if sum(set(tools) <= rules.registered_tools for _, tools in others) >= rules.cap:
        return "cap"
    return None

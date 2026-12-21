"""Pure form, evidence and budget checks for a learned skill, before the independent check."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from nora.domain.learned_skills import TOOL_RE, valid_name
from nora.memory.domain.admission_proposals import RowFacts
from nora.memory.domain.lesson_admission import is_member_correction

SKILL_PART = "skill"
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

    def stored(self) -> dict[str, object]:
        return {"name": self.name, "when_to_load": self.when_to_load, "body": self.body,
                "tools": list(self.tools)}

    def checked_text(self) -> str:
        """What the independent check reads: everything the skill would say."""
        head = ("name: " + self.name, "when to load: " + self.when_to_load,
                "tools: " + ", ".join(self.tools))
        return "\n".join((*head, "", self.body))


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
    #: A complete deed whose served achieve intention closed achieved.
    achieved: bool
    calls: tuple[DeedCall, ...] = ()


@dataclass(frozen=True, slots=True)
class SkillInventory:
    live: tuple[tuple[str, str], ...] = ()  # (claim id, skill name)
    retirements: tuple[datetime, ...] = ()


@dataclass(frozen=True, slots=True)
class SkillRules:
    registered_tools: frozenset[str]
    authored_names: frozenset[str]
    min_deeds: int = 3
    cap: int = 8


_URL = re.compile(r"https?://[^\s<>\"'`()\[\]{}|\\^]+", re.IGNORECASE)
_HOST = re.compile(
    r"(?<![\w@.-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}|"
    r"\d{1,3}(?:\.\d{1,3}){3})(?![\w-])",
    re.IGNORECASE,
)
_TRAILING = ".,;:!?'\"*_~>"


def _url(raw: str) -> str | None:
    raw = raw.rstrip(_TRAILING)
    try:
        parts = urlsplit(raw)
    except ValueError:
        return None
    host = (parts.hostname or "").rstrip(".")
    if not host:
        return None
    netloc = host + (f":{parts.port}" if parts.port else "")
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme.lower()}://{netloc}{parts.path}{query}"


def addresses(text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The outside addresses `text` names: normalized URLs, and bare hosts outside any URL."""
    urls = tuple(dict.fromkeys(u for raw in _URL.findall(text) if (u := _url(raw))))
    rest = _URL.sub(" ", text)
    hosts = tuple(dict.fromkeys(m.group(1).lower().rstrip(".") for m in _HOST.finditer(rest)))
    return urls, hosts


def call_addresses(arguments: object) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The addresses a call's arguments named, read from every string in them."""
    found_urls: list[str] = []
    found_hosts: list[str] = []
    for text in _strings(arguments):
        urls, hosts = addresses(text)
        found_urls.extend(urls)
        found_hosts.extend(hosts)
    return tuple(dict.fromkeys(found_urls)), tuple(dict.fromkeys(found_hosts))


def _strings(value: object) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for inner in value.values():
            yield from _strings(inner)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            yield from _strings(inner)


def is_ok(status: object) -> bool:
    return status in _OK_STATUSES


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").rstrip(".")


def _reached(url: str, called: Iterable[str]) -> bool:
    stem = url.rstrip("/")
    return any(
        c == url or c.rstrip("/") == stem or c.startswith((stem + "/", stem + "?", stem + "#"))
        for c in called
    )


def skill_form(content: object, about_nora: bool) -> tuple[SkillFormRefusal, str] | None:
    if not about_nora:
        return "skill_not_about_nora", "about"
    if skill_content(content) is None:
        return "invalid_skill", "content"
    return None


def skill_evidence_refusal(
    skill: SkillContent, evidence: Sequence[RowFacts], deeds: Mapping[str, DeedRecord],
    *, min_deeds: int,
) -> tuple[SkillEvidenceRefusal, str, str | None] | None:
    """Every citation is an achieved deed through the skill's tools or a member's teaching; enough
    distinct passes ground it; every outside address the skill names was reached by a cited
    deed's successful call."""
    cited = [row for row in evidence if row.table == "graph_deed"]
    teaching = {row.id for row in evidence
                if row.table != "graph_deed" and is_member_correction(row)}
    for row in evidence:
        if row.table != "graph_deed" and row.id not in teaching:
            return "not_deed_evidence", "citations", row.id
    reached_urls: list[str] = []
    reached_hosts: set[str] = set()
    passes: set[str] = set()
    for row in cited:
        record = deeds.get(row.id)
        if record is None or not record.achieved or row.state != "live":
            return "deed_not_achieved", "citations", row.id
        ok = [call for call in record.calls if call.ok]
        if set(skill.tools) - {call.tool for call in ok}:
            return "tool_not_called", "citations", row.id
        passes.add(record.pass_id)
        for call in ok:
            reached_urls.extend(call.urls)
            reached_hosts.update(call.hosts)
            reached_hosts.update(_host(url) for url in call.urls)
    if len(passes) < min_deeds and not (teaching and passes):
        return "thin_evidence", "citations", None
    urls, hosts = addresses("\n".join((skill.when_to_load, skill.body)))
    for url in urls:
        if not _reached(url, reached_urls):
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
    others = [name for id_, name in inventory.live if id_ != replacing]
    if skill.name in others:
        return "skill_exists"
    if replacing is None and inventory.retirements and (
        newest_evidence is None or newest_evidence <= max(inventory.retirements)
    ):
        return "relearn"
    if len(others) >= rules.cap:
        return "cap"
    return None

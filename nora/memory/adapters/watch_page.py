"""The closed registry of watch kinds: each kind's reader, cadence and reads per cycle, and the
check admission runs on a reference before a watch may read it."""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType
from typing import Any, Protocol

from nora.agent.egress import scan_identifiers
from nora.domain.ports import SearchProvider
from nora.memory.app.watches import WatchContent, WatchKind, WatchRecord
from nora.memory.domain.admission import WatchCheck, WatchRefusal

#: A page is read at most once every 15 minutes, at most three a cycle.
PAGE_EVERY = timedelta(minutes=15)
PAGE_LIMIT = 3
# ponytail: one social read is one browser session on the host bridge. Two accounts every half
# hour keeps every watched account under the four reads an hour a person asking live would make.
ACCOUNT_EVERY = timedelta(minutes=30)
ACCOUNT_LIMIT = 2


class PageWatch:
    def __init__(self, provider: SearchProvider | None) -> None:
        self._provider = provider

    async def __call__(self, url: str) -> WatchContent:
        if self._provider is None:
            return None
        result = await self._provider.fetch(url=url)
        text = result.get("text")
        return text if result.get("status") == "ok" and isinstance(text, str) else None


class SocialItems(Protocol):
    """The social router's item read: its backend choice, resolution and reach on every call."""

    async def read_items(
        self, *, platform: str, what: str, target: str, limit: int,
    ) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class SocialNetworkWatch:
    """A network whose reader lists an account's posts, and how one listed post becomes a record."""

    what: str
    handle: re.Pattern[str]
    posts: int
    record: Callable[[Mapping[str, Any]], WatchRecord | None]
    #: The social stream records its members' posts on this network, so a member is matched there.
    recorded: bool = False


def _x_post(item: Mapping[str, Any]) -> WatchRecord | None:
    key = item.get("id")
    if not isinstance(key, (str, int)) or isinstance(key, bool) or not str(key):
        return None
    # Counts change on every read and would make each post news again; only what the post is.
    fields: dict[str, str | bool] = {"kind": "post", "has_media": item.get("has_media") is True}
    for name, source in (("author", "author"), ("url", "url"), ("posted_at", "created_at")):
        if isinstance(value := item.get(source), str):
            fields[name] = value
    return WatchRecord(str(key), fields)


SOCIAL_NETWORKS: Mapping[str, SocialNetworkWatch] = MappingProxyType({
    "x": SocialNetworkWatch("posts", re.compile(r"[A-Za-z0-9_]{1,15}"), 10, _x_post),
})


def social_account(
    value: str, networks: Mapping[str, SocialNetworkWatch] = SOCIAL_NETWORKS,
) -> tuple[str, SocialNetworkWatch, str] | None:
    """Parse `network:handle`, or None when no listed network reads it."""
    name, _, handle = value.partition(":")
    network = networks.get(name)
    if network is None or not network.handle.fullmatch(handle) or scan_identifiers(handle):
        return None
    return name, network, handle


class SocialAccountWatch:
    def __init__(
        self, social: SocialItems | None,
        networks: Mapping[str, SocialNetworkWatch] = SOCIAL_NETWORKS,
    ) -> None:
        self._social = social
        self._networks = networks

    async def __call__(self, value: str) -> WatchContent:
        parsed = social_account(value, self._networks)
        if parsed is None or self._social is None:
            return None
        name, network, handle = parsed
        out = await self._social.read_items(
            platform=name, what=network.what, target=handle, limit=network.posts,
        )
        # Only `ok` is a read: `nothing_found` also says no account on file or no such handle,
        # which observe nothing, so it stays unhealthy and the trigger unknown.
        items = out.get("items")
        if out.get("status") != "ok" or not isinstance(items, list):
            return None
        return tuple(
            record for item in items
            if isinstance(item, Mapping) and (record := network.record(item)) is not None
        )


def account_check(
    member: Callable[[str, str], bool],
    networks: Mapping[str, SocialNetworkWatch] = SOCIAL_NETWORKS,
) -> WatchCheck:
    """Refuse an account no listed network reads, or one whose posts the social stream records
    because `member(network, handle)` says an opted-in member holds it."""

    def check(value: str) -> WatchRefusal | None:
        parsed = social_account(value, networks)
        if parsed is None:
            return "unpollable_watch_target"
        name, network, handle = parsed
        return "already_recorded" if network.recorded and member(name, handle) else None

    return check


def watch_kinds(search: SearchProvider | None, social: SocialItems | None) -> dict[str, WatchKind]:
    return {
        "page": WatchKind(PageWatch(search), PAGE_EVERY, PAGE_LIMIT),
        "account": WatchKind(SocialAccountWatch(social), ACCOUNT_EVERY, ACCOUNT_LIMIT),
    }


def watch_checks(member: Callable[[str, str], bool]) -> dict[str, WatchCheck]:
    # A page reference is checked where its entity is admitted: only a URL web_fetch already sent.
    return {"page": lambda _url: None, "account": account_check(member)}

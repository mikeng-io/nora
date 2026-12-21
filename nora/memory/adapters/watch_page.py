"""The closed registry of watch kinds: each kind's reader, cadence and reads per cycle, and the
check admission runs on a reference before a watch may read it."""

from datetime import timedelta

from nora.domain.ports import SearchProvider
from nora.memory.app.watches import WatchContent, WatchKind
from nora.memory.domain.admission import WatchCheck

#: A page is read at most once every 15 minutes, at most three a cycle.
PAGE_EVERY = timedelta(minutes=15)
PAGE_LIMIT = 3


class PageWatch:
    def __init__(self, provider: SearchProvider) -> None:
        self._provider = provider

    async def __call__(self, url: str) -> WatchContent:
        result = await self._provider.fetch(url=url)
        text = result.get("text")
        return text if result.get("status") == "ok" and isinstance(text, str) else None


def watch_kinds(search: SearchProvider) -> dict[str, WatchKind]:
    return {"page": WatchKind(PageWatch(search), PAGE_EVERY, PAGE_LIMIT)}


def watch_checks() -> dict[str, WatchCheck]:
    # A page reference is checked where its entity is admitted: only a URL web_fetch already sent.
    return {"page": lambda _url: None}

"""Reserve an act before invoking it and append its observed outcome."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Generic, Protocol, TypeVar
from uuid import UUID

from nora.domain.documents import is_handle
from nora.domain.instagram_links import is_story_frame_code, link_shape
from nora.memory.domain.acts import Act, ActAuthority, Outcome
from nora.memory.domain.authored_output import authored_text, without_reasoning

T = TypeVar("T")
T_co = TypeVar("T_co", covariant=True)


class ActStore(Protocol):
    async def reserve(self, act: Act) -> bool: ...

    async def latest(self, act: Act) -> Outcome | None: ...

    async def observe(self, act: Act, outcome: Outcome) -> None: ...

    async def by_key(self, executor: str, key: str) -> Act | None: ...

    async def by_destination(self, executor: str, destination: str) -> Act | None: ...

    async def count_since(self, executor: str, occasion: str, since: datetime) -> int: ...

    async def append_pass(
        self, authority: ActAuthority, kind: str, content: list[str] | dict[str, Any] | None,
        *, ordinal: int | None = None, silence_reason: str | None = None,
        recheck_reason: str | None = None,
    ) -> None: ...

    async def settle_pass(self, authority: ActAuthority, lost: int = 0) -> None: ...

    async def read_pass(self, unit: str, pass_id: str) -> dict[str, list[str] | None]: ...


@dataclass(frozen=True, slots=True)
class PassItem:
    id: str
    kind: str
    at: datetime
    who: str
    content: object
    room: str | None = None


@dataclass(frozen=True, slots=True)
class ActInvocation(Generic[T_co]):
    value: T_co
    outcome: Outcome


def _document_reference(value: object) -> dict[str, str | int]:
    """Pass items are searchable. Keep identifiers without duplicating the document."""
    ref: dict[str, str | int] = {}
    if not isinstance(value, dict):
        return ref
    key = value.get("document_id")
    if isinstance(key, str):
        key = key.strip().lower()
        with suppress(ValueError):
            ref["document_id"] = key if is_handle(key) else str(UUID(key))
    for field in ("revision", "base_revision"):
        if type(value.get(field)) is int:
            ref[field] = value[field]
    return ref


def _is_interactive_story(text: str) -> bool:
    with suppress(ValueError):
        payload = json.loads(text)
        return isinstance(payload, dict) and payload.get("source_kind") == "instagram_story"
    return False


def _asks_for_story(name: str, arguments: object) -> bool:
    """The call alone names a story, so a look with no story result is still caught."""
    if not isinstance(arguments, dict):
        return False
    if name == "media_fetch":
        return any(is_story_frame_code(arguments.get(key)) for key in ("code", "url"))
    if arguments.get("what") == "story":
        return True
    links = [arguments.get(key) for key in ("link", "url")]
    # social_fetch opens a link pasted without its scheme, so its shape is read with one.
    return any(
        link_shape(link if "://" in link else f"https://{link.strip()}") == "story"
        for link in links if isinstance(link, str)
    )


class ActEnvelope:
    def __init__(self, store: ActStore) -> None:
        self._store = store

    async def by_key(self, executor: str, key: str) -> Act | None:
        return await self._store.by_key(executor, key)

    async def by_destination(self, executor: str, destination: str) -> Act | None:
        return await self._store.by_destination(executor, destination)

    async def count_since(self, executor: str, occasion: str, since: datetime) -> int:
        """Acts reserved since then, whatever their outcome: the ledger a daily budget reads."""
        return await self._store.count_since(executor, occasion, since)

    async def record_act_outcome(self, act: Act, outcome: Outcome) -> None:
        await self._store.observe(act, outcome)

    async def record_expression(self, authority: ActAuthority, raw: object) -> None:
        content = authored_text(raw)
        if content:
            await self._store.append_pass(authority, "expression", content)

    async def record_tool(
        self, authority: ActAuthority, ordinal: int,
        tool_use: dict[str, Any], status: str, result: object, *, native: bool = False,
    ) -> None:
        """`native`: the tool is Nora's own, so its name may be said in a deed."""
        name = tool_use.get("name", "")
        arguments = tool_use.get("input", {})
        texts = authored_text(without_reasoning(result))
        if name.startswith("document_"):
            arguments = _document_reference(arguments)
            receipts = []
            for text in texts:
                try:
                    ref = _document_reference(json.loads(text))
                except ValueError:
                    continue
                if ref:
                    receipts.append(json.dumps(ref))
        elif name in {"social_fetch", "media_fetch"} and (
            any(_is_interactive_story(text) for text in texts)
            or _asks_for_story(name, arguments)
        ):
            # Live story reads and follow-up frame looks keep only a receipt in the pass,
            # dropping the subject, frame code, question and all story content before indexing.
            # The arguments catch a refused, empty, cancelled or crashed read with no story result.
            arguments = {}
            receipts = [json.dumps({"source_kind": "instagram_story"})]
        else:
            receipts = [self._tool_text(text) for text in texts]
        content = {
            "tool": name,
            "native": native,
            "arguments": without_reasoning(arguments),
            "status": status,
            "result": receipts,
        }
        await self._store.append_pass(
            authority, "tool_call", [json.dumps(content, ensure_ascii=False, default=str)],
            ordinal=ordinal,
        )

    @staticmethod
    def _tool_text(text: str) -> str:
        try:
            value = json.loads(text)
        except ValueError:
            return text
        return json.dumps(without_reasoning(value), ensure_ascii=False)

    async def settle_pass(self, authority: ActAuthority, lost: int = 0) -> None:
        await self._store.settle_pass(authority, lost)

    async def record_failure(self, authority: ActAuthority, reason: str) -> None:
        await self._store.append_pass(authority, "failure", [reason])

    async def record_handoff_note(
        self, authority: ActAuthority, text: str, *, do_not_share: bool = False,
        started_by: str | None = None, ordinal: int = 0,
    ) -> None:
        await self._store.append_pass(authority, "handoff_note", {
            "text": text, "do_not_share": do_not_share, "started_by": started_by,
            "ordinal": ordinal,
        }, ordinal=ordinal)

    async def record_started(self, authority: ActAuthority, graph_id: str | None) -> None:
        await self._store.append_pass(authority, "started", {"by": graph_id})

    async def record_lost_tool(self, authority: ActAuthority, count: int = 1) -> None:
        await self._store.append_pass(authority, "lost_tool", {"count": count})

    async def record_silence(
        self, authority: ActAuthority, *, reason: str | None = None,
        recheck_reason: str | None = None,
    ) -> None:
        await self._store.append_pass(
            authority, "silence", None, silence_reason=reason, recheck_reason=recheck_reason,
        )

    async def read_pass(self, unit: str, pass_id: str) -> dict[str, list[str] | None]:
        return await self._store.read_pass(unit, pass_id)

    async def stream(
        self, act: Act, call: Callable[[], AsyncIterator[T]],
        judge: Callable[[T], Outcome | None], duplicate: T,
    ) -> AsyncIterator[T]:
        if not await self._store.reserve(act):
            yield duplicate
            return
        observed = False
        try:
            async for value in call():
                outcome = judge(value)
                if outcome is not None:
                    await self._store.observe(act, outcome)
                    observed = True
                yield value
        finally:
            if not observed:
                await self._store.observe(act, Outcome("uncertain"))

    async def invoke(
        self, act: Act, call: Callable[[str | None], Awaitable[ActInvocation[T]]],
    ) -> ActInvocation[T] | None:
        if not await self._store.reserve(act):
            return None
        return await self._attempt(act, call)

    async def perform(
        self, act: Act, call: Callable[[], Awaitable[T]], observe: Callable[[T], Outcome],
    ) -> T | None:
        async def invoke_once(_key: str | None) -> ActInvocation[T]:
            result = await call()
            return ActInvocation(result, observe(result))

        invocation = await self.invoke(act, invoke_once)
        return invocation.value if invocation is not None else None

    async def _attempt(
        self, act: Act, call: Callable[[str | None], Awaitable[ActInvocation[T]]],
    ) -> ActInvocation[T]:
        try:
            invocation = await call(act.key)
        except (Exception, asyncio.CancelledError):
            await self._store.observe(act, Outcome("uncertain"))
            raise
        await self._store.observe(act, invocation.outcome)
        return invocation

    async def settle(
        self, act: Act, *,
        read_back: Callable[[str], Awaitable[Outcome]] | None = None,
        replay: Callable[[str | None], Awaitable[ActInvocation[object]]] | None = None,
    ) -> Outcome | None:
        current = await self._store.latest(act)
        if current is None or current.verdict != "uncertain" or act.guarantee == "unknown":
            return current
        if act.guarantee == "read_back" and read_back is not None:
            outcome = await read_back(act.identity.id)
            await self._store.observe(act, outcome)
            return outcome
        if act.guarantee == "idempotent_effect" and replay is not None:
            return (await self._attempt(act, replay)).outcome
        raise ValueError(f"{act.identity.executor} cannot settle under its declared guarantee")

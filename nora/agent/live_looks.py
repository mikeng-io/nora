"""The looks of a live pass: her own tools, called for a speech model that runs no agent loop. Each
goes through the same wrapper, contract check and record as a call in any other pass."""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from nora.agent.catalog.entries import is_own_tool
from nora.agent.pass_tools import _unwrap_tool_status
from nora.memory import begin_pass_tool, record_pass_tool

log = logging.getLogger("nora.agent.live_looks")

LookOutcome = Literal["found", "nothing", "unavailable"]
_NOTHING = frozenset({"nothing_found", "not_found", "no_route"})
_UNMADE = frozenset({"unavailable", "error", "cancelled", "bad_arguments"})

#: The most of one answer: every later turn of the call is charged for it again.
MAX_ANSWER_CHARS = 7000
_CUT = " … [cut here: there is more than a call can hold; ask more narrowly]"


@dataclass(frozen=True, slots=True)
class Look:
    """What became of one look: `said` is what the speech model is given."""

    outcome: LookOutcome
    said: str


def unmade() -> Look:
    """What is said of a look that could not be made; never that there is nothing."""
    return Look("unavailable", json.dumps({
        "status": "unavailable",
        "note": "This could not be looked up now. Say so, and do not guess."}))


class LiveLooks:
    """The tools of one live pass by name, each under its own budget for the whole call."""

    def __init__(
        self, tools: Iterable[Any], budgets: Mapping[str, int], *, seconds: float,
        calls_each: int,
    ) -> None:
        self._tools = {tool.tool_name: tool for tool in tools}
        # A turn's budget is for one question; a call asks many.
        self._budgets = {name: budgets.get(name, 1) * calls_each for name in self._tools}
        self._seconds = seconds
        self._made: Counter[str] = Counter()

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self._tools)

    def declared(self) -> list[dict[str, Any]]:
        """Each tool as a speech model is told of it: name, description and JSON schema."""
        return [{"name": spec["name"], "description": spec["description"],
                 "schema": spec["inputSchema"]["json"]}
                for spec in (self._tools[name].tool_spec for name in sorted(self._tools))]

    async def make(self, call_id: str, name: str, arguments: Mapping[str, Any]) -> Look:
        """Run one look within the wait window. A name that was not offered, a spent budget, a
        fault and a slow answer are all unavailable."""
        tool = self._tools.get(name)
        if tool is None or self._made[name] >= self._budgets[name]:
            log.warning("a look was not made: %s", "not offered" if tool is None else "budget")
            return unmade()
        self._made[name] += 1
        use = {"toolUseId": call_id, "name": name, "input": dict(arguments)}
        begin_pass_tool(use, native=is_own_tool(name))
        status, result = "unavailable", None
        try:
            async with asyncio.timeout(self._seconds):
                result = await _run(tool, use)
            status = _unwrap_tool_status(result, name) or str(result.get("status"))
        except TimeoutError:
            log.warning("a look outlasted the talk: %s", name)
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001 — its message may hold what was asked
            log.error("a look failed: %s (%s)", name, type(exc).__name__)
        finally:
            await _recorded(use, status, result)
        if result is None or status in _UNMADE:
            return unmade() if result is None else Look("unavailable", _text(result))
        return Look("nothing" if status in _NOTHING else "found", _text(result))


async def _run(tool: Any, use: dict[str, Any]) -> dict[str, Any]:
    result: Any = None
    async for event in tool.stream(use, {}):
        result = event
    found = getattr(result, "tool_result", None) or result
    if not isinstance(found, dict) or "content" not in found:
        raise TypeError("a tool ended without a result")
    return found


def _text(result: Mapping[str, Any]) -> str:
    text = "\n".join(part["text"] if "text" in part else json.dumps(part.get("json"), default=str)
                     for part in result.get("content", ()) if "text" in part or "json" in part)
    return text if len(text) <= MAX_ANSWER_CHARS else text[:MAX_ANSWER_CHARS] + _CUT


async def _recorded(use: dict[str, Any], status: str, result: Mapping[str, Any] | None) -> None:
    try:
        await asyncio.shield(record_pass_tool(
            use, status, () if result is None else result.get("content", ())))
    except Exception as exc:  # noqa: BLE001 — counted as lost by the pass; never fatal to the talk
        log.error("a look was not recorded (%s)", type(exc).__name__)

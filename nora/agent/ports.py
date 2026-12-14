"""Keep native specifications framework-free until adaptation so domain callers need no Strands
import."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import wraps
from typing import Any

from strands import tool as _strands_tool

log = logging.getLogger(__name__)

# Keep success, empty results and unavailable reads distinct.
R27_CORE_STATES: frozenset[str] = frozenset({"ok", "nothing_found", "unavailable"})

# Keep refusal separate from unavailability so policy denial cannot look like a failed check.
DECLARED_STATUS_EXTENSIONS: Mapping[str, str] = {
    "refused": "disclosure veto (R-31) — may not say, not couldn't check",
    "ambiguous": "the subject did not resolve to ONE thing because there "
                 "are several candidates and no way to pick one, so nothing "
                 "was looked at — two people answering to a name, or a person "
                 "with several accounts on file. NOT «no entry at all»: that "
                 "sense rode this word on the Instagram rows until "
                 "2026-09-24 and now answers `nothing_found` with a note "
                 "saying no account is on file (docs/design/platform/instagram.md).",
    "not_found": "the thing does not exist (R-27b) — a place a route does not "
                 "serve is not «no such place», so this is not `nothing_found`",
    "not_an_image": "media modality refusal",
    "already_present": "the idempotent write had nothing left to do",
    "no_route": "the routing provider found no way between origin and destination",
    "held_for_review": "the send was complete and something OUTSIDE the turn "
                       "kept it — a review mode, or the room's send cooldown. "
                       "Not `refused` (nothing vetoed it) and not "
                       "`unavailable` (nothing was broken): the difference is "
                       "whether calling again could help, and here it cannot, "
                       "because the hold is not about the text. Added "
                       "2026-09-09 after a live participation turn read a hold "
                       "as a failure and rewrote the same reply four times.",
    "started": "the call launched work that is still running: a background job has "
               "an id and no result yet. Not `ok` (that reads as «done») and not "
               "`unavailable` (it did start). The result arrives later, by message "
               "(docs/design/subagents/README.md §3).",
    "queued": "the call was durably accepted into the scope's FIFO but is "
              "waiting behind the task running now: a `task` id and no result "
              "yet. Not `started` (that work is already running) and not "
              "`unavailable` (nothing failed, and an intent-store failure "
              "answers `unavailable`, never `queued`): the result arrives "
              "later through the delivery path (docs/design/computer/browser.md, the "
              "queue lifecycle).",
    "partial": "a search answered from an index still being rebuilt, or with "
               "sources waiting on its projection queue: what it found is real, "
               "and what it did not find may still exist. Not `nothing_found` "
               "(an unfinished index is never «you never said that») and not "
               "`ok` (docs/design/cognition/graph.md «Retrieval»).",
    "bad_arguments": "the call named an argument the tool does not take; "
                     "nothing ran; calling again with the listed arguments "
                     "will work. Not `unavailable` (R-99, docs/design/"
                     "social-per-network/links.md, "
                     "2026-09-25): `unavailable` means «I could not check» "
                     "and stays true of the whole turn (conduct.md — «what "
                     "you could not check stays unchecked afterwards too»), "
                     "and `ReplyGuard`'s veto text reaches downstream model "
                     "context unfiltered — a "
                     "malformed CALL read as a broken TOOL would fold a "
                     "false «I can't» into her self-knowledge. `refused` is "
                     "also wrong: nothing vetoed disclosure. This one names "
                     "a mistake in the call itself, correctable on the very "
                     "next turn.",
}

# Derive the vocabulary from both sets to prevent drift.
OUTPUT_STATUSES: frozenset[str] = R27_CORE_STATES | frozenset(DECLARED_STATUS_EXTENSIONS)

# Validate required keys against the declared output contract.
OUTPUT_CONTRACTS: Mapping[str, frozenset[str]] = {
    "three_state": frozenset({"status"}),
    "messages": frozenset({"messages"}),
}

# An invalid result must report unavailability so malformed data never reaches the model. `reason`
# stays stable because operators search the log for it.
MALFORMED_RESULT: Mapping[str, str] = {
    "status": "unavailable",
    "reason": "malformed_result",
}


@dataclass(frozen=True)
class ToolSpec:
    """Describe a callable with a default budget of one. Empty schema and description request
    signature and docstring inference. For time_shiftable, None means timeless, False current only
    and True accepts a target time."""

    name: str
    description: str
    schema: dict
    call: Callable[..., Awaitable[Any]]
    budget: int = 1
    terminal: bool = False
    time_shiftable: bool | None = None
    disclose_failure: bool = False
    timeout_seconds: float | None = None
    side_effect_state: str = "none"
    idempotency: str = "non_idempotent"
    retry: str = "never"
    output_contract: str | None = None


def contract_violation(contract: str, result: Any) -> str | None:
    """Return a content-free structural failure reason or None. Shape validation cannot establish
    whether the answer is true."""
    required = OUTPUT_CONTRACTS.get(contract)
    if required is None:
        return "undeclared contract"
    if not isinstance(result, dict):
        return "not an object"
    # A named transcript can fail before any messages are available.
    if contract == "messages" and result.get("status") in ("unavailable", "nothing_found"):
        return None
    if not required <= set(result):
        return "missing required key"
    if "status" in required and (
        not isinstance(result["status"], str)
        or result["status"] not in OUTPUT_STATUSES
    ):
        return "undeclared status"
    return None


def _validated(spec: ToolSpec) -> Callable[..., Awaitable[Any]]:
    """Validate native returns before MCP tools join. Preserve metadata and let errors escape."""
    contract = spec.output_contract
    if contract is None:
        return spec.call
    call = spec.call

    # Strands derives the model-facing schema from the wrapped signature and docstring.
    @wraps(call)
    async def validated(*args: Any, **kwargs: Any) -> Any:
        result = await call(*args, **kwargs)
        violation = contract_violation(contract, result)
        if violation is None:
            return result
        log.error(
            "%s returned a result its %r contract rejects (%s); keys=%s",
            spec.name, contract, violation,
            sorted(result, key=str) if isinstance(result, dict) else type(result).__name__,
        )
        return dict(MALFORMED_RESULT)

    return validated


def adapt(spec: ToolSpec) -> Any:
    """Infer missing metadata from the callable. Wrap explicit input schemas under the SDK's json
    key and validate declared output contracts."""
    # Request injection only for declared tool_context parameters so Strands keeps them out of the
    # model schema.
    wants_context = "tool_context" in inspect.signature(spec.call).parameters
    return _strands_tool(  # type: ignore[call-overload]
        # The SDK accepts a callable with overrides, but its overloads declare only the two separate
        # forms.
        _validated(spec),
        name=spec.name,
        description=spec.description or None,
        inputSchema={"json": spec.schema} if spec.schema else None,
        context=wants_context,
    )

"""`ToolSpec` — the plain, framework-free description of a tool (spec §4.2)."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import wraps
from typing import Any

from strands import tool as _strands_tool

log = logging.getLogger(__name__)

#: R-27's three states — the CORE of the output vocabulary (ADR 0009 §1), valid
#: on every `three_state` result and never interchangeable with each other: a
#: wiring gap is `unavailable` («I couldn't check»), never `nothing_found`
#: («there's nothing»).
R27_CORE_STATES: frozenset[str] = frozenset({"ok", "nothing_found", "unavailable"})

#: The DECLARED EXTENSIONS (ADR 0009 §1). The core is a core, not a ceiling: the live
#: tool surface carries these beside it, each one a distinction the guards and the
#: recall ladder already depend on, and each named here with its meaning so an extension
#: cannot be added silently.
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
                     "and `ReplyGuard`'s veto text reaches the debrief/"
                     "Standing fold unfiltered (`nora.engagement."
                     "debrief_render._block`'s `toolResult` branch) — a "
                     "malformed CALL read as a broken TOOL would fold a "
                     "false «I can't» into her self-knowledge. `refused` is "
                     "also wrong: nothing vetoed disclosure. This one names "
                     "a mistake in the call itself, correctable on the very "
                     "next turn.",
}

#: The whole vocabulary, DERIVED from the two above rather than hand-listed —
#: CLAUDE.md's label rule, the same shape `SIDE_EFFECT_STATES` takes in
#: `nora.agent.tools`. This is the single source: the validator reads it, the
#: structural test reads it, and nothing restates it.
OUTPUT_STATUSES: frozenset[str] = R27_CORE_STATES | frozenset(DECLARED_STATUS_EXTENSIONS)

#: contract name -> the keys a result declaring it MUST carry. `three_state` is the
#: DEFAULT for a tool whose result carries the status axis.
OUTPUT_CONTRACTS: Mapping[str, frozenset[str]] = {
    "three_state": frozenset({"status"}),
    "messages": frozenset({"messages"}),
}

#: What the model sees instead of a result that fails its contract (ADR 0008 §3,
#: ADR 0009 §3). Fail-closed and honest: an `unavailable` says «I couldn't
#: check», which is true of a tool whose answer we could not read. `reason` is
#: stable and greppable on purpose — it is the string an operator searches the
#: log for.
MALFORMED_RESULT: Mapping[str, str] = {
    "status": "unavailable",
    "reason": "malformed_result",
}


@dataclass(frozen=True)
class ToolSpec:
    """A model-callable tool, described independently of any agent framework."""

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
    """`None` when `result` satisfies `contract`; else a short, CONTENT-FREE reason."""
    required = OUTPUT_CONTRACTS.get(contract)
    if required is None:
        return "undeclared contract"
    if not isinstance(result, dict):
        return "not an object"
    if not required <= set(result):
        return "missing required key"
    if "status" in required and (
        not isinstance(result["status"], str)
        or result["status"] not in OUTPUT_STATUSES
    ):
        return "undeclared status"
    return None


def _validated(spec: ToolSpec) -> Callable[..., Awaitable[Any]]:
    """`spec.call`, with its RETURNED VALUE checked against its declared contract."""
    contract = spec.output_contract
    if contract is None:
        return spec.call
    call = spec.call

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
    """Convert a `ToolSpec` into the Strands tool object `Agent(tools=...)` wants."""
    # A tool that must act on its OWN agent — `load_tools`, which registers
    # shelf tools on the running agent's registry — declares a `tool_context`
    # parameter, and Strands injects the context there (and leaves it out of
    # the model-facing schema) only when told to. Read off the signature
    # rather than declared on `ToolSpec` because the parameter IS the
    # declaration: a closure without it could not use the context anyway.
    wants_context = "tool_context" in inspect.signature(spec.call).parameters
    return _strands_tool(  # type: ignore[call-overload]
        # Strands' own stubs only declare `tool(func)` and `tool(**kwargs) ->
        # decorator` as overloads; calling it with BOTH a positional func and
        # keyword overrides is valid at runtime (`strands.tools.decorator.tool`
        # branches on `func is None`, not on whether kwargs were also given —
        # see its source) but matches neither declared overload.
        _validated(spec),
        name=spec.name,
        description=spec.description or None,
        inputSchema={"json": spec.schema} if spec.schema else None,
        context=wants_context,
    )
# Retained citation: R-27
# Retained citation: ADR 0009
# Retained citation: R-27
# Retained citation: R-31
# Retained citation: 2026-09-24
# Retained citation: 2026-09-09
# Retained citation: R-99
# Retained citation: 2026-09-25
# Retained citation: ADR 0009
# Retained citation: ADR 0008
# Retained citation: ADR 0009
# Retained citation: DEC-10
# Retained citation: R-7
# Retained citation: DEC-4
# Retained citation: DEC-4
# Retained citation: DEC-32
# Retained citation: DEC-21

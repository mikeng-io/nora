"""Pool clients per endpoint but isolate model state so relaxing one tag cannot alter another's
first call. Accept scalars from composition to keep configuration outside this layer."""

from __future__ import annotations

import asyncio
import functools
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from strands import Agent, ModelRetryStrategy
from strands.agent.conversation_manager import (
    NullConversationManager,
    SlidingWindowConversationManager,
)
from strands.hooks import HookCallback, HookProvider
from strands.models import Model
from strands.models.openai import OpenAIModel
from strands.tools.executors import ConcurrentToolExecutor
from strands.tools.executors._executor import ToolExecutor
from strands.types.exceptions import MaxTokensReachedException

from nora.domain.connections import OutsideKey

from ..domain.errors import PartialReplyError
from ..skills.catalogue import SkillCatalogue
from . import no_model
from .bedrock import BedrockConnection
from .bedrock_models import ADDRESS_SCHEME
from .guards import ReplyGuard, ToolCallLog
from .reasoning_carry import ReasoningCarryingOpenAIModel
from .replay_capture import hooks as replay_hooks
from .skill_tool import build_skills_tool
from .span_parity import SpanParityHooks
from .tool_choice import FIRST_CALL

log = logging.getLogger("nora.factory")

#: What a model is built on: a chat-completions client, or one AWS Region's Bedrock client.
ModelConnection = AsyncOpenAI | BedrockConnection

# Keep the default exactly "nora" because saved Langfuse views filter on the span name.
DEFAULT_AGENT_NAME = "nora"

# The second agent's span name (`create_dream_agent`). Separate from the value
# above on purpose: the Dreamer runs with nobody waiting on it, and sharing her
# span name would make every saved Langfuse view a mixture of the two.
DEFAULT_DREAM_AGENT_NAME = "dreamer"

# The fraction of one invocation's wall clock that may be spent sleeping between
# retries. The rest covers the model calls themselves, of which there may be
# `max_attempts`: a quarter leaves three quarters for up to four attempts.
RETRY_BACKOFF_FRACTION = 0.25


def provider_http_client(*, session_header: str = "") -> DefaultAsyncHttpxClient | None:
    """Build a transport on the SDK default client when a provider requires a per-request
    opaque session header."""
    if not session_header:
        return None

    async def _stamp(request: httpx.Request) -> None:
        if session_header not in request.headers:
            request.headers[session_header] = f"ses_{uuid.uuid4().hex}"

    return DefaultAsyncHttpxClient(event_hooks={"request": [_stamp]})


def create_client(
    *, base_url: str, api_key: OutsideKey, http_client: DefaultAsyncHttpxClient | None = None,
    default_headers: Mapping[str, str] | None = None,
) -> AsyncOpenAI:
    """Allow transports to add headers the SDK omits. Reserve eval budget before each request so
    refusal prevents dispatch, then reconcile actual usage."""
    if not api_key:
        raise RuntimeError("api_key is empty — refusing to start")
    headers = dict(default_headers) if default_headers else None
    client = AsyncOpenAI(
        api_key=api_key, base_url=base_url, http_client=http_client, default_headers=headers,
    )
    from nora.agent.run_budget_transport import gate_client
    return gate_client(client)


def connect(
    *, address: str, api_key: OutsideKey, timeout_seconds: float,
    headers: Mapping[str, str] | None = None, session_header: str = "",
) -> ModelConnection:
    """The client for one configured address (`ProviderConfig.address`)."""
    if address == no_model.ADDRESS:
        return no_model.no_model_client()
    region = address.removeprefix(ADDRESS_SCHEME)
    if region != address:
        return BedrockConnection(region=region, timeout_seconds=timeout_seconds)
    http_client = provider_http_client(session_header=session_header)
    extra: dict[str, Any] = {"http_client": http_client} if http_client is not None else {}
    return create_client(
        base_url=address, api_key=api_key,
        default_headers=headers,
        **extra,
    )


def create_model_provider(
    *, model: str, max_tokens: int, temperature: float, client: AsyncOpenAI,
    reasoning_effort: str = "none", tool_choice: str = FIRST_CALL,
) -> OpenAIModel:
    """Require a tool on the first call: delivery is a tool, and the configured model answers in
    plain text under `auto`. Relax the choice after speaking so the loop can finish; the Dreamer,
    with no terminal verb, passes `auto`."""
    return ReasoningCarryingOpenAIModel(
        model_id=model,
        client=client,
        params={
            "max_tokens": max_tokens,
            # Leave top_p to the provider. Setting 1.0 does nothing and lower values arbitrarily
            # truncate the distribution.
            "temperature": temperature,
            "tool_choice": tool_choice,
            "reasoning_effort": reasoning_effort,
        },
    )


@dataclass(frozen=True)
class ModelSpec:
    """Keep resolved scalar settings across turns and construct fresh models for mutable tool
    choice."""

    model: str
    max_tokens: int
    temperature: float
    reasoning_effort: str = "none"
    # Dreamer has no terminal verb, so forcing tools would prevent completion.
    tool_choice: str = FIRST_CALL


class ModelSource:
    """Share the client's connection pool while isolating each tag's model state."""

    def __init__(self, *, client: ModelConnection, spec: ModelSpec) -> None:
        self._client = client
        self._spec = spec
        if isinstance(client, BedrockConnection):
            self.create()  # refuses a model or setting its guarantees do not hold on

    def create(self) -> Model:
        if isinstance(self._client, BedrockConnection):
            return self._client.model(model_id=self._spec.model, params={
                "max_tokens": self._spec.max_tokens, "temperature": self._spec.temperature,
                "tool_choice": self._spec.tool_choice,
                "reasoning_effort": self._spec.reasoning_effort,
            })
        return create_model_provider(
            model=self._spec.model, max_tokens=self._spec.max_tokens,
            temperature=self._spec.temperature, client=self._client,
            reasoning_effort=self._spec.reasoning_effort,
            tool_choice=self._spec.tool_choice,
        )

    @property
    def model_id(self) -> str:
        return self._spec.model


def build_limits(*, output_tokens: int, turns: int, total_tokens: int) -> dict:
    """Apply all three limits across the loop. Output tokens accumulate over calls."""
    return {
        "turns": turns,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
    }


@dataclass(frozen=True)
class RetryPolicy:
    """Share scalar settings only because retry strategies keep mutable invocation state."""

    max_attempts: int
    initial_delay: int
    max_delay: int

    @property
    def total_backoff_seconds(self) -> int:
        """Bound total sleep using the SDK's capped exponential delays before the last attempt."""
        return sum(
            min(self.initial_delay * 2**attempt, self.max_delay)
            for attempt in range(max(0, self.max_attempts - 1))
        )


def build_retry_policy(
    *, timeout_seconds: float, initial_delay: int = 1,
    backoff_fraction: float = RETRY_BACKOFF_FRACTION,
) -> RetryPolicy:
    """Fit backoff inside the invocation deadline because SDK defaults can outlast the entire
    turn."""
    # A zero or negative base would never grow `spent` and the loop below would
    # not terminate; one second is the smallest delay that is still a delay.
    initial_delay = max(1, initial_delay)
    budget = timeout_seconds * backoff_fraction
    max_attempts, spent = 1, 0.0
    while spent + initial_delay * 2 ** (max_attempts - 1) <= budget:
        spent += initial_delay * 2 ** (max_attempts - 1)
        max_attempts += 1
    return RetryPolicy(
        max_attempts=max_attempts,
        initial_delay=initial_delay,
        # Nothing may sleep longer than the whole backoff budget, whatever the
        # doubling would otherwise produce.
        max_delay=max(initial_delay, int(budget)),
    )


#: How many model-controlled tool calls may run at once across EVERY agent in the process. A
#: parallel batch is not limited by Strands, and each turn, dream and sub-agent loop used to hold
#: its own unbounded batch; overlapping turns multiplied that.
TOOL_CONCURRENCY = 8

#: Slots background work (the Dreamer, the sub-agent worker) may never take. A user-facing turn
#: finds one free even while eight long-running background tools run; without the reserve they
#: could hold every slot and the turn's tool would wait out its timeout.
INTERACTIVE_RESERVE = 2


class ToolSlots:
    """Reserve interactive capacity by limiting background calls to limit minus reserve. Share only
    within one event loop because semaphores bind on first wait."""

    def __init__(self, limit: int, *, reserve: int = 0) -> None:
        if limit < 1:
            raise ValueError("a tool executor needs at least one slot")
        if not 0 <= reserve < limit:
            raise ValueError("background work must leave at least one slot for interactive turns")
        self.limit = limit
        self._total = asyncio.Semaphore(limit)
        self._background = asyncio.Semaphore(limit - reserve)
        self.in_flight = 0
        self.waiting = 0
        self.peak = 0

    async def acquire(self, *, background: bool) -> None:
        self.waiting += 1
        try:
            if background:
                await self._background.acquire()
                try:
                    await self._total.acquire()
                except BaseException:
                    self._background.release()
                    raise
            else:
                await self._total.acquire()
        finally:
            self.waiting -= 1
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)

    def release(self, *, background: bool) -> None:
        self.in_flight -= 1
        self._total.release()
        if background:
            self._background.release()


class BoundedToolExecutor(ConcurrentToolExecutor):
    """Release slots even on cancellation. Strands collects by task to preserve model order. Tools
    own timeouts and must never await an agent sharing this executor because each could hold the
    other's slot."""

    def __init__(self, slots: ToolSlots, *, background: bool = False) -> None:
        super().__init__()
        self.slots = slots
        self.background = background

    @property
    def in_flight(self) -> int:
        return self.slots.in_flight

    @property
    def waiting(self) -> int:
        return self.slots.waiting

    @property
    def peak(self) -> int:
        return self.slots.peak

    async def _task(self, agent: Any, tool_use: Any, *args: Any, **kwargs: Any) -> None:
        await self.slots.acquire(background=self.background)
        try:
            await super()._task(agent, tool_use, *args, **kwargs)
        finally:
            self.slots.release(background=self.background)


@functools.cache
def shared_tool_slots() -> ToolSlots:
    """The process's tool slots, built on first use: one object, so every executor draws on one
    limit. `functools.cache` makes it the same object for every caller."""
    return ToolSlots(TOOL_CONCURRENCY, reserve=INTERACTIVE_RESERVE)


@functools.cache
def shared_tool_executor() -> BoundedToolExecutor:
    """The interactive executor, the tag loop's default: it may take any slot."""
    return BoundedToolExecutor(shared_tool_slots())


@functools.cache
def shared_background_executor() -> BoundedToolExecutor:
    """The background executor, the Dreamer's and the sub-agent's default: the same slots, but
    at most `TOOL_CONCURRENCY - INTERACTIVE_RESERVE` of them at once."""
    return BoundedToolExecutor(shared_tool_slots(), background=True)


def _executor_or_shared(tool_executor: ToolExecutor | None) -> ToolExecutor:
    """The executor a caller passed, else the process-wide interactive one."""
    return tool_executor if tool_executor is not None else shared_tool_executor()


def _background_executor_or_shared(tool_executor: ToolExecutor | None) -> ToolExecutor:
    """The executor a caller passed, else the process-wide background one."""
    return tool_executor if tool_executor is not None else shared_background_executor()


def _with_skills(
    system_prompt: str, tools: list, skills: SkillCatalogue | None,
) -> tuple[str, list]:
    """Append the catalogue to the prompt and its `skills` tool; an empty one adds neither."""
    if not skills:
        return system_prompt, tools
    block = skills.render()
    prompt = f"{system_prompt}\n\n{block}" if system_prompt else block
    return prompt, [*tools, build_skills_tool(skills)]


def create_agent(
    *, model: Model, system_prompt: str, tools: list, pre_fill: list[dict],
    guard: ReplyGuard, tool_call_log: ToolCallLog | None = None,
    reasoning_watch: HookProvider | None = None, tool_hooks: Sequence[HookProvider] = (),
    trace_attributes: dict, retry: RetryPolicy,
    skills: SkillCatalogue | None = None,
    agent_name: str = DEFAULT_AGENT_NAME, tool_executor: ToolExecutor | None = None,
) -> Agent:
    """Build a fresh agent per turn so no state crosses tags. `skills` is this pass's catalogue;
    None or empty leaves the on-demand skill layer out."""
    system_prompt, tools = _with_skills(system_prompt, tools, skills)
    # Annotated explicitly: `[guard] + ([tool_call_log] if ... else [])` infers
    # `list[ToolCallLog | ReplyGuard]`, which mypy's invariant-list check refuses
    # to hand to `Agent(hooks=...)` even though both are `HookProvider`s.
    hooks: list[HookProvider | HookCallback[Any]] = [guard]
    if tool_call_log is not None:
        hooks.append(tool_call_log)
    # Register after the guard so the loader sees vetoes and cannot load cancelled tools. Keep
    # reasoning_watch last.
    hooks.extend(tool_hooks)
    # Register last so the watch sees cancellation and never counts reasoning on a request that will
    # never be formatted.
    if reasoning_watch is not None:
        hooks.append(reasoning_watch)
    return Agent(
        model=model,
        # Keep agent identity stable across traces because the tag is already a separate attribute.
        name=agent_name,
        agent_id=agent_name,
        # Fresh per agent; see RetryPolicy's docstring.
        retry_strategy=ModelRetryStrategy(
            max_attempts=retry.max_attempts,
            initial_delay=retry.initial_delay,
            max_delay=retry.max_delay,
        ),
        system_prompt=system_prompt,
        tools=tools,
        # Keep prefill as plain dictionaries until this boundary to avoid SDK imports upstream.
        messages=list(pre_fill),  # type: ignore[arg-type]
        hooks=[*hooks, *replay_hooks(), SpanParityHooks()],
        tool_executor=_executor_or_shared(tool_executor),
        conversation_manager=NullConversationManager(),
        session_manager=None,
        callback_handler=None,
        load_tools_from_directory=False,
        trace_attributes=trace_attributes,
    )


def create_dream_agent(
    *,
    model: Model,
    system_prompt: str,
    tools: list,
    guard: HookProvider,
    reasoning_watch: HookProvider | None = None,
    trace_attributes: dict,
    retry: RetryPolicy,
    agent_name: str = DEFAULT_DREAM_AGENT_NAME,
    tool_executor: ToolExecutor | None = None,
    tool_hooks: tuple[HookProvider, ...] = (),
) -> Agent:
    """Build a background research agent with read-only tools and no mandatory send."""
    hooks: list[HookProvider | HookCallback] = [guard]
    if reasoning_watch is not None:
        hooks.extend((reasoning_watch,))
    hooks.extend(tool_hooks)
    return Agent(
        model=model,
        # Identity, so a background run is findable in Langfuse apart from her
        # turns.
        name=agent_name,
        agent_id=agent_name,
        retry_strategy=ModelRetryStrategy(
            max_attempts=retry.max_attempts,
            initial_delay=retry.initial_delay,
            max_delay=retry.max_delay,
        ),
        system_prompt=system_prompt,
        tools=tools,
        # After the guard, for `create_agent`'s reason (see the comment on its
        # `hooks` list). `None` is the inert default.
        hooks=[*hooks, *replay_hooks(), SpanParityHooks()],
        tool_executor=_background_executor_or_shared(tool_executor),
        conversation_manager=NullConversationManager(),
        session_manager=None,
        callback_handler=None,
        load_tools_from_directory=False,
        trace_attributes=trace_attributes,
    )


#: The sub-agent worker's history window, in messages. The oldest steps scroll
#: away so a long job's history stays bounded, and the checkpoint, re-anchored
#: into the pinned brief (`SubagentProgress`), carries the place.
SUBAGENT_WINDOW_MESSAGES = 40


def create_subagent(
    *, model: Model, system_prompt: str, tools: list,
    guard: HookProvider, progress: HookProvider,
    reasoning_watch: HookProvider | None = None, skills: SkillCatalogue | None,
    trace_attributes: dict,
    retry: RetryPolicy, agent_name: str = "subagent", tool_executor: ToolExecutor | None = None,
) -> Agent:
    """Build a worker with one objective. Register progress after the guard and restore the
    checkpoint after each window trim. Let the model stop without a tool call."""
    system_prompt, tools = _with_skills(system_prompt, tools, skills)
    return Agent(
        model=model,
        name=agent_name,
        agent_id=agent_name,
        retry_strategy=ModelRetryStrategy(
            max_attempts=retry.max_attempts,
            initial_delay=retry.initial_delay,
            max_delay=retry.max_delay,
        ),
        system_prompt=system_prompt,
        tools=tools,
        # `reasoning_watch` last, for `create_agent`'s reason: it must read the
        # guard's verdicts.
        hooks=([guard, progress, *replay_hooks(), SpanParityHooks()] if reasoning_watch is None
               else [guard, progress, reasoning_watch, *replay_hooks(), SpanParityHooks()]),
        tool_executor=_background_executor_or_shared(tool_executor),
        # Trim before each model call because one invocation can contain hundreds of rounds.
        conversation_manager=SlidingWindowConversationManager(
            window_size=SUBAGENT_WINDOW_MESSAGES, per_turn=True, pin_first=1,
        ),
        session_manager=None,
        callback_handler=None,
        load_tools_from_directory=False,
        trace_attributes=trace_attributes,
    )


# Match both SDK recovery fragments to exclude synthetic prose from partial answers.
MAX_TOKENS_NOTICE_PREFIX = "The selected tool "
MAX_TOKENS_NOTICE_INFIX = "tool use was incomplete due to maximum token limits being reached"


async def invoke(agent: Agent, tag_message: str, *, invocation_state: dict, limits: dict) -> Any:
    """Return the full result including stop_reason so callers can distinguish exhausted limits from
    normal completion. Typed `Any` because `nora.app` may not import strands."""
    try:
        return await agent.invoke_async(
            tag_message,
            invocation_state=invocation_state,
            # Keep limits as plain dictionaries outside this SDK boundary.
            limits=limits,  # type: ignore[arg-type]
        )
    except MaxTokensReachedException:
        # Strands appends partial output before raising. Exclude its recovery notice so a notice
        # alone leaves empty text and a silent turn.
        partial = ""
        if agent.messages:
            last = agent.messages[-1]
            content = last.get("content") if isinstance(last, dict) else None
            if isinstance(content, list):
                parts = [
                    block["text"] for block in content
                    if isinstance(block, dict) and isinstance(block.get("text"), str)
                    and not block["text"].startswith(MAX_TOKENS_NOTICE_PREFIX)
                    and MAX_TOKENS_NOTICE_INFIX not in block["text"]
                ]
                partial = "\n".join(p for p in parts if p.strip()).strip()
        raise PartialReplyError(partial) from None


# Not "summarise": she answers the asker in her own voice. It never mentions budgets or limits,
# because the answer is delivered and telling the model it ran out makes it say so.
_DRAFT_INSTRUCTION = (
    "Answer now, from what you already have in this conversation. Do not call "
    "any tool and do not look anything else up — everything you are going to "
    "get, you already have. Say what you found, in your own voice, to the "
    "person who asked. If what you have is partial, say what you know and what "
    "you could not pin down; do not apologise for the process and do not "
    "mention searching, fetching, tools, or how much you read."
)


async def draft_from_exhausted_loop(
    agent: Agent, *, timeout_seconds: float, limits: dict,
) -> str:
    """Use the agent because the trace truncates context. Restore tool choice in finally because the
    agent is borrowed. Bound this tool-free call separately so failure can fall back to the canned
    reply without hanging."""
    model = getattr(agent, "model", None)
    previous: object = None
    restore = False
    if model is not None and hasattr(model, "get_config") and hasattr(model, "update_config"):
        try:
            previous = dict(model.get_config().get("params") or {})
            model.update_config(params={**previous, "tool_choice": "none"})
            restore = True
        except Exception:  # noqa: BLE001 — a config knob is not worth losing the draft over
            # A model that will not take the flip still gets the call: it may
            # answer in prose anyway, and refusing to draft is worse than
            # drafting with tools on.
            log.warning("draft: could not disable tool_choice; drafting anyway")
    try:
        result = await asyncio.wait_for(
            agent.invoke_async(
                _DRAFT_INSTRUCTION, invocation_state={},
                limits=limits,  # type: ignore[arg-type]
            ),
            timeout=timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001 — incl. TimeoutError; fail-closed, see docstring
        # Never re-raise into a turn that has already failed once; the caller
        # falls back to the canned line.
        log.warning("draft: exhausted-loop draft failed (%s)", type(exc).__name__)
        return ""
    finally:
        if restore and model is not None:
            try:
                model.update_config(params=previous)
            except Exception:  # noqa: BLE001 — the agent is discarded next line anyway
                log.warning("draft: could not restore tool_choice")
    return final_text(result)


def remaining_limits(agent: Agent, limits: dict) -> dict | None:
    """Subtract the latest spend because Strands resets limits per invocation. Missing metrics or an
    exhausted cap return None so callers cannot grant another full budget."""
    invocation = getattr(
        getattr(agent, "event_loop_metrics", None), "latest_agent_invocation", None,
    )
    if invocation is None:
        return None
    usage = getattr(invocation, "usage", None)
    cycles = getattr(invocation, "cycles", None)
    if not isinstance(usage, Mapping) or not isinstance(cycles, list):
        return None
    spent: dict[str, Any] = {
        "turns": len(cycles),
        "output_tokens": usage.get("outputTokens"),
        "total_tokens": usage.get("totalTokens"),
    }
    left: dict[str, int] = {}
    for key, cap in limits.items():
        if cap is None:
            continue
        used = spent.get(key)
        # A cap nothing measures, or a count that is not a number, is not a cap
        # with room left: no continuation.
        if not isinstance(used, int) or isinstance(used, bool):
            return None
        left[key] = cap - used
    if any(value <= 0 for value in left.values()):
        return None
    return left


def final_text(result: Any) -> str:
    """Extract final prose for recovery. Return empty text for tool delivery or unreadable SDK
    fields so recovery cannot abort the turn."""
    message = getattr(result, "message", None)
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if not isinstance(content, list):
        return ""
    parts = [
        block["text"] for block in content
        if isinstance(block, dict) and isinstance(block.get("text"), str)
    ]
    return "\n".join(p for p in parts if p.strip()).strip()

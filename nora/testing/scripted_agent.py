"""Share scripted turns against production tools and guards. Match AgentRunner structurally because
engagement sits above testing. This stage protocol falls outside the domain port contract rule."""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json
from collections.abc import Callable
from typing import Any

from nora.domain.tag_trace import TOOL_DELIVERY_OUTCOME, TagTrace


def group_event(*, body: str, sender: str = "+852111", conv: str = "g1",
                 name: str = "Miles", ts: int = 1,
                 mentions: list[dict] | None = None) -> dict:
    """Build Signal events with optional parallel mentions. Each requires its own metadata and a
    U+FFFC placeholder at the stated body offset."""
    data: dict = {"message": body, "groupInfo": {"groupId": conv}, "timestamp": ts}
    if mentions:
        data["mentions"] = mentions
    return {"method": "receive", "params": {"envelope": {
        "source": sender, "sourceName": name, "timestamp": ts, "dataMessage": data}}}


@dataclasses.dataclass
class ScriptedTurn:
    """Bypass guards only to isolate lower-layer defenses. Token costs default to zero. Declare
    actual spend to exercise configured caps so raising a limit changes the result."""
    tool_calls: list[tuple[str, dict]] = dataclasses.field(default_factory=list)
    final_text: str = ""
    bypass_guard: bool = False
    total_tokens: int = 0
    output_tokens: int = 0


def limit_stop_reason(
    *, cycles: int, total_tokens: int, output_tokens: int, limits: dict | None,
) -> str | None:
    """Mirror Strands 1.64.0 after tool cycles only because limits run at the next cycle's start.
    Compare with >= in turns, total tokens, output tokens order to resolve ties. Missing caps are
    unbounded."""
    # Testing cannot import Strands and its limit helper requires live Agent metrics, so mirror the
    # scalar checks here.
    if not limits:
        return None
    turns_cap = limits.get("turns")
    if turns_cap is not None and cycles >= turns_cap:
        return "limit_turns"
    total_cap = limits.get("total_tokens")
    if total_cap is not None and total_tokens >= total_cap:
        return "limit_total_tokens"
    output_cap = limits.get("output_tokens")
    if output_cap is not None and output_tokens >= output_cap:
        return "limit_output_tokens"
    return None


def _accepted_arguments(tool, kwargs: dict) -> dict:
    """Drop undeclared arguments as Strands and Pydantic do after guard accounting."""
    # A raw call would raise TypeError on unexpected conversation fields that production counts then
    # ignores.
    schema = (tool.tool_spec.get("inputSchema") or {}).get("json") or {}
    if "properties" not in schema:
        return kwargs
    declared = set(schema["properties"])
    return {k: v for k, v in kwargs.items() if k in declared}


async def _invoke_tool(tool, **kwargs):
    """Call a Strands @tool-decorated function the way a scripted turn exercises it."""
    result = tool(**_accepted_arguments(tool, kwargs))
    if asyncio.iscoroutine(result):
        result = await result
    return result


# Dispatch all three Strands hooks so even vetoed calls consume the same budget. Key callbacks by
# class name because testing cannot import Strands.
class _HookRegistry:
    """The `strands.hooks.HookRegistry` surface a `HookProvider` actually uses."""

    def __init__(self) -> None:
        self.callbacks: dict[str, list] = {}

    def add_callback(self, event_type, callback) -> None:
        self.callbacks.setdefault(event_type.__name__, []).append(callback)

    async def dispatch(self, event):
        for callback in self.callbacks.get(event.sdk_event, ()):
            if inspect.iscoroutinefunction(callback):
                await callback(event)
            else:
                callback(event)
        return event


class _BeforeToolCall:
    """`cancel_tool` starts False and is a `bool | str`, exactly as the SDK declares."""

    sdk_event = "BeforeToolCallEvent"

    def __init__(self, name: str, tool_input: dict) -> None:
        self.tool_use = {"name": name, "input": tool_input, "toolUseId": "t1"}
        self.cancel_tool: bool | str = False


class _AfterToolCall:
    """Strands 1.50.2 emits after-tool events even on cancellation. Both cases have no exception
    because cancellation returns an error result. Only cancel_message distinguishes them."""

    sdk_event = "AfterToolCallEvent"

    def __init__(self, name: str, tool_input: dict, *,
                 cancel_message: str | None = None, result: Any = None) -> None:
        self.tool_use = {"name": name, "input": tool_input, "toolUseId": "t1"}
        self.exception = None
        self.cancel_message = cancel_message
        if cancel_message is not None:
            self.result = {
                "toolUseId": "t1", "status": "error", "content": [{"text": cancel_message}],
            }
        elif result is not None:
            self.result = {
                "toolUseId": "t1", "status": "success",
                "content": [{"text": json.dumps(result)}],
            }
        else:
            self.result = {"toolUseId": "t1", "status": "success", "content": [{"text": "True"}]}


# Keep FIRST_CALL aligned with agent.tool_choice because testing sits below agent and cannot import
# it.
TOOL_CHOICE_FIRST_CALL = "required"


class ScriptedModel:
    """Match Strands 1.50.2 shallow updates. Replacing all params exposes a guard relaxation that
    drops token, temperature or reasoning settings. Deep merging would hide it."""

    def __init__(self, params: dict | None = None) -> None:
        self.config: dict = {
            "model_id": "scripted",
            "params": dict(params or {"tool_choice": TOOL_CHOICE_FIRST_CALL}),
        }

    def update_config(self, **model_config) -> None:
        self.config.update(model_config)

    def get_config(self) -> dict:
        return self.config

    @property
    def tool_choice(self):
        return self.config["params"].get("tool_choice")


class _Agent:
    """The event permits writes only to cancel. Hooks need the required agent field to reach the
    model and relax tool choice."""

    def __init__(self, model: ScriptedModel) -> None:
        self.model = model


class _BeforeModelCall:
    """`cancel` starts False and is a `bool | str`, exactly as the SDK declares."""

    sdk_event = "BeforeModelCallEvent"

    def __init__(self, agent: _Agent) -> None:
        self.agent = agent
        self.cancel: bool | str = False


class FakeAgentRunner:
    """Drive guards through hooks on a fresh model per invocation so relaxation cannot carry across
    tags. Record each tool choice in order. Invoke on_call first so logs span runner swaps. This
    double exercises orchestration, leaving SDK behavior to separate checks."""

    def __init__(self, turns: list[ScriptedTurn] | None = None, *, delay: float = 0.0,
                 raises: Exception | None = None,
                 on_call: Callable[[dict], None] | None = None,
                 follow_up_turns: list[ScriptedTurn] | None = None,
                 follow_up_delay: float = 0.0) -> None:
        self.turns = turns or []
        # What the model does AFTER a `follow_up` message, when the caller
        # passes one and it answers (`LiveAgentRunner.invoke`'s contract).
        # Replayed against the SAME hooks, guard and spend as `turns`.
        self.follow_up_turns = follow_up_turns or []
        # Wall clock the follow-up spends before its first turn, so a test can
        # run it into the caller's timeout (the real one runs inside it).
        self.follow_up_delay = follow_up_delay
        self.delay = delay
        self.raises = raises
        self._on_call = on_call
        self.invocations = 0
        # Every follow-up message sent, in order: at most one per invoke.
        self.follow_ups: list[str] = []
        self.models: list[ScriptedModel] = []
        self.tool_choices: list = []

    async def invoke(self, **kwargs) -> tuple[str | None, str, TagTrace]:
        """Return the last prose even without a send so silent turns remain reproducible. Stop on
        actual spend against configured limits in SDK order. The trace is empty because scripted
        agents have no message history."""
        self.invocations += 1
        if self._on_call is not None:
            self._on_call(kwargs)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raises:
            raise self.raises
        # Allow absent context for callers exercising the runner below the invocation stage.
        ctx = kwargs.get("ctx")
        trace = TagTrace(
            tag_id=ctx.tag_id if ctx is not None else "",
            conversation_id=ctx.message.conversation_id if ctx is not None else "",
            messages=(), transcript=(), outcome=TOOL_DELIVERY_OUTCOME, created_at=0,
        )
        tools_by_name = {t.tool_name: t for t in kwargs["tools"]}
        guard = kwargs["guard"]
        tool_call_log = kwargs.get("tool_call_log")
        limits = kwargs.get("limits")
        hooks = _HookRegistry()
        guard.register_hooks(hooks)
        if tool_call_log is not None:
            tool_call_log.register_hooks(hooks)
        # After the guard, as `factory.create_agent` orders them.
        for tool_hook in kwargs.get("tool_hooks") or ():
            tool_hook.register_hooks(hooks)
        model = ScriptedModel()
        self.models.append(model)
        agent = _Agent(model)
        spent = [0, 0, 0]  # cycles, total_tokens, output_tokens: the WHOLE turn's
        stop, final = await self._replay(
            self.turns, hooks=hooks, agent=agent, model=model,
            tools_by_name=tools_by_name, limits=limits, spent=spent,
        )
        # Continue once only on natural completion with budget left. Carry spend forward so the
        # second pass cannot reset limits.
        follow_up = kwargs.get("follow_up")
        if follow_up is not None and stop == "end_turn" and limit_stop_reason(
            cycles=spent[0], total_tokens=spent[1], output_tokens=spent[2], limits=limits,
        ) is None:
            message = follow_up(final)
            if message:
                self.follow_ups.append(message)
                if self.follow_up_delay:
                    await asyncio.sleep(self.follow_up_delay)
                stop, final = await self._replay(
                    self.follow_up_turns, hooks=hooks, agent=agent, model=model,
                    tools_by_name=tools_by_name, limits=limits, spent=spent,
                )
        return stop, final, trace

    async def _replay(
        self, turns: list[ScriptedTurn], *, hooks: _HookRegistry, agent: _Agent,
        model: ScriptedModel, tools_by_name: dict, limits: dict | None, spent: list[int],
    ) -> tuple[str, str]:
        """Replay against shared hooks and charge cumulative spend for follow-ups."""
        for turn in turns:
            cancel = (await hooks.dispatch(_BeforeModelCall(agent))).cancel
            if cancel:
                # After cancellation Strands skips the model but synthesizes assistant text and
                # end_turn. An empty result would hide accidental delivery of the veto.
                return "end_turn", cancel if isinstance(cancel, str) else ""
            # Recorded AFTER the hooks, because that is when the SDK reads the
            # model's config to build the request — a value sampled before them
            # would miss the relaxation this line exists to make visible.
            self.tool_choices.append(model.tool_choice)
            for name, args in turn.tool_calls:
                if not turn.bypass_guard:
                    veto = (await hooks.dispatch(_BeforeToolCall(name, args))).cancel_tool
                    if veto:
                        # The model sees the correction and moves on — but the
                        # SDK still fires the after-tool hook for the cancelled
                        # call, so the guard still gets to decide what it costs.
                        await hooks.dispatch(_AfterToolCall(name, args, cancel_message=veto))
                        continue
                tool_result = await _invoke_tool(tools_by_name[name], **args)
                await hooks.dispatch(_AfterToolCall(name, args, result=tool_result))
            spent[0] += 1
            spent[1] += turn.total_tokens
            spent[2] += turn.output_tokens
            if not turn.tool_calls:
                # The cycle ended `end_turn`, so the loop stops here and never
                # reaches the top-of-cycle check — a one-shot answer cannot
                # trip a cap however much it spent. See `limit_stop_reason`.
                return "end_turn", turn.final_text or ""
            stop = limit_stop_reason(
                cycles=spent[0], total_tokens=spent[1],
                output_tokens=spent[2], limits=limits,
            )
            if stop is not None:
                # Preserve final_text at a budget stop so the pipeline sees both real outcomes, a
                # partial completion or draft and an empty draft.
                return stop, turn.final_text or ""
        final = (turns[-1].final_text or "") if turns else ""
        return "end_turn", final

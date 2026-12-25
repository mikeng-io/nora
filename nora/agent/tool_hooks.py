"""Turn budgets and result recording for model-facing tool calls."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Mapping
from datetime import datetime
from typing import Any

from pydantic import TypeAdapter
from strands.hooks import (
    AfterModelCallEvent,
    AfterToolCallEvent,
    BeforeModelCallEvent,
    BeforeToolCallEvent,
    HookProvider,
    HookRegistry,
)

from nora.agent.catalog.entries import NATIVE_TOOLS
from nora.agent.catalog.entries.conversation import MESSAGE_MODE_BUDGETS
from nora.agent.pass_tools import PassToolRecorder, _unwrap_tool_status
from nora.agent.toolkit.clock import utc_now
from nora.infra.social.policy import LIVE_SOCIAL_TOOLS, NETWORK_READ_POLICY, social_network

from ..obs.metrics import Metrics
from . import tool_choice
from .call_ledger import CallLedger
from .link_owners import owner_of, supplied_link

log = logging.getLogger("nora.guards")


#: A send flag, validated as Strands validates the tool's own input.
_SEND_FLAG: TypeAdapter[bool | None] = TypeAdapter(bool | None)


def _flag(tool_input: Mapping[str, Any], key: str) -> bool:
    """A send flag read with pydantic's lax bool; unreadable is False."""
    try:
        return bool(_SEND_FLAG.validate_python(tool_input.get(key)))
    except ValueError:
        return False


def _message_budget_key(tool_input: Mapping[str, Any]) -> str:
    for argument in ("room", "media", "reaction"):
        if tool_input.get(argument) is not None:
            return f"message_send.{argument}"
    return "message_send"


#: What a tool's own answer says when the call did nothing.
_FAILED = frozenset(
    {"refused", "bad_arguments", "unavailable", "failed", "error", "nothing_found"})

_FAILED_TWICE = (
    "This same call has now given you nothing twice, in the same way. Do something else, or say "
    "what you could not do or find."
)


def _failure(result: Any) -> tuple[str, str] | None:
    """How a call that did nothing answered, status and text, or None for any other."""
    try:
        text = result["content"][0]["text"]
        if result.get("status") == "error":
            return "error", str(text)
        payload = json.loads(text)
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    status = payload.get("status") if isinstance(payload, dict) else None
    return (status, text) if status in _FAILED else None


def _list_tool_names(names: Any) -> str:
    """Sort names for deterministic unknown-tool guidance."""
    ordered = sorted(names)
    if len(ordered) <= 1:
        return ", ".join(ordered)
    return ", ".join(ordered[:-1]) + " or " + ordered[-1]


def _unknown_argument_result(
    tool_name: str, *, unknown: frozenset[str], accepted: frozenset[str],
) -> str:
    """Return argument vetoes in the same status and note format as tool results."""
    what_it_takes = (
        f"It accepts {_list_tool_names(accepted)}." if accepted
        else "It takes no arguments."
    )
    note = (
        f"{tool_name} does not declare {_list_tool_names(unknown)}. "
        f"{what_it_takes} Call it again with only the arguments it accepts."
    )
    # Not `unavailable`: that means "could not check" and stays true for the whole turn, so a
    # malformed call would read as a broken tool; this call, as written, could not run.
    return json.dumps({"status": "bad_arguments", "note": note})


def unknown_arguments_veto(
    tool_name: str, tool_input: dict, param_names: Mapping[str, frozenset[str]] | None,
) -> str | None:
    """Reject undeclared arguments only for known signatures. Missing metadata, including plugin and
    MCP tools, cannot justify a veto."""
    if param_names is None:
        return None
    accepted = param_names.get(tool_name)
    if accepted is None:
        return None
    # Exempt: an invented conversation_id is counted and never vetoed, on the tag path and here.
    unknown = frozenset(tool_input or {}) - accepted - {"conversation_id"}
    if not unknown:
        return None
    return _unknown_argument_result(tool_name, unknown=unknown, accepted=accepted)


def _live_social_cacheable(platform: object, link: object) -> bool:
    """Resolve the network from the same authority used to dispatch links."""
    if isinstance(link, str) and link.strip():
        owned = owner_of(link)
        if owned is None or not owned[1].readable:
            return False
        platform = owned[1].network
    return isinstance(platform, str) and NETWORK_READ_POLICY.get(
        social_network(platform), (0, 0, False)
    )[2]


class ToolCallLog(PassToolRecorder):
    """Cache successful recallable tools and retain every in-pass call."""

    def __init__(
        self, *, conversation_id: str, conversation_type: str, tag_id: str,
        cacheable: frozenset[str], store: Any, metrics: Metrics,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._conversation_id = conversation_id
        self._conversation_type = conversation_type
        self._tag_id = tag_id
        self._cacheable = cacheable
        self._store = store
        self._metrics = metrics
        self._clock = clock

    async def _after_tool_async(self, event: Any) -> None:
        try:
            if getattr(event, "cancel_message", None) is not None:
                return
            name = (getattr(event, "tool_use", None) or {}).get("name", "")
            if name not in self._cacheable or self._store is None:
                return
            if _unwrap_tool_status(event.result, name) != "ok":
                return
            tool_input = (getattr(event, "tool_use", None) or {}).get("input") or {}
            if name in LIVE_SOCIAL_TOOLS and not _live_social_cacheable(
                tool_input.get("platform"),
                supplied_link(tool_input.get("link"), tool_input.get("url")),
            ):
                return
            # Only public name lookups are safe to replay without a new disclosure.
            if name == "place_read" and (
                tool_input.get("lat") is not None or tool_input.get("lng") is not None
            ):
                return
            try:
                tool_result = json.loads(event.result["content"][0]["text"])
            except (KeyError, IndexError, TypeError, json.JSONDecodeError):
                return
            from uuid import uuid4

            from nora.domain.tool_call_log import ToolCallLogEntry

            entry = ToolCallLogEntry(
                id=uuid4(), conversation_id=self._conversation_id,
                conversation_type=self._conversation_type, tag_id=self._tag_id,
                tool_name=name, tool_input=tool_input, tool_result=tool_result,
                created_at=self._clock(),
            )
            await self._store.append(entry)
            self._metrics.inc("nora_tool_call_log_writes_total", tool=name, outcome="ok")
        except Exception:
            # Decoration on a turn that has already completed correctly without
            # it: a log write must never cost the reply that already went out.
            log.exception("ToolCallLog write failed; ignoring")
            self._metrics.inc(
                "nora_tool_call_log_writes_total",
                tool=name if "name" in locals() else "unknown",
                outcome="failed",
            )

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        super().register_hooks(registry, **kwargs)
        registry.add_callback(AfterToolCallEvent, self._after_tool_async)


class ReplyGuard(HookProvider):
    """Keep veto state per tag and separate pure decisions from SDK hooks. `terminal` has no
    default: under required tool choice a guard that ends no turn could never stop the loop."""

    def __init__(
        self, *, conversation_id: str, budgets: Mapping[str, int],
        terminal: Collection[str], deliverer=None, metrics: Metrics,
        forced_first_tool: str | None = None,
        param_names: Mapping[str, frozenset[str]] | None = None, here: str | None = None,
        gives_up: bool = False,
    ) -> None:
        self._here, self._gives_up = here, gives_up
        # Each failed call with its answer: how often it came, and after which model call last.
        self._failures: dict[str, tuple[int, int]] = {}
        self._stuck = False
        # The turn was ended over one call that kept failing. Its answer is still owed.
        self.gave_up = False
        self._conversation_id = conversation_id
        self._budgets = dict(budgets)
        self._terminal = frozenset(terminal)
        self._deliverer = deliverer
        self._metrics = metrics
        # Share reservation semantics with Dreamer so parallel calls count immediately.
        self._ledger = CallLedger({
            **self._budgets,
            **(MESSAGE_MODE_BUDGETS if "message_send" in self._budgets else {}),
        })
        self.recovering_reply = False
        # Set by `_after_tool` when a terminal verb has actually RUN, not when
        # one was merely attempted. See `_before_model`.
        self._spoke = False
        self._turn_is_over = False
        # A landed local heads-up leaves its answer outstanding for prose recovery.
        self._followup_owed = False
        # Recovery must ignore synthetic assistant text emitted by a guard cancellation.
        self.cancelled_model_call = False
        # None abstains. Release the forced tool after the first model call so later calls can
        # answer.
        self._forced_first_tool = forced_first_tool
        # Count completions because the SDK fires the before hook on every retry.
        self._model_calls = 0
        # Admitted, uncancelled, uncounted: a retry must not recount; a cancelled call is no answer.
        self._model_call_in_flight = False
        # Use callable signatures for accepted input names. None disables the check instead of
        # marking every parameter unknown.
        self._param_names: Mapping[str, frozenset[str]] | None = param_names

    def _veto(self, rule: str, message: str) -> str:
        self._metrics.inc("nora_guard_vetoes_total", rule=rule)
        log.warning("guard veto %s: %s", rule, message)
        return message

    @property
    def counts(self) -> dict[str, int]:
        """Calls that COMPLETED this tag, per tool. The ledger's own dict, read
        by the guard test files."""
        return self._ledger.counts

    def record(self, tool_name: str) -> None:
        self._ledger.record(tool_name)

    def reserve(self, tool_name: str, *, ref: str = "") -> None:
        """Mark a call ADMITTED BUT NOT YET FINISHED, so it counts against the
        ceiling while it runs (see `nora.agent.call_ledger`)."""
        self._ledger.reserve(tool_name, ref=ref)

    def release(self, tool_name: str, *, ref: str = "") -> None:
        """Drop a reservation, whatever the call's outcome."""
        self._ledger.release(tool_name, ref=ref)

    def evaluate(self, tool_name: str, tool_input: dict) -> str | None:
        if tool_name not in self._budgets:
            return self._veto(
                "R-7", f"The tool {tool_name!r} does not exist. "
                       f"Use {_list_tool_names(self._budgets)}.",
            )

        # Reject extra arguments before Strands silently drops them during validation.
        bad_arguments = unknown_arguments_veto(tool_name, tool_input, self._param_names)
        if bad_arguments is not None:
            return self._veto("R-99", bad_arguments)

        # Check raw input before Strands drops undeclared arguments. Count only supplied
        # conversation IDs because valid calls omit the bound ID. Workers cannot redirect transcript
        # reads.
        target = (tool_input or {}).get("conversation_id")
        if target is not None and target != self._conversation_id:
            log.warning(
                "tool scope mismatch on %s: model supplied conversation_id=%r (not a "
                "parameter of any tool); the bound %r is used regardless",
                tool_name, target, self._conversation_id,
            )
            self._metrics.inc("nora_tool_scope_violations_total", tool=tool_name)

        send = tool_name == "message_send"
        message_mode = _message_budget_key(tool_input or {}) if send else tool_name
        if self.recovering_reply and (
            not send or message_mode != "message_send"
            or (tool_input or {}).get("reply_to") is not None
            or (tool_input or {}).get("caption") is not None
            or _flag(tool_input or {}, "more") or _flag(tool_input or {}, "heads_up")
        ):
            return self._veto("R-3", "Send the recovered text here without other arguments.")

        # Count finished and in-flight calls before checking the delivery latch.
        # Relays and attachments have their own allowances, so they cannot
        # exhaust the text budget of the calling room.
        if self._ledger.at_ceiling(message_mode):
            if message_mode == "message_send":
                # Keep both ceilings under the delivery label because the refusal looks identical.
                # Review both when changing the cap.
                return self._veto(
                    "R-2", "You already sent your reply. Do not call message_send "
                           "again. If you still need something, use one of the "
                           "other tools; otherwise finish your turn.",
                )
            # Quote reservations too so a parallel veto never suggests the model has calls left.
            spent = self._ledger.spent(message_mode)
            if tool_name == "skills":
                # Each skill name loads different content, so a generic reuse warning would promise
                # unavailable context.
                return self._veto(
                    "R-7", f"You already called {spent} skill(s) this turn, and "
                           "that is the limit. Any skill that did not come back is "
                           "not in front of you: answer from the ones that did, "
                           "and say you cannot check the rest rather than "
                           "describing what they say.",
                )
            spec = NATIVE_TOOLS.get(tool_name)
            if spec is not None and not spec.read_only:
                # A write tool's earlier calls may all have failed, so "you have that context" is
                # false and "answer" invites a claim it did not earn.
                return self._veto(
                    "R-7", f"You already called {tool_name} {spent} time(s), which is the "
                           "limit, and no more will run. Only a call that returned ok did "
                           "anything: say what was not done, and do not say it was.",
                )
            return self._veto(
                "R-7", f"You already called {tool_name} "
                       f"{spent} time(s), the limit. This lookup did not run. "
                       "You have not seen its result. Say what you could not check.",
            )

        if message_mode == "message_send":
            text = (tool_input or {}).get("text")
            if (isinstance(text, str) and not text.strip()
                    and (tool_input or {}).get("caption") is None):
                return self._veto("R-4", "Your reply text is empty. "
                                         "Send real text or end your turn.")
            # Consult the deliverer's attempt latch because only it knows what reached the platform.
            if self._deliverer is not None and self._deliverer.exhausted:
                return self._veto(
                    "R-2", "You already sent your reply. Do not call message_send "
                           "again. If you still need something, use one of the "
                           "other tools; otherwise finish your turn.",
                )

        return None

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self._before_tool)
        registry.add_callback(AfterToolCallEvent, self._after_tool)
        registry.add_callback(BeforeModelCallEvent, self._before_model)
        registry.add_callback(AfterModelCallEvent, self._after_model)

    @property
    def answer_still_owed(self) -> bool:
        """An answer that may have arrived is not owed: a second one could stand beside it."""
        sent = self._deliverer and (self._deliverer.delivered or getattr(
            self._deliverer, "may_have_answered", False))
        return not sent or self.reply_still_owed

    @property
    def _unsent(self) -> Any:
        return getattr(self._deliverer, "unsent", None)

    @property
    def words_unsent(self) -> bool:
        """Words of hers that a card kept back wait to go out at the end of the turn."""
        return self._unsent is not None and self._unsent.held

    def words_went(self, *, answered: bool) -> None:
        """Those words reached the room after the loop ended."""
        self._followup_owed = not answered

    @property
    def reply_still_owed(self) -> bool:
        """A landed local heads-up still owes the answer it announced."""
        return self._followup_owed

    def _kept_by_a_card(self, result: Any) -> bool:
        """Whether a send was answered about its card alone: nothing was tried, nothing is spent."""
        if self._unsent is None:
            return False
        try:
            payload = json.loads(result["content"][0]["text"])
        except (KeyError, IndexError, TypeError, ValueError):
            return False
        return isinstance(payload, dict) and payload.get("status") == "refused" and bool(
            {"blocks", "card"} & payload.keys())

    @staticmethod
    def _landed(result: Any) -> bool:
        try:
            text = result["content"][0]["text"]
        except (KeyError, IndexError, TypeError):
            return False
        if not isinstance(text, str):
            return False
        if text.strip() in ("sent", "held_for_review"):
            return True
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            return False
        return isinstance(payload, dict) and payload.get("status") in {"ok", "held_for_review"}

    @staticmethod
    def _reply_closes_turn(name: str, tool_input: Any, result: Any) -> bool:
        """True when a landed local `message_send` carried no `more` or `heads_up`."""
        if name != "message_send" or not isinstance(tool_input, dict):
            return False
        if tool_input.get("room") is not None:
            return False
        if _flag(tool_input, "more") or _flag(tool_input, "heads_up"):
            return False
        return ReplyGuard._landed(result)

    def _before_model(self, event: BeforeModelCallEvent) -> None:
        """Cancel at the cap before relaxing tool choice so skipped calls never mutate the model."""
        if self._turn_is_over:
            event.cancel = "Reply already sent — the turn is finished."
            # Mark cancellation so recovery cannot deliver the SDK's synthetic assistant text.
            self.cancelled_model_call = True
            return
        if self._stuck and not self.gave_up:
            self.gave_up = self.cancelled_model_call = True
            event.cancel = self._veto("same-failure", "One call failed three times the same way.")
            return
        model = getattr(getattr(event, "agent", None), "model", None)
        # A real call from here on. Set before the `_spoke` return so a relaxed
        # call is counted like any other.
        self._model_call_in_flight = True
        # Which call this is, counting from 1: completed calls plus this one. A
        # retry pass re-enters here with `_model_calls` unchanged, so it
        # re-computes the same index and re-applies the same pin.
        call_index = self._model_calls + 1
        if self.recovering_reply:
            return
        if self._spoke:
            tool_choice.relax(model)
            return
        # Release the first-call pin only before speech. Keep tools required because prose alone
        # cannot deliver. After speech, leave the relaxed choice alone.
        if self._forced_first_tool is not None:
            if call_index == 1:
                tool_choice.force(model, self._forced_first_tool)
            elif call_index == 2:
                tool_choice.require(model)

    def _after_model(self, event: AfterModelCallEvent) -> None:
        """Count answers since retries repeat before hooks and later hooks may set retry."""
        try:
            if not self._model_call_in_flight:
                return                      # a call this guard cancelled
            if getattr(event, "exception", None) is not None:
                return                      # attempt failed; a retry re-uses the index
            self._model_calls += 1
            self._model_call_in_flight = False
            if self._unsent is not None:
                self._unsent.next_step()
        except Exception:
            log.exception("ReplyGuard._after_model raised; ignoring")

    def _before_tool(self, event) -> None:
        try:
            tool_use = getattr(event, "tool_use", None) or {}
            name = tool_use.get("name", "")
            tool_input = tool_use.get("input") or {}
            if not name:
                return
            if (name == "message_send" and self._here is not None
                    and tool_input.get("room") == self._here):
                # Her own room by its id is the same as none, for everything that reads the call.
                tool_input = {key: tool_input[key] for key in tool_input if key != "room"}
                event.tool_use = {**tool_use, "input": tool_input}
            message = self.evaluate(name, tool_input)
            if message:
                event.cancel_tool = message
                return
            # Reserve before parallel siblings check the budget.
            key = _message_budget_key(tool_input) if name == "message_send" else name
            self.reserve(key, ref=str(tool_use.get("toolUseId") or ""))
        except Exception:
            log.exception("ReplyGuard._before_tool raised; allowing the call")

    def loop_ended(self) -> None:
        """The next model call is the draft that answers for the loop, and is not cancelled."""
        self._stuck = False

    def _count_failure(self, event: Any, name: str, tool_input: Any) -> None:
        """Say so when a call has failed twice alike; the third time an answering turn ends."""
        result = getattr(event, "result", None)
        failure = _failure(result)
        if result is None or failure is None:
            return
        # A message no guard blocked fails the same way in any words: only where it goes counts.
        unsent = name == "message_send" and failure[0] == "unavailable"
        said = tool_input.get("room") if unsent else tool_input
        key = json.dumps([name, said, failure], sort_keys=True, default=str)
        times, after = self._failures.get(key, (0, 0))
        if times and after == self._model_calls:
            return                           # side by side: no answer was seen in between
        self._failures[key] = (times + 1, self._model_calls)
        if times == 1:
            event.result = {**result, "content": [*result["content"], {"text": _FAILED_TWICE}]}
        self._stuck |= self._gives_up and times >= 2

    def _after_tool(self, event) -> None:
        """Release on every exit, then charge only calls that actually ran."""
        try:
            # Release first because failed calls also stop running and must leave capacity for later
            # calls.
            tool_use = getattr(event, "tool_use", None) or {}
            name = tool_use.get("name", "")
            # Use toolUseId because a vetoed sibling also fires this hook without a reservation.
            tool_input = tool_use.get("input") or {}
            key = _message_budget_key(tool_input) if name == "message_send" else name
            self.release(key, ref=str(tool_use.get("toolUseId") or ""))
            self._count_failure(event, name, tool_input)
            if getattr(event, "exception", None) is not None:
                return                       # a failed call does not consume budget
            # Only cancel_message distinguishes a veto with no exception. Do not spend the terminal
            # budget or the model could lose its only chance to correct the reply.
            if getattr(event, "cancel_message", None) is not None:
                return
            if name == "message_send" and self._kept_by_a_card(getattr(event, "result", None)):
                return
            self.record(key)
            if name not in self._terminal:
                return
            if name == "message_send":
                if tool_input.get("room") is not None:
                    return
                result = getattr(event, "result", None)
                if self._landed(result):
                    self._spoke = True
                    self._followup_owed = _flag(tool_input, "heads_up")
                    self._turn_is_over |= self._reply_closes_turn(name, tool_input, result)
                if (key == name and not _flag(tool_input, "more")
                        and not _flag(tool_input, "heads_up")):
                    self._turn_is_over |= self.counts[name] >= self._budgets[name]
            elif name == "poll_create":
                # A poll is the answer once it lands; a failed one leaves her free to say so.
                if self._landed(getattr(event, "result", None)):
                    self._spoke = self._turn_is_over = True
            else:
                self._spoke = True
                self._turn_is_over |= self.counts.get(name, 0) >= self._budgets.get(name, 0)
        except Exception:
            log.exception("ReplyGuard._after_tool raised; ignoring")

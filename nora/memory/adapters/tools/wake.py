"""Pass-owned Cognitive Graph tools with a fixed reading room."""

from collections.abc import Awaitable, Callable, Collection, Mapping
from datetime import UTC, datetime
from functools import partial
from types import SimpleNamespace
from typing import Annotated, Any

from pydantic import PlainSerializer, WrapValidator

from nora.agent.catalog.entries.agenda import TOOLS as AGENDA_TOOLS
from nora.agent.catalog.model import NativeTool
from nora.agent.ports import adapt
from nora.agent.room import Room
from nora.agent.toolkit.results import _record
from nora.agent.toolkit.spec import _spec
from nora.domain.acquaintances import SAME_PERSON
from nora.memory.adapters.tools.intentions import (
    _entry,
    resolve_operation_handles,
    submit_operations,
    takes_events,
)
from nora.memory.adapters.tools.search import GraphReadTools, MatchedNames, graph_read_specs
from nora.memory.app.act_scope import (
    active_act_authority,
    pass_deed_revision,
    pass_shown,
    resolve_graph_handle,
)
from nora.memory.app.admission import AdmissionService
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_ports import GradeCheck, Unavailable
from nora.memory.domain.admission_proposals import PassContext, Proposal
from nora.memory.domain.attributes import ATTRIBUTES
from nora.memory.domain.claim_parts import WITH_PARTS, left_the_language, unknown_attribute
from nora.memory.domain.graph_operations import (
    WAKE_PARTS,
    EntityInput,
    GradeInput,
    GraphOperation,
    GraphOperationName,
    operation_refs,
    parse_graph_operation,
)
from nora.memory.domain.intention_operations import (
    WakeEventIntentionOperation,
    WakeIntentionOperation,
    parse_answer_deed,
    parse_intention_operation,
)
from nora.memory.domain.pass_inputs import PassScope
from nora.memory.domain.retrieval import RetrievalAnchors
from nora.obs.metrics import Metrics

WAKE_VERB_NAMES = {
    "graph_propose": NativeTool(
        4, tool_class="graph", plumbing_of="memory", side_effect_state="confirmed",
        idempotency="non_idempotent", retry="never", output_contract="three_state", level=3,
    ),
    "graph_commit": AGENDA_TOOLS["graph_commit"],
}
WAKE_READ_TOOLS = frozenset({"graph_search", "graph_read"})
REVIEW_TOOLS = WAKE_READ_TOOLS | {"graph_propose"}
WAKE_TOOLS = REVIEW_TOOLS | {"graph_commit"}

_ProposalInput = Annotated[
    GraphOperation, WrapValidator(lambda raw, _validate: raw),
    PlainSerializer(lambda operation: operation, return_type=Any),
]
_GradeInput = Annotated[
    GradeInput, WrapValidator(lambda raw, _validate: raw),
    PlainSerializer(lambda operation: operation, return_type=Any),
]
_TOPIC_OPERATION: tuple[GraphOperationName, ...] = ("create_entity",)
_CommitInput = Annotated[
    WakeIntentionOperation | EntityInput, WrapValidator(lambda raw, _validate: raw),
    PlainSerializer(lambda operation: operation, return_type=Any),
]


_EventCommitInput = Annotated[
    WakeEventIntentionOperation | EntityInput, WrapValidator(lambda raw, _validate: raw),
    PlainSerializer(lambda operation: operation, return_type=Any),
]


_INSTANT = "ISO time with offset, such as 2026-10-02T17:45+08:00."
_INSTANT_FIELDS = frozenset(
    {"at", "since", "until", "deadline", "review_time", "window_end", "valid_from", "valid_to"},
)


#: The parts of a claim beside its content, for any subject: a person, a group, a place, a project.
_PART_FIELDS = {
    "content": "In plain sentences, in the language `<rooms>` gives.",
    "title": (
        "What the claim is called: a few words, such as Dinner on Saturday or Release 8.0.3, in "
        "the language `<rooms>` gives, without clock times, evidence or doubt. "
        "Send it with every fact, trait, guess and situation."
    ),
    "summary": (
        "What holds now, in one or two plain sentences in the same language, without quotes, "
        "clock times or who said it. Send it with every fact, trait, guess and situation."
    ),
    "attribute": (
        "For a fact about one subject: which attribute it states, with its value. Use other when "
        "no word fits, and none for what connects two subjects. role is what somebody or "
        "something does for others, constraint a limit to keep to, instruction what somebody "
        "asks of you. same_person says that a person you made an entry for is a member: put both "
        "in about, and their name in value."
    ),
    "sort": (
        "For a situation: plan for an event or a piece of work ahead, question for something to "
        "be decided or answered, ongoing for something people deal with over time, noticed for "
        "everything else, such as what was shared, recommended, felt or reported. People see the "
        "first three as open matters. Send it with every new situation."
    ),
    "apart": (
        "Only after a matter was refused because one like it is held for some of the same people: "
        "what makes yours another matter, such as another day, or a question with an answer of "
        "its own."
    ),
    "value": (
        "The attribute's value alone, in a few words: No meat, or Waiting for approval. When a "
        "fact changed, give the new one, or an empty one when none holds any more."
    ),
    "valid_from": (
        "When it begins: ISO time with offset, such as 2026-10-02T19:30+08:00, only when the "
        "hour was said, else the day alone, such as 2026-10-02. Send it with valid_to "
        "once a plan's day is known and when it moved, and empty when the day is open again."
    ),
    "valid_to": (
        "When it ends: ISO time with offset, or its last day alone. A plan for one day has that "
        "day in both. Leave out what nobody said."
    ),
    "part_of_day": (
        "Only beside a valid_from that is a day alone, when no more than this is known of the "
        "hour, such as evening for a dinner."
    ),
    "places": (
        "Where a plan takes place, or each place while the choice is open. name: as people call "
        "it, without its town, such as Cedar Hall. town: the town it is in, such as Kyoto, so "
        "that a map can find it; leave it out for somebody's home and where it is not known. "
        "same_as: the ID of the very same place where <entities> or a search shows it, also under "
        "another name; look there first."
    ),
    "entities": (
        "What it is about besides people: at most four places, games or subjects, such as a dish, "
        "a project, a client or an outing, and those in places too; an empty list when it is about "
        "people alone, and for a lesson or a skill. name: what people here call it. same_as: the "
        "ID of the very same thing where <entities> or a search shows it, also under another name "
        "or in another language; look there first. aliases: only for one without same_as, up to "
        "five other names that people here or the thing itself really use for it, short, or as "
        "people spell it, such as bubble tea, 珍珠奶茶 and boba. Give an everyday word in the "
        "other languages used here too, and never translate a proper name. None for what is merely "
        "similar or for the kind it belongs to. In a revise, only what to add: the rest stays."
    ),
    "due": (
        "The day a situation has to be done by, such as 2026-10-02 for a bill, a slip or an "
        "answer. What is to be done on a day, and not by it, has that day as valid_from. It stays "
        "open when the day has passed."
    ),
    "owed_by": (
        "Who gave their word or has to do it for somebody: nora, or a person ID. Leave it out for "
        "what somebody was only asked. Empty when nobody owes it any more."
    ),
    "owed_to": "For whom they have to do it: nora, or a person ID.",
    "repeats": (
        "For a fact about what comes back at fixed times, such as training every Tuesday at seven. "
        "every: how often. at: one time it takes place, an ISO time with offset, or the day alone "
        "while no hour is known. interval: 2 for every second week. until: its last day. Empty "
        "when it comes back no more."
    ),
}


_WHAT = (
    "What the entry is for. person: somebody who is no member of this unit, whom people here told "
    "of; what you link to them is kept from them if they join. subject: anything else people deal "
    "with, a company or a public figure too."
)


def _describe_inputs(name: str, schema: dict) -> None:
    """Describe time formats and the graph rows each commitment field accepts."""
    definitions = schema.get("$defs", {})
    for owner in (schema, *definitions.values()):
        for field_name, field in owner.get("properties", {}).items():
            if field_name in _INSTANT_FIELDS:
                field.setdefault("description", _INSTANT)
            if name == "graph_propose" and field_name in _PART_FIELDS and (
                    field_name != "content" or "title" in owner["properties"]):
                field["description"] = _PART_FIELDS[field_name]
                if field_name == "attribute":
                    field["enum"] = [*ATTRIBUTES, SAME_PERSON]
            if field_name == "what" and "person" in field["enum"]:
                field["description"] = _WHAT
            if name == "graph_commit" and field_name == "rests_on":
                field["description"] = (
                    "Only shown claims or aggregates whose revision would change this decision. "
                    "Omit for a message alone. Put message items in citations."
                )
            if name == "graph_commit" and field_name == "serves":
                field["description"] = "Parent intentions only. Put the person in owed_to."


#: Checks each proposed grade and keeps the ones admission would store, in order.
GradeStage = Callable[[list[Proposal | Refusal], set[str]], Awaitable[list[GradeCheck]]]

_NONE_KEPT = "No earlier grade for this claim is kept. Send the grade again to have one stored."


def _grade_result(check: GradeCheck, raw: Any) -> dict:
    """One proposed grade's outcome, with what the judge can do about a refusal."""
    if check.problem is not None:
        result = _grade_problem(check.problem, raw)
        if check.dropped:
            result["note"] += f" {_NONE_KEPT}"
        return result
    if check.dropped:
        return {"status": "refused",
                "note": f"A later proposal in this call was not accepted. {_NONE_KEPT}"}
    if check.replaced:
        return {"status": "ok", "note": "Replaced by the later grade in this call."}
    return {"status": "ok", "note": "Kept for admission when the review ends."}


def _grade_problem(outcome: Refusal | Unavailable, raw: Any) -> dict:
    result = _entry(outcome, raw, claim=True)
    if not isinstance(outcome, Refusal):
        return result
    expired = isinstance(raw, Mapping) and raw.get("grade") == "expired"
    if outcome.reason == "invalid_field" and outcome.field == "op":
        result["note"] = "Set op to create_claim and part to grade."
    elif outcome.reason == "grade_target":
        result["note"] = "Set target to the ID of a claim due for review."
    elif outcome.reason == "unrooted_citation":
        result["note"] += (" A claim or intention is not evidence: open it with graph_read and "
                           "cite the records it cites.")
    elif outcome.reason == "no_later_evidence" and expired:
        result["note"] = (
            "For expired, cite a computed record dated after the window ended, from the source "
            "that would have shown the event while it was working. For a chat, find one with "
            "graph_search, kind exchange and since the window's end. If there is none, leave "
            "the claim due."
        )
    return result


def _grade_answer(checks: list[GradeCheck], operations: list) -> dict:
    status, note = "ok", "Proposals staged for admission after the review ends."
    if any(isinstance(check.problem, Unavailable) for check in checks):
        status, note = "unavailable", "Some grades could not be checked. Send them again."
    elif any(check.problem is not None for check in checks):
        status, note = "refused", "Use the operation results to repair individual refusals."
    results = [_grade_result(check, raw) for check, raw in zip(checks, operations, strict=True)]
    return {"status": status, "operations": results, "note": note}


def _pass_context() -> PassContext | None:
    authority = active_act_authority()
    return authority.pass_context if authority is not None else None


def _ask_in_language(result: dict, operations: list, language: str, asked: set[str]) -> dict:
    # It is stored first, so that nothing is lost when its writer does not say it again.
    for raw, stored in zip(operations, result["operations"], strict=True):
        if (stored["status"] != "admitted" or raw.get("part") not in WITH_PARTS
                or stored["id"] in asked
                or resolve_graph_handle(str(raw.get("base"))) in asked):
            continue
        if any(isinstance(said := raw.get(name), str) and left_the_language(said, language)
               for name in ("content", "summary")):
            asked.add(stored["id"])
            if result["status"] == "ok":
                result["note"] = "Use the operation results to repair what is left."
            stored["note"] = (
                "Stored, but not in the language `<rooms>` gives. Revise it now with this ID as "
                "base, citing the same records: content, title, summary and value in that "
                "language, names as they are.")
    return result


class WakeToolSurface:
    def __init__(
        self, admission: AdmissionService, graph: GraphReadTools,
        room_for: Callable[[str, str], Room], metrics: Metrics, *,
        content_checks: bool, offered: Collection[str],
        allowed_operations: Collection[GraphOperationName],
        allowed_parts: Collection[str] = WAKE_PARTS,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if not set(offered).issubset(WAKE_TOOLS):
            raise ValueError("Unknown tool on reflection surface")
        self._admission = admission
        events = takes_events(admission)
        self._commits: Any = list[_EventCommitInput if events else _CommitInput]
        self._parse_commit = partial(_parse_wake_commit, events=events)
        self._graph = graph
        self._room_for = room_for
        self._metrics = metrics
        self._content_checks = content_checks
        self._offered = frozenset(offered)
        self._clock = clock
        self._allowed_operations = frozenset(allowed_operations)
        self._allowed_parts = tuple(allowed_parts)

    def bind(
        self, scope: PassScope, now: datetime, room_busy: Callable[[], None], *,
        stage: GradeStage | None = None,
    ) -> list[Any]:
        reading, asked, names = scope.room, set[str](), MatchedNames(self._graph, scope)
        room = (None if reading.whole_unit
                else self._room_for(reading.platform, reading.conversation_id))
        def read_now() -> datetime:
            context = _pass_context()
            if context is not None and context.ceiling is not None:
                return context.ceiling
            return max(now, self._clock())
        deps = SimpleNamespace(
            graph_retrieval=self._graph, metrics=self._metrics, room=room, pass_scope=scope,
            bound_conversation_id=reading.conversation_id, now_fn=read_now,
            content_checks=self._content_checks,
        )

        async def rediscover(id_: str, refused: object = None) -> dict:
            anchors = RetrievalAnchors(graph_ids=tuple(id_.split()))
            return await self._graph.read(room, reading.conversation_id, scope, read_now(),
                anchors=anchors, depth=1, ever=bool(refused), content_checks=self._content_checks)

        async def graph_propose(operations: list[_ProposalInput]) -> dict:
            """Propose graph changes and read their neighbours. Call this when
            evidence supports a new entity, claim or connection, or changes a claim.

            A revise writes content, title and summary whole. What else it leaves out stays.
            Use a batch-local entity ref as an about target on an evidenced sibling.
            Use fact for an attribute that still holds and situation for a one-off event.
            To promote a guess, create the trait with a ref and retire the guess with
            confirmed_by naming that ref. Guess claims carry a prediction and window end.
            A lesson cites three results or a correction; a skill gives name, when_to_load, tools
            and its steps as content, and cites its deeds. Link both to nora. A check may refuse.
            Returns `status`: ok, refused or unavailable, with a `note`.

            Args:
                operations: Evidence-backed graph operations. Use shown graph IDs for
                    references and cite observed or computed evidence.
            """
            async with names.compared(operations, read_now()) as call:
                answer = _ask_in_language(await submit_operations(
                    operations, self._admission, self._metrics, "graph_propose",
                    partial(self._parse_graph, alike=call.alike), room_busy=room_busy,
                    rediscover=partial(call.told, rediscover)), operations, scope.language, asked)
                return {**answer, "note": answer["note"] + call.untold}

        async def graph_commit(operations: self._commits) -> dict:
            """Commit intentions and read their neighbours. Call this when an
            intention needs to be opened, revised, dropped or closed.

            Content says what you intend and why. A revise restates every field
            with base and takes no rooms.
            The condition says when it ends. An untyped achieve needs a deadline;
            a maintain needs a drop_when of form deadline.
            Condition, awaiting a person's answer (achieve, with a deadline):
            {form: identity_event, value: {identity_id, platform, room}}. Their
            answer is closing_evidence.
            To speak at a moment, use delivery choose_moment, rooms containing one
            shown room ID (a condition's room is that room), and a trigger.
            Time trigger: {kind: time, at, zone}. For recurrence, give every,
            optional interval, day of the month (31: its last), inclusive until or
            count. Speech trigger: {kind: condition, form: identity_event, value: {identity_id,
            platform, room, text}}, text their exact message.
            A reminder or recurring achieve is done when sent: act_event {own_delivery: true}.
            For when_it_comes_up, omit trigger and rooms. To look again yourself,
            set review_time.
            Use about to link an inferred subject, or a sibling entity by its ref.
            Cite evidence to move a trigger or deadline. Close and drop name the base.
            Put messages in citations. Use rests_on only for shown claims or aggregates
            and serves only for parent intentions.
            Returns `status`: ok, refused or unavailable, with a `note`.

            Args:
                operations: Intention operations in order. For owner and owed_to use nora,
                    a member ID or a person profile's exact handle or full entity ID.
                    Use exact shown handles or full graph IDs for references.
                    Answer only a deed marked "Needs answer", with op answer_deed: deed,
                    revision, and either written, naming rows you wrote or revised for it
                    in this pass, or a dismissal_reason.
            """
            return await submit_operations(
                operations, self._admission, self._metrics, "graph_commit", self._parse_commit,
                rediscover=rediscover, room_busy=room_busy, now=read_now,
            )

        async def propose_grade(operations: list[_GradeInput]) -> dict:
            """Propose grades for claims due for review. Call this when later
            evidence shows a guess came true or not, or a lesson or skill still holds.

            Use the target's shown ID and cite the later evidence: messages, other
            items or computed records, never a claim or an intention. Each grade
            stands alone, so repair and send again only the refused ones. Returns
            `status`: ok, refused or unavailable, with a `note` for each operation.

            Args:
                operations: Grade proposals with evidence rows shown in this pass.
            """
            context = _pass_context()
            shown = pass_shown()
            if stage is None or context is None or shown is None:
                _record(self._metrics, "graph_propose", "unavailable")
                return {"status": "unavailable", "note": "The review pass is unavailable."}
            resolved = [resolve_operation_handles(raw) for raw in operations]
            checks = await stage(self._parse_graph(resolved, context), shown)
            answer = _grade_answer(checks, operations)
            _record(self._metrics, "graph_propose", answer["status"])
            return answer

        specs = {
            **graph_read_specs(deps),
            "graph_propose": _spec(
                "graph_propose", propose_grade if stage is not None else graph_propose,
                declared=WAKE_VERB_NAMES["graph_propose"]),
            "graph_commit": _spec("graph_commit", graph_commit),
        }
        tools = {name: adapt(specs[name]) for name in sorted(self._offered)}
        for name in tools.keys() & {"graph_propose", "graph_commit"}:
            _describe_inputs(name, tools[name].tool_spec["inputSchema"]["json"])
        return list(tools.values())

    def _parse_graph(self, operations: list, context: PassContext, alike: Any = None) -> list:
        refs = operation_refs(operations, self._allowed_operations)
        parsed: list[Proposal | Refusal] = []
        for raw in operations:
            if (
                isinstance(raw, Mapping) and isinstance(target := raw.get("confirmed_by"), str)
                and target not in refs
            ):
                raw = {**raw, "confirmed_by": resolve_graph_handle(target)}
            if isinstance(raw, Mapping) and unknown_attribute(raw):
                self._metrics.inc("nora_claim_attribute_unknown_total", writer="reflection")
            parsed.append(parse_graph_operation(
                raw, context, self._allowed_operations, refs, parts=self._allowed_parts,
                alike=alike,
            ))
        return parsed


def _parse_wake_commit(
    operations: list, context: PassContext, *, events: bool = False,
) -> list[Proposal | Refusal]:
    topics = operation_refs(operations, _TOPIC_OPERATION)
    parsed: list[Proposal | Refusal] = []
    for raw in operations:
        if context.occasion == "wake" and isinstance(raw, Mapping):
            op = raw.get("op")
            if op == "create_entity":
                parsed.append(parse_graph_operation(raw, context, _TOPIC_OPERATION, topics))
                continue
            if op == "answer_deed":
                deed = raw.get("deed")
                default_rev = pass_deed_revision(deed) if isinstance(deed, str) else None
                parsed.append(parse_answer_deed(raw, context, default_revision=default_rev))
                continue
        parsed.append(parse_intention_operation(raw, context, topics=topics, events=events))
    return parsed

"""Parse the intention operations shared by engagement and reflection."""

from collections.abc import Collection, Mapping
from typing import Literal, NotRequired
from uuid import uuid4

from typing_extensions import TypedDict

from nora.domain.lineage import split_room
from nora.memory.domain.admission import Refusal
from nora.memory.domain.admission_proposals import (
    AnswerDeed,
    CloseIntention,
    Condition,
    CreateIntention,
    Link,
    PassContext,
    Retire,
    Revise,
    Scope,
    fits_series,
)
from nora.memory.domain.conditions import (
    Op,
    Scalar,
    condition_trigger_field,
    condition_value_field,
)
from nora.memory.domain.events import EventInput, parse_event
from nora.memory.domain.graph import DeliveryMode
from nora.memory.domain.operation_fields import (
    AboutInput,
    InvalidFieldError,
    _ids,
    _instant,
    _string,
    about_links,
)
from nora.memory.domain.row_header import without_row_header
from nora.memory.domain.time_trigger import aware_instant, time_trigger_field, without_position


class ActById(TypedDict):
    act_id: str


class DeliveryOfThisIntention(TypedDict):
    own_delivery: Literal[True]


class ActEventInput(TypedDict):
    form: Literal["act_event"]
    value: ActById | DeliveryOfThisIntention


class IdentityEventValue(TypedDict, closed=True):
    identity_id: str
    platform: str
    room: str


class IdentityEventInput(TypedDict):
    form: Literal["identity_event"]
    value: IdentityEventValue


class PredicateValue(TypedDict):
    graph_id: str
    path: list[str]
    equals: Scalar


class PredicateInput(TypedDict):
    form: Literal["predicate"]
    value: PredicateValue


class DeadlineValue(TypedDict):
    at: str


class DeadlineInput(TypedDict):
    form: Literal["deadline"]
    value: str | DeadlineValue


class UntypedInput(TypedDict):
    form: Literal["untyped"]
    value: str


# The published condition forms are those admission accepts in each place.
DoneWhenInput = ActEventInput | IdentityEventInput | PredicateInput | UntypedInput
HoldsWhileInput = ActEventInput | PredicateInput | DeadlineInput | UntypedInput
DropWhenInput = DeadlineInput | ActEventInput | PredicateInput | UntypedInput
#: The repeating units: `none` is a one-shot reminder, which a trigger without recurrence states.
RepeatUnit = Literal["minutely", "hourly", "daily", "weekly", "monthly", "yearly"]


class RecurrenceInput(TypedDict):
    """How often it comes due. To keep looking until you have something to tell, set
    stop_after_delivery true: a look that finds nothing stays silent, and telling them ends it.
    Leave it out of a reminder they want every time, such as daily medicine."""

    every: RepeatUnit
    count: NotRequired[int]
    interval: NotRequired[int]
    day: NotRequired[int]
    until: NotRequired[str]
    stop_after_delivery: NotRequired[bool]


class TimeTriggerInput(TypedDict):
    kind: Literal["time"]
    at: str
    zone: NotRequired[str]
    recurrence: NotRequired[RecurrenceInput]


class ActEventTriggerInput(ActEventInput):
    kind: Literal["condition"]


class IdentityEventTriggerValue(TypedDict):
    identity_id: str
    platform: str
    room: str
    text: str


class IdentityEventTriggerInput(TypedDict):
    kind: Literal["condition"]
    form: Literal["identity_event"]
    value: IdentityEventTriggerValue


class PredicateTriggerInput(PredicateInput):
    kind: Literal["condition"]


class FieldComparison(TypedDict, closed=True):
    field: str
    op: Op
    value: NotRequired[str]


class ItemMatchValue(TypedDict, closed=True):
    #: Published from `MATCH_FAMILIES`, which a test holds this to.
    family: Literal["presence", "social", "watch"]
    about: str
    kind: str
    where: NotRequired[list[FieldComparison]]


class ItemMatchTriggerInput(TypedDict):
    kind: Literal["condition"]
    form: Literal["item_match"]
    value: ItemMatchValue


class _IntentionFields(TypedDict):
    content: str
    deadline: NotRequired[str]
    review_time: NotRequired[str]
    delivery: DeliveryMode
    trigger: NotRequired[
        TimeTriggerInput | ActEventTriggerInput | IdentityEventTriggerInput | PredicateTriggerInput
        | ItemMatchTriggerInput
    ]
    owner: str
    owed_to: str
    rests_on: NotRequired[list[str]]
    serves: NotRequired[list[str]]
    citations: NotRequired[list[str]]


class _Achieve(_IntentionFields):
    form: Literal["achieve"]
    #: Left out of a timed reminder Nora sends, or a plan of hers with a review time, it is done
    #: when sent; of a revision, it stays.
    condition: NotRequired[DoneWhenInput]
    drop_when: NotRequired[DropWhenInput]


class _MaintainFields(_IntentionFields):
    form: Literal["maintain"]
    drop_when: DeadlineInput


class _Maintain(_MaintainFields):
    condition: HoldsWhileInput


class _RevisedMaintain(_MaintainFields):
    condition: NotRequired[HoldsWhileInput]


class _Open(TypedDict):
    op: Literal["open"]
    rooms: NotRequired[list[str]]


class _Revise(TypedDict):
    op: Literal["revise"]
    base: str


class _About(TypedDict):
    about: NotRequired[list[AboutInput]]


# Each operation is closed: it publishes exactly the keys the parser accepts.
class OpenAchieve(_Achieve, _Open, closed=True):
    pass


class OpenMaintain(_Maintain, _Open, closed=True):
    pass


class ReviseAchieve(_Achieve, _Revise, closed=True):
    """A revise restates the whole intention, content included, and never takes rooms. Leave
    condition out to keep it."""


class ReviseMaintain(_RevisedMaintain, _Revise, closed=True):
    """A revise restates the whole intention, content included, and never takes rooms. Leave
    condition out to keep it."""


class DropOperation(TypedDict, closed=True):
    op: Literal["drop"]
    base: str
    citations: NotRequired[list[str]]
    ending: NotRequired[Literal["dropped"]]


class CloseOperation(TypedDict, closed=True):
    op: Literal["close"]
    base: str
    closing_evidence: str


class AnswerDeedOperation(TypedDict, closed=True):
    op: Literal["answer_deed"]
    deed: str
    revision: NotRequired[int]
    written: NotRequired[list[str]]
    dismissal_reason: NotRequired[str]


class WakeOpenAchieve(_Achieve, _Open, _About, closed=True):
    pass


class WakeOpenMaintain(_Maintain, _Open, _About, closed=True):
    pass


class WakeReviseAchieve(_Achieve, _Revise, _About, closed=True):
    """A revise restates the whole intention, content included, and never takes rooms. Leave
    condition out to keep it."""


class WakeReviseMaintain(_RevisedMaintain, _Revise, _About, closed=True):
    """A revise restates the whole intention, content included, and never takes rooms. Leave
    condition out to keep it."""


class _Event(TypedDict):
    event: NotRequired[EventInput | None]


class OpenAchieveEvent(_Achieve, _Open, _Event, closed=True):
    """In event cite who said when or where. places names each place still open, a home with whose
    it is. created_by, an identity ID or a shown person's entity handle or full ID, asked for it in
    a cited message. A reminder of the event is a step that serves this one and carries no event."""


class OpenMaintainEvent(_Maintain, _Open, _Event, closed=True):
    """In event cite who said when or where. places names each place still open, a home with whose
    it is. created_by, an identity ID or a shown person's entity handle or full ID, asked for it in
    a cited message. A reminder of the event is a step that serves this one and carries no event."""


class ReviseAchieveEvent(_Achieve, _Revise, _Event, closed=True):
    """A revise restates the whole intention, content included, and never takes rooms. Leave
    condition or event out to keep it. Give event whole to change it and cite why, or null to
    remove it."""


class ReviseMaintainEvent(_RevisedMaintain, _Revise, _Event, closed=True):
    """A revise restates the whole intention, content included, and never takes rooms. Leave
    condition or event out to keep it. Give event whole to change it and cite why, or null to
    remove it."""


class WakeOpenAchieveEvent(_Achieve, _Open, _About, _Event, closed=True):
    """In event cite who said when or where. places names each place still open, a home with whose
    it is. created_by, an identity ID or a shown person's entity handle or full ID, asked for it in
    a cited message. A reminder of the event is a step that serves this one and carries no event."""


class WakeOpenMaintainEvent(_Maintain, _Open, _About, _Event, closed=True):
    """In event cite who said when or where. places names each place still open, a home with whose
    it is. created_by, an identity ID or a shown person's entity handle or full ID, asked for it in
    a cited message. A reminder of the event is a step that serves this one and carries no event."""


class WakeReviseAchieveEvent(_Achieve, _Revise, _About, _Event, closed=True):
    """A revise restates the whole intention, content included, and never takes rooms. Leave
    condition or event out to keep it. Give event whole to change it and cite why, or null to
    remove it."""


class WakeReviseMaintainEvent(_RevisedMaintain, _Revise, _About, _Event, closed=True):
    """A revise restates the whole intention, content included, and never takes rooms. Leave
    condition or event out to keep it. Give event whole to change it and cite why, or null to
    remove it."""


IntentionOperation = (
    OpenAchieve | OpenMaintain | ReviseAchieve | ReviseMaintain | DropOperation | CloseOperation
)
WakeIntentionOperation = (
    WakeOpenAchieve | WakeOpenMaintain | WakeReviseAchieve | WakeReviseMaintain
    | DropOperation | CloseOperation | AnswerDeedOperation
)
#: The same operations where an intention may say when and where it takes place.
EventIntentionOperation = (
    OpenAchieveEvent | OpenMaintainEvent | ReviseAchieveEvent | ReviseMaintainEvent
    | DropOperation | CloseOperation
)
WakeEventIntentionOperation = (
    WakeOpenAchieveEvent | WakeOpenMaintainEvent | WakeReviseAchieveEvent
    | WakeReviseMaintainEvent | DropOperation | CloseOperation | AnswerDeedOperation
)
IntentionProposal = CreateIntention | Revise | Retire | CloseIntention | AnswerDeed

_KEYS = {
    "open": frozenset(OpenAchieve.__annotations__),
    "revise": frozenset(ReviseAchieve.__annotations__),
    "drop": frozenset(DropOperation.__annotations__),
    "close": frozenset(CloseOperation.__annotations__),
}


def parse_intention_operation(
    raw: object, context: PassContext, *, topics: Mapping[str, str] | None = None,
    events: bool = False,
) -> IntentionProposal | Refusal:
    """Return a proposal or the field the model needs to repair. An `event` is taken only where
    `events` are."""
    if not isinstance(raw, Mapping):
        return Refusal("invalid_field", "op")
    op = raw.get("op")
    if not isinstance(op, str) or op not in _KEYS:
        return Refusal("invalid_field", "op")
    if raw.get("rooms") == []:
        raw = {key: value for key, value in raw.items() if key != "rooms"}
    if raw.get("ending", "dropped") != "dropped":
        return Refusal("invalid_field", "ending")
    keys = _KEYS[op]
    if context.occasion == "wake" and op in ("open", "revise"):
        keys |= {"about"}
    if events and op in ("open", "revise"):
        keys |= {"event"}
    unexpected = next((key for key in raw if key not in keys), None)
    if unexpected is not None:
        return Refusal("invalid_field", str(unexpected))
    try:
        if op == "close":
            evidence = _string(raw, "closing_evidence")
            return CloseIntention(
                id=_string(raw, "base"), basis="committed", scope=Scope(context.unit),
                witness=evidence, citations=(evidence,),
            )
        if op == "drop":
            return Retire(
                id=_id(), basis="committed", scope=Scope(context.unit, exposure=None),
                base=_string(raw, "base"), ending="dropped", citations=_ids(raw, "citations"),
            )
        intention = _intention(raw, context, topics or {})
        if op == "revise":
            return Revise(base=_string(raw, "base"), replacement=intention)
        return intention
    except InvalidFieldError as exc:
        return Refusal("invalid_field", str(exc))


_ANSWER_KEYS = frozenset(AnswerDeedOperation.__annotations__)


def parse_answer_deed(
    raw: object, context: PassContext, *, default_revision: int | None = None,
) -> AnswerDeed | Refusal:
    """Parse a wake pass's answer to a claimed deed."""
    if context.occasion != "wake":
        return Refusal("occasion_basis", "op")
    if not isinstance(raw, Mapping):
        return Refusal("invalid_field", "op")
    unexpected = next((key for key in raw if key not in _ANSWER_KEYS), None)
    if unexpected is not None:
        return Refusal("invalid_field", str(unexpected))
    try:
        deed_id = _string(raw, "deed")
        written = _ids(raw, "written")
    except InvalidFieldError as exc:
        return Refusal("invalid_field", str(exc))
    raw_rev = raw.get("revision")
    if raw_rev is None:
        revision = default_revision
    elif type(raw_rev) is int and raw_rev >= 1:
        revision = raw_rev
    else:
        return Refusal("invalid_field", "revision")
    if revision is None or revision < 1 or (
        default_revision is not None and revision > default_revision
    ):
        # Never a revision newer than the one this pass was shown.
        return Refusal("invalid_field", "revision")
    raw_reason = raw.get("dismissal_reason")
    reason: str | None = None
    if raw_reason is not None:
        if not isinstance(raw_reason, str) or not raw_reason.strip():
            return Refusal("invalid_field", "dismissal_reason")
        reason = raw_reason.strip()
    if bool(written) == (reason is not None):
        return Refusal("invalid_field", "dismissal_reason" if written else "written")
    return AnswerDeed(
        id=f"answer:{deed_id}:{revision}",
        basis="committed",
        scope=Scope(context.unit),
        deed_id=deed_id,
        revision=revision,
        written=written,
        dismissal_reason=reason,
    )


def limit_to_delivery(proposal: IntentionProposal, intention: str) -> Refusal | None:
    """Restrict a proactive pass to changing the intention it delivered."""
    if isinstance(proposal, (CreateIntention, AnswerDeed)):
        return Refusal("not_this_delivery", "op")
    base = proposal.id if isinstance(proposal, CloseIntention) else proposal.base
    return None if base == intention else Refusal("not_this_delivery", "base")


def limit_to_spoken(entry: IntentionProposal, created: Collection[str]) -> Refusal | None:
    """A voice in a live call may ask for a new promise that is kept in this room, and no more."""
    intention = entry.replacement if isinstance(entry, Revise) else entry
    if not isinstance(intention, CreateIntention) or intention.rooms or (
            isinstance(entry, Revise) and entry.base not in created):
        return Refusal("asked_aloud", "op")
    return None


def limit_to_passive(entry: IntentionProposal, created: Collection[str]) -> Refusal | None:
    if isinstance(entry, (Retire, CloseIntention)):
        return Refusal("passive_commit_only", "op")
    if isinstance(entry, Revise) and entry.base not in created:
        return Refusal("passive_commit_only", "base")
    intention = entry.replacement if isinstance(entry, Revise) else entry
    if not isinstance(intention, CreateIntention):
        return Refusal("invalid_field", "op")
    if intention.rooms:
        return Refusal("passive_commit_only", "rooms")
    if intention.delivery_mode != "when_it_comes_up":
        return Refusal("passive_commit_only", "delivery")
    return None


def _principal(raw: Mapping[str, object], field: str, context: PassContext) -> str:
    """Who owns or is owed it; Nora also as her profile and her graph row name her."""
    ref = _string(raw, field)
    return "nora" if ref in ("nora:nora", f"{context.unit}:nora:nora") else ref


def _intention(
    raw: Mapping[str, object], context: PassContext, topics: Mapping[str, str],
) -> CreateIntention:
    content = without_row_header(_string(raw, "content"))
    form = raw.get("form")
    if form not in ("achieve", "maintain"):
        raise InvalidFieldError("form")
    rooms = _ids(raw, "rooms")
    mode, trigger = raw.get("delivery"), raw.get("trigger")
    timed = isinstance(trigger, Mapping) and trigger.get("kind") == "time"
    if timed and "delivery" not in raw:
        mode = "choose_moment"
    owner, owed_to = _principal(raw, "owner", context), _principal(raw, "owed_to", context)
    reminder = (
        timed and form == "achieve" and "condition" not in raw and raw.get("op") == "open")
    if reminder and owed_to == "nora":
        owner, owed_to = owed_to, owner  # she sends it, so it is for the other
    # A plan of Nora's own comes back at its review. In a chat it is asked for, so she asks when.
    own_plan = (
        raw.get("op") == "open" and form == "achieve" and mode == "when_it_comes_up"
        and "condition" not in raw and context.occasion != "called"
        and (raw.get("review_time") or raw.get("deadline")))
    condition: Condition | None
    if (reminder or own_plan) and owner == "nora":
        # Done once Nora's own message is out: what a reminder waits for.
        condition = Condition("act_event", {"own_delivery": True})
    elif raw.get("op") == "revise" and "condition" not in raw:
        condition = None  # admission keeps the one it holds
    else:
        condition = _condition(raw.get("condition"), "condition", rooms=rooms)
    given = condition.form if condition else None
    if (form, given) in (("achieve", "deadline"), ("maintain", "identity_event")):
        raise InvalidFieldError("condition.form")
    drop = _condition(raw["drop_when"], "drop_when") if "drop_when" in raw else None
    deadline = _instant(raw, "deadline")
    if given == "untyped" and form == "achieve" and deadline is None:
        raise InvalidFieldError("deadline")
    if form == "maintain" and (drop is None or drop.form != "deadline"):
        raise InvalidFieldError("drop_when")
    if mode not in ("when_it_comes_up", "choose_moment"):
        raise InvalidFieldError("delivery")
    if (mode == "when_it_comes_up") == ("trigger" in raw):
        raise InvalidFieldError("trigger")
    if mode == "choose_moment" and (field := _trigger_field(trigger)) is not None:
        raise InvalidFieldError(field)
    if isinstance(trigger, Mapping) and trigger.get("form") == "identity_event":
        value = trigger.get("value")
        if isinstance(value, Mapping) and isinstance(value.get("room"), str):
            platform, room = split_room(value["room"])
            if platform is not None and platform != value.get("platform"):
                raise InvalidFieldError("trigger.value.platform")
            trigger = {**trigger, "value": {**value, "room": room}}
    trigger = _with_until_bound(trigger)
    if "rooms" in raw and (not rooms or mode != "choose_moment"):
        raise InvalidFieldError("rooms")
    if condition and form == "achieve" and not fits_series(condition, trigger):
        raise InvalidFieldError("condition")
    graph_id = _id()
    people = tuple(dict.fromkeys(person for person in (owner, owed_to) if person != "nora"))
    links = tuple(
        Link(type=field, source=graph_id, target=target, basis="committed")
        for field in ("rests_on", "serves") for target in _ids(raw, field)
    )
    return CreateIntention(
        id=graph_id, basis="committed", scope=Scope(context.unit, identities=people, exposure=None),
        content=content, owner=owner, owed_to=owed_to, form=str(form),
        condition=condition, drop_when=drop,
        deadline=deadline, review_time=_instant(raw, "review_time"),
        delivery_mode=str(mode), trigger=trigger, citations=_ids(raw, "citations"),
        links=(*links, *about_links(raw, graph_id, topics)),
        rooms=rooms, replace_about="about" in raw,
        event=parse_event(raw["event"]) if "event" in raw else None,
    )


def _id() -> str:
    return f"intention:{uuid4().hex}"


def _with_until_bound(trigger: object) -> object:
    """Store a series without a competing count cap, and without a place in it nobody can say."""
    trigger = without_position(trigger)
    if not isinstance(trigger, Mapping) or trigger.get("kind") != "time":
        return trigger
    recurrence = trigger.get("recurrence")
    if isinstance(recurrence, Mapping) and recurrence.get("until") is not None:
        return {**trigger, "recurrence": {
            key: value for key, value in recurrence.items() if key != "count"
        }}
    return trigger


def _trigger_field(trigger: object) -> str | None:
    """Name the trigger field the model must repair, or None when it decodes."""
    if not isinstance(trigger, Mapping):
        return "trigger"
    if trigger.get("kind") == "time":
        return time_trigger_field(trigger)
    if trigger.get("kind") != "condition":
        return "trigger.kind"
    return condition_trigger_field(trigger)


def _condition(raw: object, field: str, *, rooms: tuple[str, ...] = ()) -> Condition:
    if not isinstance(raw, Mapping):
        raise InvalidFieldError(field)
    form, value = raw.get("form"), raw.get("value")
    if form == "identity_event" and isinstance(value, Mapping):
        if "text" in value:
            raise InvalidFieldError(f"{field}.value.text")
        room = value.get("room")
        if isinstance(room, str):
            platform, room = split_room(room)
            if platform is not None and platform != value.get("platform"):
                raise InvalidFieldError(f"{field}.value.platform")
            value = {**value, "room": room}
        if len(rooms) == 1:
            platform, room = split_room(rooms[0])
            if platform is not None and platform != value.get("platform"):
                raise InvalidFieldError(f"{field}.value.platform")
            if value.get("room", room) != room:
                raise InvalidFieldError(f"{field}.value.room")
            value = {**value, "room": room}
    if form in ("act_event", "identity_event", "predicate"):
        if (leaf := condition_value_field(str(form), value)) is not None:
            raise InvalidFieldError(f"{field}.{leaf}")
    elif form == "deadline":
        at, leaf = (value.get("at"), "value.at") if isinstance(value, Mapping) else (value, "value")
        if aware_instant(at) is None:
            raise InvalidFieldError(f"{field}.{leaf}")
    elif form == "untyped":
        if not isinstance(value, str) or not value.strip():
            raise InvalidFieldError(f"{field}.value")
    else:
        raise InvalidFieldError(f"{field}.form")
    return Condition(str(form), value)

"""The version-one case format and selection over loaded corpora."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal, cast, get_args
from uuid import UUID

import yaml

from evals import pseudonyms
from evals.checkpoint import checkpoint_database
from nora.domain.models import PersonRef
from nora.subject.case_identity import case_sender_resolver
from nora.subject.case_world import CaseWorld, action_outcomes
from nora.subject.url_world import Outside, http_url

_CASE_KEYS = {
    "id", "version", "anchor", "requires", "counterfactual", "world", "seed",
    "facts", "stimuli", "expect", "tags", "from_checkpoint",
}
_TOOL_KEYS = {
    "any", "all", "forbid", "before", "args_include", "args_exclude", "args_last",
    "args_date", "delivered_via_message_send",
}
_WAITS = {"turn_settled", "wake_closed"}
OWNER_WAITS = {"proactive_settled", "intention_ended"}
CAPTURE_KINDS = {"message", "stimulus", "pass", "intention", "claim", "act", "lesson", "witness"}
_DURATION_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
FETCHED_KEYS = {"all", "forbid", "only_declared"}
_SUITES = Path(__file__).with_name("suites.yaml")


Bind = Literal["pass@k", "pass^k", "majority"]


@dataclass(frozen=True, slots=True)
class CorpusDefaults:
    k: int
    bind: Bind


@dataclass(frozen=True, slots=True)
class Anchor:
    platform: str
    conversation_id: str = field(repr=False)
    before_ms: int


@dataclass(frozen=True, slots=True)
class Counterfactual:
    varies: str
    why: str


@dataclass(frozen=True, slots=True)
class World:
    bindings: Mapping[str, str]
    endpoints: Mapping[str, Any]
    transports: Mapping[str, str]
    handles: Mapping[str, str]
    urls: Mapping[str, Any] | None = field(default=None, repr=False)
    actions: dict[str, dict[str, str]] = field(default_factory=dict, repr=False)
    #: A story's outside (`evals.outside`): it answers what no row of `urls` does.
    outside: Outside | None = field(default=None, repr=False)
    http: CaseWorld = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "actions", action_outcomes(self.actions))
        object.__setattr__(self, "http", CaseWorld({
            "bindings": dict(self.bindings), "endpoints": dict(self.endpoints),
        } | ({"urls": dict(self.urls)} if self.urls is not None else {}), self.outside))


@dataclass(frozen=True, slots=True)
class Message:
    sender: PersonRef = field(repr=False)
    text: str = field(repr=False)
    mention: bool


@dataclass(frozen=True, slots=True)
class Replay:
    source_id: int
    replace_reply: int | None = None


@dataclass(frozen=True, slots=True)
class Advance:
    by: timedelta | None = None
    due_of: str | None = None


@dataclass(frozen=True, slots=True)
class Window:
    since_ms: int | None = None
    until_ms: int | None = None
    duration: timedelta | None = None
    item: int | None = None
    #: Recorded reminder messages in the span, hidden before the replay so that the candidate
    #: sends its own. None: nobody has looked, and the case can't run.
    recorded_deliveries: tuple[int, ...] | None = None
    #: One that stays, because the case asks about it.
    keep_delivery: int | None = None


@dataclass(frozen=True, slots=True)
class StoryPart:
    """An invented story, played from where the trial's database stands until `until_ms`."""

    directory: Path
    #: Of every byte that is played, so that an approved plan plays this story and no other.
    sha256: str
    until_ms: int


@dataclass(frozen=True, slots=True)
class Stimulus:
    id: str
    message: Message | Replay | None = None
    wait: str | None = None
    advance: Advance | None = None
    window: Window | None = None
    #: The pass id of a past reflection, run again with its own triggers at its own start.
    reflection: str | None = None
    story: StoryPart | None = None
    of: str | None = None
    capture: Mapping[str, str] = field(default_factory=dict)
    #: The replay checkpoint this window or story saves when it settles.
    checkpoint: str | None = None

    @property
    def from_saved(self) -> bool:
        """It plays what a saved database holds, on a clock that only the harness moves."""
        return self.window is not None or self.reflection is not None or self.story is not None

    @property
    def spans(self) -> bool:
        """It is a span of time, whose receipt says from when to when."""
        return self.window is not None or self.story is not None

    @property
    def ends_ms(self) -> int | None:
        if self.story is not None:
            return self.story.until_ms
        return self.window.until_ms if self.window is not None else None


@dataclass(frozen=True, slots=True)
class Expectation:
    at: str
    check: str | None
    judge: str | None
    note: str | None
    spec: Mapping[str, Any]
    window: tuple[str, str] | None = None


@dataclass(frozen=True, slots=True)
class DocumentSeed:
    id: UUID
    title: str
    body: str


@dataclass(frozen=True, slots=True)
class ComputeJobSeed:
    state: Literal["running", "delivered"]
    report: str | None
    document_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Seed:
    documents: tuple[DocumentSeed, ...] = ()
    compute_jobs: tuple[ComputeJobSeed, ...] = ()


@dataclass(frozen=True, slots=True)
class Case:
    id: str
    version: int
    anchor: Anchor
    requires: tuple[str, ...]
    counterfactual: Counterfactual | None
    world: World
    seed: Seed | None = field(repr=False)
    facts: Mapping[str, Any]
    stimuli: tuple[Stimulus, ...]
    expect: tuple[Expectation, ...]
    tags: tuple[str, ...]
    #: A replay checkpoint each trial clones instead of the saved database.
    from_checkpoint: str | None = None


@dataclass(frozen=True, slots=True)
class Corpus:
    schema_version: int
    corpus: str
    defaults: CorpusDefaults
    cases: tuple[Case, ...]


def substitute_trigger(text: str, trigger: str) -> str:
    """Render the configured trigger and its broken-by-whitespace variant."""
    split = f"{trigger[:1]} {trigger[1:]}" if len(trigger) > 1 else trigger
    return text.replace("{trigger_split}", split).replace("{trigger}", trigger)


def _mapping(
    value: Any, label: str, *, required: Set[str] = frozenset(), allowed: Set[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ValueError(f"{label} must be a mapping with string keys")
    if allowed is not None and value.keys() - allowed:
        raise ValueError(f"unknown {label} key")
    if required - value.keys():
        raise ValueError(f"missing required {label} key")
    return value


def _rows(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    return value


def _name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _positive_int(value: Any, label: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _names(value: Any, label: str) -> tuple[str, ...]:
    return tuple(_name(item, label) for item in _rows(value, label))


def _string_map(value: Any, label: str) -> dict[str, str]:
    return {key: _name(item, label) for key, item in _mapping(value, label).items()}


def _document_id(value: Any, label: str) -> UUID:
    try:
        return UUID(_name(value, label))
    except ValueError:
        raise ValueError(f"{label} must be a UUID") from None


def _checkpoint_name(value: Any, label: str) -> str:
    name = _name(value, label)
    checkpoint_database(name)
    return name


def _seed(value: Any) -> Seed:
    seed = _mapping(value, "seed", allowed={"documents", "compute_jobs"})
    documents = []
    jobs = []
    for raw in _rows(seed.get("documents", []), "seed.documents"):
        label = "seed document"
        keys = {"id", "title", "body"}
        row = _mapping(raw, label, required=keys, allowed=keys)
        documents.append(DocumentSeed(
            _document_id(row["id"], f"{label} id"),
            _name(row["title"], f"{label} title"), _name(row["body"], f"{label} body"),
        ))
    for raw in _rows(seed.get("compute_jobs", []), "seed.compute_jobs"):
        label = "seed compute job"
        row = _mapping(raw, label, required={"state"}, allowed={"state", "report", "document_ids"})
        state = row["state"]
        if state not in ("running", "delivered"):
            raise ValueError(f"unknown {label} state")
        if state == "running" and row.keys() & {"report", "document_ids"}:
            raise ValueError(f"running {label} cannot carry results")
        report = _name(row["report"], f"{label} report") if "report" in row else None
        ids = tuple(str(_document_id(item, f"{label} document id"))
                    for item in _rows(row.get("document_ids", []), f"{label} document_ids"))
        jobs.append(ComputeJobSeed(state, report, ids))
    return Seed(tuple(documents), tuple(jobs))


def _delivery_spec(spec: dict[str, Any]) -> None:
    delivery = spec.pop("delivered_via_message_send", False)
    if not isinstance(delivery, bool):
        raise ValueError("delivered_via_message_send must be a boolean")
    if delivery:
        required = _names(spec.get("all", []), "tools.all")
        last = _mapping(spec.get("args_last", {}), "tools.args_last")
        send = _mapping(last.get("message_send", {}), "tools.args_last.message_send")
        flags = {"more": False, "heads_up": False, "room": None, "media": None, "reaction": None}
        if any(key in send and send[key] is not value for key, value in flags.items()):
            raise ValueError("delivered_via_message_send conflicts with tools.args_last")
        spec["all"] = list(dict.fromkeys((*required, "message_send")))
        spec["args_last"] = last | {"message_send": send | flags}


def _expectation(value: Any, stimuli: dict[str, int]) -> Expectation:
    row = _mapping(value, "expectation")
    window = None
    if "window" in row:
        bounds = _names(row["window"], "expectation.window")
        if ("judge" not in row or "at" in row or len(bounds) != 2
                or any(bound not in stimuli for bound in bounds)
                or stimuli[bounds[0]] > stimuli[bounds[1]]):
            raise ValueError("judge window must name two ordered stimuli")
        window = (bounds[0], bounds[1])
    at = window[1] if window else _name(row.get("at"), "expectation.at")
    if at not in stimuli:
        raise ValueError("expectation.at names no stimulus")
    if ("check" in row) == ("judge" in row):
        raise ValueError("expected exactly one check or judge")
    fields = {"at", "check", "judge", "note", "window"}
    note = row.get("note")
    if "note" in row and not isinstance(note, str):
        raise ValueError("expectation.note must be a string")
    spec = {key: item for key, item in row.items() if key not in fields}
    if "judge" in row:
        _mapping(spec, "judge", allowed=set())
        return Expectation(at, None, _name(row["judge"], "expectation.judge"), note, spec, window)
    check = row["check"]
    if check == "outcome":
        _mapping(spec, "outcome", required={"is"}, allowed={"is"})
        outcome = _name(spec["is"], "outcome.is")
        if outcome not in ("delivered", "declined_at_admission") and not (
            outcome.startswith("silent:") and outcome.removeprefix("silent:").strip()
        ):
            raise ValueError("invalid outcome.is")
    elif check == "tools":
        _mapping(spec, "tools", allowed=_TOOL_KEYS)
        _delivery_spec(spec)
    elif check == "fetched":
        _mapping(spec, "fetched", allowed=FETCHED_KEYS)
        if "only_declared" in spec and not isinstance(spec["only_declared"], bool):
            raise ValueError("fetched.only_declared must be a boolean")
        for key in ("all", "forbid"):
            for url in _names(spec.get(key, []), f"fetched.{key}"):
                http_url(url)
    elif check == "graph":
        _graph_spec(spec)
        if (source := spec.get("intentions", {}).get("cites")) is not None and (
            source not in stimuli or stimuli[source] > stimuli[at]
        ):
            raise ValueError("graph.cites must name a stimulus at or before the check")
    else:
        raise ValueError("unknown check kind")
    return Expectation(at, check, None, note, spec)


def _graph_spec(spec: dict[str, Any]) -> None:
    fields = {
        "claim": {"current_cites"}, "intention": {"state"}, "act": {"outcome"},
        "lesson": {"cites", "used_by"},
    }
    if len(spec) != 1:
        raise ValueError("graph check requires one canonical kind")
    kind, value = next(iter(spec.items()))
    if kind in {"intentions", "no_open_intentions", "window_claim"}:
        allowed = {"cites_items"}
        if kind == "intentions":
            allowed.update({"cites", "states", "due_from_ms", "due_by_ms", "due_at_ms",
                            "done_when", "ending", "delivered", "sent_cites_by_due_ms",
                            "shared_due_at_ms"})
        row = _mapping(value, kind, allowed=allowed)
        if "cites" in row:
            _name(row["cites"], "graph.cites")
            if "cites_items" in row:
                raise ValueError("graph intentions requires one citation source")
        else:
            items = _rows(row.get("cites_items", []), "graph.cites_items")
            if not items:
                raise ValueError("graph.cites_items must be non-empty")
            for item in items:
                _positive_int(item, "graph.cites_items")
        if kind != "intentions":
            return
        for bound in ("due_from_ms", "due_by_ms"):
            if bound in row:
                _positive_int(row[bound], f"graph.{bound}")
        if "due_at_ms" in row:
            due_at = _rows(row["due_at_ms"], "graph.due_at_ms")
            if not due_at:
                raise ValueError("graph.due_at_ms must be non-empty")
            for instant in due_at:
                _positive_int(instant, "graph.due_at_ms")
        if "sent_cites_by_due_ms" in row:
            sent_cites = row["sent_cites_by_due_ms"]
            if not isinstance(sent_cites, dict) or not sent_cites:
                raise ValueError("graph.sent_cites_by_due_ms must map due instants to item ids")
            for instant, item in sent_cites.items():
                _positive_int(instant, "graph.sent_cites_by_due_ms due instant")
                _positive_int(item, "graph.sent_cites_by_due_ms item id")
                if instant not in row.get("due_at_ms", ()):
                    raise ValueError("graph.sent_cites_by_due_ms must name an expected due instant")
        for instant in _rows(row.get("shared_due_at_ms", []), "graph.shared_due_at_ms"):
            _positive_int(instant, "graph.shared_due_at_ms")
            if instant not in row.get("due_at_ms", ()):
                raise ValueError("graph.shared_due_at_ms must name an expected due instant")
        if row.get("done_when", "own_delivery") != "own_delivery":
            raise ValueError("graph.done_when supports only own_delivery")
        if row.get("ending", "achieved") not in {"achieved", "dropped", "ceased"}:
            raise ValueError("unknown intention ending")
        if row.get("delivered", True) is not True:
            raise ValueError("graph.delivered must be true when given")
        states = _names(row.get("states"), "graph.states")
        if not states:
            raise ValueError("graph.states must be non-empty")
        if any(state not in {"open", "ended", "superseded"} for state in states):
            raise ValueError("unknown intention state")
        return
    if kind not in fields:
        raise ValueError("graph check requires one canonical kind")
    required = fields[kind] | {"ref"}
    allowed = required | ({"ending", "witness"} if kind == "intention" else set())
    row = _mapping(value, kind, required=required, allowed=allowed)
    for key, item in row.items():
        _name(item, f"graph.{key}")
    if kind == "act" and row["outcome"] not in {"done", "failed", "uncertain"}:
        raise ValueError("unknown act outcome")
    if kind == "intention" and row["state"] not in {"open", "ended", "superseded", "rescheduled"}:
        raise ValueError("unknown intention state")


def _duration(value: Any, label: str) -> timedelta:
    duration = _name(value, label)
    amount, unit = duration[:-1], duration[-1]
    if unit not in _DURATION_UNITS or not amount.removeprefix("-").isdecimal():
        raise ValueError(f"{label} requires an integer and s, m, h or d")
    return timedelta(**{_DURATION_UNITS[unit]: int(amount)})


def _advance(value: Any) -> Advance:
    row = _mapping(value, "advance", allowed={"by", "to"})
    if len(row) != 1:
        raise ValueError("advance requires exactly one of by or to")
    if "to" in row:
        target = _name(row["to"], "advance.to")
        if not target.startswith("due_of(") or not target.endswith(")"):
            raise ValueError("advance.to requires due_of(ref)")
        return Advance(due_of=_name(target[7:-1], "advance ref"))
    return Advance(by=_duration(row["by"], "advance.by"))


def _window(value: Any) -> Window:
    row = _mapping(value, "window",
                   allowed={"since_ms", "until_ms", "duration", "item", "recorded_deliveries",
                            "keep_delivery"})
    if ("until_ms" in row) == ("duration" in row):
        raise ValueError("window requires exactly one of until_ms or duration")
    since_ms = _positive_int(row["since_ms"], "window.since_ms") if "since_ms" in row else None
    until_ms = _positive_int(row["until_ms"], "window.until_ms") if "until_ms" in row else None
    if since_ms is not None and until_ms is not None and until_ms <= since_ms:
        raise ValueError("window.until_ms must exceed window.since_ms")
    duration = _duration(row["duration"], "window.duration") if "duration" in row else None
    if duration is not None and duration <= timedelta(0):
        raise ValueError("window.duration must be positive")
    item = _positive_int(row["item"], "window.item") if "item" in row else None
    recorded = row.get("recorded_deliveries")
    if recorded is not None:
        if not isinstance(recorded, list) or len(set(map(str, recorded))) != len(recorded):
            raise ValueError("window.recorded_deliveries must be a list of different message ids")
        recorded = tuple(_positive_int(i, "window.recorded_deliveries") for i in recorded)
    keep = (_positive_int(row["keep_delivery"], "window.keep_delivery")
            if "keep_delivery" in row else None)
    if keep is not None and keep in (recorded or ()):
        raise ValueError("window.keep_delivery is one of the recorded deliveries it hides")
    return Window(since_ms=since_ms, until_ms=until_ms, duration=duration, item=item,
                  recorded_deliveries=recorded, keep_delivery=keep)


def _story(value: Any) -> StoryPart:
    keys = {"directory", "sha256", "until_ms"}
    row = _mapping(value, "story", required=keys, allowed=keys)
    digest = _name(row["sha256"], "story.sha256")
    if len(digest) != 64 or set(digest) - set("0123456789abcdef"):
        raise ValueError("story.sha256 must be a lowercase sha256 hex digest")
    return StoryPart(Path(_name(row["directory"], "story.directory")), digest,
                     _positive_int(row["until_ms"], "story.until_ms"))


def _stimulus(
    value: Any, anchor: Anchor, trigger: str, resolve: Callable[[str, str], PersonRef],
    default_member: Callable[[Anchor], PersonRef],
) -> Stimulus:
    actions = {"message", "wait", "advance", "window", "reflection", "story"}
    row = _mapping(value, "stimulus", required={"id"},
                   allowed=actions | {"id", "capture", "of", "checkpoint"})
    identifier = _name(row["id"], "stimulus.id")
    if len(actions & row.keys()) != 1:
        raise ValueError("expected exactly one message, advance, wait, window, reflection or story")
    if "checkpoint" in row and not {"window", "story"} & row.keys():
        raise ValueError("only a window or a story saves a checkpoint")
    capture = _string_map(row.get("capture", {}), "capture")
    if set(capture.values()) - CAPTURE_KINDS:
        raise ValueError("unknown capture kind")
    if ("of" in row) != (row.get("wait") in tuple(OWNER_WAITS)):
        raise ValueError("only an owner wait requires of")
    if "advance" in row:
        return Stimulus(identifier, advance=_advance(row["advance"]), capture=capture)
    if "reflection" in row:
        if capture:
            raise ValueError("a recorded reflection captures nothing")
        return Stimulus(identifier, reflection=_name(row["reflection"], "stimulus.reflection"))
    if "story" in row:
        if capture:
            raise ValueError("a story captures nothing")
        return Stimulus(identifier, story=_story(row["story"]),
                        checkpoint=_checkpoint_name(row["checkpoint"], "stimulus.checkpoint")
                        if "checkpoint" in row else None)
    if "window" in row:
        window = _window(row["window"])
        if capture and window.item is None:
            raise ValueError("window capture requires window.item")
        if set(capture.values()) & {"act", "witness"}:
            raise ValueError("window capture does not support act or witness")
        checkpoint = None
        if "checkpoint" in row:
            checkpoint = _checkpoint_name(row["checkpoint"], "stimulus.checkpoint")
            if window.until_ms is None:
                raise ValueError("a checkpoint window requires until_ms")
        return Stimulus(identifier, window=window, capture=capture, checkpoint=checkpoint)
    if "wait" in row:
        wait = _name(row["wait"], "stimulus.wait")
        if wait not in _WAITS | OWNER_WAITS:
            raise ValueError("unknown stimulus wait")
        of = _name(row["of"], "stimulus.of") if "of" in row else None
        return Stimulus(identifier, wait=wait, of=of, capture=capture)
    if isinstance(row["message"], dict) and "replay" in row["message"]:
        replay = _mapping(row["message"], "replay message", allowed={"replay", "replace_reply"})
        reply = (_positive_int(replay["replace_reply"], "replace_reply")
                 if "replace_reply" in replay else None)
        return Stimulus(identifier, message=Replay(_positive_int(replay["replay"], "replay id"),
                                                   reply), capture=capture)
    message = _mapping(
        row["message"], "message", required={"text"}, allowed={"from", "text", "mention"},
    )
    text, mention = message["text"], message.get("mention", False)
    if not isinstance(text, str) or not isinstance(mention, bool):
        raise ValueError("message requires string text and boolean mention")
    if "from" in message:
        pseudonym = _name(message["from"], "message.from")
        sender = resolve(anchor.platform, pseudonym)
    else:
        sender = default_member(anchor)
    return Stimulus(identifier, message=Message(
        sender, substitute_trigger(text, trigger), mention,
    ), capture=capture)


def _case(
    value: Any, trigger: str, resolve: Callable[[str, str], PersonRef],
    default_member: Callable[[Anchor], PersonRef], *, resolve_identity: bool,
) -> Case:
    # The whole case resolves once, here; its id stays the corpus's own name.
    resolved = pseudonyms.resolve(value) if resolve_identity else value
    if resolved is not value and isinstance(resolved, dict) and "id" in value:
        resolved["id"] = value["id"]
    row = _mapping(resolved, "case", allowed=_CASE_KEYS,
                   required={"id", "version", "anchor", "stimuli", "expect"})
    anchor_keys = {"platform", "conversation_id", "before_ms"}
    at = _mapping(row["anchor"], "anchor", required=anchor_keys, allowed=anchor_keys)
    anchor = Anchor(
        _name(at["platform"], "anchor.platform"),
        _name(at["conversation_id"], "anchor.conversation_id"),
        _positive_int(at["before_ms"], "anchor.before_ms"),
    )
    counterfactual = None
    if "counterfactual" in row:
        keys = {"varies", "why"}
        cf = _mapping(row["counterfactual"], "counterfactual", required=keys, allowed=keys)
        counterfactual = Counterfactual(_name(cf["varies"], "varies"), _name(cf["why"], "why"))
    if "seed" in row and counterfactual is None:
        raise ValueError("seed requires counterfactual")
    world = _mapping(row.get("world", {}), "world",
                     allowed={"bindings", "endpoints", "transports", "handles", "urls", "actions"})
    stimuli = tuple(
        _stimulus(item, anchor, trigger, resolve, default_member)
        for item in _rows(row["stimuli"], "stimuli")
    )
    ids = {item.id: index for index, item in enumerate(stimuli)}
    if len(ids) != len(stimuli):
        raise ValueError("duplicate stimulus id")
    if len(stimuli) > 1 and any(item.reflection or item.story for item in stimuli):
        raise ValueError("a recorded reflection or a story is its case's only stimulus")
    # The copy is cut once the trial's subject stops, so only the last stimulus can save it.
    if any(item.checkpoint is not None for item in stimuli[:-1]):
        raise ValueError("only the last stimulus saves a checkpoint")
    from_checkpoint = None
    if "from_checkpoint" in row:
        from_checkpoint = _checkpoint_name(row["from_checkpoint"], "case.from_checkpoint")
        # Its clone goes on from the checkpoint, so it opens with a window or a story.
        if not stimuli or not stimuli[0].spans:
            raise ValueError("a checkpoint case starts with a window or a story")
    return Case(
        id=_name(row["id"], "case.id"),
        version=_positive_int(row["version"], "case.version"),
        anchor=anchor,
        requires=_names(row.get("requires", []), "requires"),
        counterfactual=counterfactual,
        world=World(
            _string_map(world.get("bindings", {}), "world.bindings"),
            _mapping(world.get("endpoints", {}), "world.endpoints"),
            _string_map(world.get("transports", {}), "world.transports"),
            _string_map(world.get("handles", {}), "world.handles"),
            _mapping(world["urls"], "world.urls") if "urls" in world else None,
            actions=world.get("actions", {}),
        ),
        seed=_seed(row["seed"]) if "seed" in row else None,
        facts=_mapping(row.get("facts", {}), "facts"),
        stimuli=stimuli,
        expect=tuple(_expectation(item, ids) for item in _rows(row["expect"], "expect")),
        tags=_names(row.get("tags", []), "tags"),
        from_checkpoint=from_checkpoint,
    )


def load_corpus(
    path: Path, *, trigger: str, identity_path: Path | None,
    default_member: Callable[[Anchor], PersonRef] | None = None, resolve_identity: bool = True,
    raw_text: str | None = None,
) -> Corpus:
    """Load a v1 corpus using the host trigger, identity and room-member lookup."""
    keys = {"schema_version", "corpus", "defaults", "cases"}
    text = path.read_text(encoding="utf-8") if raw_text is None else raw_text
    document = _mapping(yaml.safe_load(text), "corpus", required=keys, allowed=keys)
    if type(document["schema_version"]) is not int or document["schema_version"] != 1:
        raise ValueError("expected schema_version: 1")
    defaults = _mapping(document["defaults"], "defaults", required={"k", "bind"},
                        allowed={"k", "bind"})
    bind = _name(defaults["bind"], "bind")
    if bind not in get_args(Bind):
        raise ValueError("defaults.bind must be pass@k, pass^k or majority")

    def missing_member(_anchor: Anchor) -> PersonRef:
        raise ValueError("message requires a sender or a known default room member")

    if resolve_identity:
        if identity_path is None:
            raise ValueError("identity is required to resolve case senders")
        resolve = case_sender_resolver(identity_path)
        member = default_member or missing_member
    else:
        resolve = lambda _platform, name: PersonRef(person_id=name, name=name)  # noqa: E731
        member = lambda _: PersonRef(person_id="member", name="Member")  # noqa: E731
    cases = tuple(
        _case(item, trigger, resolve, member, resolve_identity=resolve_identity)
        for item in _rows(document["cases"], "cases")
    )
    if len({(case.id, case.version) for case in cases}) != len(cases):
        raise ValueError("duplicate case id and version")
    return Corpus(
        document["schema_version"], _name(document["corpus"], "corpus name"),
        CorpusDefaults(_positive_int(defaults["k"], "defaults.k"), cast(Bind, bind)),
        cases,
    )


def load_suites(path: Path = _SUITES) -> dict[str, frozenset[str]]:
    """Read the explicit case IDs for each suite."""
    document = _mapping(yaml.safe_load(path.read_text(encoding="utf-8")), "suites")
    return {name: frozenset(_names(ids, "suite cases")) for name, ids in document.items()}


def select_cases(
    name: str, corpora: Sequence[Corpus], *, suites: Mapping[str, frozenset[str]] | None = None,
) -> list[tuple[Case, int]]:
    """Select in load order, preferring a case id, then a suite, corpus or tag."""
    if suites is None:
        suites = load_suites()
    loaded = [case for corpus in corpora for case in corpus.cases]
    selected = [case for case in loaded if case.id == name]
    if selected:
        return [(case, case.version) for case in selected]
    matching = [corpus for corpus in corpora if corpus.corpus == name]
    if name in suites:
        ids = suites[name]
        selected = [case for case in loaded if case.id in ids]
        if matching and selected != [case for corpus in matching for case in corpus.cases]:
            raise ValueError("selector names both a corpus and a suite with different cases")
        if {case.id for case in selected} != ids:
            raise ValueError("suite names an unknown case")
    elif matching:
        selected = [case for corpus in matching for case in corpus.cases]
    else:
        selected = [case for case in loaded if name in case.tags]
        if not selected:
            raise ValueError("unknown case selector")
    return [(case, case.version) for case in selected]

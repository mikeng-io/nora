"""The version-one case format and selection over loaded corpora."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast, get_args
from uuid import UUID

import yaml

from evals import pseudonyms
from nora.domain.models import PersonRef
from nora.subject.case_identity import case_sender_resolver
from nora.subject.case_world import CaseWorld, action_outcomes
from nora.subject.url_world import http_url

_CASE_KEYS = {
    "id", "version", "anchor", "requires", "counterfactual", "world", "seed",
    "facts", "stimuli", "expect", "tags",
}
_TOOL_KEYS = {
    "any", "all", "forbid", "before", "args_include", "args_exclude", "args_last",
    "args_date", "delivered_via_send_reply",
}
_WAITS = {"turn_settled", "wake_closed"}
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
    http: CaseWorld = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "actions", action_outcomes(self.actions))
        object.__setattr__(self, "http", CaseWorld({
            "bindings": dict(self.bindings), "endpoints": dict(self.endpoints),
        } | ({"urls": dict(self.urls)} if self.urls is not None else {})))


@dataclass(frozen=True, slots=True)
class Message:
    sender: PersonRef = field(repr=False)
    text: str = field(repr=False)
    mention: bool


@dataclass(frozen=True, slots=True)
class Stimulus:
    id: str
    message: Message | None = None
    wait: str | None = None


@dataclass(frozen=True, slots=True)
class Expectation:
    at: str
    check: str | None
    judge: str | None
    note: str | None
    spec: Mapping[str, Any]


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
    delivery = spec.pop("delivered_via_send_reply", False)
    if not isinstance(delivery, bool):
        raise ValueError("delivered_via_send_reply must be a boolean")
    if delivery:
        required = _names(spec.get("all", []), "tools.all")
        last = _mapping(spec.get("args_last", {}), "tools.args_last")
        send = _mapping(last.get("send_reply", {}), "tools.args_last.send_reply")
        flags = {"more": False, "heads_up": False}
        if any(key in send and send[key] is not value for key, value in flags.items()):
            raise ValueError("delivered_via_send_reply conflicts with tools.args_last.send_reply")
        spec["all"] = list(dict.fromkeys((*required, "send_reply")))
        spec["args_last"] = last | {"send_reply": send | flags}


def _expectation(value: Any, stimuli: set[str]) -> Expectation:
    row = _mapping(value, "expectation", required={"at"})
    at = _name(row["at"], "expectation.at")
    if at not in stimuli:
        raise ValueError("expectation.at names no stimulus")
    if ("check" in row) == ("judge" in row):
        raise ValueError("expected exactly one check or judge")
    fields = {"at", "check", "judge", "note"}
    note = row.get("note")
    if "note" in row and not isinstance(note, str):
        raise ValueError("expectation.note must be a string")
    spec = {key: item for key, item in row.items() if key not in fields}
    if "judge" in row:
        _mapping(spec, "judge", allowed=set())
        return Expectation(at, None, _name(row["judge"], "expectation.judge"), note, spec)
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
    else:
        raise ValueError("unknown check kind")
    return Expectation(at, check, None, note, spec)


def _stimulus(
    value: Any, anchor: Anchor, trigger: str, resolve: Callable[[str, str], PersonRef],
    default_member: Callable[[Anchor], PersonRef],
) -> Stimulus:
    row = _mapping(value, "stimulus", required={"id"}, allowed={"id", "message", "wait"})
    identifier = _name(row["id"], "stimulus.id")
    if ("message" in row) == ("wait" in row):
        raise ValueError("expected exactly one message or wait")
    if "wait" in row:
        wait = _name(row["wait"], "stimulus.wait")
        if wait not in _WAITS:
            raise ValueError("unknown stimulus wait")
        return Stimulus(identifier, wait=wait)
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
    ))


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
    ids = {item.id for item in stimuli}
    if len(ids) != len(stimuli):
        raise ValueError("duplicate stimulus id")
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
    )


def load_corpus(
    path: Path, *, trigger: str, identity_path: Path | None,
    default_member: Callable[[Anchor], PersonRef] | None = None, resolve_identity: bool = True,
) -> Corpus:
    """Load a v1 corpus using the host trigger, identity and room-member lookup."""
    keys = {"schema_version", "corpus", "defaults", "cases"}
    document = _mapping(yaml.safe_load(path.read_text(encoding="utf-8")), "corpus",
                        required=keys, allowed=keys)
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
    """Read the named suite tag sets."""
    document = _mapping(yaml.safe_load(path.read_text(encoding="utf-8")), "suites")
    return {name: frozenset(_names(tags, "suite tags")) for name, tags in document.items()}


def missing_suite_tags(
    corpora: Sequence[Corpus], suites: Mapping[str, frozenset[str]],
) -> dict[str, tuple[str, ...]]:
    """Report suite tags absent from this loaded case set."""
    loaded = {tag for corpus in corpora for case in corpus.cases for tag in case.tags}
    return {name: tuple(sorted(tags - loaded)) for name, tags in suites.items() if tags - loaded}


def refuse_ambiguous_selector(
    name: str, corpus_names: Set[str], suites: Mapping[str, Any],
) -> None:
    """A name that is both a corpus and a suite selects nothing until one is renamed."""
    if name in corpus_names and name in suites:
        raise ValueError("selector names both a corpus and a suite")


def select_cases(
    name: str, corpora: Sequence[Corpus], *, suites: Mapping[str, frozenset[str]] | None = None,
) -> list[tuple[Case, int]]:
    """Select in load order, preferring a case id, then corpus, suite or tag."""
    if suites is None:
        suites = load_suites()
    if not any(case.id == name for corpus in corpora for case in corpus.cases):
        refuse_ambiguous_selector(name, {corpus.corpus for corpus in corpora}, suites)
    loaded = [case for corpus in corpora for case in corpus.cases]
    selected = [case for case in loaded if case.id == name]
    if selected:
        return [(case, case.version) for case in selected]
    if matching := [corpus for corpus in corpora if corpus.corpus == name]:
        selected = [case for corpus in matching for case in corpus.cases]
    else:
        tags = suites.get(name, frozenset({name}))
        selected = [case for case in loaded if tags.intersection(case.tags)]
        if not selected and name not in suites:
            raise ValueError("unknown case selector")
    return [(case, case.version) for case in selected]

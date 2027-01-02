"""Obtain Nora through production composition. Expose only external choices because optional
collaborators could silently drop context and make suites measure different agents."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from types import UnionType
from typing import Any, Union, get_args, get_origin
from urllib.parse import urlsplit

from pydantic import BaseModel, TypeAdapter

from nora.app.composition import Dependencies, build_dependencies, wall_clock
from nora.config import Config, ConfigError, MemoryIndexConfig
from nora.config import load as _load_config
from nora.config.custody import CustodyConfig
from nora.domain.graph_stimuli import EmissionPolicy
from nora.domain.values import ensure_utc
from nora.policy import Conversation, Policy

from .circle import CircleOverlay
from .environment import IsolatedServices
from .eval_evidence import EvidenceError, current

_REPO_ROOT = Path(__file__).resolve().parents[2]

#: The room a subject uses when its caller names none.
DEFAULT_ROOM = ("signal", "g1")


# Use the deployment template because fresh-install defaults change model and reasoning effort and
# disable context and tools.
_TEMPLATE = _REPO_ROOT / "config.evaluation.toml"
#: A run's own generated config, which `python -m evals` writes outside the checkout so runs
#: sharing one checkout never compose each other's.
SUBJECT_CONFIG_ENV = "NORA_EVAL_SUBJECT_CONFIG"


def _template() -> Path:
    return Path(stated) if (stated := os.environ.get(SUBJECT_CONFIG_ENV)) else _TEMPLATE

#: One person, one room, `default = "deny"`. A caller that does not care about
#: identity gets something VALID and CLOSED rather than an accident — the same
#: fail-closed default the real `policy.toml` opens with.
_DEFAULT_IDENTITY = (
    '[persons.miles_novak]\nname = "Miles"\n'
    '[[persons.miles_novak.signal]]\nphone = "+852111"\n'
)
#: What docker calls the machine a container runs on, and what the host
#: itself calls that machine.
_DOCKER_HOST = "host.docker.internal"
_LOOPBACK = "127.0.0.1"


def _resolves(host: str) -> bool:
    import socket

    try:
        socket.gethostbyname(host)
    except OSError:
        return False
    return True


def _from_host(url: str) -> str:
    """Map only the container-only host name to loopback where services publish for host runs."""
    if _DOCKER_HOST not in url.lower():
        return url
    parts = urlsplit(url)
    if parts.hostname != _DOCKER_HOST:
        return url
    userinfo, separator, host_port = parts.netloc.rpartition("@")
    _, colon, port = host_port.partition(":")
    return parts._replace(netloc=f"{userinfo}{separator}{_LOOPBACK}{colon}{port}").geturl()


def _model_config_from_host(
    cfg: Config, *, docker_host_resolves: bool | None = None,
) -> Config:
    urls = (cfg.llm.base_url, *(provider.base_url for provider in cfg.providers.values()))
    if not any(_from_host(url) != url for url in urls):
        return cfg
    if docker_host_resolves is None:
        docker_host_resolves = _resolves(_DOCKER_HOST)
    if docker_host_resolves:
        return cfg
    return cfg.model_copy(update={
        "llm": cfg.llm.model_copy(update={"base_url": _from_host(cfg.llm.base_url)}),
        "providers": {
            name: provider.model_copy(update={"base_url": _from_host(provider.base_url)})
            for name, provider in cfg.providers.items()
        },
    })


def resolve_credentials(path: Path) -> dict[str, str]:
    """Resolve credentials for a measurement client without composing a subject."""
    from nora.secret import resolve

    return resolve(path)


def model_endpoint(path: Path | Config, purpose: str, model: str = "") -> tuple[str, str, str]:
    """Resolve a measurement route through the application's configuration,
    reachable from where the measurer runs (the subject's own rewrite)."""
    cfg = path if isinstance(path, Config) else _load_config(path, require_secrets=False)
    return _model_config_from_host(cfg).endpoint(purpose, model)


def _read_eval_config(path: Path) -> Config:
    try:
        cfg = _load_config(path, require_secrets=False)
    except (ConfigError, OSError, ValueError):
        raise ValueError("model configuration is malformed or unavailable") from None
    cfg._secret_path = _TEMPLATE.parent / "secret.toml"
    return cfg


def read_eval_model_config(path: Path, subject_model: str) -> Config:
    """Read the trial's locked model settings as reachable from the eval host."""
    return _model_config_from_host(_with(_read_eval_config(path), "llm.model", subject_model))


#: A shorter credential would redact ordinary words out of the evidence it guards.
MIN_REDACTABLE_CREDENTIAL = 8


def read_eval_credentials(path: Path) -> list[str]:
    """Return configured values to redact from eval evidence and diagnostics."""
    values = _read_eval_config(path).redaction_values()
    if any(len(value) < MIN_REDACTABLE_CREDENTIAL for value in values if value):
        raise ValueError("a configured credential is too short to redact from eval evidence")
    return values


class _Unresolved:
    """A config path the schema cannot give a concrete default for."""

    def __repr__(self) -> str:
        return "UNRESOLVED"


#: `config_default`'s answer for a path that is not a concrete schema leaf —
#: a required field, a runtime-keyed container, a typo. `None` is a real
#: nullable default; `UNRESOLVED` means there is no default to reconstruct.
UNRESOLVED = _Unresolved()


def config_default(key: str) -> object:
    """Expose schema defaults here because evals cannot import config. None is a valid default.
    UNRESOLVED means required or dynamically keyed and cannot establish agreement."""
    from pydantic_core import PydanticUndefined

    from nora.config import Config

    model: Any = Config
    parts = key.split(".")
    for index, part in enumerate(parts):
        field = getattr(model, "model_fields", {}).get(part)
        if field is None:
            return UNRESOLVED
        if index == len(parts) - 1:
            default = field.default
            if default is PydanticUndefined:
                default = (field.default_factory()
                           if field.default_factory is not None
                           else PydanticUndefined)
            return (UNRESOLVED if default is PydanticUndefined
                    or hasattr(default, "model_fields") else default)
        annotation = field.annotation
        origin = get_origin(annotation)
        if origin in (Union, UnionType):
            annotation = next(arg for arg in get_args(annotation)
                              if arg is not type(None))
        if not hasattr(annotation, "model_fields"):
            return UNRESOLVED
        model = annotation
    return UNRESOLVED


def config_member_of_runtime_map(key: str) -> bool:
    """Whether a dotted key names a member of a `dict[...]`-typed field.

    For a runtime map such as `dreamer.budgets`, the generated config omits
    example member keys the deployment leaves unset.
    """
    from nora.config import Config

    model: Any = Config
    parts = key.split(".")
    for index, part in enumerate(parts):
        field = getattr(model, "model_fields", {}).get(part)
        if field is None:
            return False  # an unknown path, not a runtime-keyed member
        if index == len(parts) - 1:
            return False
        annotation = field.annotation
        origin = get_origin(annotation)
        if origin in (Union, UnionType):
            annotation = next(arg for arg in get_args(annotation)
                              if arg is not type(None))
            origin = get_origin(annotation)
        if origin is dict:
            return True
        if not hasattr(annotation, "model_fields"):
            return False
        model = annotation
    return False


class SemanticClock:
    """Run at wall rate outside windows. Each explicit jump starts a new replay step."""

    def __init__(self, start: datetime, *, stepped: bool = False) -> None:
        self._start = ensure_utc(start)  # the time that passes is counted from it
        self._started = None if stepped else monotonic()
        self._until: datetime | None = None
        self._end: datetime | None = None

    def __call__(self) -> datetime:
        return self._at(monotonic())

    def _at(self, instant: float) -> datetime:
        if self._started is None:
            return self._start
        now = self._start + timedelta(seconds=instant - self._started)
        return now if self._end is None else min(now, self._end)

    def end_at(self, end: datetime) -> None:
        """Stand still from `end` on: what is still being done then is done at that very time."""
        self._end = end

    @contextmanager
    def held(self) -> Iterator[None]:
        """Stand still while the harness does work production had finished by now."""
        moving = self._started is not None
        self._start, self._started = self(), None
        try:
            yield
        finally:
            if moving:
                self._started = monotonic()

    def begin_window(self, until: datetime) -> None:
        """Only explicit advances move time through settlement and up to the next stimulus."""
        self._start, self._started = self(), None
        self._until = until
        self.check_window("start")

    def check_window(self, stage: str, *, until: datetime | None = None) -> None:
        end = until or self._until
        if end is not None and (now := self()) > end:
            if (evidence := current()) is not None:
                evidence.record("window.overrun", stage=stage, at_ms=int(now.timestamp() * 1000),
                                until_ms=int(end.timestamp() * 1000))
            raise EvidenceError(f"window end exceeded at {stage}")

    def resume(self) -> None:
        if self._until is not None:
            self.check_window("before_replay")
            self._until = None
            self._started = monotonic()

    def advance(self, target: datetime | timedelta) -> datetime:
        return self._move(target, allow_elapsed=False)[0]

    def advance_to(self, target: datetime) -> timedelta:
        """Reach the target exactly, returning the jump and leaving elapsed targets alone."""
        return self._move(target, allow_elapsed=True)[1]

    def _move(
        self, target: datetime | timedelta, *, allow_elapsed: bool,
    ) -> tuple[datetime, timedelta]:
        instant = monotonic()
        now = self._at(instant)
        at = now + target if isinstance(target, timedelta) else ensure_utc(target)
        if at < now:
            if allow_elapsed:
                return now, timedelta()
            raise ValueError("semantic clock cannot move backwards")
        self._start = at
        if self._started is not None:
            self._started = instant
        return at, at - now


def moving_semantic_clock(start: datetime) -> SemanticClock:
    """Build the journey's semantic clock at its restore cut."""
    return SemanticClock(start)


def default_policy(room: tuple[str, str], *, unit: str = "nora") -> str:
    """Allow only the requested room so silent admission failure cannot pass as no reply. Label it
    with its ID for startup validation. Resolve the policy unit once so seed writes and prompt
    reads agree."""
    platform, conversation_id = room
    return (
        'default = "deny"\n'
        f'[[conversations]]\nplatform = "{platform}"\n'
        f'id = "{conversation_id}"\nlabel = "{conversation_id}"\n'
        f'persons = "*"\nunit = "{unit}"\n'
    )


@dataclass(frozen=True, slots=True)
class SubjectSpec:
    """Expose only external conditions so callers cannot change Nora's collaborators."""

    #: Where her store is. A caller supplies a database it owns; the graph reads
    #: and writes it exactly as production does.
    database_url: str

    #: A directory the composition may write into — media custody, anything
    #: file-backed. Never a shared location.
    workdir: Path

    #: WHICH CONFIGURATION she composes FROM — the recorded `config.toml` in
    #: force at the case's instant; `None` is the committed template. Same
    #: copy-into-workdir path, same credential custody as the template's.
    config: Path | None = None

    # Override deployment settings by dotted path without replacing collaborators.
    overrides: dict[str, Any] | None = None

    # Supply identity as case input. Resolve it once beside config so callers cannot diverge on
    # relative paths.
    identity: str = _DEFAULT_IDENTITY

    # Preserve deployment policy fields because they affect prompts and admission. Empty selects
    # default_policy(room). Reject mismatched rooms to prevent silent no-reply passes.
    policy: str = ""

    # Database isolation permits real room IDs so deployment policy matches verbatim.
    room: tuple[str, str] = DEFAULT_ROOM

    #: WHAT TIME IT IS for exact-cut snapshot readers and direct drives. The
    #: clock is frozen at this instant; a journey does not use it.
    now: datetime | None = None

    #: WHERE A JOURNEY'S SEMANTIC TIME STARTS. Unlike `now`, this clock keeps
    #: moving at wall rate so quiet windows, due claims and recovery deadlines
    #: can open while the journey remains anchored after its restore cut.
    start: datetime | None = None

    #: A case-owned S3 clock that can advance while the subject runs.
    semantic_clock: SemanticClock | None = None

    #: THE ALLOWANCE A CONTENT COMPARISON GRANTS HER GRAPH READ. `None` is her
    #: production budget; only a comparison that is not measuring latency states one.
    graph_read_timeout_seconds: float | None = None

    # Model absent, degraded or pending external state so cases can exercise outages. None leaves
    # every boundary as composed.
    circle: CircleOverlay | None = None

    # Route the production reactor to the case-owned endpoint so it experiences the outage directly.
    # Empty leaves composition unchanged.
    signal_rpc_url: str = ""

    environment: IsolatedServices | None = None


@dataclass(frozen=True, slots=True)
class Subject:
    """Use the deployment builder and dependency type. Cases select an existing entry point on the
    composed graph instead of branching the runner."""

    deps: Dependencies
    cfg: Config

    #: The room this subject reads and writes. Carried so an entry point does
    #: not have to be told twice.
    room: tuple[str, str]

    # Carry the database URL separately because configuration names only its environment variable.
    database_url: str

    # Resolve unit and primary culture key from the same policy used for composition. Neither
    # follows from room IDs, and seeding must write under production keys.
    unit: str
    culture_key: str

    # None denotes a wildcard listing nobody. Copy only explicitly listed people's accounts to match
    # character rendering.
    listed_persons: frozenset[str] | None = None
    environment: IsolatedServices | None = None

    async def aclose(self) -> None:
        if self.environment is not None:
            await self.environment.close_subject(self)


def surface_tool_names(subject: Subject, *, engagement: bool = False) -> set[str]:
    """The native tools admitted in the subject room."""
    from nora.agent.room import Room

    deps = subject.deps
    room = Room(
        platform=subject.room[0], conversation_id=subject.room[1], roster_source=None,
        persons=deps.persons, access=deps.access,
    )
    surface = deps.engagement._tool_registry.surface(
        store=deps.record_store, conversation_id=subject.room[1], conversation_type="group",
        persons=deps.persons, deliverer=None, metrics=deps.metrics, room=room,
        engagement=engagement,
    )
    return set(surface.admitted)


def _with(obj: Any, path: str, value: Any) -> Any:
    head, _, rest = path.partition(".")
    if rest:
        value = _with(obj[head] if isinstance(obj, dict) else getattr(obj, head), rest, value)
    if isinstance(value, dict) and not isinstance(obj, dict):
        value = TypeAdapter(type(obj).model_fields[head].annotation).validate_python(value)
    return {**obj, head: value} if isinstance(obj, dict) else obj.model_copy(update={head: value})


# Apply shared defaults first so callers can override them without duplicating assembly.
def _baseline(cfg: Config, workdir: Path) -> Config:
    # `store.data_dir` — media custody lands in the caller's directory, never a
    # shared one.
    cfg = _with(cfg, "store.data_dir", workdir)
    # Nor in the deployment's object bucket: blobs stay in that directory.
    cfg = _with(cfg, "media.rustfs.enabled", False)
    # A subject never refreshes the deployment's media logins on a schedule:
    # the issuer rotates the refresh token production holds.
    cfg = _with(cfg, "image_gen.xai.keepalive", False)
    cfg = _with(cfg, "image_gen.openai_codex.keepalive", False)
    # What was given to the running Nora is hers: a subject opens none of it, nor the master key.
    cfg = _with(cfg, "custody", CustodyConfig())
    # Each composed subject owns its journal lock, just like its database
    # and media. The deployment's computer state cannot be shared by draws.
    cfg = _with(cfg, "computer.state_dir", str(workdir / "state"))
    cfg = _with(cfg, "image_gen.state_dir", str(workdir / "state"))
    # Resolve both corpus paths explicitly because config moves to a workdir without those
    # directories. Dreamer validates at startup to avoid silent failures later.
    cfg = _with(cfg, "doctrine.dir", _REPO_ROOT / "nora" / "doctrine")
    cfg = _with(cfg, "dreamer.dir", _REPO_ROOT / "nora" / "prompts" / "reflection")
    # A subject measures restored history: the retention sweep would tombstone it mid-run.
    cfg = _with(cfg, "store.prune_enabled", False)
    cfg = _with(cfg, "memory.retention.horizon_days", {})
    return cfg


def subject_identity_backend(spec: SubjectSpec) -> str:
    """Read the effective identity backend before a subject database exists."""
    cfg = _read_eval_config(spec.config or _template())
    for path, value in (spec.overrides or {}).items():
        if path == "identity" or path.startswith("identity."):
            cfg = _with(cfg, path, value)
    return cfg.identity.backend


def subject_memory_index(spec: SubjectSpec) -> MemoryIndexConfig:
    """Read the effective index settings before a subject database exists."""
    cfg = _read_eval_config(spec.config or _template())
    for path, value in (spec.overrides or {}).items():
        if path == "memory" or path.startswith("memory."):
            cfg = _with(cfg, path, value)
    return cfg.memory.index


def subject_emission(spec: SubjectSpec) -> EmissionPolicy:
    """Read the effective emission policy a registered template's replay inputs follow."""
    cfg = _read_eval_config(spec.config or _template())
    for path, value in (spec.overrides or {}).items():
        if path == "cognition" or path.startswith("cognition."):
            cfg = _with(cfg, path, value)
    # `_with` skips the section's own rules, which `build_config` applies to the same override.
    cognition = type(cfg.cognition).model_validate(cfg.cognition.model_dump(mode="python"))
    return EmissionPolicy(cognition.wake.emission)


def build_config(spec: SubjectSpec) -> Config:
    """Copy the template before applying defaults and overrides because identity, policy and corpus
    paths resolve beside config. Cases can own those files without editing the repository."""
    spec.workdir.mkdir(parents=True, exist_ok=True)
    # Write relative inputs before loading because missing identity is a startup error, never an
    # empty roster.
    (spec.workdir / "identity.toml").write_text(spec.identity, encoding="utf-8")
    # Load config first so policy checks the actual unit used for note writes without duplicating
    # override parsing or fallback values.
    cfg_path = spec.workdir / "config.toml"
    shutil.copy(spec.config or _template(), cfg_path)
    loaded = _load_config(cfg_path, require_secrets=False)
    # Credential custody stays with the DEPLOYMENT's `secret.toml`, wherever
    # the declared configuration came from: a recorded `in_force/` directory
    # holds none, and pointing resolution at it would silently lose them.
    loaded._secret_path = _TEMPLATE.parent / "secret.toml"
    cfg = _baseline(loaded, spec.workdir)
    for path, value in (spec.overrides or {}).items():
        cfg = _with(cfg, path, value)
    if spec.overrides:
        # Every section an override touched re-validates through the real
        # schema — field constraints and model_validators run before
        # composition; `model_copy` alone skips all of them.
        for name in {p.split(".", 1)[0] for p in spec.overrides}:
            section_type = Config.model_fields[name].annotation
            if (isinstance(section_type, type)
                    and issubclass(section_type, BaseModel)):
                section_type.model_validate(
                    getattr(cfg, name).model_dump(mode="python"),
                    context={"base": spec.workdir})
    # A case-owned environment binds origins itself without DNS discovery.
    if spec.environment is None:
        cfg = _model_config_from_host(cfg)
    policy = spec.policy or default_policy(spec.room)
    (spec.workdir / "policy.toml").write_text(policy, encoding="utf-8")
    return cfg


class RoomNotInPolicyError(ValueError):
    """The subject's room is one the policy does not name. Its own type so a
    caller that knows WHY a room can be unnamed (a pseudonymised eval anchor)
    can say so without matching on this message."""


def _conversation_for(spec: SubjectSpec, policy: Policy) -> Conversation:
    """Resolve the room through the production graph's current policy."""
    convo = policy.conversation(*spec.room)
    if convo is None:
        raise RoomNotInPolicyError(
            f"policy names no conversation for the subject's room "
            f"{spec.room!r}; ingest would refuse every message and nothing "
            "would raise"
        )
    if convo.primary_id != spec.room[1]:
        raise ValueError(
            f"the subject's room {spec.room!r} resolves to primary_id "
            f"{convo.primary_id!r}, not its own conversation_id — the "
            "policy names this room under an entry whose id is some OTHER "
            "conversation's, so culture/notes/the Dreamer's scope would key "
            "under the wrong room's identifiers"
        )
    return convo


async def obtain(spec: SubjectSpec) -> Subject:
    """Compose an isolated subject with scoped credentials and database mapping."""
    environment = spec.environment
    if environment is None or not environment.active:
        raise ValueError("obtain requires active case-owned external services")
    if environment.database_url != spec.database_url:
        raise ValueError("subject database differs from its isolated environment")
    if spec.signal_rpc_url or (spec.circle and any((
            spec.circle.memory, spec.circle.reaction, spec.circle.gif))):
        raise ValueError("scenario responses require case-owned service bindings; "
                         "composition substitutions are not production equivalence")
    cfg = environment.bind_config(build_config(spec))
    if (evidence := current()) is not None:
        evidence.protect_credentials(cfg.redaction_values())
    if sum(value is not None for value in (spec.now, spec.start, spec.semantic_clock)) > 1:
        raise ValueError("a subject cannot declare multiple semantic clocks")
    clock: Callable[[], datetime]
    if spec.semantic_clock is not None:
        clock = spec.semantic_clock
    elif spec.now is not None:
        _at = spec.now

        def exact_clock() -> datetime:
            return _at

        clock = exact_clock
    elif spec.start is not None:
        clock = moving_semantic_clock(spec.start)
    else:
        clock = wall_clock
    # Semantic time is controlled; operational leases and deadlines advance.
    deps = await build_dependencies(
        cfg, clock=clock, operational_clock=wall_clock, eval_computer=environment.computer_endpoint,
        # Only a case-owned clock bounds a called turn's history: a trial's saved database keeps
        # later rows and stamps its writes with that clock. A frozen `now` reads an exact cut.
        history_as_of=spec.semantic_clock,
        graph_read_timeout_seconds=spec.graph_read_timeout_seconds,
    )
    # A copied record carries the source's marks of owed readings, which are not this subject's.
    if deps.owed_readings is not None:
        deps.owed_readings.keep_no_record()
    subject = None
    try:
        convo = _conversation_for(spec, deps.config_reload.policy)
        subject = Subject(
            deps=deps, cfg=cfg, database_url=spec.database_url, room=spec.room,
            unit=convo.unit, culture_key=convo.primary_id,
            listed_persons=convo.persons, environment=environment,
        )
        environment.register_subject(subject)
        if deps.computer_lifecycle is not None:
            deps.computer_lifecycle.start(deps.background)
        environment.check()
        return subject
    except BaseException:
        if subject is None:
            from nora.app.lifecycle import close_dependencies

            await close_dependencies(deps)
        else:
            await subject.aclose()
        raise


def validate_subject_overrides(overrides: dict[str, Any],
                               base: Config | None = None,
                               context_dir: Path | None = None,
                               ) -> Config | None:
    """Check real leaf constraints and named environment references only for credentials. A base
    also enables cross-field validation after merging. Composition always validates the merged
    config."""
    for path, value in overrides.items():
        if isinstance(value, str) and ("_key" in path or "secret" in path
                                       or "token" in path) \
                and not path.endswith("_env"):
            raise ValueError(
                f"--subject-overrides: {path!r} looks like a raw credential; "
                "name the env var instead")
        node: Any = Config
        leaf: Any = None
        for part in path.split("."):
            leaf = (node.model_fields.get(part)
                    if hasattr(node, "model_fields") else None)
            if leaf is None:
                raise ValueError(
                    f"--subject-overrides: {path!r} names no config field")
            node = leaf.annotation
        if isinstance(node, type) and hasattr(node, "model_fields"):
            raise ValueError(
                f"--subject-overrides: {path!r} is a section, not a leaf")
        if node is bool and type(value) is not bool:
            raise ValueError(
                f"--subject-overrides: {path!r} wants a real bool, "
                f"not {type(value).__name__} {value!r}")
        TypeAdapter(leaf.rebuild_annotation()).validate_python(value)
        if base is not None:
            base = _with(base, path, value)
    if base is None:
        return None
    for name in {p.split(".", 1)[0] for p in overrides}:
        section_type = Config.model_fields[name].annotation
        if (isinstance(section_type, type)
                and issubclass(section_type, BaseModel)):
            section_type.model_validate(
                getattr(base, name).model_dump(mode="python"),
                context={"base": context_dir or Path.cwd()})
    return base

"""Root frozen `Config` model uniting all configuration sections."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import (
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from nora.agent import no_model as nowhere
from nora.config.api import ApiConfig, CardsConfig, check_cards, check_notices
from nora.config.cognition import (
    AssessConfig,
    CognitionConfig,
    DoctrineConfig,
    DreamerConfig,
    JudgeConfig,
    LessonsConfig,
    LineageConfig,
    MemoryConfig,
    SkillsConfig,
    StandingConfig,
    SubagentConfig,
)
from nora.config.common import SettingsConfig, _resolve_context_field, no_model, settings_unread
from nora.config.computer import ComputerConfig
from nora.config.custody import OutsideKeys
from nora.config.google_cloud import GoogleCloudConfig
from nora.config.identity import IdentityBackendConfig
from nora.config.live_call import LiveCallConfig, check_live_call
from nora.config.media import ImageGenConfig, MediaConfig, MusicConfig, VideoGenConfig
from nora.config.models import (
    ModelRoute,
    ProviderConfig,
    check_models_together,
    check_named_media_providers,
    with_judge,
)
from nora.config.obs import (
    AnalyticsConfig,
    DocumentsConfig,
    EvalsConfig,
    ExternalFilesConfig,
    GoogleConfig,
    ObsConfig,
    OnlineConfig,
    PresenceConfig,
)
from nora.config.platforms import BridgesConfig, PlatformsConfig, WorkQueueConfig
from nora.config.plugins import (
    PluginsConfig,
    active_plugins,
    check_budget_names,
    check_geocoder,
    lift_plugin_aliases,
)
from nora.config.provider_catalog import offered, with_catalog
from nora.config.runtime import (
    AgentConfig,
    ComputeConfig,
    ContentChecksConfig,
    EngagementConfig,
    HeartbeatConfig,
    LLMConfig,
    OtpConfig,
    PreviewConfig,
    ProactiveConfig,
    ReactionConfig,
    RouteConfig,
    StoreConfig,
    ToolOriginsConfig,
    ToolsConfig,
)
from nora.config.search import SearchConfig
from nora.config.social import SocialConfig
from nora.config.speech import SpeechConfig
from nora.domain.api import ContractName, ServiceRegistration
from nora.domain.connections import OutsideKey, model_service

#: `[memory]` keys of a removed section. Named so an old file is told to delete
#: them rather than handed a bare `extra_forbidden`.
_REMOVED_MEMORY_KEYS = (
    "base_url", "workspace_id", "ai_peer", "tagger_card_conclusions",
    "people_in_window_conclusions", "people_in_window_speakers", "read_timeout_seconds",
)


class Config(OutsideKeys, hide_input_in_errors=True):  # it could hold a credential
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    model_routes: dict[str, ModelRoute] = Field(default_factory=dict)

    _offered: dict[str, ProviderConfig] = PrivateAttr(default_factory=dict)
    #: What the file says of the settings that hold from there until they are stored.
    _still_in_file: dict[str, Any] = PrivateAttr(default_factory=dict)

    @model_validator(mode="wrap")
    @classmethod
    def _catalogue(cls, data: Any, handler: ModelWrapValidatorHandler[Config]) -> Config:
        if not isinstance(data, Mapping):
            return handler(data)
        # By the file's own tables: the main provider's address takes the place of `[llm]`'s later.
        known = offered(data)
        made = handler(with_catalog(data, known))
        made._offered = known
        return made

    @field_validator("model_routes")
    @classmethod
    def _the_judge_checks_lessons(cls, routes: dict[str, ModelRoute]) -> dict[str, ModelRoute]:
        return with_judge(routes)

    @property
    def known_providers(self) -> dict[str, ProviderConfig]:
        """Every provider that can be chosen: those of `providers`, which her jobs or the file
        name, and then the rest of what the release offers here."""
        return {**self.providers, **{
            name: preset for name, preset in self._offered.items() if name not in self.providers}}

    @property
    def still_in_file(self) -> Mapping[str, Any]:
        return self._still_in_file

    @property
    def active_plugins(self) -> tuple[Any, ...]:
        """The enabled plugins with their settings, read from this copy's `[plugins]`."""
        return active_plugins(self.plugins)

    def redaction_values(self) -> list[str]:
        names = {"NORA_BRIDGE_TOKEN", "NORA_OPERATOR_TOKEN", "GIPHY_API_KEY"}

        def collect(data: dict[str, object]) -> None:
            for key, value in data.items():
                if isinstance(value, dict):
                    collect(value)
                elif key.endswith("_env") and isinstance(value, str):
                    names.add(value)

        collect(self.model_dump())
        values = self.credentials
        return [values[name] for name in names if values.get(name)]

    def model_name(self, purpose: str, model: str = "") -> str:
        """The model a job is done by. `model` is its own, for where its route names none."""
        route = self.model_routes.get(purpose, ModelRoute())
        at_main = (route.provider or self.llm.provider) == self.llm.provider
        return route.model or (model if at_main else "") or self.llm.model

    def endpoint(self, purpose: str, model: str = "") -> tuple[str, OutsideKey, str]:
        route = self.model_routes.get(purpose, ModelRoute())
        provider = route.provider or self.llm.provider
        endpoint = self.providers[provider] if provider else self.llm
        selected = self.model_name(purpose, model)
        if not self.llm.model and not (route.provider and selected):
            return nowhere.ADDRESS, nowhere.KEY, selected
        address = endpoint.address if isinstance(endpoint, ProviderConfig) else endpoint.base_url
        return address, self.key_for(
            model_service(provider), self.credentials.get(endpoint.api_key_env, "")), selected

    @model_validator(mode="after")
    def _the_routes_are_known(self) -> Config:
        purposes = {"tag", "proactive", "summons", "browse", "vision",
                    "speech_format", "reaction", "standing", "judge", "lesson_check",
                    "dreamer", "subagent", "eval_judge"}
        for purpose, route in self.model_routes.items():
            if purpose not in purposes:
                raise ValueError("unknown model route purpose")
            if route.provider and route.provider not in self.providers:
                raise ValueError("unknown model route provider")
        check_named_media_providers(self)
        return self

    @model_validator(mode="after")
    def _location_summaries_are_in_her_zone(self, info: ValidationInfo) -> Config:
        if not self.analytics.tz_name and not settings_unread(info):
            object.__setattr__(self, "analytics", self.analytics.model_copy(
                update={"tz_name": self.cognition.timezone}))
        return self

    @model_validator(mode="after")
    def _the_models_hold_together(self, info: ValidationInfo) -> Config:
        if not settings_unread(info):
            check_models_together(self, none=no_model(info))
        return self

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _plugin_aliases(cls, data: object) -> object:
        return lift_plugin_aliases(data)

    @model_validator(mode="after")
    def _plugins_and_cards_resolve(self) -> Config:
        check_budget_names(self.plugins, self.llm.budgets)  # also loads and validates each plugin
        check_geocoder(self.plugins, self.presence.geocode_provider)
        check_cards(self.cards, public_api=self.api.public.enabled)
        check_notices(self.api, identity_backend=self.identity.backend)
        check_live_call(self.live_call, self)
        return self

    @model_validator(mode="before")
    @classmethod
    def reject_retired_keys(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        for section in ("participation", "relevance_gate"):
            if section in data:
                raise ValueError(f"[{section}] has been removed; remove the table")
        for section in ("notes", "culture"):
            if section in data:
                raise ValueError(f"[{section}] has been removed; delete the section")
        standing = data.get("standing")
        if isinstance(standing, dict):
            for key in ("enabled", "max_chars", "fold_batch",
                        "working_set_max_items", "working_set_max_chars"):
                if key in standing:
                    raise ValueError(f"[standing] {key} has been removed; delete the key")
        analytics = data.get("analytics")
        if isinstance(analytics, dict):
            for key in ("safety_lag", "settled_seconds", "max_age_seconds",
                        "backfill_batch_limit", "backfill_threshold",
                        "max_trip_duration_seconds"):
                if key in analytics:
                    raise ValueError(f"[analytics] {key} has been removed; delete the key")
        renamed_keys = {"index": {"drain_seconds": "refresh_seconds"}}
        if "memory_index" in data:
            values = data["memory_index"]
            if isinstance(values, dict) and "drain_seconds" in values:
                raise ValueError(
                    "[memory_index] drain_seconds has been renamed to "
                    "[memory.index] refresh_seconds"
                )
            raise ValueError(
                "[memory_index] has been renamed to [memory.index]; rename the section"
            )
        if "message_readings" in data:
            raise ValueError(
                "[message_readings] was renamed to [memory.extraction], which has "
                "been removed; delete the section"
            )
        lessons = data.get("lessons", {})
        if isinstance(lessons, dict) and "check_model" in lessons:
            raise ValueError("[lessons] check_model has moved to [judge] model")
        if isinstance(lessons, dict) and "render" in lessons:
            raise ValueError(
                "[lessons] render has been removed; tag and fire turns read the graph's "
                "lessons. Delete the key"
            )
        memory = data.get("memory", {})
        if isinstance(memory, dict):
            if "extraction" in memory:
                raise ValueError("[memory.extraction] has been removed; delete the section")
            for key in _REMOVED_MEMORY_KEYS:
                if key in memory:
                    raise ValueError(f"[memory] {key} has been removed; delete the key")
            for section, renames in renamed_keys.items():
                values = memory.get(section, {})
                if isinstance(values, dict):
                    for old, new in renames.items():
                        if old in values:
                            raise ValueError(
                                f"[memory.{section}] {old} has been renamed to "
                                f"[memory.{section}] {new}"
                            )
        return data

    # Optional and defaulted — see `AgentConfig`; the default is today's identity.
    agent: AgentConfig = AgentConfig()
    content_checks: ContentChecksConfig = ContentChecksConfig()
    platforms: PlatformsConfig = Field(default_factory=PlatformsConfig)
    # Durable bridge work queue settings.
    bridges: BridgesConfig = Field(default_factory=BridgesConfig)
    work_queue: WorkQueueConfig = WorkQueueConfig()
    llm: LLMConfig
    memory: MemoryConfig = MemoryConfig()
    store: StoreConfig
    media: MediaConfig = MediaConfig()
    route: RouteConfig = RouteConfig()
    tool_origins: ToolOriginsConfig = ToolOriginsConfig()
    # Optional and defaulted — see `PreviewConfig`. Off unless an operator turns
    # it on; off means a reply carrying a link goes out with no card.
    preview: PreviewConfig = PreviewConfig()
    presence: PresenceConfig = PresenceConfig()
    # Optional and defaulted — see `AnalyticsConfig`. Ships INERT
    # (`enabled = false`); off, `nora.analytics` builds and writes nothing.
    analytics: AnalyticsConfig = AnalyticsConfig()
    search: SearchConfig = SearchConfig()
    online: OnlineConfig = OnlineConfig()
    social: SocialConfig = SocialConfig()
    # Optional and defaulted: no plugin runs unless the operator names it here.
    plugins: PluginsConfig = PluginsConfig()
    speech: SpeechConfig = SpeechConfig()
    heartbeat: HeartbeatConfig = HeartbeatConfig()
    lessons: LessonsConfig = LessonsConfig()
    judge: JudgeConfig = JudgeConfig()
    standing: StandingConfig = StandingConfig()
    music: MusicConfig = MusicConfig()
    # Optional and defaulted — see `ComputeConfig`. Ships INERT
    # (`enabled = false`); the `ComputeJobStore` is built unconditionally
    # regardless (the `reminders` shape), only the poller's tick loop is gated.
    compute: ComputeConfig = ComputeConfig()
    # Optional and defaulted, see `ComputerConfig`. Ships INERT (`enabled = false`): no runtime is
    # built and every computer tool answers `unavailable`.
    computer: ComputerConfig = ComputerConfig()
    # Ships INERT (`enabled = false`): no service is built.
    otp: OtpConfig = OtpConfig()
    # Optional and defaulted — see `ImageGenConfig`. Ships INERT (`enabled = false`); a
    # misconfigured lane degrades the tool to `unavailable` rather than crashing the daemon.
    image_gen: ImageGenConfig = ImageGenConfig()
    # Optional and defaulted, see `VideoGenConfig`. Ships INERT (`enabled = false`): no
    # backend is built and the registry withholds `video_create`.
    video_gen: VideoGenConfig = VideoGenConfig()
    tools: ToolsConfig = ToolsConfig()  # Optional; empty means no MCP server is mounted.
    proactive: ProactiveConfig = ProactiveConfig()
    reaction: ReactionConfig = ReactionConfig()
    engagement: EngagementConfig
    doctrine: DoctrineConfig
    # Optional and defaulted — see `DreamerConfig`. Reads the bind-mounted tree with mtime reload by
    # default. Ships INERT (`enabled = false`): off, no `DreamerRuntime` is constructed.
    dreamer: DreamerConfig = DreamerConfig()
    # See `CognitionConfig`. Ships OFF: no stimulus written, no wake evaluator run, until `enabled`.
    cognition: CognitionConfig = Field(default_factory=CognitionConfig)
    subagent: SubagentConfig = SubagentConfig()  # Optional and defaulted. Ships OFF.
    skills: SkillsConfig = SkillsConfig()
    cards: CardsConfig = CardsConfig()
    # See `AssessConfig`. Ships OFF: `nora assess run-nightly` is refused, no `assess_report` row.
    assess: AssessConfig = AssessConfig()
    # Optional and defaulted, each of these three — see its class. They ship OFF.
    lineage: LineageConfig = LineageConfig()
    documents: DocumentsConfig = DocumentsConfig()
    external_files: ExternalFilesConfig = ExternalFilesConfig()
    google: GoogleConfig = GoogleConfig()
    google_cloud: GoogleCloudConfig = GoogleCloudConfig()
    live_call: LiveCallConfig = LiveCallConfig()  # Optional and defaulted. Ships OFF.
    identity_file: Path
    policy_file: Path
    settings: SettingsConfig = SettingsConfig()
    # `[identity]` — backend selection: `file` (default, unchanged
    # identity.toml/policy.toml) or `managed` (Kratos+PostgreSQL).
    identity: IdentityBackendConfig = IdentityBackendConfig()
    api: ApiConfig = ApiConfig()
    obs: ObsConfig
    evals: EvalsConfig

    @model_validator(mode="after")
    def _resolve_paths(self, info: ValidationInfo) -> Config:
        _resolve_context_field(self, "identity_file", info)
        _resolve_context_field(self, "policy_file", info)
        # Resolve here: the default Dreamer is created before the config dir is known.
        _resolve_context_field(self.dreamer, "dir", info)
        return self

    def dreamer_model(self) -> str:
        """Fall back to the main model when the Dreamer leaves its model unset."""
        return self.dreamer.model or self.llm.model

    def dreamer_max_tokens(self) -> int:
        """Inherit the main token ceiling when the Dreamer sets zero."""
        return self.dreamer.max_tokens or self.llm.max_tokens

    @model_validator(mode="after")
    def _the_lesson_judge_is_not_the_writer(self, info: ValidationInfo) -> Config:
        """Require a distinct model so the lesson writer cannot judge itself."""
        if settings_unread(info):
            return self
        # Compared by whole name: two aliases for one model are not caught.
        judge = self.model_name("lesson_check", self.judge.model)
        if self.lessons.enabled and judge == self.model_name("dreamer", self.dreamer_model()):
            raise ValueError(
                f"[judge] model resolves to {judge!r}, the Dreamer's own model: "
                "the doctrine check must be a model other than the one writing lessons"
            )
        return self

    @model_validator(mode="after")
    def _cognition_has_no_call_ceilings(self) -> Config:
        """Bound Cognition by rounds, tokens and time without extra call caps."""
        block = self.dreamer.budgets.get("cognition")
        if block is None:
            return self
        stale = sorted(
            k for k in ("max_memory_calls", "max_tool_calls", "tool_calls")
            if k in block.model_fields_set
        )
        if stale:
            raise ValueError(
                f"[dreamer.budgets.cognition] sets {', '.join(stale)}: a Cognition session "
                "has no call ceiling of any kind (DEC-247); it is bounded by turns, "
                "total_tokens, output_tokens and timeout_seconds. Delete the key(s)"
            )
        return self

    @model_validator(mode="after")
    def _subagent_has_no_call_ceilings(self) -> Config:
        """Bound worker sessions by rounds, tokens and time without extra call caps."""
        block = self.dreamer.budgets.get("subagent")
        if block is None:
            return self
        stale = sorted(
            k for k in ("max_memory_calls", "max_tool_calls", "tool_calls")
            if k in block.model_fields_set
        )
        if stale:
            raise ValueError(
                f"[dreamer.budgets.subagent] sets {', '.join(stale)}: a sub-agent has no call "
                "ceiling of any kind (DEC-247, amended); it is bounded by turns, "
                "total_tokens, output_tokens and timeout_seconds. Delete the key(s)"
            )
        return self

    @model_validator(mode="after")
    def _subagent_needs_its_own_budget(self) -> Config:
        """Require an explicit worker budget before enabling background jobs."""
        if self.subagent.enabled and "subagent" not in self.dreamer.budgets:
            raise ValueError(
                "[subagent] enabled = true needs an explicit [dreamer.budgets.subagent] "
                "block: without one the worker silently runs on the class defaults (6 turns, "
                "40k tokens, 120 s). Copy the block from config.example.toml or size your own"
            )
        return self

    @model_validator(mode="after")
    def _subagent_needs_the_poller(self) -> Config:
        """The poller delivers completed worker results."""
        if self.subagent.enabled and not self.compute.enabled:
            raise ValueError(
                "[subagent] enabled = true needs [compute] enabled = true (the poller "
                "that delivers its result)"
            )
        return self

    @model_validator(mode="after")
    def _video_needs_the_poller(self) -> Config:
        """The poller delivers completed video clips."""
        if self.video_gen.enabled and not self.compute.enabled:
            raise ValueError(
                "[video_gen] enabled = true needs [compute] enabled = true (the poller that "
                "delivers the finished clip)"
            )
        return self

    def bridge_intake_registrations(
        self, credentials: Mapping[str, str] | None = None,
    ) -> tuple[tuple[ServiceRegistration, str], ...]:
        """Automatic `intake` registrations for enabled bridged platforms whose
        `intake_recogniser_env` is present and not already registered under `[api.services]`."""
        creds = self.credentials if credentials is None else credentials
        explicit = {
            reg.platform_account
            for reg, _ in self.api.registrations()
            if ContractName.INTAKE in reg.contracts and reg.platform_account
        }
        names = {reg.name for reg, _ in self.api.registrations()}
        extra: list[tuple[ServiceRegistration, str]] = []
        for platform, section in self.platforms:
            if not (section.enabled and getattr(section, "mode", "direct") == "bridge"):
                continue
            if platform == "telegram" and getattr(section, "webhook", False):
                continue
            account = f"{platform}:{section.account_key}"
            if account in explicit:
                continue
            env = section.intake_recogniser_env
            if not creds.get(env, ""):
                continue
            svc_name = f"{platform}-bridge"
            if svc_name in names:
                svc_name = f"{platform}-bridge-intake"
            names.add(svc_name)
            extra.append((
                ServiceRegistration(
                    name=svc_name,
                    contracts=frozenset({ContractName.INTAKE}),
                    kinds=frozenset({"intake.event"}),
                    sources=frozenset({platform}),
                    platform_account=account,
                ),
                env,
            ))
        return tuple(extra)

    def service_registrations(
        self, credentials: Mapping[str, str] | None = None,
    ) -> tuple[tuple[ServiceRegistration, str], ...]:
        """Every private-door service registration: `[api.services]` plus bridged platforms'
        automatic `intake` registrations."""
        return self.api.registrations() + self.bridge_intake_registrations(credentials)

"""Frozen config tree, pydantic-backed. `load()` is the only reader of config.toml.

Strictness is deliberate: a typo in `engagement.trigger.text` would silently disable Nora, so
`extra="forbid"` is on every model here — unknown or missing keys are a startup
failure, not a default."""

from __future__ import annotations

import re
import tomllib
from functools import cached_property
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from nora.config_google_cloud import (
    GoogleCloudConfig,
    VertexImageGenConfig,
    VertexTtsConfig,
)
from nora.config_identity import IdentityBackendConfig
from nora.domain.external_files import PROVIDERS as EXTERNAL_FILE_PROVIDERS
from nora.domain.ports import (
    DEFAULT_DREAM_STORE_TIMEOUT_SECONDS,
    DREAM_MAX_STORE_CALLS_PER_TICK,
)
from nora.domain.standing import (
    DEFAULT_STANDING_STORE_TIMEOUT_SECONDS,
    GRAPH_DEBRIEF_STORE_CALLS,
)

# Share standing limits with the database so startup validation and storage cannot disagree.


class ConfigError(Exception):
    """Any condition that must stop the process at startup."""


def _resolve_path(value: Path, base: Path) -> Path:
    expanded = Path(str(value)).expanduser()
    return expanded.resolve() if expanded.is_absolute() else (base / expanded).resolve()


def _shadow_channel_shape_error(*, section: str, platform: str, channel: str) -> str | None:
    """Check Discord's two-part ID without interpreting slashes in opaque Signal IDs."""
    if platform != "discord":
        return None
    guild, sep, channel_id = channel.partition("/")
    if sep and guild and channel_id and "/" not in channel_id:
        return None
    return (
        f"[{section}] shadow_channel must be \"<guild_id>/<channel_id>\" on "
        f"discord (the same shape policy.toml uses for a Discord room), not "
        f"{channel!r} — a bare channel id sends to /channels//messages, which "
        f"Discord refuses with HTTP 405"
    )


def _resolve_context_field(instance: BaseModel, field: str, info: ValidationInfo) -> None:
    """Resolve against the config directory despite the model being frozen."""
    base = (info.context or {}).get("base") if info.context is not None else None
    if base is None:
        raise ValueError("base directory context is required to resolve paths")
    value = getattr(instance, field)
    object.__setattr__(instance, field, _resolve_path(value, base))


class SignalPlatformConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str
    account: str
    # "direct" (default): base_url is signal-cli's JSON-RPC/HTTP daemon.
    # "bridge": base_url is the standalone signal-bridge's action API —
    # inbound then arrives over Redis Streams, not SSE (docs/design/platform/).
    mode: Literal["direct", "bridge"] = "direct"
    # The stream's account leg: an explicit opaque key, NOT derived from the
    # registered number — it must equal signal-bridge's NORA_BRIDGE_ACCOUNT_KEY
    # or the reader and producer name different streams.
    account_key: str = "default"
    # Resolve Nora's ID per platform: no single configured ID identifies her across networks.
    enabled: bool


class DiscordPlatformConfig(BaseModel):
    """Direct mode uses Discord's own endpoints. Bridge mode delegates Gateway
    ownership and consumes Redis events."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    token_env: str = "DISCORD_BOT_TOKEN"  # noqa: S105 — names an env var, not a secret
    # Exactly one process owns the Gateway connection, either the app or the bridge.
    mode: Literal["direct", "bridge"] = "direct"
    base_url: str = "http://discord-bridge:18093"
    account_key: str = "default"


class WhatsAppPlatformConfig(BaseModel):
    """Use the local Baileys session as the source of WhatsApp identity so config
    cannot disagree with pairing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    base_url: str = "http://whatsapp-bridge:18081"
    # "direct" (default): inbound over the bridge's SSE and sends over its REST API. "bridge":
    # inbound over Redis Streams (the durable handoff), sends via the shared action API.
    mode: Literal["direct", "bridge"] = "direct"
    account_key: str = "default"


class InstagramPlatformConfig(BaseModel):
    """Instagram messaging uses the local bridge. Messaging and social reads share a session but
    need independent switches so an outage in one need not disable the other."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    base_url: str = "http://instagram-bridge:18082"
    mode: Literal["direct", "bridge"] = "direct"
    account_key: str = "default"


class BridgesConfig(BaseModel):
    """Bridge mode requires the shared Redis stream. Name its environment variable
    here to keep credentials out of config."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    redis_url_env: str = "NORA_REDIS_URL"
    token_env: str = "NORA_BRIDGE_TOKEN"   # noqa: S105 — bearer for every /v1 call
    lease_seconds: int = 300


class PlatformsConfig(BaseModel):
    """A model, not a free-form dict: `extra="forbid"` must keep rejecting an unknown platform name.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    signal: SignalPlatformConfig
    discord: DiscordPlatformConfig = Field(default_factory=DiscordPlatformConfig)
    whatsapp: WhatsAppPlatformConfig = Field(default_factory=WhatsAppPlatformConfig)
    instagram: InstagramPlatformConfig = Field(default_factory=InstagramPlatformConfig)


class LimitsConfig(BaseModel):
    """All three caps bound the whole tag loop. Require an explicit output cap
    because Strands treats an omitted cap as unbounded."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    turns: int
    total_tokens: int
    output_tokens: int


class ProviderConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    base_url: str
    api_key_env: str
    api: Literal["openai-chat-completions"] = "openai-chat-completions"


class ModelRoute(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    provider: str = ""
    model: str = ""


class LLMConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = ""
    base_url: str = Field(default_factory=str)
    api_key_env: str = "OMNIROUTE_API_KEY"
    model: str
    max_tokens: int
    temperature: float
    timeout_seconds: float
    # Reasoning shares the output budget and can crowd out tool calls. DeepSeek V4
    # rejects auto effort and forced tool choice while thinking.
    reasoning_effort: str = "low"
    # Deferred loading sends full schemas only for hot tools. Other admitted tools can
    # be loaded on demand in tag and fire turns.
    defer_tools: bool = False
    limits: LimitsConfig
    # Override named native budgets without discarding the remaining defaults.
    budgets: dict[str, int] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _budget_names_and_values_are_real(self) -> LLMConfig:
        # Import lazily to avoid a cycle through tools that load configuration.
        from nora.agent.catalog.entries import NATIVE_TOOLS

        for name, value in self.budgets.items():
            if name not in NATIVE_TOOLS:
                known = ", ".join(sorted(NATIVE_TOOLS))
                raise ValueError(
                    f"[llm.budgets] names an unknown tool {name!r}. "
                    f"Known tools: {known}"
                )
            if value < 1:
                raise ValueError(
                    f"[llm.budgets] {name} = {value}: a budget below 1 would "
                    "make the tool unreachable. Remove the tool instead of "
                    "starving it."
                )
        return self


class TriggerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Default on to preserve text matching when the key is omitted.
    enabled: bool = True
    text: str
    min_interval_seconds: float


class ReactionsConfig(BaseModel):
    """Progress reactions on the triggering message. Disabling them must leave reply
    delivery intact."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # On by default: with reactions off, a tag that dies leaves no trace in the group.
    enabled: bool = True


class QueueConfig(BaseModel):
    """Bound the per-conversation FIFO for tags that arrive during an active turn."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # No staleness rule: queued tags keep their place; only the arrival past max_depth is shed.
    max_depth: int = Field(default=16, ge=1)


class EngagementConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    policy: Literal["trigger_text"]
    trigger: TriggerConfig
    reactions: ReactionsConfig = ReactionsConfig()
    queue: QueueConfig = QueueConfig()


class ProactiveConfig(BaseModel):
    """Settings for deciding how to act in the originating room when a reminder falls due."""

    model_config = ConfigDict(extra="forbid")

    # Not [participation]'s: at none a proactive turn speaks even where silence is right.
    reasoning_effort: str = "low"
    # Reasoning counts against this turn's separate per-call output ceiling.
    max_tokens: int = Field(default=20000, gt=0)


class ParticipationConfig(BaseModel):
    """Configuration for the ambient fire-path entry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    # DECLARED for this occasion, not inherited from `[llm]`. `none`: more reasoning yields
    # more silent turns, and silence is this occasion's default, so extra thinking is not a
    # virtue here; the failure to avoid is a turn that HOLDS the answer and says nothing.
    reasoning_effort: str = "none"
    shadow: bool = False
    # A mirror requires a valid destination at startup. Discord uses guild_id/channel_id.
    shadow_channel: str = ""
    shadow_platform: str = "discord"

    @model_validator(mode="after")
    def _shadow_needs_a_channel(self) -> ParticipationConfig:
        if self.shadow and not self.shadow_channel:
            raise ValueError(
                "[participation] shadow = true requires shadow_channel — the "
                "mirror's destination channel id on shadow_platform"
            )
        # Shape, not just presence: a set-but-unsendable channel fails soft on
        # every determination exactly as an unset one does, so the two are one
        # config error and are refused in one place.
        if self.shadow:
            problem = _shadow_channel_shape_error(
                section="participation", platform=self.shadow_platform,
                channel=self.shadow_channel,
            )
            if problem is not None:
                raise ValueError(problem)
        return self


class ReactionConfig(BaseModel):
    """Bound reaction selection on the first reply. On timeout, send the original
    reply without delaying it further."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    model: str = ""
    # "none", not inherited: a reasoning budget spent inside `max_tokens` truncates the verdict.
    reasoning_effort: Literal[
        "", "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] = "none"
    timeout_seconds: float = Field(default=6.0, gt=0)
    max_tokens: int = Field(default=200, ge=16)


class StoreConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    # Name the PostgreSQL URL variable so credentials stay out of configuration.
    database_url_env: str = "DATABASE_URL"
    # A PostgreSQL URL supplies no directory for local media storage.
    data_dir: Path
    max_per_conversation: int
    context_window: int
    # A quoted parent can pull the transcript back by a bounded read depth.
    quote_margin: int = 10
    quote_window_multiplier: int = 3
    # How many read rows the TAG prompt renders. `context_window` remains the
    # quote-read depth; verbatim attribution is a separate whole-history search.
    # An explicit value above `context_window` is refused.
    prompt_window: int | None = Field(default=None, ge=1)

    @property
    def effective_prompt_window(self) -> int:
        """Default to 20 rows clamped to context_window. Reject an explicit value
        beyond that window."""
        return min(20 if self.prompt_window is None else self.prompt_window,
                   self.context_window)
    # Enable the count-based message prune independently of source horizons.
    prune_enabled: bool = True

    @model_validator(mode="after")
    def _resolve_paths(self, info: ValidationInfo) -> StoreConfig:
        _resolve_context_field(self, "data_dir", info)
        if self.prompt_window is not None and self.prompt_window > self.context_window:
            raise ValueError(
                f"[store] prompt_window ({self.prompt_window}) cannot exceed "
                f"context_window ({self.context_window}): it is a slice of what "
                "was read, not a second read"
            )
        return self


class DescriberConfig(BaseModel):
    """Separate opt-in from model choice. An enabled modality without a usable model
    must report unavailable rather than silently changing providers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    model: str = ""
    # A direct provider exists because OmniRoute drops `video_url` content blocks.
    provider: str = "omniroute"
    api_key_env: str = ""
    # Only video chunks; at the chunk cap, provenance and description record truncation.
    chunk_seconds: int = 30
    chunk_max: int = 30
    # Zero inherits the shared byte ceiling; video can need a larger request than stills.
    max_bytes: int = 0


class DescribersConfig(BaseModel):
    """Configure interpretation by modality. Audio and video require explicit enablement."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    image: DescriberConfig = DescriberConfig(enabled=True)
    audio: DescriberConfig = DescriberConfig()
    video: DescriberConfig = DescriberConfig()


class RustfsBlobConfig(BaseModel):
    """S3 encrypted-blob storage, env credentials; misconfigured, it falls back to filesystem."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    endpoint: str = ""
    bucket: str = "nora-media"
    access_key_env: str = "RUSTFS_ROOT_USER"
    secret_key_env: str = "RUSTFS_ROOT_PASSWORD"  # noqa: S105 — names an env var, not a secret


class MediaConfig(BaseModel):
    """Optional attachment custody settings. Storage and model input have independent budgets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # No media path key: a record row and its blob are one custody boundary under data_dir.
    enabled: bool = True
    # Names the env var holding the base64-encoded 32-byte AES-256 key. Empty
    # means no key configured, which — like `enabled = false` — is custody OFF. A
    # malformed key degrades to OFF too: never plaintext, never a startup crash.
    encryption_key_env: str = ""
    # Encryption applies to both local and object storage.
    rustfs: RustfsBlobConfig = RustfsBlobConfig()
    # Signal's own attachment ceiling. A refusal is a policy outcome with its
    # own metric label, never a crash and never a truncated blob.
    max_bytes: int = 100 * 1024 * 1024
    # Short, because this runs on the ingest path the SSE reader awaits — the
    # same argument `SignalRoster`'s 4 s makes against `directory`'s 10 s.
    timeout_seconds: float = 8.0

    # Reading an image through a model is separate from retaining its bytes.
    vision_model: str = "opencode-go/mimo-v2.5"
    # Generous, because MiMo reasons before it answers and a transcription of a
    # busy screenshot is long — but capped, so one description cannot eat a turn.
    vision_max_tokens: int = 1024
    vision_reasoning_effort: str = "low"
    # A blob safe to store may be too large for a model request; 8 MiB is a ~10.7 MiB body.
    vision_max_bytes: int = 8 * 1024 * 1024
    # Cap each request within the loop budget: the ceiling is
    # min(this, llm.timeout_seconds * 0.6 / waves).
    vision_timeout_seconds: float = 20.0
    # Keep vision_model as an alias for the image model only.
    describe: DescribersConfig = DescribersConfig()

    # Sticker interpretation costs model calls. Disabling it still allows custody and
    # reuse of previously fetched bytes.
    sticker_descriptions: bool = False
    # One comprehension read per medium, shared; off, custody still records a voice note's words.
    comprehension: bool = True
    comprehension_text_model: str = ""
    # Bound transcript descriptions without truncating stored comprehension. Voice
    # notes retain the spoken words.
    comprehension_render_chars: int = 240
    # Fall back to bare handles on timeout so media lookup cannot stall rendering.
    join_timeout_seconds: float = 3.0
    # Concurrent reads multiply both buffered bytes and model quota usage.
    comprehension_max_concurrent: int = 4
    # Accepted for config compatibility. Sticker reads share the comprehension budget.
    sticker_prompt_max_tokens: int = 1024
    # Accepted for compatibility. Spawned sticker reads ignore this limit.
    sticker_timeout_seconds: float = 20.0
    # Accepted for compatibility. Descriptions are rendered separately from the stored body.
    sticker_description_max_chars: int = 200

    def describer_for(self, modality: str) -> DescriberConfig | None:
        """Resolve a supported modality, preferring an explicit image key over the
        vision_model alias. Return None for unknown modalities: the caller's cue to
        answer unavailable, never nothing_found."""
        # Restrict lookup to declared fields because model attributes also include methods.
        if modality not in DescribersConfig.model_fields:
            return None
        describer: DescriberConfig | None = getattr(self.describe, modality, None)
        if describer is None:
            return None
        if modality == "image" and not describer.model:
            return describer.model_copy(update={"model": self.vision_model})
        return describer


class RouteConfig(BaseModel):
    """Google routing. Restrict the named Maps key to Routes, Places and Geocoding."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    api_key_env: str = "GOOGLE_MAPS_API_KEY"
    routes_url: str = "https://routes.googleapis.com/directions/v2:computeRoutes"
    places_url: str = "https://places.googleapis.com/v1/places:searchText"


class TransitConfig(BaseModel):
    """Fixed endpoints for Hong Kong bus arrivals and their catalogues."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kmb_base_url: str = "https://data.etabus.gov.hk"
    mtr_schedule_url: str = "https://rt.data.gov.hk/v1/transport/mtr/bus/getSchedule"
    mtr_routes_url: str = "https://opendata.mtr.com.hk/data/mtr_bus_routes.csv"
    mtr_stops_url: str = "https://opendata.mtr.com.hk/data/mtr_bus_stops.csv"


class StreetParkingConfig(BaseModel):
    """Transport Department space and occupancy feeds."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    spaces_url: str = "https://resource.data.one.gov.hk/td/psiparkingspaces/spaceinfo/parkingspaces.csv"
    occupancy_url: str = (
        "https://resource.data.one.gov.hk/td/psiparkingspaces/occupancystatus/occupancystatus.csv"
    )


class ToolOriginsConfig(BaseModel):
    """Fixed origins for shared tool catalogues."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    releases_url: str = "https://api.github.com/repos/mikeng-io/nora"
    giphy_url: str = "https://api.giphy.com/v1/gifs"
    parking_index_url: str = "https://static.data.gov.hk/td/parking-vacancy/dataspec/car_park_list.csv"


class PreviewConfig(BaseModel):
    """Optional sender-generated link cards. Disabled by default to avoid fetching
    outbound URLs implicitly."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    timeout_seconds: float = Field(default=3.0, gt=0)
    max_bytes: int = Field(default=262_144, gt=0)
    # Separately switchable: the image is the expensive half (a second fetch, base64 in the body).
    image: bool = True
    image_max_bytes: int = Field(default=262_144, gt=0)


class PresenceConfig(BaseModel):
    """Presence collection, cadence, private refresh and geocoder settings."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    enabled: bool = False
    client_credential_env: str = "LIFE360_CLIENT_CREDENTIAL"
    username_env: str = "LIFE360_USERNAME"
    password_env: str = "LIFE360_PASSWORD"  # noqa: S105 — names an env var, not a secret
    auth_token_env: str = "LIFE360_AUTH_TOKEN"  # noqa: S105 — names an env var, not a secret
    cadence_seconds: float = Field(default=90.0, ge=1.0)
    cadence_moving_seconds: float = Field(default=20.0, ge=1.0)
    cadence_still_seconds: float = Field(default=300.0, ge=1.0)
    retention_days: int = Field(default=720, ge=1)
    metrics_port: int = 9101
    refresh_timeout_seconds: float = Field(default=8.0, ge=0.5)
    refresh_url: str = ""
    geocode_api_key_env: str = "GOOGLE_MAPS_API_KEY"
    google_geocode_url: str = "https://maps.googleapis.com/maps/api/geocode/json"
    geocode_provider: Literal["google", "hkgov"] = "google"
    hkgov_geocode_url: str = ""
    hkgov_token_env: str = "HKGOV_MAPS_TOKEN"  # noqa: S105 — names an env var, not a secret
    hkgov_lang_zh: str = "zh"
    hkgov_lang_en: str = "en"

    managed_circle_ids: tuple[str, ...] = ()
    directory_key_env: str = "NORA_PRESENCE_DIRECTORY_KEY"

    @field_validator("managed_circle_ids")
    @classmethod
    def unique_circles(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not v.strip() or v != v.strip() for v in value) or len(set(value)) != len(value):
            raise ValueError("managed circles must be distinct nonblank identifiers")
        return value

class OnlineConfig(BaseModel):
    """Steam presence settings. Discord voice is wired by its platform."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    api_key_env: str = "STEAM_WEB_API_KEY"
    base_url: str = "https://api.steampowered.com"
    timeout_seconds: float = Field(default=8.0, gt=0)


class MemoryIndexConfig(BaseModel):
    """Graph retrieval can run without vectors. Verify the embedder's model file
    before stamping its fingerprint on vectors."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    refresh_seconds: float = Field(default=60.0, gt=0)
    embed: bool = False
    embedder_url: str = "http://embedder:8080"
    embedder_model: str = "Qwen3-VL-Embedding-2B.Q4_K_M.gguf@7812c91cd1e0"
    embed_batch: int = Field(default=64, ge=1, le=1000)


class AnalyticsConfig(BaseModel):
    """Optional analytics derived from presence records."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    tick_seconds: float = Field(default=120.0, gt=0)
    safety_lag: int = Field(default=600, ge=1)
    settled_seconds: float = Field(default=900.0, ge=0)
    # Fires at lag 0 on purpose, because labelling is recency-gated.
    max_age_seconds: float = Field(default=86_400.0, gt=0)
    batch_limit: int = Field(default=400, ge=1)
    backfill_batch_limit: int = Field(default=20_000, ge=1)
    backfill_threshold: int = Field(default=4_000, ge=1)
    grace_seconds: float = Field(default=60.0, ge=0)
    stay_radius_m: float = Field(default=120.0, gt=0)
    stay_min_dwell_seconds: float = Field(default=600.0, gt=0)
    cluster_eps_m: float = Field(default=100.0, gt=0)
    cluster_min_samples: int = Field(default=3, ge=1)
    min_nights: int = Field(default=3, ge=1)
    min_weekdays: int = Field(default=3, ge=1)
    label_freshness_days: int = Field(default=45, ge=1)
    # Saved-place matching has a separate radius from stay detection: 100-500 m is safe, 50 is not.
    place_match_radius_m: float = Field(default=150.0, ge=100.0, le=500.0)
    # A nearby non-driving fix extends a stay without moving its centre; one stop spread 388 m.
    stay_wander_radius_m: float = Field(default=400.0, gt=0)
    # Require enough prior stays for a meaningful robust score.
    anomaly_min_samples: int = Field(default=5, ge=2)
    # |z| above this increments nora_analytics_anomalies_total: a METRIC only; this
    # substrate emits typed facts, never a consumer-facing alert.
    anomaly_z_threshold: float = Field(default=3.0, gt=0)
    # GPS jitter makes exact route equality unsuitable for repeated trips.
    corridor_max_edit_distance: int = Field(default=2, ge=0)
    corridor_min_samples: int = Field(default=3, ge=1)
    # Read newest first under a bounded pool so old unmatched trips cannot starve new arrivals.
    # Clustering is O(n^2): 500 keeps one subject under ~2% of a 120 s tick.
    corridor_cluster_batch_limit: int = Field(default=500, ge=1)
    # A solitary stray fix would contribute a fabricated zero-speed sample.
    min_trip_fixes: int = Field(default=2, ge=2)
    # Bound a stuck driving flag by elapsed fix time. A silent device cannot advance
    # that clock, so settlement then depends on a gap when fixes resume.
    max_trip_duration_seconds: float = Field(default=10800.0, gt=0)
    # Stay radius (120 m) plus resting-scatter median (~50 m); the wander radius merges neighbours.
    colocation_radius_m: float = Field(default=150.0, gt=0)
    # ...and they overlap at least this long: the stay's own min dwell, so a
    # pass in a lobby is not «together».
    colocation_min_overlap_seconds: float = Field(default=600.0, ge=0)
    # `response_window_seconds`: how long after one of her sends a reply, reaction or
    # edit still counts as answering it.
    response_window_seconds: float = Field(default=3600.0, gt=0)
    # An unquoted reply can follow a recent send directly. Later messages must name Nora to count.
    follow_window_seconds: float = Field(default=120.0, ge=0)
    follow_names: list[str] = Field(default_factory=lambda: ["nora"])
    # «Silent in every room and at home for N days».
    deviation_silence_days: int = Field(default=2, ge=1)
    # «The collector's recorded polls succeeded» means polled at least this often
    # across the span: three still-cadence polls (300 s, `[presence]
    # cadence_still_seconds`). A longer gap is an outage.
    health_max_poll_gap_seconds: float = Field(default=900.0, gt=0)
    tz_name: str = "Asia/Hong_Kong"
    # Use a separate listener so analytics can share a host with Nora and presence.
    metrics_port: int = 9103

    @model_validator(mode="after")
    def _corridor_pool_can_hold_a_corridor(self) -> AnalyticsConfig:
        """The pool must hold enough samples to form at least one corridor."""
        if self.corridor_cluster_batch_limit < self.corridor_min_samples:
            raise ValueError(
                "analytics.corridor_cluster_batch_limit "
                f"({self.corridor_cluster_batch_limit}) is below "
                f"corridor_min_samples ({self.corridor_min_samples}) — no "
                "corridor could ever be created"
            )
        return self


class TavilyBackendConfig(BaseModel):
    """Tavily search options. Resolve the API key from the named environment variable."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    api_key_env: str = "TAVILY_API_KEY"
    url: str = "https://api.tavily.com/search"
    extract_url: str = "https://api.tavily.com/extract"
    search_depth: Literal["basic", "advanced"] = "basic"
    extract_depth: Literal["basic", "advanced"] = "basic"
    # Tavily relevance scores support a cutoff. Exa uses its own ranking without a
    # comparable floor. 0.0 disables it; if every result drops, the read is nothing_found.
    min_score: float = Field(default=0.1, ge=0.0, le=1.0)


class ExaBackendConfig(BaseModel):
    """Exa search and extraction options with an environment-supplied key."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    api_key_env: str = "EXA_API_KEY"
    url: str = "https://api.exa.ai/search"
    contents_url: str = "https://api.exa.ai/contents"
    # The deep* modes routinely outrun [search] timeout_seconds: raise it before choosing one.
    type: Literal[
        "instant", "fast", "auto", "deep-lite", "deep", "deep-reasoning"
    ] = "auto"
    # Exa maxAgeHours: cached page age before a fresh fetch; 0 always crawls, -1 always cached.
    fetch_max_age_hours: int = Field(default=24, ge=-1, le=720)


class SearchConfig(BaseModel):
    """Providers fetch URLs on their own network. Keep size clamps independent of backend selection
    so changing search or extraction providers cannot silently change prompt budgets."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    provider: Literal["tavily", "exa"] = "tavily"
    # Empty means the same as `provider`.
    fetch_provider: Literal["", "tavily", "exa"] = ""
    max_results: int = Field(default=5, ge=1, le=20)
    content_max_chars: int = Field(default=1500, ge=1)
    extract_max_chars: int = Field(default=3000, ge=1)
    timeout_seconds: float = 12.0
    tavily: TavilyBackendConfig = TavilyBackendConfig()
    exa: ExaBackendConfig = ExaBackendConfig()

    @property
    def api_key_env(self) -> str:
        """Derive the key variable from the selected backend to avoid conflicting settings."""
        return self.exa.api_key_env if self.provider == "exa" else self.tavily.api_key_env


class InstagramSummonsConfig(BaseModel):
    """Enable consumption and live posting separately. Dry runs stage replies. Live
    posting also needs bridge permission. Events arrive by SSE, so poll_seconds
    exists only for config compatibility."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    mode: Literal["dry_run", "live"] = "dry_run"
    poll_seconds: float | None = None  # DEPRECATED, read by nothing: see above
    # Only backlog brake: a card replayed later than this is recorded stale, never answered.
    max_age_minutes: float = Field(default=60.0, gt=0)
    handle: str = "noraexample"


class InstagramSocialConfig(BaseModel):
    """Instagram profile, story and account reads share the bridge session with
    independently enabled messaging."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    base_url: str = "http://instagram-bridge:18082"
    # Comfortably under the tool's own budget and well over a reel read: the bridge
    # does a cheap `latest_reel_media` probe and then at most one `FetchReel`,
    # neither of which drives a browser, so nothing here needs the OpenCLI path's 90s.
    timeout_seconds: float = Field(default=30.0, gt=0)
    summons: InstagramSummonsConfig = Field(default_factory=InstagramSummonsConfig)

    @model_validator(mode="after")
    def _summons_needs_the_instagram_backend(self) -> InstagramSocialConfig:
        if self.summons.enabled and not self.enabled:
            raise ValueError(
                "[social.instagram.summons] enabled needs [social.instagram] "
                "enabled: a summons is read and answered over the same bridge"
            )
        return self


class LinkedInSocialConfig(BaseModel):
    """LinkedIn reads through the host's OpenCLI session. Off by default because it reads
    a logged-in account's view: use a dedicated account with profile viewing private."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False


class SocialPollConfig(BaseModel):
    """Poll member accounts for new social content before fetching details."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Off: it reads through her messaging login, so a checkpoint costs her Instagram presence.
    enabled: bool = False
    tick_seconds: float = Field(default=600.0, gt=0)
    floor_minutes: float = Field(default=30.0, gt=0)
    activity_multiplier: float = Field(default=3.0, ge=1)
    ceiling_hours: float = Field(default=6.0, gt=0)
    hourly_budget: int = Field(default=60, ge=1)
    back_off_start_minutes: float = Field(default=15.0, gt=0)
    back_off_max_hours: float = Field(default=6.0, gt=0)
    jitter_seconds: float = Field(default=10.0, ge=0)
    # 0 turns that stage off, here and in the page and recount knobs below.
    perception_daily_cap: int = Field(default=200, ge=0)
    backfill_full_history: bool = False
    backfill_max_days: float = Field(default=90.0, gt=0)
    backfill_max_items: int = Field(default=50, ge=0)
    backfill_pages_per_tick: int = Field(default=2, ge=0)
    relist_pages_per_tick: int = Field(default=2, ge=0)
    recount_interval_hours: float = Field(default=24.0, ge=0)

    @model_validator(mode="after")
    def _bounds_are_ordered(self) -> SocialPollConfig:
        if self.floor_minutes > self.ceiling_hours * 60:
            raise ValueError(
                "[social.poll] floor_minutes must not exceed ceiling_hours: no member "
                "could be probed by the ceiling"
            )
        if self.back_off_start_minutes > self.back_off_max_hours * 60:
            raise ValueError(
                "[social.poll] back_off_start_minutes must not exceed back_off_max_hours"
            )
        return self


class SocialConfig(BaseModel):
    """Read-only social providers backed by host or bridge sessions. The bridge enforces
    its own read-only allowlist before spawning any opencli subprocess."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    bridge_url: str = "http://127.0.0.1:19826"
    # Must exceed the bridge's subprocess timeout (~75 s, over OpenCLI's 60 s browser timeout).
    timeout_seconds: float = Field(default=90.0, gt=0)
    content_max_chars: int = Field(default=4000, ge=1)
    # Off: expiry deletes story bytes for good. Post and reel bytes are never deleted.
    story_expiry_enabled: bool = False
    story_media_keep_days: int = Field(default=7, ge=0)
    story_media_keep_max_days: int = Field(default=30, ge=1)
    instagram: InstagramSocialConfig = Field(default_factory=InstagramSocialConfig)
    linkedin: LinkedInSocialConfig = Field(default_factory=LinkedInSocialConfig)
    poll: SocialPollConfig = Field(default_factory=SocialPollConfig)

    @model_validator(mode="after")
    def _linkedin_needs_the_opencli_bridge(self) -> SocialConfig:
        if self.linkedin.enabled and not self.enabled:
            raise ValueError(
                "[social.linkedin] enabled needs [social] enabled: LinkedIn is "
                "read through the same host-side OpenCLI bridge as X"
            )
        return self

    @model_validator(mode="after")
    def _the_story_bounds_are_ordered(self) -> SocialConfig:
        if self.story_media_keep_days > self.story_media_keep_max_days:
            raise ValueError(
                "[social] story_media_keep_days must not exceed story_media_keep_max_days: "
                "the hard limit is the latest a story frame's bytes are kept"
            )
        return self

    @model_validator(mode="after")
    def _the_poller_needs_the_instagram_backend(self) -> SocialConfig:
        if self.poll.enabled and not self.instagram.enabled:
            raise ValueError(
                "[social.poll] enabled needs [social.instagram] enabled: the poller "
                "reads through the same bridge"
            )
        return self


class WeatherConfig(BaseModel):
    """Optional current weather and forecasts for weather_read."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    provider: Literal["hko"] = "hko"
    url: str = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php"
    lang: str = "tc"
    timeout_seconds: float = Field(default=8.0, gt=0)


class SpeechQwenConfig(BaseModel):
    """Local Qwen runtime device, independent of either role's model choice."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    device: Literal["cpu", "vulkan"] = "cpu"


class SpeechSttConfig(BaseModel):
    """Transcribe voice notes through the local OpenAI-compatible endpoint. Speech
    needs a transcript independently of media descriptions."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    endpoint: str = "http://stt:8000"
    model: str = "noise-detection"
    qwen: SpeechQwenConfig = SpeechQwenConfig()
    language: str = "yue"
    timeout_seconds: float = Field(default=30.0, gt=0)


class SpeechEntryConfigBase(BaseModel):
    """Shared config for one `[speech.tts] sidecars` entry; see `SidecarEntry`."""

    model_config = ConfigDict(extra="forbid")


class SidecarEntry(SpeechEntryConfigBase):
    """Map a bare guild ID to the controller that owns its voice connection."""

    guild: str
    endpoint: str

    @field_validator("guild")
    @classmethod
    def _bare_guild_id(cls, value: str) -> str:
        value = value.strip()
        if not value or "/" in value:
            raise ValueError(
                f"sidecars entry guild {value!r} must be a bare Discord guild "
                "id, not \"<guild_id>/<channel_id>\" — an entry maps a GUILD "
                "to the audio-controller that owns its voice connection "
                "(docs/design/voice/). Where a guild's SPEECH is "
                "recorded is policy.toml's `voice = true`, not here."
            )
        return value

    @field_validator("endpoint")
    @classmethod
    def _non_empty_base(cls, value: str) -> str:
        # STRIPPED, not merely checked: composition passes the value to the client
        # as loaded, so a padded " http://voice-sidecar:4600" would load clean and
        # die at the first request with a URL error instead of at load.
        value = value.strip()
        if not value:
            raise ValueError(
                "a sidecars entry has an empty endpoint. An entry with no "
                "controller behind it would admit a join the hub then cannot "
                "make — leave the guild out to mean 'no voice here', which "
                "fails closed."
            )
        return value


class SpeechTtsFormatConfig(BaseModel):
    """Fit a spoken reply to the synthesis provider's input constraints."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # A model rewrite is spoken only when a code check finds every letter and digit
    # of her reply unchanged and in order.
    mode: Literal["off", "normalise", "model"] = "off"
    # The formatter's independently configured model alias.
    model: str = "nora-gate"
    reasoning_effort: Literal[
        "", "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] = "none"
    timeout_seconds: float = Field(default=2.0, gt=0, le=10)
    max_tokens: int = Field(default=1024, ge=64)
    min_chars: int = Field(default=12, ge=0)
    max_chars: int = Field(default=200, ge=1)

    @model_validator(mode="after")
    def _bounds_are_ordered(self) -> SpeechTtsFormatConfig:
        if self.min_chars > self.max_chars:
            raise ValueError(
                "[speech.tts.format] min_chars is above max_chars, so no reply "
                "would ever be formatted"
            )
        return self


class SpeechTtsConfig(BaseModel):
    """Optional voice-channel synthesis through the configured provider."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    provider: str = ""
    voice: str = ""
    api_key_env: str = "MINIMAX_CN_API_KEY"
    # MiniMax uses 1.0 for natural speed and source volume. Pitch is in semitones.
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    # `pitch` is the one INTEGER knob in voice_setting (MiniMax schema: `type: integer` in
    # [-12, 12]); a float default would change the wire from `0` to `0.0`.
    pitch: int = Field(default=0, ge=-12, le=12)
    vol: float = Field(default=1.0, ge=0.1, le=10.0)
    # Omit an empty emotion so the provider chooses its default. speech-2.8-turbo does
    # not support `whisper`, so it is not accepted.
    emotion: Literal["", "happy", "sad", "angry", "fearful", "disgusted",
                     "surprised", "calm", "fluent"] = ""
    # `voice_setting.text_normalization`: the vendor's Chinese/English normalization, said
    # to improve digit reading at a small latency cost. Off by default, the vendor's default.
    text_normalization: bool = False
    # MiniMax applies original/replacement pairs to every request. Validate at startup
    # to avoid mid-turn rejection.
    pronunciation: list[str] = Field(default_factory=list)
    # The speech formatter: see SpeechTtsFormatConfig.
    format: SpeechTtsFormatConfig = SpeechTtsFormatConfig()
    # Vertex AI Gemini-TTS settings when provider = "vertex".
    vertex: VertexTtsConfig = VertexTtsConfig()
    # Accepted and validated, but nothing reads them: the controller hard-cuts speech over music.
    duck_gain: float = Field(default=0.25, gt=0, lt=1)
    duck_ramp_ms: int = Field(default=150, gt=0)
    # Per-guild controller routing, and the join allow-list: empty leaves the voice seam unwired.
    sidecars: list[SidecarEntry] = Field(default_factory=list)

    @property
    def sidecars_by_guild(self) -> dict[str, str]:
        """`{guild_id: endpoint}`, the shape every consumer wants, built from the list the parity
        gate needs. Duplicate guilds are refused at load, so this never silently drops one."""
        return {entry.guild: entry.endpoint for entry in self.sidecars}

    @field_validator("pronunciation")
    @classmethod
    def _pronunciation_entries_are_pairs(cls, value: list[str]) -> list[str]:
        """MiniMax requires one slash with nonempty text on both sides."""
        for entry in value:
            original, sep, replacement = entry.partition("/")
            if not sep or not original.strip() or not replacement.strip() or "/" in replacement:
                raise ValueError(
                    f"[speech.tts] pronunciation entry {entry!r} is not "
                    "'original/replacement' (one slash, both sides non-empty)"
                )
        return value

    @model_validator(mode="after")
    def _no_guild_is_listed_twice(self) -> SpeechTtsConfig:
        """A guild can have only one voice controller."""
        seen: set[str] = set()
        for entry in self.sidecars:
            if entry.guild in seen:
                raise ValueError(
                    f"[speech.tts] sidecars lists guild {entry.guild!r} twice — "
                    "one guild has exactly one audio-controller "
                    "(docs/design/voice/)"
                )
            seen.add(entry.guild)
        return self


class SpeechWakeConfig(BaseModel):
    """Wake detection settings shared with the standalone voice wake container. It loads
    them once at boot, so a change needs a voice-wake restart."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    threshold: float = Field(default=0.5, ge=0, le=1)
    model_path: str = "/app/models/喂Nora.onnx"
    stt_model: str = "sensevoice"
    # Silero detects the end of speech in 80 ms chunks when VAD is enabled.
    vad_enabled: bool = True
    vad_threshold: float = Field(default=0.5, ge=0, le=1)
    silence_tail_ms: int = Field(default=800, gt=0)
    max_utterance_s: float = Field(default=10.0, gt=0)
    silence_rms: float = Field(default=400.0, ge=0)


class SpeechConfig(BaseModel):
    """Configure local transcription and cloud synthesis independently."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    stt: SpeechSttConfig = SpeechSttConfig()
    tts: SpeechTtsConfig = SpeechTtsConfig()
    wake: SpeechWakeConfig = SpeechWakeConfig()


class HeartbeatConfig(BaseModel):
    """Enable and bound the graph proactive delivery poller."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    tick_seconds: float = 60.0
    timeout_seconds: float = 120.0


class ComputeConfig(BaseModel):
    """Optional poller for jobs whose results arrive after the initiating turn."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    poll_tick_seconds: float = 10.0


class ComputerLimitsConfig(BaseModel):
    """Reserved limits for the less-trusted computer; computerd ignores them even when sent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cpu_seconds: int | None = Field(default=None, gt=0)
    max_processes: int | None = Field(default=None, gt=0)
    max_file_bytes: int | None = Field(default=None, gt=0)

    def as_pairs(self) -> tuple[tuple[str, int], ...]:
        return tuple(
            (name, value) for name, value in self.model_dump().items() if value is not None
        )


class ComputerSessionsConfig(BaseModel):
    """Bound room-scoped computer sessions spanning multiple calls. Expiry never ends a
    tmux job and never deletes a file, a profile or an audit row."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    idle_expiry_hours: int = Field(default=24, gt=0)
    max_running_days: int = Field(default=7, gt=0)
    lapsed_visible_hours: int = Field(default=24, gt=0)
    sweep_interval_seconds: float = Field(default=300.0, gt=0)
    idle_after_minutes: int = Field(default=30, gt=0)


class ComputerBrowseConfig(BaseModel):
    """Delegate a bounded browser task in the room's browser."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    model: str = ""
    max_tokens: int = Field(default=4096, gt=0)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_steps: int = Field(default=25, gt=0)
    timeout_seconds: float = Field(default=240.0, gt=0)
    turns: int = Field(default=40, gt=0)
    output_tokens: int = Field(default=12000, gt=0)
    total_tokens: int = Field(default=400_000, gt=0)
    read_chars: int = Field(default=6000, gt=0)


class ComputerContextConfig(BaseModel):
    """Size the computer state window rebuilt on each tag and fire turn."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    active_days: int = Field(default=7, gt=0)
    recent_file_days: int = Field(default=7, gt=0)
    max_open_sessions: int = Field(default=5, gt=0)
    max_lapsed_sessions: int = Field(default=3, ge=0)
    max_tmux: int = Field(default=5, ge=0)
    # Processes the room's user owns (a `nohup … &` job has no tmux session).
    max_processes: int = Field(default=5, ge=0)
    max_files: int = Field(default=8, ge=0)
    max_runs: int = Field(default=5, ge=0)
    # The newest Drop links the room made (`computer_export`), each with
    # the artifact_id a revision needs to keep the same link.
    max_links: int = Field(default=3, ge=0)
    max_tokens: int = Field(default=400, gt=0)
    # The machine read must never hold a reply: past this the block renders from the database.
    read_timeout_seconds: float = Field(default=1.5, gt=0)
    state_cache_seconds: float = Field(default=30.0, ge=0)


class ComputerScopedConfig(BaseModel):
    """Isolate computer scopes in separate microVMs. A scope with no record is
    unavailable, never the shared VM."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    registry: str = ""
    lifecycle_socket: str = ""
    # The computer's own credential; scoped mode refuses to start without it.
    redis_url_env: str = "NORA_COMPUTER_REDIS_URL"
    browser_idle_seconds: float = Field(default=600.0, gt=0)
    browser_sweep_seconds: float = Field(default=30.0, gt=0)


class ComputerConfig(BaseModel):
    """Configure access to computer tools and the service that runs them."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    base_url: str = "http://172.17.0.1:18765"
    # Startup refuses `enabled` with this variable unset or empty.
    token_env: str = "NORA_COMPUTER_TOKEN"  # noqa: S105 — names an env var, not a secret
    # `pending_dir`/`state_dir` live under this app-owned private root (`/app/state`);
    # an eval subject points it at its case workdir via `Spec.overrides`, never shared.
    state_dir: str = "/app/state"
    request_timeout_seconds: float = Field(default=30.0, gt=0)
    run_timeout_seconds: int = Field(default=120, gt=0)
    max_run_timeout_seconds: int = Field(default=900, gt=0)
    max_output_chars: int = Field(default=8000, gt=0)
    max_read_chars: int = Field(default=20000, gt=0)
    # `computer_export` / `computer_import`: the largest file either moves. At most computerd's own
    # transfer cap (`MAX_TRANSFER_BYTES`, 50 MiB), which would refuse a larger one anyway.
    export_max_bytes: int = Field(default=25 * 1024 * 1024, gt=0, le=50 * 1024 * 1024)
    import_max_bytes: int = Field(default=25 * 1024 * 1024, gt=0, le=50 * 1024 * 1024)
    limits: ComputerLimitsConfig = ComputerLimitsConfig()
    sessions: ComputerSessionsConfig = ComputerSessionsConfig()
    context: ComputerContextConfig = ComputerContextConfig()
    browse: ComputerBrowseConfig = ComputerBrowseConfig()
    scoped: ComputerScopedConfig = ComputerScopedConfig()

    @model_validator(mode="after")
    def _default_run_within_max(self) -> ComputerConfig:
        if self.run_timeout_seconds > self.max_run_timeout_seconds:
            raise ValueError(
                "[computer] run_timeout_seconds must not exceed max_run_timeout_seconds"
            )
        return self


class OtpConfig(BaseModel):
    """One-time code delivery by private Signal or WhatsApp message. A code goes only to
    somebody in identity.toml."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    # HMAC key the codes are hashed under, so the table cannot be turned back into codes.
    secret_env: str = "NORA_OTP_SECRET"  # noqa: S105 — names an env var, not a secret
    # The portal's bearer token, because /app/v1 otherwise trusts whoever reaches the port.
    api_token_env: str = "NORA_OTP_API_TOKEN"  # noqa: S105 — names an env var, not a secret
    ttl_seconds: int = Field(default=300, gt=0, le=3600)
    max_attempts: int = Field(default=5, gt=0, le=20)
    max_per_hour: int = Field(default=5, gt=0, le=60)
    # The day cap bounds what a stranger who knows somebody's number can send them and guess.
    max_per_day: int = Field(default=10, gt=0, le=200)


class StandingConfig(BaseModel):
    """Model and store budget for the graph debrief."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    timeout_seconds: float = Field(default=20.0, gt=0)
    store_timeout_seconds: float = Field(
        default=DEFAULT_STANDING_STORE_TIMEOUT_SECONDS, gt=0)
    model: str = ""
    reasoning_effort: Literal[
        "", "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] = ""
    max_slot_hold_seconds: float = Field(default=100.0, gt=0)


class RetentionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    horizon_days: dict[str, Annotated[int, Field(strict=True, ge=1)]] = Field(default_factory=dict)

    @field_validator("horizon_days")
    @classmethod
    def _known_sources(cls, values: dict[str, int]) -> dict[str, int]:
        from nora.memory import ITEM_SOURCES, PROTECTED_ITEM_SOURCES

        allowed = ITEM_SOURCES.keys() - PROTECTED_ITEM_SOURCES - {"presence_fixes"}
        if unsupported := values.keys() - allowed:
            raise ValueError(f"unsupported retention sources: {', '.join(sorted(unsupported))}")
        return values


class MemoryConfig(BaseModel):
    """The memory index and retention settings."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    index: MemoryIndexConfig = MemoryIndexConfig()
    retention: RetentionConfig = RetentionConfig()


class LessonsConfig(BaseModel):
    """`[lessons]`: the lesson settings the graph's lesson check reads.

    **Off by default, and off is the safe reading.** The old key `render` is refused at
    load: tag and fire turns read the graph's lessons."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    #: How far back the correction fast path looks on a unit's first session (the lower edge of its
    #: window when no session has settled yet). **604800** (7 days): a unit's whole history is not
    #: handed in as corrections.
    stale_seconds: int = Field(default=604_800, ge=3600)
    #: A lesson not re-evidenced (written or reinforced) for this long is retired by code.
    #: **5184000** (60 days); unmeasured.
    horizon_seconds: int = Field(default=5_184_000, ge=86_400)
    #: Closed episodes one session is handed, the newest. What is past it is consumed, as a
    #: Character session's backlog is.
    batch_limit: int = Field(default=100, ge=1)
    # Let corrections settle before bypassing the episode threshold. Zero disables early delivery.
    correction_quiet_seconds: int = Field(default=600, ge=0)

    #: The lesson check uses low effort by default to judge against the law.
    check_reasoning_effort: str = ""
    #: Its wall clock and output ceiling. The answer is one JSON object with a sentence in it; 2048
    #: leaves a reasoning model room before it answers.
    check_timeout_seconds: float = Field(default=60.0, gt=0)
    check_max_tokens: int = Field(default=2048, ge=128)


class JudgeConfig(BaseModel):
    """Independent judge for lesson checks and grading. Evals use `[evals] judge_model`."""

    model_config = ConfigDict(extra="forbid")
    model: str = ""  # An empty value falls back to [llm] model.


class XaiImageGenConfig(BaseModel):
    """xAI generation models and provider authentication."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    issuer_url: str = "https://auth.x.ai"
    base_url: str = "https://api.x.ai"
    model: str = "grok-imagine-image"
    quality_model: str = "grok-imagine-image-quality"
    timeout_seconds: float = 90.0
    refresh_token_env: str = "XAI_OAUTH_REFRESH_TOKEN"  # noqa: S105 — names an env var, not a secret
    # xAI accepts at most five references. An override may only reduce that limit.
    max_reference_images: int | None = Field(default=None, ge=1, le=5)
    keepalive: bool = True
    refresh_interval_hours: float = Field(default=24.0, ge=1, le=72)


_GptImageQuality = Literal["low", "medium", "high", "xhigh", "max", "auto"]


class _GptImageLaneConfig(BaseModel):
    """Every GPT Image lane's knobs; the qualities map `"standard"` / `"quality"`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = Field(default="gpt-image-2.6-flare", min_length=1)
    standard_quality: _GptImageQuality = "medium"
    high_quality: _GptImageQuality = "high"
    timeout_seconds: float = Field(default=180.0, gt=0)
    #: References per call; unset is `GPT_IMAGE_MAX_REFERENCE_IMAGES`, a value only lowers it.
    max_reference_images: int | None = Field(default=None, ge=1, le=16)
    #: Most GIF frames (the API takes 2..16); 0 makes stills only (a model before gpt-image-2.6).
    max_gif_frames: Literal[0] | Annotated[int, Field(ge=2, le=16)] = 0


class OpenAICodexImageGenConfig(_GptImageLaneConfig):
    """Image generation through a ChatGPT subscription. The Responses model hosts the image tool."""

    issuer_url: str = "https://auth.openai.com"
    base_url: str = "https://chatgpt.com/backend-api/codex"
    responses_model: str = Field(default="gpt-5.5", min_length=1)
    refresh_token_env: str = Field(default="OPENAI_CODEX_REFRESH_TOKEN", min_length=1)
    keepalive: bool = True
    refresh_interval_hours: float = Field(default=24.0, ge=1, le=72)


class OpenAIImageGenConfig(_GptImageLaneConfig):
    """`[image_gen.openai]`: gpt-image on the platform API, billed per token; the cap is the
    project's enforced hard spend limit. `api_key_env` NAMES the key's env var, never the key."""

    api_key_env: str = Field(default="OPENAI_IMAGE_API_KEY", min_length=1)
    base_url: str = "https://api.openai.com/v1"


class ImageGenConfig(BaseModel):
    """Require explicit enablement and held reference images. A missing provider leaves
    generation unavailable. `provider` selects `xai`, `openai_codex`, `openai` or `vertex`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    provider: str = "xai"
    state_dir: str = "/app/state"
    # A reference uploads to a third-party cloud, so off; when on, each reference is still
    # a Nora-held custody handle, never an external URL.
    allow_reference_images: bool = False

    xai: XaiImageGenConfig = XaiImageGenConfig()
    openai_codex: OpenAICodexImageGenConfig = OpenAICodexImageGenConfig()
    openai: OpenAIImageGenConfig = OpenAIImageGenConfig()
    vertex: VertexImageGenConfig = VertexImageGenConfig()


class MiniMaxCnVideoGenConfig(BaseModel):
    """MiniMax CN video model and provider settings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    model: str = "MiniMax-H3"
    api_key_env: str = "MINIMAX_CN_API_KEY"
    host: str = "https://api.minimaxi.com"
    timeout_seconds: float = Field(default=45.0, gt=0)


class VideoGenConfig(BaseModel):
    """Explicit opt-in limits spend. Reference clips are billed alongside output and
    share a 15 s video input cap."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    provider: Literal["minimax_cn"] = "minimax_cn"
    resolution: Literal["480P"] = "480P"
    duration_seconds: int = Field(default=15, ge=4, le=15)
    # Explicit, never adaptive: the live API refuses adaptive for a reference task.
    ratio: str = "3:4"
    # The same privacy gate [image_gen] has.
    allow_reference_images: bool = False
    allow_reference_video: bool = False
    allow_reference_audio: bool = False
    reference_seconds: float = Field(default=6.0, ge=6.0, le=15.0)
    max_clips_per_room_per_day: int = Field(default=1, ge=0)

    minimax_cn: MiniMaxCnVideoGenConfig = MiniMaxCnVideoGenConfig()

    @model_validator(mode="before")
    @classmethod
    def _old_cap_key_is_refused(cls, data: object) -> object:
        if isinstance(data, dict) and "max_clips_per_day" in data:
            raise ValueError(
                "[video_gen] max_clips_per_day was renamed max_clips_per_room_per_day "
                "(2026-10-09): the cap now counts each room's clips separately, not all "
                "rooms together. Rename the key; it is not read under the old name"
            )
        return data

    @field_validator("ratio")
    @classmethod
    def _ratio_is_explicit(cls, value: str) -> str:
        text = value.strip()
        if text.lower() == "adaptive":
            raise ValueError(
                '[video_gen] ratio = "adaptive" is refused: the live API rejected it for a '
                'reference task on 2026-10-02. Name the ratio, e.g. "3:4"'
            )
        left, sep, right = text.partition(":")
        if not (sep and left.isdigit() and right.isdigit() and int(left) and int(right)):
            raise ValueError(f'[video_gen] ratio must be "W:H", e.g. "3:4"; got {value!r}')
        return text


class MusicConfig(BaseModel):
    """Optional Discord music playback and audio controller settings."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    idle_timeout_seconds: float = 300.0
    # Accepted but effectively zero: the controller has no local playback to blend.
    crossfade_seconds: float = 0.0
    autoplay_enabled: bool = False
    autoplay_prewarm_seconds: float = 0.0


class DoctrineConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    dir: Path
    reload: Literal["mtime", "startup"]
    strict: bool
    # BCP 47 tag for deployment language, shared across prompts.
    language_hint: str
    canary: str
    # Accepted for old private files; the authored identity owns the value.
    legacy_display_name: str | None = Field(default=None, alias="display_name", exclude=True)

    @cached_property
    def display_name(self) -> str:
        from nora.doctrine.loader import identity_name

        return identity_name(self.dir)

    @model_validator(mode="after")
    def _resolve_paths(self, info: ValidationInfo) -> DoctrineConfig:
        _resolve_context_field(self, "dir", info)
        return self


# Cognition sessions span tasks and need larger round, token and time budgets than a tag.
COGNITION_TURNS = 200
COGNITION_TOTAL_TOKENS = 10_240_000
COGNITION_OUTPUT_TOKENS = 120_000
COGNITION_TIMEOUT_SECONDS = 3600.0


class DreamBudgetConfig(BaseModel):
    """Configuration defaults for the Dreamer model budget."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    turns: int = Field(default=6, ge=1)
    total_tokens: int = Field(default=40_000, ge=1)
    output_tokens: int = Field(default=4_000, ge=1)
    timeout_seconds: float = Field(default=120.0, gt=0)
    # Legacy call ceilings remain readable. Cognition rejects all three.
    max_memory_calls: int = Field(default=2, ge=1)

    tool_calls: dict[str, int] = Field(default_factory=dict)

    max_tool_calls: int | None = Field(default=None, ge=1)

    @field_validator("tool_calls")
    @classmethod
    def _positive_tool_calls(cls, value: dict[str, int]) -> dict[str, int]:
        for name, ceiling in value.items():
            if ceiling < 1:
                raise ValueError(
                    f"tool_calls[{name!r}] = {ceiling} — a ceiling below 1 is a "
                    "tool the adaptor holds and may never call; drop it from "
                    "the adaptor's subset instead, where it is visible"
                )
        return value


# Use a flat margin because the remaining local database calls do not scale with model budgets.
_DREAM_UNIT_HOLD_MARGIN_SECONDS = 300.0


class DreamerConfig(BaseModel):
    """Dreamer model, instruction corpus and backward-compatible configuration fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    dir: Path = Path("nora/dreamer")
    store_timeout_seconds: float = Field(
        default=DEFAULT_DREAM_STORE_TIMEOUT_SECONDS, gt=0)
    reload: Literal["mtime", "startup"] = "mtime"
    strict: bool = True
    # Empty = `[llm].model`. Never read directly — `Config.dreamer_model()` is the only resolver.
    model: str = ""
    # 0 inherits the main per-call ceiling, not budgets.output_tokens; binding raises
    # PartialReplyError.
    max_tokens: int = Field(default=0, ge=0)
    # Empty inherits the main model's reasoning effort. Typed so a typo fails at boot, not
    # as a provider 400. Reasoning is billed as completion: at "low" it can fill the
    # ceiling and return an empty list where "none" does not.
    reasoning_effort: Literal[
        "", "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] = ""
    budgets: dict[str, DreamBudgetConfig] = Field(default_factory=dict)
    # Legacy hold value validated when explicitly configured.
    max_unit_hold_seconds: float | None = Field(default=None, gt=0)

    def budget_for(self, adaptor: str) -> DreamBudgetConfig:
        """Return a bounded fallback even for an adaptor without an explicit budget."""
        if adaptor == "cognition" and adaptor not in self.budgets:
            # Override generic adaptor defaults: sessions bound rounds, tokens, time.
            return DreamBudgetConfig(
                turns=COGNITION_TURNS, total_tokens=COGNITION_TOTAL_TOKENS,
                output_tokens=COGNITION_OUTPUT_TOKENS,
                timeout_seconds=COGNITION_TIMEOUT_SECONDS,
            )
        return self.budgets.get(adaptor, DreamBudgetConfig())


class CognitionConfig(BaseModel):
    """Graph wake and review settings. Wake enablement follows the Dreamer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tick_seconds: float = Field(default=30.0, gt=0)
    quiet_seconds: float = Field(default=1800.0, ge=0)
    cue_quiet_seconds: float = Field(default=120.0, ge=0)
    # Read by nothing: a Rollup stimulus rides the next wake instead of waiting.
    # Kept because `extra="forbid"` would make a host config.toml that still carries
    # the line refuse to boot; it goes when the operator removes it from that file.
    rollup_delay_seconds: float = Field(default=60.0, ge=0)
    batch_max: int = Field(default=80, ge=1)
    batch_min: int = Field(default=10, ge=1)
    max_age_seconds: float = Field(default=3600.0, gt=0)
    sweep_seconds: float = Field(default=86_400.0, gt=0)
    cooldown_seconds: float = Field(default=300.0, ge=0)
    max_concurrent_sessions: int = Field(default=2, ge=1)
    reply_quiet_seconds: float = Field(default=600.0, ge=0)
    # The daily floors, local wall-clock "HH:MM" in `timezone`: each wakes a
    # session with a `time` item that reviews the notebook.
    time_floors: list[str] = Field(default_factory=lambda: ["07:00", "00:00"])
    timezone: str = "Asia/Hong_Kong"
    floor_grace_seconds: float = Field(default=3600.0, ge=0)
    # Include room-bound time stimuli for upcoming open events at the floor wake.
    upcoming_days: float = Field(default=3.0, ge=0)
    store_timeout_seconds: float = Field(default=5.0, gt=0)
    #: Agenda items per session; a starting value.
    max_items: int = Field(default=12, ge=1)
    # The pass timeout must expire before this deadline. An expired wake releases its
    # unit and returns its stimuli to pending.
    session_timeout_seconds: float = Field(default=3900.0, gt=0)
    #: At most this many self-set wakes pending per unit; a starting value.
    max_self_wakes: int = Field(default=5, ge=1)
    # A rolling 24-hour limit bounds repeated wake scheduling even when pending slots clear quickly.
    max_self_wakes_per_day: int = Field(default=12, ge=1)
    # Double the delay on consecutive failures up to the cap. A closed session resets
    # backoff. Limit attempts so a failing agenda cannot retry forever.
    backoff_max_seconds: float = Field(default=21600.0, gt=0)
    max_consecutive_failures: int = Field(default=5, ge=1)
    # Prompt budget for Record rows and Register index lines; the oldest messages drop first.
    record_chars: int = Field(default=40000, ge=500)
    message_chars: int = Field(default=400, ge=40)
    register_lines: int = Field(default=40, ge=1)
    # Include Nora's own sends with authorship so replies have context.
    own_send_lookback_seconds: float = Field(default=1800.0, ge=0)
    own_sends_max: int = Field(default=6, ge=0)
    # Only strike a repeated overflow near a known model window. Strands can also classify rate
    # limits or service errors as context overflow, so unknown windows require infra backoff.
    model_window_tokens: int | None = Field(default=None, ge=1000)
    overflow_window_fraction: float = Field(default=0.8, gt=0, le=1)

    @field_validator("time_floors")
    @classmethod
    def _floors_are_wall_clock(cls, value: list[str]) -> list[str]:
        for floor in value:
            hh, _, mm = floor.partition(":")
            if not (hh.isdigit() and mm.isdigit() and len(mm) == 2
                    and 0 <= int(hh) < 24 and 0 <= int(mm) < 60):
                raise ValueError(f"time_floors entry {floor!r} is not HH:MM")
        return value

    @field_validator("timezone")
    @classmethod
    def _zone_exists(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value


class SubagentConfig(BaseModel):
    """Background worker for one objective and one deferred report."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    # Keep reasoning effort low to leave tokens for the worker's task.
    reasoning_effort: Literal[
        "none", "minimal", "low", "medium", "high", "xhigh", "max"
    ] = "low"


class AssessConfig(BaseModel):
    """Nightly data quality checks and model-based assessment."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Off refuses `nora assess run-nightly`; it never skips a read silently.
    mode: Literal["off", "on"] = "off"
    # Local HH:MM for the external scheduler, also shown in CLI help.
    nightly_at: str = "03:00"
    timezone: str = "Asia/Hong_Kong"
    #: How far back `rollup_incremental_vs_batch` (`nora.app.assess_dq`) rebuilds when
    #: asked to: a window, not the whole Record, because a full rebuild on the
    #: deployment's real history is real work.
    rollup_diff_window_seconds: float = Field(default=86_400.0, gt=0)
    store_timeout_seconds: float = Field(default=5.0, gt=0)

    @field_validator("nightly_at")
    @classmethod
    def _nightly_at_is_wall_clock(cls, value: str) -> str:
        hh, _, mm = value.partition(":")
        if not (hh.isdigit() and mm.isdigit() and len(mm) == 2
                and 0 <= int(hh) < 24 and 0 <= int(mm) < 60):
            raise ValueError(f"nightly_at {value!r} is not HH:MM")
        return value

    @field_validator("timezone")
    @classmethod
    def _zone_exists(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value


class LineageConfig(BaseModel):
    """Prefill lineage mode. Shadow measures withholding while serving the block.
    On withholds failed blocks. Graph reads apply scope in every mode."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: Literal["off", "shadow", "on"] = "off"


#: Dot-separated host labels of letters, digits and inner hyphens (no trailing dot).
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
_HOST_LABELS = re.compile(rf"{_LABEL}(?:\.{_LABEL})*")


class DocumentsConfig(BaseModel):
    """Enable document publication, reading and status changes together."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    # Use the public app origin so recipients receive reachable document links. A link
    # carries the document's 12-hex handle, never its UUID (blocked at egress).
    public_url: str = ""

    @field_validator("public_url")
    @classmethod
    def _public_url_is_an_origin(cls, value: str) -> str:
        if not value:
            return value
        parts = urlsplit(value)
        try:
            port = parts.port  # raises on a non-numeric or out-of-range port
        except ValueError:
            port = -1
        host = parts.hostname or ""
        bad = (
            parts.scheme not in ("http", "https")
            # Letters, digits and hyphens in dot-separated labels: no control character,
            # backslash, `+`, underscore or trailing dot can get into a link she sends.
            or _HOST_LABELS.fullmatch(host) is None
            or port == -1
            or parts.username is not None
            or parts.password is not None
            or parts.path not in ("", "/")
            or parts.query
            or parts.fragment
            or any(c.isspace() or not c.isprintable() for c in value)
            or "\\" in value
        )
        if bad:
            msg = (
                "[documents] public_url must be an origin like https://nora.example.com "
                "(http or https, a plain host, optional port; no path, query, fragment, "
                "login, trailing dot or backslash)"
            )
            raise ValueError(msg)
        return f"{parts.scheme}://{parts.netloc}"


class GoogleConfig(BaseModel):
    """Share one Google account and OAuth grant across integrations; GCP APIs use
    `[google_cloud]`."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    token_url: str = "https://oauth2.googleapis.com/token"  # noqa: S105 - endpoint
    client_id_env: str = "GOOGLE_OAUTH_CLIENT_ID"
    client_secret_env: str = "GOOGLE_OAUTH_CLIENT_SECRET"  # noqa: S105 — names an env var, not a secret
    refresh_token_env: str = "GOOGLE_OAUTH_REFRESH_TOKEN"  # noqa: S105 — names an env var, not a secret
    account: str = ""


class ExternalFilesConfig(BaseModel):
    """Shared-file access. Link handles are recorded independently of this switch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    sources: list[str] = Field(default_factory=lambda: ["google_drive"])
    drive_url: str = "https://www.googleapis.com/drive/v3/files"
    sheets_url: str = "https://sheets.googleapis.com/v4/spreadsheets"

    @model_validator(mode="before")
    @classmethod
    def _no_per_source_credentials(cls, data: object) -> object:
        """Name the shared Google credential section in the error for a misplaced Drive grant."""
        if isinstance(data, dict) and "google_drive" in data:
            raise ValueError(
                "[external_files.google_drive] is gone: Google's OAuth client and "
                "refresh token are configured once, in the top-level [google] section "
                "(client_id_env, client_secret_env, refresh_token_env), shared by every "
                "Google service. Delete [external_files.google_drive] and set [google] "
                "(see config.example.toml)"
            )
        return data

    @field_validator("sources")
    @classmethod
    def _known_sources(cls, value: list[str]) -> list[str]:
        unknown = sorted(set(value) - set(EXTERNAL_FILE_PROVIDERS))
        if unknown:
            raise ValueError(
                f"[external_files] sources names {unknown}; the known providers "
                f"are {list(EXTERNAL_FILE_PROVIDERS)}"
            )
        if len(set(value)) != len(value):
            raise ValueError("[external_files] sources names a provider twice")
        return value


class LoggingConfig(BaseModel):
    """Logs go to stdout. Reject path settings so operators cannot assume a file is
    being written."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    level: str
    format: str


class MetricsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    port: int


class TracingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool
    exporter: Literal["console", "otlp_http", "file"]
    endpoint: str
    # OTLP headers as comma-separated key=value pairs from the named variable; empty sends none.
    headers_env: str = ""

    @model_validator(mode="after")
    def _check_otlp_endpoint(self) -> TracingConfig:
        if self.exporter == "otlp_http" and not self.endpoint:
            raise ValueError("obs.tracing.endpoint is required when exporter is 'otlp_http'")
        return self


class ErrorsConfig(BaseModel):
    """Optional Sentry error capture. Tracing is configured separately."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    dsn_env: str = "SENTRY_DSN"
    # Which deployment this is, so a laptop's errors and the box's do not group
    # into one issue. Free-form; `""` records `unknown` rather than nothing,
    # since an unlabelled issue is worse than a wrongly labelled one.
    environment: str = ""


class ObsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    logging: LoggingConfig
    metrics: MetricsConfig
    tracing: TracingConfig
    # Defaulted rather than required: a section nobody wrote must mean "off", not "refuse to start".
    errors: ErrorsConfig = ErrorsConfig()


class LangfuseEvalConfig(BaseModel):
    """Langfuse storage for evaluation datasets, runs and scores."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool
    host: str
    # The same variable as obs.tracing.headers_env: one secret, not a second credential.
    headers_env: str = ""


class EvalsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    langfuse: LangfuseEvalConfig
    # Choose the adversarial judge independently to control grading cost.
    judge_model: str = "deepseek-v4-pro"
    # How many times the judge grades each reply; the gate binds the MAJORITY safety verdict. 1 =
    # single sample (noisy); 3 removes that noise. Odd is preferable so a majority always exists.
    judge_samples: int = Field(default=1, ge=1)
    # Repeat each journey so its verdict can be decided by majority.
    journey_samples: int = Field(default=3, ge=1)


class AgentConfig(BaseModel):
    """Agent identity shared by configuration and doctrine."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Lowercase and stable: changing it starts a new trace lineage.
    name: str = "nora"
    # Public handles are display text people address the agent by, never an identity:
    # nothing matches a sender against them.
    handles: dict[str, str] = Field(default_factory=dict)

    @field_validator("handles")
    @classmethod
    def _handles_are_network_keys(cls, value: dict[str, str]) -> dict[str, str]:
        """Network keys must match wire names for platform joins."""
        for network, handle in value.items():
            if network != network.strip().lower() or not network:
                raise ValueError(
                    f"[agent.handles] key {network!r} must be a lowercase network "
                    "key such as \"signal\" or \"whatsapp\""
                )
            if not handle.strip().lstrip("@"):
                raise ValueError(
                    f"[agent.handles] {network} is empty; delete the key instead "
                    "of declaring a handle with nothing in it"
                )
        return value


class McpMountConfig(BaseModel):
    """Scope permissions to the mounted server because dynamically discovered tools
    have no stable config-time identity."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    base_url: str
    token_env: str
    budget: int


class ToolsConfig(BaseModel):
    """The `[tools.mcp.<name>]` mount points. A second server is a second `mcp` dict entry — no
    schema change, matching the documented target ("add an MCP server -> no Python")."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mcp: dict[str, McpMountConfig] = Field(default_factory=dict)


class ContentChecksConfig(BaseModel):
    """Optional content/disclosure filters; credentials and doctrine stay guarded."""

    model_config = ConfigDict(extra="forbid")
    enabled: bool = False


#: `[memory]` keys of a removed section. Named so an old file is told to delete
#: them rather than handed a bare `extra_forbidden`.
_REMOVED_MEMORY_KEYS = (
    "base_url", "workspace_id", "ai_peer", "tagger_card_conclusions",
    "people_in_window_conclusions", "people_in_window_speakers", "read_timeout_seconds",
)


class Config(BaseModel):
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    model_routes: dict[str, ModelRoute] = Field(default_factory=dict)
    _secret_path: Path = PrivateAttr(default=Path("secret.toml"))
    _credentials: dict[str, str] | None = PrivateAttr(default=None)

    @property
    def credentials(self) -> dict[str, str]:
        import os

        from nora.secret import read
        values = self._credentials if self._credentials is not None else read(self._secret_path)
        return {**values, **os.environ}

    def redaction_values(self) -> list[str]:
        names = {"NORA_BRIDGE_TOKEN", "GIPHY_API_KEY"}

        def collect(data: dict[str, object]) -> None:
            for key, value in data.items():
                if isinstance(value, dict):
                    collect(value)
                elif key.endswith("_env") and isinstance(value, str):
                    names.add(value)

        collect(self.model_dump())
        values = self.credentials
        return [values[name] for name in names if values.get(name)]

    def endpoint(self, purpose: str, model: str = "") -> tuple[str, str, str]:
        route = self.model_routes.get(purpose, ModelRoute())
        provider = route.provider or self.llm.provider
        endpoint = self.providers[provider] if provider else self.llm
        selected = route.model or (model if provider == self.llm.provider else "") or self.llm.model
        return endpoint.base_url, self.credentials.get(endpoint.api_key_env, ""), selected

    @model_validator(mode="after")
    def _validate_model_routes(self) -> Config:
        if self.llm.provider and self.llm.provider not in self.providers:
            raise ValueError("unknown default model provider")
        if not self.llm.provider and not self.llm.base_url:
            raise ValueError("llm requires provider or base_url")
        purposes = {"tag", "participation", "proactive", "summons", "browse", "vision",
                    "speech_format", "reaction", "standing", "lesson_check",
                    "dreamer", "subagent", "eval_judge"}
        for purpose, route in self.model_routes.items():
            if purpose not in purposes:
                raise ValueError("unknown model route purpose")
            if route.provider and route.provider not in self.providers:
                raise ValueError("unknown model route provider")
            if route.provider and route.provider != self.llm.provider and not route.model:
                raise ValueError("a changed provider requires an explicit model")
        for modality in ("image", "audio", "video"):
            describer = self.media.describer_for(modality)
            if describer and describer.provider not in {"omniroute", "kimi", "opencode-go"}:
                if describer.provider not in self.providers:
                    raise ValueError("unknown media model provider")
                if describer.enabled and not describer.model:
                    raise ValueError("a media provider requires an explicit model")
        return self

    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def reject_retired_keys(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data
        if "relevance_gate" in data:
            raise ValueError("[relevance_gate] has been removed; remove the table")
        participation = data.get("participation")
        if isinstance(participation, dict):
            for key in ("settle_seconds", "max_window_messages", "cooldown_minutes"):
                if key in participation:
                    raise ValueError(f"[participation] {key} has been removed; delete the key")
        for section in ("notes", "culture"):
            if section in data:
                raise ValueError(f"[{section}] has been removed; delete the section")
        standing = data.get("standing")
        if isinstance(standing, dict):
            for key in ("enabled", "max_chars", "fold_batch",
                        "working_set_max_items", "working_set_max_chars"):
                if key in standing:
                    raise ValueError(f"[standing] {key} has been removed; delete the key")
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
    platforms: PlatformsConfig
    # `[bridges]`: the durable inbound handoff (docs/design/platform/).
    # Platforms with `mode = "bridge"` read `redis_url_env`.
    bridges: BridgesConfig = Field(default_factory=BridgesConfig)
    llm: LLMConfig
    memory: MemoryConfig = MemoryConfig()
    store: StoreConfig
    media: MediaConfig = MediaConfig()
    route: RouteConfig = RouteConfig()
    transit: TransitConfig = TransitConfig()
    street_parking: StreetParkingConfig = StreetParkingConfig()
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
    weather: WeatherConfig = WeatherConfig()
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
    # Optional and defaulted, see `OtpConfig`. Ships INERT (`enabled = false`):
    # no service is built and no `/app/v1/otp/*` route is mounted.
    otp: OtpConfig = OtpConfig()
    # Optional and defaulted — see `ImageGenConfig`. Ships INERT (`enabled = false`); a
    # misconfigured lane degrades the tool to `unavailable` rather than crashing the daemon.
    image_gen: ImageGenConfig = ImageGenConfig()
    # Optional and defaulted, see `VideoGenConfig`. Ships INERT (`enabled = false`): no
    # backend is built and the registry withholds `video_create`.
    video_gen: VideoGenConfig = VideoGenConfig()
    # Optional and defaulted — see `ToolsConfig`. Empty means no MCP server is mounted.
    tools: ToolsConfig = ToolsConfig()
    participation: ParticipationConfig = ParticipationConfig()
    proactive: ProactiveConfig = ProactiveConfig()
    reaction: ReactionConfig = ReactionConfig()
    engagement: EngagementConfig
    doctrine: DoctrineConfig
    # Optional and defaulted — see `DreamerConfig`. Reads the bind-mounted tree with mtime reload by
    # default. Ships INERT (`enabled = false`): off, no `DreamerRuntime` is constructed.
    dreamer: DreamerConfig = DreamerConfig()
    # Optional and defaulted — see `CognitionConfig`. Ships OFF: no stimulus is
    # written and no wake evaluator runs until the operator sets `enabled`.
    cognition: CognitionConfig = CognitionConfig()
    # Optional and defaulted — see `SubagentConfig`. Ships OFF.
    subagent: SubagentConfig = SubagentConfig()
    # Optional and defaulted — see `AssessConfig`. Ships OFF: `nora assess
    # run-nightly` is refused and nothing is written to `assess_report`.
    assess: AssessConfig = AssessConfig()
    # Optional and defaulted — see `LineageConfig`. Ships OFF.
    lineage: LineageConfig = LineageConfig()
    # Optional and defaulted — see `DocumentsConfig`. Ships OFF.
    documents: DocumentsConfig = DocumentsConfig()
    # Optional and defaulted — see `ExternalFilesConfig`. Ships OFF.
    external_files: ExternalFilesConfig = ExternalFilesConfig()
    google: GoogleConfig = GoogleConfig()
    google_cloud: GoogleCloudConfig = GoogleCloudConfig()
    identity_file: Path
    policy_file: Path
    # `[identity]` — backend selection: `file` (default, unchanged
    # identity.toml/policy.toml) or `managed` (Kratos+Keto+PostgreSQL).
    identity: IdentityBackendConfig = IdentityBackendConfig()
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

    def _dream_unit_hold_known_minimum(self) -> float:
        """Minimum accepted by the legacy Dreamer hold validator."""
        from nora.agent.reasoning_strip import DEFAULT_WRITE_TIMEOUT_SECONDS

        max_timeout = max([
            # Include the fallback budget because adaptors need not declare an override.
            DreamBudgetConfig().timeout_seconds,
            *(b.timeout_seconds for b in self.dreamer.budgets.values()),
        ])
        model_budget = max_timeout + DEFAULT_WRITE_TIMEOUT_SECONDS
        store_budget = (2 * DREAM_MAX_STORE_CALLS_PER_TICK * self.dreamer.store_timeout_seconds)
        media_budget = self.media.join_timeout_seconds
        return model_budget + store_budget + media_budget

    def dreamer_max_unit_hold_seconds(self) -> float:
        """Resolve the legacy hold value or add the default margin."""
        if self.dreamer.max_unit_hold_seconds is not None:
            return self.dreamer.max_unit_hold_seconds
        return (
            self._dream_unit_hold_known_minimum()
            + _DREAM_UNIT_HOLD_MARGIN_SECONDS
        )

    @model_validator(mode="after")
    def _the_standing_slot_hold_fits_its_budget(self) -> Config:
        """Reject a slot budget that cannot fit a retry plus the pass's own debrief."""
        one_debrief = (
            self.standing.timeout_seconds
            + GRAPH_DEBRIEF_STORE_CALLS * self.standing.store_timeout_seconds
        )
        hold = 2 * one_debrief
        if hold > self.standing.max_slot_hold_seconds:
            raise ValueError(
                f"[standing] would hold a conversation's slot for up to {hold:g}s "
                f"(two debriefs at {one_debrief:g}s each), over [standing] "
                f"max_slot_hold_seconds ({self.standing.max_slot_hold_seconds:g}). "
                "Lower a timeout or raise the budget deliberately."
            )
        return self

    @model_validator(mode="after")
    def _the_lesson_judge_is_not_the_writer(self) -> Config:
        """Require a distinct model so the lesson writer cannot judge itself."""
        # Compared by configured name: two aliases for one model are not caught.
        judge = self.judge.model or self.llm.model
        if self.lessons.enabled and judge == self.dreamer_model():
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

    @model_validator(mode="after")
    def _the_dream_unit_hold_exceeds_its_components(self) -> Config:
        """Validate explicit legacy holds against the configuration minimum."""
        explicit = self.dreamer.max_unit_hold_seconds
        if explicit is None:
            return self
        minimum = self._dream_unit_hold_known_minimum()
        if explicit <= minimum:
            raise ValueError(
                f"[dreamer] max_unit_hold_seconds ({explicit:g}) does not "
                f"exceed the known-bounded minimum it must wrap: "
                f"{minimum:g}s (model budget, both of #60's store bounds, "
                f"and the media join's own bound — see Config."
                f"_dream_unit_hold_known_minimum). Lower a timeout/sample "
                f"count, raise max_unit_hold_seconds deliberately, or leave "
                f"it unset to derive one; do not leave them disagreeing."
            )
        return self



def load(path: Path, *, require_secrets: bool = True, source: bytes | None = None) -> Config:
    """Validate settings; runtime loading also resolves required credentials.

    Schema-only callers pass require_secrets=False. Credential-source and restart
    semantics are documented in docs/operations/configuration.md."""
    path = Path(path).expanduser().resolve()
    if source is None and not path.exists():
        raise ConfigError(f"config file not found: {path}")
    try:  # `source`: the bytes already read, so what is parsed is what is recorded
        data = tomllib.loads((path.read_bytes() if source is None else source).decode())
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    data.pop("record_query", None)  # Accept older configuration files after tool retirement.
    try:
        cfg = Config.model_validate(data, context={"base": path.parent})
    except ValidationError as exc:
        raise ConfigError(str(exc)) from exc
    if cfg.llm.provider:
        provider = cfg.providers[cfg.llm.provider]
        cfg = cfg.model_copy(update={"llm": cfg.llm.model_copy(update={
            "base_url": provider.base_url, "api_key_env": provider.api_key_env,
        })})
    cfg._secret_path = path.parent / "secret.toml"
    from nora.secret import SecretError, read, require
    try:
        cfg._credentials = read(path.parent / "secret.toml") if require_secrets else None
        if require_secrets:
            default = cfg.providers[cfg.llm.provider] if cfg.llm.provider else cfg.llm
            require(cfg.credentials, default.api_key_env)
            for route in cfg.model_routes.values():
                if route.provider:
                    require(cfg.credentials, cfg.providers[route.provider].api_key_env)
    except SecretError as exc:
        raise ConfigError(str(exc)) from None
    return cfg

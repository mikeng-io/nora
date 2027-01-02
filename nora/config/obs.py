"""Presence, analytics, documents, Google OAuth, external files, observability, and evals config."""

from __future__ import annotations

import os
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from nora.domain.external_files import PROVIDERS as EXTERNAL_FILE_PROVIDERS

#: The one address that takes spans into a log group; it names the region a request is signed for.
XRAY = re.compile(r"https://xray\.([a-z0-9-]+)\.amazonaws\.com/v1/traces")

WORDS_MOVED_BY = "OTEL_SEMCONV_STABILITY_OPT_IN"


class TracingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool
    exporter: Literal["console", "otlp_http", "file"]
    endpoint: str
    # OTLP headers as comma-separated key=value pairs from the named variable; empty sends none.
    headers_env: str = ""
    # For a function on AWS: X-Ray writes the spans to this log group, as the process's own role,
    # and a listener sends what waits before each answer.
    aws_log_group: str = Field(default="", pattern=r"^[A-Za-z0-9._/#-]{0,512}$")

    # Whether the public door traces what the web app's pages tell of themselves, and puts the
    # requests of one page visit into one trace.
    page_visits: bool = False

    @model_validator(mode="after")
    def _check_otlp_endpoint(self) -> TracingConfig:
        if self.exporter == "otlp_http" and not self.endpoint:
            raise ValueError("obs.tracing.endpoint is required when exporter is 'otlp_http'")
        if self.aws_log_group and (
                self.exporter != "otlp_http" or not XRAY.fullmatch(self.endpoint)):
            raise ValueError("obs.tracing.aws_log_group needs exporter = 'otlp_http' and "
                             "endpoint = 'https://xray.REGION.amazonaws.com/v1/traces'")
        # It moves a model call's words from the events, which lose them, into the attributes.
        if self.aws_log_group and "gen_ai" in os.environ.get(WORDS_MOVED_BY, ""):
            raise ValueError(f"obs.tracing.aws_log_group sends no words off the host, so take "
                             f"every gen_ai value out of the variable {WORDS_MOVED_BY}")
        return self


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
    # "google", or a geocoder an enabled plugin supplies (`[plugins]`).
    geocode_provider: str = "google"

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



class AnalyticsConfig(BaseModel):
    """Optional analytics derived from presence records."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    tick_seconds: float = Field(default=120.0, gt=0)
    batch_limit: int = Field(default=400, ge=1)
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
    #: The zone location summaries count days and hours in; empty takes `[cognition] timezone`.
    tz_name: str = ""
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


class ErrorsConfig(BaseModel):
    """Optional Sentry error capture. Tracing is configured separately."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    enabled: bool = False
    dsn_env: str = "SENTRY_DSN"
    # Which deployment this is, so a laptop's errors and the box's do not group
    # into one issue. Free-form; `""` records `unknown` rather than nothing,
    # since an unlabelled issue is worse than a wrongly labelled one.
    environment: str = ""
    # Whether the web app's crash reports go to the same Sentry; needs `enabled` as well.
    page_faults: bool = False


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

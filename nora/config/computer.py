"""Computer unit, session, browser, scoped microVM, and code-interpreter configuration models."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator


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


class ComputerCodeInterpreterConfig(BaseModel):
    """Rent the computer from AWS for each piece of work, in place of `computerd`'s. On AWS its
    stack fills in `arn`. `session_seconds` ends a machine that nothing else ended."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    arn: str = Field(default="", pattern=(
        r"^$|^arn:[a-z-]+:bedrock-agentcore:[a-z0-9-]+:\d{12}:"
        r"code-interpreter-custom/[A-Za-z][A-Za-z0-9_]*-[A-Za-z0-9]{10}$"))
    session_seconds: int = Field(default=900, ge=120, le=28_800)

    @property
    def region(self) -> str:
        return self.arn.split(":")[3]

    @property
    def identifier(self) -> str:
        return self.arn.rpartition("/")[2]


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
    code_interpreter: ComputerCodeInterpreterConfig = ComputerCodeInterpreterConfig()

    @model_validator(mode="after")
    def _default_run_within_max(self) -> ComputerConfig:
        if self.run_timeout_seconds > self.max_run_timeout_seconds:
            raise ValueError(
                "[computer] run_timeout_seconds must not exceed max_run_timeout_seconds"
            )
        if self.code_interpreter.arn and (self.scoped.enabled or self.browse.enabled):
            raise ValueError(
                "[computer.code_interpreter] has no browser and no machine that lasts: leave "
                "[computer.scoped] and [computer.browse] off")
        return self

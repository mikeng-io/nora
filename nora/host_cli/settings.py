"""`config.toml` of an instance: written once, then changed key by key so that its comments and
what somebody added stay."""

from __future__ import annotations

import secrets
import tomllib
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.exceptions import TOMLKitError

from .credentials import connection_pair
from .files import write_settings
from .names import CONNECTS, PLATFORMS, HostError, Origin

#: The settings that the database holds once Nora runs. `up` brings them there from the file and
#: takes them out of it, because she does not start where the two say different things.
DECLARED = (
    "llm.provider", "llm.model", "llm.reasoning_effort", "media.describe.image.model",
    "model_routes.lesson_check.provider", "model_routes.lesson_check.model",
    "model_routes.judge.provider", "model_routes.judge.model",
    "model_routes.dreamer.provider", "model_routes.dreamer.model",
    "model_routes.vision.provider", "model_routes.vision.model",
    "cognition.quiet_seconds", "cognition.timezone", "search.enabled", "search.provider",
    "image_gen.enabled", "social.enabled", "presence.enabled", "speech.stt.enabled",
    "speech.tts.enabled", "speech.tts.voice", "heartbeat.enabled")
MASTER_KEY = "/app/state/master-key"

_BEGINNING = '''\
# Nora's settings on this computer, made by `nora init`. What else can stand here:
# https://github.com/mikeng-io/nora/blob/master/config.example.toml
# After a change: nora up

identity_file = "identity.toml"
policy_file = "policy.toml"

# Her model, the time zone and a few more settings live in the database, where the web app changes
# them. `nora up` moves those that stand here into it.
[settings]
source = "database"

# What she thinks with: an OpenAI-compatible address, and its key as OMNIROUTE_API_KEY in .env.
# `localhost` would be her container: for a model on this computer write host.docker.internal.
[llm]
# base_url = "https://api.example.com/v1"
# model = "a-model-of-theirs"
api_key_env = "OMNIROUTE_API_KEY"
max_tokens = 2000
temperature = 0.7
timeout_seconds = 360

[llm.limits]
turns = 20
total_tokens = 1024000
output_tokens = 12000

# A second model at the same address, which checks what she learns. It must be another than hers, or
# she does not start. Until it answers, nothing that has to be checked is kept.
[judge]
model = "nora-judge"

[store]
data_dir = "/app/data"  # a volume; anything else is lost with the container
max_per_conversation = 500
context_window = 40

[engagement]
policy = "trigger_text"

[engagement.trigger]
enabled = true
text = "nora"
min_interval_seconds = 5

[media]
enabled = true
encryption_key_env = "MEDIA_ENCRYPTION_KEY"

[doctrine]
dir = "nora/doctrine"
reload = "startup"
strict = true
language_hint = "en-US"

[obs.logging]
level = "INFO"
format = "json"

[obs.metrics]
port = 9100

[obs.tracing]
enabled = false
exporter = "file"
endpoint = ""
headers_env = ""

[evals.langfuse]
enabled = false
host = "http://127.0.0.1:3100"
'''

#: What a chosen profile needs in the file besides its containers.
_CAPABILITY: Mapping[str, Mapping[str, Any]] = {
    "rustfs": {"media.rustfs.enabled": True, "media.rustfs.endpoint": "http://rustfs:9000"},
    "voice": {
        "speech.stt.enabled": True,
        "api.services.voice-wake.contracts": ["intake"],
        "api.services.voice-wake.sources": ["discord"],
        "api.services.voice-wake.kinds": ["intake.woken_utterance"],
        "api.services.voice-wake.recogniser_env": "NORA_SERVICE_VOICE_WAKE"},
    "presence": {"presence.enabled": True},
    "analytics": {"analytics.enabled": True},
    "embedder": {"memory.index.embed": True, "memory.index.embedder_url": "http://embedder:8080"},
    "face-recogniser": {"media.recognition.enabled": True,
                        "media.recognition.url": "http://face-recogniser:8000"},
    "firecrawl": {"search.firecrawl.url": "http://firecrawl-relay:3002"},
}


class Settings:
    """The document of one `config.toml`."""

    def __init__(self, text: str) -> None:
        try:
            self._document = tomlkit.parse(text)
        except TOMLKitError as exc:
            raise HostError(f"config.toml is not valid TOML: {exc}") from None

    @classmethod
    def new(cls, timezone: str) -> Settings:
        made = cls(_BEGINNING)
        made.set("doctrine.canary", secrets.token_hex(16))
        made.set("cognition.timezone", timezone)
        return made

    @classmethod
    def read(cls, path: Path) -> Settings:
        try:
            return cls(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            raise HostError(f"{path} cannot be read ({type(exc).__name__})") from None

    @property
    def text(self) -> str:
        return tomlkit.dumps(self._document)

    def write(self, path: Path) -> None:
        tomllib.loads(self.text)
        write_settings(path, self.text)

    def get(self, name: str) -> Any:
        """What stands at a dotted name; None where nothing does."""
        found: Any = self._document
        for part in name.split("."):
            if not isinstance(found, dict) or part not in found:
                return None
            found = found[part]
        return found.unwrap() if hasattr(found, "unwrap") else found

    def fill(self, name: str, value: Any) -> None:
        """Set what is not there."""
        if self.get(name) is None:
            self.set(name, value)

    def set(self, name: str, value: Any) -> None:
        if self.get(name) == value and type(self.get(name)) is type(value):
            return
        *way, last = name.split(".")
        table: Any = self._document
        for at, part in enumerate(way):
            if part not in table:
                table[part] = tomlkit.table(is_super_table=at < len(way) - 1)
            table = table[part]
        table[last] = value

    def take_out(self, names: Iterable[str]) -> tuple[str, ...]:
        """Remove the keys that are there, and name them."""
        gone = []
        for name in names:
            *way, last = name.split(".")
            table: Any = self._document
            for part in way:
                table = table.get(part) if isinstance(table, dict) else None
            if isinstance(table, dict) and last in table:
                del table[last]
                gone.append(name)
        return tuple(gone)

    @property
    def for_the_database(self) -> tuple[str, ...]:
        """The declared settings that still stand in the file, where the database is to hold them.
        A choice that is written as empty is none."""
        if self.get("settings.source") != "database":
            return ()
        return tuple(name for name in DECLARED if self.get(name) not in (None, ""))

    def platform_on(self, name: str) -> bool:
        return self.get(f"platforms.{name}.enabled") is True

    def add_platform(self, name: str, account_key: str) -> None:
        here = f"platforms.{name}"
        self.set(f"{here}.enabled", True)
        self.set(f"{here}.mode", "bridge")
        self.set(f"{here}.account_key", account_key)
        if name == "signal":  # both have to be written down where it is on
            self.fill(f"{here}.base_url", "http://signal-bridge:18090")
            self.fill(f"{here}.account", "")
        if name in CONNECTS:
            asks = f"api.services.{name}-bridge"
            self.fill(f"{asks}.contracts", ["system"])
            self.fill(f"{asks}.collections", ["system.own-credentials"])
            self.fill(f"{asks}.connection", name)
            self.fill(f"{asks}.recogniser_env", connection_pair(name)[1])
        # Where the bridges reach her. The port is never published.
        self.set("api.private_host", "0.0.0.0")  # noqa: S104 -- inside her container

    def remove_platform(self, name: str) -> None:
        if self.get(f"platforms.{name}") is not None:
            self.set(f"platforms.{name}.enabled", False)
        if not any(self.platform_on(other) for other in PLATFORMS):
            self.set("api.private_host", "127.0.0.1")

    def add_portal(self, origin: Origin | None) -> None:
        """Switch the web app on. Without `origin` it stays at the address that is there."""
        self.set("api.public.enabled", True)
        if origin:
            self.set("api.public.portal_origin", origin.text)
            self.set("api.public.url", origin.text)
        self.set("identity.backend", "managed")
        self.fill("identity.managed.kratos_admin_url", "http://kratos:4434")
        self.fill("identity.managed.kratos_public_url", "http://kratos:4433")
        self.fill("identity.managed.hydra_admin_url", "http://hydra:4445")

    def remove_portal(self) -> None:
        """Switch the web app off, and what Nora takes only with it. Its address stays."""
        self.set("api.public.enabled", False)
        self.set("identity.backend", "file")
        for name in ("api.notifications.enabled", "cards.enabled"):
            if self.get(name) is True:
                self.set(name, False)

    def add_capability(self, name: str, *, new: bool = True) -> None:
        """What its containers need here. Of one that was on, only what is missing, and nothing
        that the database holds."""
        for key, value in _CAPABILITY[name].items():
            if new:
                self.set(key, value)
            elif key not in DECLARED:
                self.fill(key, value)

    def remove_capability(self, name: str) -> None:
        for key, value in _CAPABILITY[name].items():
            if value is True:
                self.set(key, False)
        if name == "firecrawl":  # it has no switch: she asks it where it has an address
            self.set("search.firecrawl.url", "")

    def add_custody(self, instance: str, public_key: str) -> None:
        """Where what is given to Nora while she runs is sealed. `instance` never changes."""
        self.set("custody.instance", instance)
        self.set("custody.public_key", public_key)
        self.set("custody.master_key_file", MASTER_KEY)

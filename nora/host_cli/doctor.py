"""`nora doctor`: what keeps an instance from starting or from being well. It changes nothing and
names a value by its name alone."""

from __future__ import annotations

import json
import stat
import tomllib
from dataclasses import dataclass, field
from typing import Any

from .credentials import (
    GIVEN,
    REQUIRED,
    connection_pair,
    connection_url,
    given_in_the_web_app,
    pairs,
    recogniser_of,
)
from .docker import (
    OLD_ENGINE,
    SAFE_ENGINE,
    UNSAFE_FIRECRAWL,
    Compose,
    Host,
    Versions,
    health_url,
)
from .files import SETTINGS_FILES, EnvFile, Instance
from .lifecycle import NORA, profiles_of, say, settings_are_taken_up
from .names import CONNECTS, PLATFORMS, PORTAL, HostError
from .platforms import mismatches
from .settings import Settings

HEALTHY, DEGRADED, FATAL = 0, 1, 2
_PORTAL_SECRETS = (
    "NORA_PORTAL_HOST", "ORY_KRATOS_DB_PASSWORD", "ORY_KRATOS_SECRET_DEFAULT",
    "ORY_KRATOS_SECRET_COOKIE", "ORY_KRATOS_SECRET_PAGINATION", "ORY_KRATOS_SECRET_CIPHER",
    "ORY_HYDRA_DB_PASSWORD", "ORY_HYDRA_SECRET_SYSTEM", "ORY_HYDRA_SECRET_COOKIE",
    "ORY_HYDRA_PAIRWISE_SALT", "NORA_ACCESS_READER_DB_PASSWORD", "NORA_OTP_SECRET")
#: The states of a connection (nora/domain/connections.py) that are a fault. A pause is a choice.
FAULTS = ("not_working", "needs_you")
#: A model that is paused or without a key answers nobody, whoever chose it.
MUTE = {"not_set_up": "has no key", "paused": "is paused"}
_MODEL_FILES = ("Qwen3-VL-Embedding-2B.Q4_K_M.gguf", "Qwen3-VL-Embedding-2B.mmproj-f16.gguf")


@dataclass
class Report:
    """What was found, each with how bad it is."""

    found: list[tuple[int, str]] = field(default_factory=list)

    def fine(self, text: str) -> None:
        self.found.append((HEALTHY, text))

    def warn(self, text: str) -> None:
        self.found.append((DEGRADED, text))

    def fail(self, text: str) -> None:
        self.found.append((FATAL, text))

    @property
    def worst(self) -> int:
        return max((level for level, _ in self.found), default=HEALTHY)


def doctor(instance: Instance, host: Host) -> int:
    """0: nothing found. 1: she can start, and something does not work. 2: she cannot."""
    report = Report()
    versions = Versions.ask(host)
    env = _files(instance, report)
    _docker(versions, profiles_of(env) if env else (), report)
    settings = _settings(instance, report)
    if env:
        _values(instance, env, report)
        if settings:
            for text in mismatches(env, settings):
                report.warn(text)
        if not versions.wrong and instance.compose.is_file():
            _live(instance, host, env, report)
    for level, text in report.found:
        say(f"{('ok   ', 'warn ', 'FATAL')[level]}  {text}")
    say({HEALTHY: "Nothing is wrong.", DEGRADED: "She can run, and not everything works.",
         FATAL: "She cannot run like this."}[report.worst])
    return report.worst


def _docker(versions: Versions, profiles: tuple[str, ...], report: Report) -> None:
    for text in versions.wrong:
        report.fail(text)
    if versions.wrong or versions.engine is None:
        return
    if versions.engine < SAFE_ENGINE:
        report.warn(OLD_ENGINE)
        if "firecrawl" in profiles:
            report.fail(UNSAFE_FIRECRAWL)
    else:
        report.fine("Docker and Docker Compose are there and new enough")


def _files(instance: Instance, report: Report) -> EnvFile | None:
    for path in (instance.compose, *(instance.folder / name for name in SETTINGS_FILES)):
        if not path.is_file():
            report.fail(f"{path} is missing")
    if instance.open_to_others:
        report.warn(f"others on this computer can open {instance.folder} and read her settings: "
                    f"chmod 700 {instance.folder}")
    try:
        env = instance.env()
    except HostError as exc:
        report.fail(str(exc))
        return None
    if rights := stat.S_IMODE(instance.env_file.stat().st_mode) & 0o077:
        report.warn(f".env can be read by others ({rights:03o}): chmod 600 {instance.env_file}")
    else:
        report.fine(".env is there, and only yours")
    return env


def _settings(instance: Instance, report: Report) -> Settings | None:
    for name in SETTINGS_FILES[1:]:
        path = instance.folder / name
        try:
            tomllib.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            continue  # said already
        except (OSError, ValueError) as exc:
            report.fail(f"{name} cannot be read ({type(exc).__name__})")
    if not instance.config.is_file():
        return None
    try:
        return Settings.read(instance.config)
    except HostError as exc:
        report.fail(str(exc))
        return None


def _values(instance: Instance, env: EnvFile, report: Report) -> None:
    profiles, values = profiles_of(env), env.values
    needed = [*REQUIRED, *(_PORTAL_SECRETS if PORTAL in profiles else ())]
    with_pairs = [name for name in (*PLATFORMS, "voice") if name in profiles]
    # An instance from before its bridge could ask Nora for a token has no address for that.
    unasked = {connection_pair(name) for name in CONNECTS if not values.get(connection_url(name))}
    needed += [name for profile in with_pairs for pair in pairs(profile)
               if pair not in unasked for name in pair]
    if empty := [name for name in needed if not values.get(name)]:
        report.fail(f".env has no value for {', '.join(empty)}")
    else:
        report.fine("every password and key that is needed is there")
    for credential, recogniser in (pair for profile in with_pairs for pair in pairs(profile)):
        if values.get(credential) and values.get(recogniser) and (
                recogniser_of(values[credential]) != values[recogniser]):
            report.warn(f"{recogniser} does not recognise {credential}")
    for platform in PLATFORMS:
        name = GIVEN.get(platform)
        if platform == "signal" or given_in_the_web_app(platform, env, profiles):
            continue
        if platform in profiles and name and not values.get(name):
            report.warn(f"{platform} waits for {name} in .env, and hears nothing until then")
    if "embedder" in profiles:
        folder = instance.folder / (values.get("EMBEDDER_MODELS_DIR") or "../../models/embedder")
        if missing := [name for name in _MODEL_FILES if not (folder / name).is_file()]:
            report.warn(f"embedder waits for {', '.join(missing)} in {folder}")


def _signal(compose: Compose, env: EnvFile, report: Report) -> None:
    """Without a number in `.env` its bridge starts signal-cli only for the one linked account."""
    if "signal" not in profiles_of(env) or env.get(GIVEN["signal"]):
        return
    if compose.ask("exec", "-T", "signal-bridge", "curl", "-fsS", "-m", "5",
                   "http://127.0.0.1:18080/api/v1/check").code == 0:
        report.fine("signal runs with the account that is linked")
    else:
        report.warn("signal does not run with a linked account: it waits for one, or, where "
                    f"several are linked, for {GIVEN['signal']} in .env")


def _told(compose: Compose, collection: str) -> list[dict[str, Any]] | None:
    """What she answers the operator, asked inside her container; None where she does not."""
    answer = compose.ask("exec", "-T", *NORA, "get", collection, "--json")
    try:
        return list(json.loads(answer.out)["payload"]["items"])
    except (ValueError, KeyError, TypeError):
        return None


def _parts(compose: Compose, instance: Instance, env: EnvFile, report: Report) -> None:
    """Whether she has a model, and each platform its account: her health's 200 leaves both out."""
    settings, connections = _told(compose, "settings"), _told(compose, "connections")
    if settings is None or connections is None:
        report.warn("she does not say whether she has a model and her accounts. Is "
                    "NORA_OPERATOR_TOKEN in .env, and did she start with it?")
        return
    if not any(one.get("id") == "llm.model" and one.get("value") for one in settings):
        report.warn("she has no model, so she answers nobody. Choose one in the web app, or under "
                    f"[llm] in {instance.config}")
    for one in connections:
        name, state = one.get("name") or one.get("id"), one.get("state")
        if one.get("kind") == "chat" and one.get("id") in profiles_of(env) and (
                one.get("id") != "signal" and state == "not_set_up"):
            report.warn(f"{name} has no account yet, and hears nothing until it has")
        elif one.get("kind") == "models" and one.get("used") and state in MUTE:
            report.warn(f"{name}, whose model she uses, {MUTE[state]}")
        elif one.get("kind") in ("chat", "models") and one.get("used") and state in FAULTS:
            why = f" ({one['reason']})" if one.get("reason") else ""
            report.warn(f"{name} does not work: {str(state).replace('_', ' ')}{why}")


def _live(instance: Instance, host: Host, env: EnvFile, report: Report) -> None:
    compose = Compose(host, instance)
    checked = compose.ask("config", "--quiet")
    if checked.code:
        report.fail(f"Docker Compose refuses the files: {checked.why}")
        return
    try:
        runs = compose.nora_runs
    except HostError as exc:
        report.warn(str(exc))
        return
    if settings_are_taken_up(instance) is False:
        report.warn("a settings file is not as she last started with it. To take the change up: "
                    f"nora up{instance.named}")
    if not runs:
        if left := compose.ask("ps", "--all", "-q").out.split():
            report.warn(f"she does not run, and {len(left)} container(s) of hers are there, so "
                        "her last start did not end well, or she was stopped by hand. Start her: "
                        f"nora up{instance.named}")
        else:
            report.fine(f"she does not run now; to start her: nora up{instance.named}")
        return
    _signal(compose, env, report)
    up = set(compose.ask("ps", "--services", "--status", "running").out.split())
    if away := [name for name in compose.lasting(profiles_of(env)) if name not in up]:
        report.warn(f"not running, or starting again and again: {', '.join(away)}")
    status = host.status(health_url(env.values))
    if status == 200:
        report.fine("she runs, and her health answers")
        _parts(compose, instance, env, report)
    else:
        report.warn("she runs and " + ("does not answer" if status is None
                                       else f"is not well: her health answers {status}"))

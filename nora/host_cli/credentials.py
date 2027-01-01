"""What an installation makes for itself, once: passwords, keys, and the credential each bridge
has with the recogniser that Nora keeps of it. Whatever is in `.env` already stays."""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from collections.abc import Callable, Sequence

from .files import EnvFile
from .names import CONNECTS, PORTAL

#: How a credential of one of Nora's services begins, as `nora auth service` prints it.
PREFIX = "nora_service_"
_CREDENTIAL = re.compile(rf"{PREFIX}[A-Za-z0-9_-]{{43}}")


def _password() -> str:
    return secrets.token_hex(32)


def _aes_key() -> str:
    return base64.b64encode(secrets.token_bytes(32)).decode()


#: Compose refuses to start without the first five, whatever runs.
REQUIRED = ("POSTGRES_PASSWORD", "NORA_BRIDGE_TOKEN", "NORA_BRIDGE_CORRELATION_KEY",
            "RUSTFS_ROOT_USER", "RUSTFS_ROOT_PASSWORD")
_ALWAYS: dict[str, Callable[[], str]] = {
    **dict.fromkeys((*REQUIRED, "NORA_OPERATOR_TOKEN", "NORA_OTP_SECRET"), _password),
    "MEDIA_ENCRYPTION_KEY": _aes_key}
_PORTAL: dict[str, Callable[[], str]] = {
    **dict.fromkeys((
        "ORY_KRATOS_DB_PASSWORD", "ORY_KRATOS_SECRET_DEFAULT", "ORY_KRATOS_SECRET_COOKIE",
        "ORY_KRATOS_SECRET_PAGINATION", "ORY_HYDRA_DB_PASSWORD", "ORY_HYDRA_SECRET_SYSTEM",
        "ORY_HYDRA_SECRET_COOKIE", "ORY_HYDRA_PAIRWISE_SALT", "NORA_ACCESS_READER_DB_PASSWORD",
    ), _password),
    # Kratos takes exactly 32 characters.
    "ORY_KRATOS_SECRET_CIPHER": lambda: secrets.token_hex(16)}
#: What only the platform can give. WhatsApp and Instagram have a session instead.
GIVEN = {"discord": "DISCORD_BOT_TOKEN", "telegram": "TELEGRAM_BOT_TOKEN",
         "signal": "SIGNAL_ACCOUNT"}


def recogniser_of(credential: str) -> str:
    """What recognises a credential; empty for a value that is none."""
    if not _CREDENTIAL.fullmatch(credential):
        return ""
    return "sha256:" + hashlib.sha256(credential.encode("ascii")).hexdigest()


def pairs(profile: str) -> tuple[tuple[str, str], ...]:
    """The credentials that come with a profile, each with the name of its recogniser."""
    if profile == "voice":
        return (("VOICE_CONTROLLER_CREDENTIAL", "VOICE_CONTROLLER_RECOGNISER"),
                ("VOICE_OWNER_CREDENTIAL", "VOICE_OWNER_RECOGNISER"),
                ("VOICE_WAKE_CREDENTIAL", "NORA_SERVICE_VOICE_WAKE"))
    begin = f"{profile.upper()}_BRIDGE"
    own = tuple((f"{begin}{part}_CREDENTIAL", f"{begin}{part}_RECOGNISER")
                for part in ("", "_PROJECTION", "_INTAKE"))
    return (*own, connection_pair(profile)) if profile in CONNECTS else own


def connection_pair(platform: str) -> tuple[str, str]:
    """What the bridge asks Nora for its own token with, and the name of its recogniser."""
    begin = f"{platform.upper()}_BRIDGE"
    return f"{begin}_CONNECTION_CREDENTIAL", f"NORA_SERVICE_{begin}"


def connection_url(platform: str) -> str:
    return f"{platform.upper()}_BRIDGE_CONNECTION_URL"


def given_in_the_web_app(platform: str, env: EnvFile, profiles: Sequence[str]) -> bool:
    """Whether its token can be given to Nora while she runs, and need not stand in `.env`."""
    if platform == "discord" and "voice" in profiles:
        return False  # the audio controller takes the same token from `.env` alone
    return platform in CONNECTS and PORTAL in profiles and bool(env.get(connection_url(platform)))


def account_key(platform: str) -> str:
    return f"{platform.upper()}_BRIDGE_ACCOUNT_KEY"


def fill_shared(env: EnvFile, profiles: Sequence[str]) -> None:
    """Make what is missing of the installation's own, and of the web app's and the map's."""
    env.heading("Made once by `nora init`. Keep them: the database and the kept files need them.")
    _fill(env, _ALWAYS)
    if PORTAL in profiles:
        env.heading("The web app and its sign-in")
        _fill(env, _PORTAL)
    if "voice" in profiles:
        env.heading("voice")
        _fill_pairs(env, "voice")
    if "presence" in profiles:
        env.heading("presence: a token of the Life360 account that shares a circle with people")
        _fill(env, {"NORA_PRESENCE_DIRECTORY_KEY": _password, "LIFE360_AUTH_TOKEN": str})


def fill_platform(env: EnvFile, platform: str, key: str = "") -> str:
    """Make what is missing for one platform's bridge, and tell the account key it goes by."""
    env.heading(platform)
    if name := GIVEN.get(platform):
        _fill(env, {name: str})
    kept = env.get(account_key(platform))
    key = key or (kept if kept != "default" else "") or f"{platform}-acct-1"
    env.set(account_key(platform), key)
    _fill_pairs(env, platform)
    if platform in CONNECTS:
        env.set(connection_url(platform), "http://nora:9110")
    return key


def _fill(env: EnvFile, makers: dict[str, Callable[[], str]]) -> None:
    for name, make in makers.items():
        if not env.get(name):
            env.set(name, make())


def _fill_pairs(env: EnvFile, profile: str) -> None:
    for credential, recogniser in pairs(profile):
        if not recogniser_of(env.get(credential)):
            env.set(credential, PREFIX + secrets.token_urlsafe(32))
        env.set(recogniser, recogniser_of(env.get(credential)))

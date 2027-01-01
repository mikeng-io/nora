"""Host-local private Compose projection and migration; no values on stdout."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import tempfile
import tomllib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

NATIVE_CREDENTIALS = {
    "NORA_BRIDGE_TOKEN", "NORA_BRIDGE_API_TOKEN", "NORA_OPERATOR_TOKEN", "POSTGRES_PASSWORD",
    "RUSTFS_ROOT_USER", "RUSTFS_ROOT_PASSWORD",
    "DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET", "AUTH_SECRET", "DISCORD_BOT_TOKEN",
    "AUTH_TELEGRAM_ID", "AUTH_TELEGRAM_SECRET",
    "NORA_OTP_SECRET", "NORA_COMPUTER_TOKEN", "MEDIA_ENCRYPTION_KEY",
    "XAI_OAUTH_REFRESH_TOKEN", "OPENAI_CODEX_REFRESH_TOKEN", "GIPHY_API_KEY",
    "ORY_KRATOS_DB_PASSWORD", "ORY_KETO_DB_PASSWORD", "NORA_ACCESS_READER_DB_PASSWORD",
    "ORY_KRATOS_SECRET_DEFAULT", "ORY_KRATOS_SECRET_COOKIE",
    "ORY_KRATOS_SECRET_PAGINATION", "ORY_KRATOS_SECRET_CIPHER",
    "ORY_KRATOS_DSN", "ORY_KETO_DSN",
    "ORY_HYDRA_DB_PASSWORD", "ORY_HYDRA_SECRET_SYSTEM", "ORY_HYDRA_SECRET_COOKIE",
    "ORY_HYDRA_PAIRWISE_SALT", "ORY_HYDRA_DSN",
    "VOICE_CONTROLLER_CREDENTIAL", "VOICE_CONTROLLER_RECOGNISER",
    "VOICE_CONTROLLER_OPERATOR_RECOGNISER",
    "VOICE_OWNER_CREDENTIAL", "VOICE_OWNER_RECOGNISER", "VOICE_WAKE_CREDENTIAL",
} | {
    f"{platform}_BRIDGE_{name}"
    for platform in ("SIGNAL", "DISCORD", "WHATSAPP", "INSTAGRAM", "TELEGRAM")
    for name in ("CREDENTIAL", "RECOGNISER", "PROJECTION_CREDENTIAL", "PROJECTION_RECOGNISER",
                 "INTAKE_CREDENTIAL", "INTAKE_RECOGNISER", "OPERATOR_RECOGNISER")
}


def dotenv(path: Path) -> dict[str, str]:
    values = {}
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:]
            key, sep, raw = line.partition("=")
            if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                raise ValueError("unsupported dotenv assignment; inspect privately")
            if raw.lstrip().startswith(("'", '"')):
                words = shlex.split(raw, comments=True)
            else:
                words = [raw.split(" #", 1)[0].strip()] if raw.strip() else []
            if len(words) > 1 or "${" in raw:
                raise ValueError("unsupported dotenv syntax; inspect privately")
            values[key] = words[0] if words else ""
    return values


def source(runtime: Path, environ: dict[str, str] | None = None) -> dict[str, str]:
    secret = runtime / "secret.toml"
    data = tomllib.loads(secret.read_text()) if secret.exists() else {}
    if set(data) - {"credentials"}:
        raise ValueError("invalid secret schema")
    credentials = data.get("credentials", {})
    if not isinstance(credentials, dict) or any(
        not isinstance(v, str) for v in credentials.values()
    ):
        raise ValueError("invalid credential values")
    return {
        **credentials,
        **dotenv(runtime / ".env"),
        **(os.environ if environ is None else environ),
    }


def references(tree: dict) -> set[str]:
    result: set[str] = set()
    for key, value in tree.items():
        if isinstance(value, dict):
            result.update(references(value))
        elif key.endswith("_env") and isinstance(value, str) and value:
            result.add(value)
    return result


def _controller_credential(config: dict) -> str:
    return (config.get("speech", {}).get("tts", {}).get("controller_credential_env")
            or "VOICE_CONTROLLER_CREDENTIAL")


def _asks_controllers(config: dict) -> bool:
    """Whether Nora holds the Discord connection herself; else only its bridge asks them."""
    discord = config.get("platforms", {}).get("discord", {})
    return (bool(config.get("speech", {}).get("tts", {}).get("sidecars"))
            and discord.get("enabled") is True and discord.get("mode", "direct") == "direct")


def service_references(config: dict) -> dict[str, set[str]]:
    """Resolve credential references per reader."""
    presence = config.get("presence", {})
    login_fields = {"client_credential_env", "username_env", "password_env", "auth_token_env"}
    gcp_env = _google_cloud_env_name(config)
    gcp_creds = {gcp_env} if gcp_env else set()
    controllers = _controller_credential(config)
    return {
        "nora": (references(
            {k: v for k, v in config.items() if k not in ("presence", "live_call")})
                 - {controllers})
        | ({controllers} if _asks_controllers(config) else set())
        | references({k: v for k, v in presence.items() if k not in login_fields})
        | gcp_creds,
        "presence": references({k: config[k] for k in ("store", "obs") if k in config})
        | references({k: v for k, v in presence.items()
                      if k in login_fields | {"directory_key_env"}}),
        "analytics": references({k: config[k] for k in ("store", "obs") if k in config}),
    }


def with_own_files_user(config: dict, values: dict[str, str]) -> dict[str, str]:
    """`values` as Nora and her door read them: her own user of the object store under the names
    that config.toml gives it, where `nora instance` made her one, and the store's root nowhere."""
    files = config.get("media", {}).get("rustfs", {})
    names = {files.get("access_key_env") or "RUSTFS_ROOT_USER": "NORA_FILES_USER",
             files.get("secret_key_env") or "RUSTFS_ROOT_PASSWORD": "NORA_FILES_PASSWORD"}
    return {**values, **{name: values[own] for name, own in names.items() if values.get(own)}}


def public_door_credentials(config: dict, values: dict[str, str]) -> dict[str, str]:
    """The credentials config.toml names for what the public API door reads, and no other."""
    values = with_own_files_user(config, values)
    media = config.get("media", {})
    read = {
        **{k: config[k] for k in ("store", "obs") if k in config},
        "media": {k: media[k] for k in ("rustfs", "encryption_key_env") if k in media},
        "otp": {"secret_env": config.get("otp", {}).get("secret_env", "")},
        "presence": {
            "directory_key_env": config.get("presence", {}).get("directory_key_env", "")},
        "ory": config.get("identity", {}).get("managed", {}),
    }
    return {name: values[name] for name in sorted(references(read)) if name in values}


def live_call_credentials(config: dict, values: dict[str, str]) -> dict[str, dict[str, str]]:
    """What each side of a live call reads: the public door its credential for the call host, and
    the call host what recognises it, its own credential for Nora and the speech model's sign-in."""
    settings, values = config.get("live_call", {}), dict(values)
    if settings.get("provider", "google") == "qwen":
        speech_env = settings.get("api_key_env") or "QWEN_CLOUD_API_KEY"
    else:
        _canonicalize_google_cloud_sa(config, values)
        speech_env = _google_cloud_env_name(config) or "GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON"

    def named(setting: str) -> str:
        return settings.get(f"{setting}_env") or f"CALL_HOST_{setting.upper()}"

    read = {
        "public-door": (named("door_credential"),),
        "call-host": (named("door_recogniser"), named("credential"), speech_env),
    }
    return {service: {name: values.get(name, "") for name in names}
            for service, names in read.items()}


def live_call_settings(config: dict) -> dict:
    """`[live_call]` while it is enabled, else nothing."""
    settings = config.get("live_call", {})
    if not isinstance(enabled := settings.get("enabled", False), bool):
        raise ValueError("[live_call] enabled requires a TOML boolean")
    return settings if enabled else {}


def live_call_overlay(overlay: dict, nora: str, config: dict, values: dict[str, str]) -> dict:
    """The call host from Nora's own pinned image, and what it and the public door know each other
    by. Without one of these nothing is replaced: a call would answer `unavailable`."""
    credentials = live_call_credentials(config, values)
    missing = sorted(
        name for names in credentials.values() for name, value in names.items() if not value)
    if missing:
        print(f"LIVE CALL: not set, so nothing was replaced: {', '.join(missing)}", flush=True)
        raise ValueError("live calls are on and lack a credential")
    overlay["services"]["call-host"]["image"] = nora
    for service, names in credentials.items():
        # Compose reads literal dollars escaped.
        overlay["services"].setdefault(service, {}).setdefault("environment", {}).update(
            {name: value.replace("$", "$$") for name, value in names.items()})
    return overlay


def validate_bridge_credentials(model: dict, settings: dict) -> None:
    """Verify each enabled bridge has its outbound, projection, and intake credential pairs and
    `private_host = "0.0.0.0"` when containerized bridges target `http://nora:...`."""
    def said(service: str, name: str) -> str:
        return (model['services'].get(service, {}).get('environment') or {}).get(name) or ''

    explicit_intake = {
        svc.get('platform_account'): svc.get('recogniser_env') or ''
        for svc in ((settings.get('api') or {}).get('services') or {}).values()
        if 'intake' in (svc.get('contracts') or ()) and svc.get('platform_account')
    }
    missing = []
    needs_private_door = False
    for platform, config in (settings.get('platforms') or {}).items():
        bridge = f'{platform}-bridge'
        environment = model['services'].get(bridge, {}).get('environment') or {}
        if ('NORA_BRIDGE_RECOGNISER' not in environment
                or not config.get('enabled', platform == 'signal')
                or config.get('mode') == 'direct'
                or (platform == 'telegram' and config.get('webhook'))):
            continue
        for kind, caller in (('', 'nora'), ('PROJECTION_', 'bridge-projection')):
            name = f'{platform.upper()}_BRIDGE_{kind}'
            shown = (caller == 'nora' and config.get('credential_env')) or f'{name}CREDENTIAL'
            missing += [] if said(caller, shown) else [shown]
            missing += [] if said(bridge, f'NORA_BRIDGE_{kind}RECOGNISER') else [
                f'{name}RECOGNISER']
        if 'NORA_BRIDGE_INTAKE_CREDENTIAL' in environment:
            intake_cred = f'{platform.upper()}_BRIDGE_INTAKE_CREDENTIAL'
            missing += [] if said(bridge, 'NORA_BRIDGE_INTAKE_CREDENTIAL') else [intake_cred]
            account = f"{platform}:{config.get('account_key', 'default')}"
            rec_env = (explicit_intake.get(account)
                       or config.get('intake_recogniser_env')
                       or f'{platform.upper()}_BRIDGE_INTAKE_RECOGNISER')
            missing += [] if said('nora', rec_env) else [rec_env]
            if '://nora:' in said(bridge, 'NORA_BRIDGE_INTAKE_URL'):
                needs_private_door = True
    api_host = (settings.get('api') or {}).get('private_host', '127.0.0.1')
    if needs_private_door and api_host != '0.0.0.0':  # noqa: S104 — required for container bridges
        missing.append('[api] private_host = "0.0.0.0"')
    if missing:
        print(f'BRIDGES: not set, so nothing was replaced: {", ".join(missing)}', flush=True)
        raise ValueError('a bridge in use lacks a credential')


def validate_voice_credentials(model: dict, settings: dict) -> None:
    """The same for the audio controller and the wake gate, where a server has a voice. The
    recogniser of whoever calls Nora's own door is the one its entry in [api.services] names."""
    def environment(service: str) -> dict:
        return model['services'].get(service, {}).get('environment') or {}

    tts = (settings.get('speech') or {}).get('tts') or {}
    if not tts.get('sidecars') or 'VOICE_CONTROLLER_RECOGNISER' not in environment('voice-sidecar'):
        return
    discord = (settings.get('platforms') or {}).get('discord') or {}
    bridge = discord.get('mode', 'direct') == 'bridge'
    shown = tts.get('controller_credential_env') or 'VOICE_CONTROLLER_CREDENTIAL'
    wanted = [('discord-bridge' if bridge else 'nora', shown, shown)] + [
        (service, name, name) for service, name in (
            ('voice-sidecar', 'VOICE_CONTROLLER_RECOGNISER'),
            ('voice-sidecar', 'VOICE_OWNER_CREDENTIAL'), ('voice-wake', 'VOICE_WAKE_CREDENTIAL'))]
    if bridge:
        wanted.append(
            ('discord-bridge', 'NORA_BRIDGE_CONTROLLER_RECOGNISER', 'VOICE_OWNER_RECOGNISER'))
    callers = ((settings.get('api') or {}).get('services') or {}).values()
    for kind in ('intake.woken_utterance', *(() if bridge else ('voice.playback_event',))):
        names = [one.get('recogniser_env', '') for one in callers if kind in one.get('kinds', [])]
        wanted += [('nora', name, name) for name in names] or [
            ('nora', '', f'an entry in [api.services] with {kind}')]
    missing = [told for service, name, told in wanted if not environment(service).get(name)]
    if missing:
        print(f'VOICE: not set, so nothing was replaced: {", ".join(missing)}', flush=True)
        raise ValueError('voice is in use and lacks a credential')


_URL_SAFE = r"[A-Za-z0-9_-]+"
_ORY = (
    ("ORY_KRATOS_DB_PASSWORD", _URL_SAFE),
    ("ORY_KRATOS_SECRET_DEFAULT", r"[A-Za-z0-9_-]{16,}"),
    ("ORY_KRATOS_SECRET_COOKIE", r"[A-Za-z0-9_-]{16,}"),
    ("ORY_KRATOS_SECRET_PAGINATION", r"[A-Za-z0-9_-]{16,}"),
    ("ORY_KRATOS_SECRET_CIPHER", r"[A-Za-z0-9_-]{32}"),
)
_ISSUER = (
    ("ORY_HYDRA_DB_PASSWORD", _URL_SAFE),
    ("ORY_HYDRA_SECRET_SYSTEM", r"[A-Za-z0-9_-]{32,}"),
    ("ORY_HYDRA_SECRET_COOKIE", r"[A-Za-z0-9_-]{32,}"),
    ("ORY_HYDRA_PAIRWISE_SALT", r"[A-Za-z0-9_-]{32,}"),
)
#: The password and the address of each part of Ory that only an earlier release carries.
_RETIRED_ORY = {"keto": ("ORY_KETO_DB_PASSWORD", "ORY_KETO_DSN")}
_PG_SSL_MODES = {"disable", "allow", "prefer", "require", "verify-ca", "verify-full"}


def _require(values: dict[str, str], shapes: tuple[tuple[str, str], ...]) -> None:
    if any(not re.fullmatch(pattern, values.get(name, "")) for name, pattern in shapes):
        raise ValueError("missing or malformed Ory credential")


def _check_dsn(dsn: str, role: str) -> None:
    if not dsn:
        return
    try:
        parsed = urlsplit(dsn)
        port = parsed.port
    except ValueError:
        raise ValueError("malformed Ory DSN") from None
    sslmode = parse_qs(parsed.query, keep_blank_values=True).get("sslmode", [])
    if (parsed.scheme != "postgres" or not parsed.hostname or port == 0
            or parsed.username != role or not parsed.password or parsed.path != f"/{role}"
            or parsed.fragment or any(ch.isspace() for ch in dsn)
            or len(sslmode) != 1 or sslmode[0] not in _PG_SSL_MODES):
        raise ValueError("malformed Ory DSN")


def validate_ory_credentials(values: dict[str, str], config: dict, *, issuer: bool) -> None:
    """All that an installation with Ory needs, and the issuer's where there is one."""
    _require(values, _ORY)
    _check_dsn(values.get("ORY_KRATOS_DSN", ""), "kratos")
    # The bridges' access list reads the account bindings with it, under managed identity only.
    # Its address is built from it in file mode too, so a malformed one is always refused.
    password = values.get("NORA_ACCESS_READER_DB_PASSWORD", "")
    managed = config.get("identity", {}).get("backend") == "managed"
    if (password or managed) and not re.fullmatch(_URL_SAFE, password):
        raise ValueError("missing or malformed NORA_ACCESS_READER_DB_PASSWORD")
    if issuer:
        _require(values, _ISSUER)
        _check_dsn(values.get("ORY_HYDRA_DSN", ""), "hydra")


def validate_retired_ory(values: dict[str, str], carried: tuple[str, ...]) -> None:
    """Ask for what an earlier release needs, where this one is such a release: its services of Ory
    are `carried`. Else name in one line what is left of it here, and read none of it."""
    left = []
    for role, (password, dsn) in _RETIRED_ORY.items():
        if role in carried:
            _require(values, ((password, _URL_SAFE),))
            _check_dsn(values.get(dsn, ""), role)
        else:
            left += [name for name in (password, dsn) if name in values]
    if left:
        print(f"SECRETS: nothing reads {', '.join(left)} any more; ignored", flush=True)


def projection(config: dict, values: dict[str, str]) -> dict:
    """Project each reader's credentials under the names it reads."""
    scopes = service_references(config)
    values = with_own_files_user(config, values)
    services = {
        service: {"environment": {k: values[k] for k in sorted(keys) if k in values}}
        for service, keys in scopes.items()
    }
    native = {
        "voice-sidecar": {"DISCORD_BOT_TOKEN": config.get("platforms", {}).get(
            "discord", {}).get("token_env", "")},
    }
    if config.get("speech", {}).get("tts", {}).get("controller_credential_env"):
        native["discord-bridge"] = {_controller_credential(config): _controller_credential(config)}
    for service, aliases in native.items():
        projected = {target: values[ref] for target, ref in aliases.items() if ref in values}
        if projected:
            services.setdefault(service, {"environment": {}})["environment"].update(projected)
    return {"services": services}



def private_write(path: Path, body: str) -> None:
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".delivery-")
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _google_cloud_env_name(config: dict) -> str | None:
    gcp_cfg = config.get("google_cloud", {})
    live_cfg = config.get("live_call", {})
    uses_vertex = (
        (isinstance(gcp_cfg, dict) and bool(gcp_cfg))
        or (bool(live_cfg.get("enabled")) and live_cfg.get("provider", "google") == "google")
        or config.get("image_gen", {}).get("provider") == "vertex"
        or config.get("speech", {}).get("tts", {}).get("provider") == "vertex"
    )
    if not uses_vertex:
        return None
    name = gcp_cfg.get("credentials_env") if isinstance(gcp_cfg, dict) else None
    return name if isinstance(name, str) and name else "GOOGLE_CLOUD_SERVICE_ACCOUNT_JSON"


def _canonicalize_google_cloud_sa(config: dict, values: dict[str, str]) -> None:
    """Resolve a host SA key file or multiline JSON into compact single-line JSON."""
    key = _google_cloud_env_name(config)
    if key is None or key not in values:
        return
    raw = values[key].strip()
    if not raw:
        return
    if raw.startswith("{"):
        text = raw
    else:
        path = Path(raw).expanduser()
        if not path.is_file():
            # Leave container-visible paths (e.g. /app/state/service-account.json) intact.
            return
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError("unreadable google_cloud key file; inspect privately") from exc
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ValueError("invalid google_cloud service account JSON; inspect privately") from exc
    if not isinstance(parsed, dict) or parsed.get("type") != "service_account":
        raise ValueError("invalid google_cloud service account JSON; inspect privately")
    values[key] = json.dumps(parsed, separators=(",", ":"))


def prepare(runtime: Path, environ: dict[str, str] | None = None,
            *, output_directory: Path | None = None) -> list[str]:
    config_path = runtime / "config.toml"
    config = tomllib.loads(config_path.read_text()) if config_path.exists() else {}
    # Operator drop-ins: every `compose.d/*.yaml` is layered on after the projection.
    # Nora does not know what they are for; whoever owns that concern installs its file.
    dropins = sorted(f for f in (runtime / "compose.d").glob("*.yaml") if f.is_file())
    resolved = set().union(*service_references(config).values())
    managed = config.get("identity", {}).get("backend") == "managed"
    if not (runtime / "secret.toml").exists() and not resolved and not dropins and not managed:
        return []
    values = source(runtime, environ)
    file_keys = set(dotenv(runtime / ".env"))
    secret_path = runtime / "secret.toml"
    if secret_path.exists():
        file_keys.update(tomllib.loads(secret_path.read_text()).get("credentials", {}))
    file_keys.update(resolved)
    values = {k: v for k, v in values.items() if k in file_keys}
    _canonicalize_google_cloud_sa(config, values)
    directory = output_directory if output_directory is not None else runtime / ".secret-delivery"
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)
    envfile = directory / "compose.env"
    # Single quotes prevent Compose interpolation of credential dollars.
    if any("\n" in v or "\r" in v or "'" in v for v in values.values()):
        raise ValueError("unsupported Compose credential encoding; inspect privately")
    private_write(envfile, "".join(f"{k}='{v}'\n" for k, v in sorted(values.items())))
    overlay = directory / "compose.json"
    projected = projection(config, values)
    # Compose performs interpolation in YAML/JSON values as well.
    private_write(overlay, json.dumps(projected).replace("$", "$$"))
    arguments = ["--env-file", str(envfile), "-f", str(overlay)]
    for dropin in dropins:
        arguments.extend(["-f", str(dropin)])
    return arguments


def migrate(runtime: Path, *, apply: bool) -> None:
    target = runtime / "secret.toml"
    existing = tomllib.loads(target.read_text()).get("credentials", {}) if target.exists() else {}
    config_path = runtime / "config.toml"
    config = tomllib.loads(config_path.read_text()) if config_path.exists() else {}
    credential_names = NATIVE_CREDENTIALS | references(config) | set(existing)
    values = {k: v for k, v in dotenv(runtime / ".env").items() if k in credential_names}
    # Preserve an existing secret entry; differing env overrides need operator reconciliation.
    if any(k in existing and existing[k] != v for k, v in values.items()):
        raise ValueError("environment and secret entries differ; reconcile privately")
    merged = {**values, **existing}
    body = "[credentials]\n" + "".join(
        f"{k} = {json.dumps(v)}\n" for k, v in sorted(merged.items())
    )
    tomllib.loads(body)
    if not apply:
        print("VALIDATED: migration candidate; no files changed")
        return
    backup = Path(tempfile.mkdtemp(prefix="secret-migration-", dir=runtime))
    backup.chmod(0o700)
    for name in (".env", "secret.toml", "config.toml"):
        if (runtime / name).exists():
            shutil.copy2(runtime / name, backup / name)
            (backup / name).chmod(0o600)
    # OAuth state is not changed; backup the complete existing state directory.
    if (runtime / "state").exists():
        shutil.copytree(runtime / "state", backup / "state", symlinks=True)
    private_write(target, body)
    print("APPLIED: private backup and secret.toml written; legacy .env retained")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-root", type=Path, required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--compose-exec", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.compose_exec == []:
        parser.error("--compose-exec requires exec arguments")
    try:
        runtime = args.runtime_root.resolve()
        if args.compose_exec is not None:
            values = source(runtime)
            os.chdir(runtime)
            os.execvpe(  # noqa: S606 -- replace helper; preserve stdin and exit status
                "docker",  # noqa: S607 -- host Docker CLI resolved through PATH
                ["docker", "compose", "exec", *args.compose_exec], values)
        migrate(runtime, apply=args.apply)
    except (ValueError, OSError):
        raise SystemExit("FAILED: private migration validation; values withheld") from None


if __name__ == "__main__":
    main()

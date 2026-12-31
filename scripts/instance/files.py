"""The files of a new agent: its settings, its secrets and its plain seed."""

from __future__ import annotations

import json
import re
import secrets
import tomllib
from pathlib import Path
from typing import Any

from .docker import docker, server
from .model import EARLIER, seed_file
from .postgres import new_password, owner, reader
from .record import Agent, RefusedError, write_private

#: Made in the release's own image, for only it knows their form.
_IN_THE_IMAGE = """
import base64, json, os, sys
from pathlib import Path
from nora.web.v1.services import issue_service_credential
pairs = [issue_service_credential() for _ in range(int(sys.argv[1]))]
print(json.dumps({"pairs": pairs, "media": base64.b64encode(os.urandom(32)).decode()}))
"""
#: The name of the second model until the operator gives one: Nora does not start without another
#: than the one she thinks with.
JUDGE = "nora-judge"
#: What only a release that `has_earlier` (model.py) needs, and an agent of such a one keeps.
EARLIER_DSN = "ORY_KETO_DSN"
_SEED = Path(__file__).with_name("seed.md")
_ORY_SECRETS = {"ORY_KRATOS_SECRET_DEFAULT": 43, "ORY_KRATOS_SECRET_COOKIE": 43,
                "ORY_KRATOS_SECRET_PAGINATION": 43, "ORY_KRATOS_SECRET_CIPHER": 32,
                "ORY_HYDRA_SECRET_SYSTEM": 43, "ORY_HYDRA_SECRET_COOKIE": 43,
                "ORY_HYDRA_PAIRWISE_SALT": 43}


def toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text()) if path.exists() else {}


def in_toml(text: str) -> str:
    """A string as TOML takes it. JSON writes an emoji as two halves, which TOML refuses."""
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")


def check_called(name: str) -> str:
    """What people call an agent, as every other agent's settings take it (nora/config/api.py)."""
    if not name.strip() or name != name.strip() or len(name) > 64 or not name.isprintable():
        raise RefusedError("what people call an agent is one line of at most 64 characters")
    return name


def replace_settings(path: Path, text: str, told: dict[str, Any]) -> None:
    """Replace a file of settings, but only by one that reads as `told`."""
    if tomllib.loads(text) != told:
        raise ValueError(f"{path.name} would not say what it should; it stays as it is")
    write_private(path, text)


def secrets_of(agent: Agent) -> dict[str, str]:
    found: dict[str, str] = toml(agent.folder / "secret.toml").get("credentials", {})
    return found


def keep_secrets(agent: Agent, **added: str) -> dict[str, str]:
    kept = {**secrets_of(agent), **added}
    replace_settings(agent.folder / "secret.toml", "[credentials]\n" + "".join(
        f"{name} = {in_toml(value)}\n" for name, value in sorted(kept.items())),
        {"credentials": kept})
    return kept


def in_image(image: str, *words: str, step: str, options: tuple[str, ...] = (),
             env: dict[str, str] | None = None, log: Path | None = None) -> str:
    """Run the release's own Python once, with no network unless `options` name one."""
    lonely = () if "--network" in options else ("--network", "none")
    flags = [word for name in env or {} for word in ("-e", name)]
    return docker("run", "--rm", *lonely, *options, *flags, "--entrypoint", "/app/.venv/bin/python",
                  image, *words, step=step, env=env, log=log)


def _ory(*, earlier: bool) -> tuple[str, ...]:
    """The parts of Ory with a database and a login of their own."""
    return ("kratos", *(EARLIER if earlier else ()), "hydra")


def make_secrets(agent: Agent, image: str, *, earlier: bool) -> dict[str, str]:
    """Every inside secret of the agent, each made once and kept."""
    kept = secrets_of(agent)
    wanted = [f"{platform.upper()}_BRIDGE_{kind}" for platform in agent.platforms
              for kind in ("", "PROJECTION_", "INTAKE_")
              if f"{platform.upper()}_BRIDGE_{kind}CREDENTIAL" not in kept]
    made: dict[str, str] = {}
    if wanted or "MEDIA_ENCRYPTION_KEY" not in kept:
        answer = json.loads(in_image(image, "-c", _IN_THE_IMAGE, str(len(wanted)),
                                     step="make the credentials"))
        for name, (credential, recogniser) in zip(wanted, answer["pairs"], strict=True):
            made |= {f"{name}CREDENTIAL": credential, f"{name}RECOGNISER": recogniser}
        made.setdefault("MEDIA_ENCRYPTION_KEY", answer["media"])
    made |= {name: new_password()[:length] for name, length in _ORY_SECRETS.items()}
    made |= {f"{platform.upper()}_BRIDGE_ACCOUNT_KEY": f"{platform}-{agent.name}"
             for platform in agent.platforms}
    made |= {name: new_password() for name in (
        "NORA_BRIDGE_TOKEN", "NORA_OTP_SECRET", "NORA_FILES_PASSWORD", "OWNER_PASSWORD",
        "NORA_ACCESS_READER_DB_PASSWORD",
        *(f"ORY_{part.upper()}_DB_PASSWORD" for part in _ory(earlier=earlier)))}
    made |= {"NORA_BRIDGE_CORRELATION_KEY": secrets.token_hex(32), "NORA_FILES_USER": agent.bucket}
    database = agent.database
    given = {**made, **kept}
    addresses = {
        "NORA_OWNER_DATABASE_URL": ("postgresql+asyncpg", owner(agent), "OWNER_PASSWORD", database),
        "NORA_ACCESS_DATABASE_URL": ("postgresql+asyncpg", reader(agent),
                                     "NORA_ACCESS_READER_DB_PASSWORD", database),
        **{f"ORY_{part.upper()}_DSN": ("postgres", f"{database}_{part}",
                                       f"ORY_{part.upper()}_DB_PASSWORD", f"{database}_{part}")
           for part in _ory(earlier=earlier)}}
    for name, (scheme, login, password, on) in addresses.items():
        # Ory opens as many connections as it has work for, and its database lets in ten.
        end = "?sslmode=disable&max_conns=8&max_idle_conns=2" if scheme == "postgres" else ""
        given[name] = f"{scheme}://{login}:{given[password]}@db:5432/{on}{end}"
    return keep_secrets(agent, **given)


def login_passwords(kept: dict[str, str], agent: Agent, *, earlier: bool) -> dict[str, str]:
    database = agent.database
    return {owner(agent): kept["OWNER_PASSWORD"],
            reader(agent): kept["NORA_ACCESS_READER_DB_PASSWORD"],
            **{f"{database}_{part}": kept[f"ORY_{part.upper()}_DB_PASSWORD"]
               for part in _ory(earlier=earlier)}}


#: Where a bridge keeps its platform's own session.
_SESSIONS = {"signal": "signal-cli", "whatsapp": "whatsapp", "instagram": "instagram"}


def make_folders(agent: Agent, image: str) -> None:
    """`data/` and `state/` belong to the user every container of Nora runs as."""
    inside = ["data", "state", *(f"state/bridge/{platform}" for platform in agent.platforms),
              *(f"state/{_SESSIONS[platform]}" for platform in agent.platforms
                if platform in _SESSIONS)]
    for name in inside:
        (agent.folder / name).mkdir(mode=0o700, parents=True, exist_ok=True)
    docker("run", "--rm", "--network", "none", "--user", "0:0", "-v", f"{agent.folder}:/agent",
           "--entrypoint", "chown", image, "-R", "1000:1000", "/agent/data", "/agent/state",
           step="give the folders to Nora's user")


def let_nora_read(agent: Agent, image: str) -> None:
    """Her containers' group may read what is mounted into them; the rest stays the operator's."""
    names = [f"/agent/{name}" for name in (
        "config.toml", "policy.toml", "identity.toml", ".made/identity.md")]
    docker("run", "--rm", "--network", "none", "--user", "0:0", "-v", f"{agent.folder}:/agent",
           "--entrypoint", "sh", image, "-c", 'chgrp 1000 "$@" && chmod 640 "$@"', "sh", *names,
           step="let Nora read her settings")


def make_master_key(agent: Agent, image: str) -> str:
    """Make the key that opens this agent's credentials, once, and answer its public half."""
    if (agent.folder / "config.toml").exists():
        return str(toml(agent.folder / "config.toml")["custody"]["public_key"])
    where = ("-v", f"{agent.folder / 'state'}:/app/state", "--user", "1000:1000")
    # One from an attempt that stopped here has sealed nothing yet.
    docker("run", "--rm", "--network", "none", *where, "--entrypoint", "rm", image, "-f",
           "/app/state/master-key", step="make the master key")
    said = in_image(image, "-m", "nora", "auth", "master-key", "/app/state/master-key",
                    step="make the master key", options=where, log=agent.home.control / "failed")
    found = re.search(r"^public_key (\S+)$", said, re.MULTILINE)
    if found is None:
        raise ValueError("the release printed no public key")
    return found[1]


def write_settings(agent: Agent, public_key: str, called: str, *, earlier: bool) -> None:
    """Its settings that the host decides. Whoever sets it up gives the rest in the web app, and
    whoever runs the host may change this file, so it is written once."""
    for name, text in {"policy.toml": 'default = "deny"\n', "identity.toml": ""}.items():
        if not (agent.folder / name).exists():
            write_private(agent.folder / name, text)
    if not (agent.folder / "seed.md").exists():
        write_private(agent.folder / "seed.md", _SEED.read_text().replace("NAME", called))
    path = agent.folder / "config.toml"
    if not path.exists():
        text = settings(agent, public_key, called, earlier=earlier)
        if tomllib.loads(text)["engagement"]["trigger"]["text"] != called.lower():
            raise ValueError("the settings would not say what people call the agent")
        write_private(path, text)
    told = path.read_text()
    for platform in agent.platforms:
        if platform == "signal":
            told = told.replace("[platforms.signal]\nenabled = false",
                                "[platforms.signal]\nenabled = true")
        elif f"[platforms.{platform}]" not in told:
            told += _platform(agent, platform)
    if told != path.read_text():
        read = tomllib.loads(told)["platforms"]
        if missing := [one for one in agent.platforms if not read.get(one, {}).get("enabled")]:
            raise ValueError(f"config.toml would not switch on {', '.join(missing)}")
        write_private(path, told)


_SETTINGS_STATIC = """\
[llm]
max_tokens = 2000
temperature = 0.7
timeout_seconds = 360

[llm.limits]
turns = 20
total_tokens = 1024000
output_tokens = 12000

[engagement]
policy = "trigger_text"
"""

_SETTINGS_STORE_OBS = """\
[store]
data_dir = "/app/data"
migrate_at_start = false
max_per_conversation = 500
context_window = 40

[obs.logging]
level = "INFO"
format = "json"

[obs.metrics]
port = 9100

[obs.tracing]
enabled = false
exporter = "file"
endpoint = ""

[evals.langfuse]
enabled = false
host = "http://127.0.0.1:3100"
"""


_EARLIER_SETTINGS = """\
keto_read_url = "http://keto:4466"
keto_write_url = "http://keto:4467"
"""


def settings(agent: Agent, public_key: str, called: str, *, earlier: bool) -> str:
    """Only what has no default, or not this one. The release's own check says what is missing."""
    first = toml(agent.home.root / "config.toml").get("doctrine", {})
    language = in_toml(first.get("language_hint", "en"))

    def helper(service: str, text: str) -> str:
        return text if server(agent.home.project, service) else ""

    issuer = (f'url = "{agent.address}"\n', 'hydra_admin_url = "http://hydra:4445"\n')
    return f"""\
# The settings of the agent {agent.name} that belong to the host. `nora instance` wrote them once.
identity_file = "identity.toml"
policy_file = "policy.toml"

[settings]
source = "database"

[agent]
name = "{agent.name}"

[platforms.signal]
enabled = {"true" if "signal" in agent.platforms else "false"}
mode = "bridge"
base_url = "http://signal-bridge:18090"
account = ""
account_key = "signal-{agent.name}"
credential_env = "SIGNAL_BRIDGE_CREDENTIAL"

{_SETTINGS_STATIC}
[engagement.trigger]
text = {in_toml(called.lower())}
min_interval_seconds = 5

{_SETTINGS_STORE_OBS}
[doctrine]
dir = "nora/doctrine"
reload = "mtime"
strict = true
language_hint = {language}
canary = "{new_password()}"

[identity]
backend = "managed"

[identity.managed]
deploy_ory = true
kratos_admin_url = "http://kratos:4434"
kratos_public_url = "http://kratos:4433"
{_EARLIER_SETTINGS if earlier else ''}{issuer[1] if agent.secure else ''}
[api]
private_host = "0.0.0.0"

[api.public]
enabled = true
portal_origin = "{agent.address}"
{issuer[0] if agent.secure else ''}
[custody]
instance = "{agent.name}"
public_key = "{public_key}"
master_key_file = "/app/state/master-key"

# It checks what she learns, and has to be another model than the one she thinks with. Until the
# provider given to her has one by this name, nothing is learned from a check.
[judge]
model = "{JUDGE}"

[media]
enabled = true
encryption_key_env = "MEDIA_ENCRYPTION_KEY"

[media.rustfs]
enabled = true
endpoint = "http://rustfs:9000"
bucket = "{agent.bucket}"
access_key_env = "NORA_FILES_USER"
secret_key_env = "NORA_FILES_PASSWORD"
{helper('embedder', '''
[memory.index]
embed = true
embedder_url = "http://embedder:8080"
''')}{helper('stt', '''
[speech.stt]
endpoint = "http://stt:8000"
''')}{helper('firecrawl-relay', '''
[search.firecrawl]
url = "http://firecrawl-relay:3002"
''')}"""


_PORTS = {"discord": 18093, "whatsapp": 18081, "instagram": 18082}


def _platform(agent: Agent, platform: str) -> str:
    return f"""
[platforms.{platform}]
enabled = true
mode = "bridge"
base_url = "http://{platform}-bridge:{_PORTS[platform]}"
account_key = "{platform}-{agent.name}"
credential_env = "{platform.upper()}_BRIDGE_CREDENTIAL"
"""


def write_seed(agent: Agent, image: str) -> None:
    """The release's own first page of who she is, with this agent's name and the words of its
    `seed.md` in place of the release's. What that page has of law stays the release's."""
    page = docker("run", "--rm", "--network", "none", "--entrypoint", "cat", image,
                  "/app/nora/doctrine/core/identity.md", step="read the seed")
    words, name = (agent.folder / "seed.md").read_text(), check_called(name_in_seed(agent))
    who = re.sub(r"\A---\n.*?\n---\n", "", words, flags=re.DOTALL).strip()
    shown = f"display_name: {json.dumps(name, ensure_ascii=False)}"
    page, names = re.subn(r"^display_name: .*$", lambda _: shown, page, count=1,
                          flags=re.MULTILINE)
    page, said = re.subn(r"(?s)(^# Who you are\n\n).*?(?=\n# )", lambda m: f"{m[1]}{who}\n", page,
                         count=1, flags=re.MULTILINE)
    if not (names and said):
        raise ValueError("the release's page of who she is has another form")
    write_private(seed_file(agent), page)


def name_in_seed(agent: Agent) -> str:
    """What people call the agent."""
    found = re.search(r"^name: *(.+)$", (agent.folder / "seed.md").read_text(), re.MULTILINE)
    return found[1].strip() if found else agent.name

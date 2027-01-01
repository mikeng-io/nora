"""A host that keeps its settings in the database, seen by whatever has no database: the processes
that read the file alone, `nora migrate`, `nora config`, and the checks before a release."""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import tomlkit

from nora.__main__ import build_parser
from nora.app import cli, telegram_receiver
from nora.app.call_host_process import CallHostStartupError
from nora.app.public_door_process import PublicDoorStartupError
from nora.config import Config, ConfigError, load
from nora.config.settings import SETTINGS, UNREAD, build, read_file
from nora.web.v1.services import issue_service_credential
from scripts import komodo_deploy

ROOT = Path(__file__).resolve().parents[2]
ORY = {f"{name}_url": "http://127.0.0.1:9"
       for name in ("kratos_admin", "kratos_public")}
#: What leans on a declared setting, or a check asks for, all switched on.
HOST: dict[str, Any] = {
    "providers": {"second": {"base_url": "http://generated.invalid/v1", "api_key_env": "MAIN_KEY"},
                  "third": {"base_url": "http://other.invalid/v1", "api_key_env": "ROUTED_KEY"}},
    # A route that names its provider and no model holds while that is the main one.
    "model_routes": {"reaction": {"provider": "second"},
                     "dreamer": {"provider": "second", "model": "generated/dreams"},
                     "lesson_check": {"provider": "third", "model": "generated/checks"},
                     "judge": {"provider": "third", "model": "generated/judges"},
                     "vision": {"provider": "third", "model": "generated/media"},
                     "standing": {"provider": "third", "model": "generated/other"}},
    "llm": {"provider": "second", "model": "generated/model", "reasoning_effort": "high"},
    "dreamer": {"model": ""}, "judge": {"model": "generated/judge"}, "lessons": {"enabled": True},
    "cognition": {"timezone": "Asia/Kathmandu", "quiet_seconds": 60},
    "heartbeat": {"enabled": True}, "search": {"enabled": True, "provider": "exa"},
    "social": {"enabled": True, "linkedin": {"enabled": True}, "accounts": {"enabled": True}},
    "presence": {"enabled": True}, "image_gen": {"enabled": True},
    "media": {"encryption_key_env": "MEDIA_ENCRYPTION_KEY",
              "describe": {"image": {"enabled": True, "model": "generated/eyes"}}},
    "speech": {"stt": {"enabled": True}, "tts": {"enabled": True, "voice": "Generated",
                                                 "format": {"mode": "model"}}},
    "identity": {"backend": "managed", "managed": ORY},
    "api": {"private_host": "0.0.0.0",
            "public": {"enabled": True, "portal_origin": "https://portal.example"},
            "services": {"call-host": {"contracts": ["voice"], "recogniser_env": "LINE_RECOGNISER",
                                       "collections": ["voice.live-passes"]}}},
    "live_call": {"enabled": True, "people": ["ada"]},
}


def _over(data: dict[str, Any], more: dict[str, Any]) -> None:
    for key, value in more.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            _over(data[key], value)
        else:
            data[key] = value


@pytest.fixture
def host(example_config_path: Path, monkeypatch) -> Path:
    """The file while it still says everything, with the credentials such a host has."""
    data = tomllib.loads(example_config_path.read_text("utf-8"))
    data["llm"].pop("base_url")
    _over(data, HOST)
    example_config_path.write_text(tomlkit.dumps(data), "utf-8")
    credential, recogniser = issue_service_credential()
    for name, value in {
        "MAIN_KEY": "generated", "ROUTED_KEY": "generated", "SOCIAL_BRIDGE_CREDENTIAL": credential,
        "LINE_RECOGNISER": recogniser, "CALL_HOST_DOOR_RECOGNISER": recogniser,
        "CALL_HOST_CREDENTIAL": credential,
        "DATABASE_URL": "postgresql+asyncpg://door:generated@127.0.0.1:9/none",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("OMNIROUTE_API_KEY", raising=False)
    monkeypatch.setattr("nora.app.call_host_process.load_google_cloud_credentials",
                        lambda *_, **__: SimpleNamespace(project_id="generated"))
    return example_config_path


def _keep_in_database(path: Path, *names: str) -> None:
    """Switch the file to the database and take these settings out of it."""
    data = tomllib.loads(path.read_text("utf-8"))
    data["settings"] = {"source": "database"}
    for name in names:
        *tables, key = name.split(".")
        table = data
        for part in tables:
            table = table[part]
        del table[key]
    path.write_text(tomlkit.dumps(data), "utf-8")


def _projection(path: Path) -> None:
    spec = importlib.util.spec_from_file_location(
        "projection_entry", ROOT / "deploy/bridge-projection/entry.py")
    assert spec is not None and spec.loader is not None
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    entry._load(path)


def _validate(path: Path) -> None:
    args = build_parser().parse_args(["config", "validate", "--config", str(path)])
    said = io.StringIO()
    with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
        code = cli.run(args)
    if code:
        raise cli.CliError(said.getvalue())


def _migrate(path: Path) -> None:
    args = build_parser().parse_args(["migrate", "--config", str(path)])
    assert cli._database_url(cli._config(args, reads_settings=False))


def _release_check(service: str):
    """The very words the wrapper runs in the candidate image."""
    def check(path: Path) -> None:
        ran: list[str] = []
        _wrapper_checks(path, ran)
        [words] = [one for one in ran if MARKS[service] in one]
        exec(words.replace("/tmp/config.toml", str(path)), {})  # noqa: S102, S108

    return check


MARKS = {"nora": "import load; load(", "public-door": "public_door_process(",
                "call-host": "CallHostProcess("}


def _wrapper_checks(path: Path, ran: list[str]) -> None:
    """`validate_candidate` with Docker away, noting what each container was to run."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(komodo_deploy, "run", lambda command, **_: ran.append(command[-1]) or "")
        patch.setattr(komodo_deploy, "stt_overlay", lambda *_: [])
        services = {name: {"image": "generated", "environment": {}} for name in MARKS}
        komodo_deploy.validate_candidate(
            services, dict.fromkeys(MARKS, "generated"), path.read_bytes(), {})


READERS = {
    "bridge projection": _projection, "config validate": _validate, "migrate": _migrate,
    **{f"release check of {name}": _release_check(name) for name in MARKS},
}


#: How each reader says that it will not go on with a file.
REFUSED = (ConfigError, cli.CliError, PublicDoorStartupError, CallHostStartupError)


@pytest.mark.parametrize("reader", READERS)
def test_each_setting_and_all_of_them_may_be_gone_from_the_file(host, reader):
    whole = host.read_text("utf-8")
    assert not [name for name, one in SETTINGS.items() if one.in_file(read_file(host)) is None]
    for gone in (tuple(SETTINGS), *((name,) for name in SETTINGS)):
        host.write_text(whole, "utf-8")
        _keep_in_database(host, *gone)
        READERS[reader](host)


@pytest.mark.parametrize("reader", READERS)
def test_a_host_whose_file_still_names_keto_goes_on_and_is_told_in_one_line(
    host, monkeypatch, caplog, reader,
):
    """An installation updates by itself, with the lines its file has had since Keto was there."""
    data = tomllib.loads(host.read_text("utf-8"))
    data["identity"]["managed"] |= {
        "keto_read_url": "http://keto:4466", "keto_write_url": "http://keto:4467",
        "keto_key_env": "KETO_KEY"}
    host.write_text(tomlkit.dumps(data), "utf-8")
    monkeypatch.delenv("KETO_KEY", raising=False)
    with caplog.at_level("WARNING", logger="nora.config"):
        READERS[reader](host)
    told = {record.getMessage().partition("ignored: ")[2] for record in caplog.records
            if "ignored: " in record.getMessage()}
    assert told == {"identity.managed.keto_key_env, identity.managed.keto_read_url, "
                    "identity.managed.keto_write_url"}


def test_the_main_models_key_is_demanded_only_where_the_file_names_its_provider(
    host, monkeypatch,
):
    data = tomllib.loads(host.read_text("utf-8"))
    data["model_routes"] = {name: route for name, route in data["model_routes"].items()
                            if route["provider"] != "second"}
    host.write_text(tomlkit.dumps(data), "utf-8")
    monkeypatch.delenv("MAIN_KEY")
    _keep_in_database(host)
    with pytest.raises(ConfigError, match="MAIN_KEY"):
        READERS["release check of nora"](host)
    _keep_in_database(host, "llm.provider")
    READERS["release check of nora"](host)
    monkeypatch.delenv("ROUTED_KEY")
    with pytest.raises(ConfigError, match="ROUTED_KEY"):
        READERS["release check of nora"](host)


def test_every_process_without_the_database_says_so_wherever_it_loads():
    files = (*ROOT.glob("deploy/*/entry.py"), ROOT / "nora/app/call_host_process.py",
             ROOT / "nora/app/telegram_receiver.py", ROOT / "nora/app/config_cli.py")
    loads = 0
    for file in files:
        for node in ast.walk(ast.parse(file.read_text("utf-8"))):
            if isinstance(node, ast.Call) and ast.unparse(node.func) in ("load", "config.load"):
                loads += 1
                assert "reads_settings=False" in ast.unparse(node), f"{file.name}:{node.lineno}"
    assert loads >= 9


async def test_the_telegram_receiver_starts_from_such_a_file(host, monkeypatch):
    _keep_in_database(host, *SETTINGS)
    seen: list[Config] = []

    class Started(Exception):
        pass

    def receiver(cfg: Config) -> None:
        seen.append(cfg)
        raise Started

    monkeypatch.setattr(telegram_receiver, "TelegramReceiver", receiver)
    with pytest.raises(Started):
        await telegram_receiver.receive(host)
    assert seen[0].llm.model == UNREAD and seen[0].social.linkedin.enabled


def test_no_rule_asks_for_a_setting_that_is_not_read(host, monkeypatch):
    """Any rule, a later one too: each look at a declared setting while the file is checked is
    noted, and there is none. With the settings at hand the same rules do look."""
    looked: set[str] = set()
    owners: dict[type, set[str]] = {}
    for setting in SETTINGS.values():
        if setting.path[0] == "model_routes":
            continue  # who is named there is looked up, and who is not says nothing
        owner: Any = Config
        for part in setting.path[:-1]:
            owner = owner.model_fields[part].annotation
        owners.setdefault(owner, set()).add(setting.path[-1])

    def noting(owner: type, keys: set[str]) -> Any:
        def look(self: Any, name: str) -> Any:
            if name in keys:
                looked.add(f"{owner.__name__}.{name}")
            return object.__getattribute__(self, name)
        return look

    data = read_file(host)
    for owner, keys in owners.items():
        monkeypatch.setattr(owner, "__getattribute__", noting(owner, keys), raising=False)
    build(data, host.parent)
    assert {"LLMConfig.provider", "LLMConfig.model", "SocialConfig.enabled",
            "DescriberConfig.model", "SpeechTtsConfig.enabled"} <= looked
    looked.clear()
    build(data, host.parent, unread=True)
    assert looked == set()


def test_the_checks_of_a_host_on_the_file_stay_what_an_older_release_knows(host):
    ran: list[str] = []
    _wrapper_checks(host, ran)
    assert len(ran) == 4 and not [words for words in ran if "reads_settings" in words]


def test_what_is_wrong_in_the_file_alone_is_still_refused(host):
    _keep_in_database(host, *SETTINGS)
    data = tomllib.loads(host.read_text("utf-8"))
    data["model_routes"]["dreamer"]["provider"] = "nowhere"
    host.write_text(tomlkit.dumps(data), "utf-8")
    with pytest.raises(ConfigError, match="unknown model route provider"):
        load(host, require_secrets=False, reads_settings=False)


@pytest.mark.parametrize(("endpoint", "named", "said"), [
    (None, "nowhere", "unknown media model provider: 'nowhere'"),
    ({"api": "bedrock-converse", "region": "us-east-1"}, "eyes", "must be openai-chat-completions"),
    ({"base_url": "http://eyes.invalid/v1", "api_key_env": "EYES_KEY",
      "accepts": ["audio"]}, "eyes", "does not accept image"),
])
@pytest.mark.parametrize("reader", READERS)
def test_a_media_provider_that_cannot_be_is_refused_from_the_file_alone(
    host, reader, endpoint, named, said,
):
    _keep_in_database(host, *SETTINGS)
    data = tomllib.loads(host.read_text("utf-8"))
    data["media"]["describe"]["image"]["provider"] = named
    if endpoint is not None:
        data["providers"]["eyes"] = endpoint
    host.write_text(tomlkit.dumps(data), "utf-8")
    with pytest.raises(REFUSED, match=said):
        READERS[reader](host)


@pytest.mark.parametrize("reader", READERS)
def test_a_main_provider_that_the_file_does_not_have_is_refused_by_its_name(host, reader):
    _keep_in_database(host, *(name for name in SETTINGS if name != "llm.provider"))
    data = tomllib.loads(host.read_text("utf-8"))
    data["llm"]["provider"] = "nowhere"
    host.write_text(tomlkit.dumps(data), "utf-8")
    with pytest.raises(REFUSED, match=r"llm\.provider names none"):
        READERS[reader](host)

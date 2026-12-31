"""Nora's own services (`docs/design/api/callers.md`, «Her services»): their registration is
validated at start, Nora recognises a credential without holding it, and `nora auth service`
issues one that is shown once and logged nowhere."""

from __future__ import annotations

import ast
import asyncio
import inspect
import logging
import re
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import nora.__main__ as main_module
from nora.__main__ import StartupError, build_app, build_parser
from nora.app.service_credentials import cmd_auth_service, service_directory
from nora.config import ConfigError, load
from nora.domain.api import Caller, CallerKind, ContractName, ServiceRegistration
from nora.people import OPERATOR_TOKEN_ENV
from nora.web.v1.services import Services, issue_service_credential

BRIDGE = ServiceRegistration(
    name="example-bridge", contracts=frozenset({ContractName.INTAKE}),
    kinds=frozenset({"intake.note"}), sources=frozenset({"discord"}),
    platform_account="discord:example-account",
)
COLLECTOR = ServiceRegistration(name="example-collector",
                                contracts=frozenset({ContractName.INTAKE}))


def _registered(**changes: object) -> dict[str, object]:
    fields: dict[str, object] = {"name": "example-bridge",
                                 "contracts": frozenset({ContractName.INTAKE})}
    return fields | changes


@pytest.mark.parametrize(
    ("changes", "match"),
    [
        ({"contracts": frozenset()}, "registered for no contract"),
        ({"contracts": frozenset({"ledger"})}, "unknown contract"),
        ({"kinds": frozenset({"ledger.note"})}, "known contract"),
        ({"kinds": frozenset({"intake"})}, "known contract"),
        ({"kinds": frozenset({"management.grant"})}, "among its contracts"),
        ({"collections": frozenset({"system.health"})}, "one of its contracts"),
        ({"collections": frozenset({"intake"})}, "one of its contracts"),
        ({"name": "Example Bridge"}, "lowercase"),
        ({"sources": frozenset({" "})}, "empty source"),
        ({"platform_account": ""}, "empty platform account"),
    ],
)
def test_a_registration_that_names_nothing_or_something_unknown_is_refused(
    changes: dict[str, object], match: str,
) -> None:
    with pytest.raises(ValueError, match=match):
        ServiceRegistration(**_registered(**changes))  # type: ignore[arg-type]


def test_a_service_caller_carries_its_registration_and_no_person() -> None:
    caller = Caller(kind=CallerKind.SERVICE, service=BRIDGE)
    assert caller.actor == ("service", "example-bridge")
    for wrong in ({"kind": CallerKind.SERVICE},
                  {"kind": CallerKind.SERVICE, "service": BRIDGE, "person_id": "ada"},
                  {"kind": CallerKind.OPERATOR, "service": BRIDGE}):
        with pytest.raises(ValueError):
            Caller(**wrong)  # type: ignore[arg-type]


def test_each_actor_kind_has_its_own_operation_identities() -> None:
    actors = {
        Caller(kind=CallerKind.SERVICE, service=BRIDGE).actor,
        Caller(kind=CallerKind.SERVICE, service=COLLECTOR).actor,
        Caller(kind=CallerKind.OPERATOR).actor,
        Caller(kind=CallerKind.PERSON, person_id="example-bridge").actor,
    }
    assert len(actors) == 4
    assert Caller(kind=CallerKind.PERSON, person_id="ada").actor == ("person", "ada")


def test_a_registered_credential_is_its_service_and_anything_else_is_nobody() -> None:
    credential, recogniser = issue_service_credential()
    other, other_recogniser = issue_service_credential()
    services = Services([(BRIDGE, recogniser), (COLLECTOR, other_recogniser)])
    assert services.identify(f"Bearer {credential}") == Caller(CallerKind.SERVICE, service=BRIDGE)
    assert services.identify(f"Bearer {other}") == Caller(CallerKind.SERVICE, service=COLLECTOR)
    for wrong in (None, "", "Bearer ", credential, f"Basic {credential}", f"Bearer {credential}x",
                  f"Bearer {credential[:-1]}", "Bearer nora_service_short"):
        assert services.identify(wrong) is None
    assert Services().identify(f"Bearer {credential}") is None


def test_a_replaced_credential_is_nobody_from_the_next_start() -> None:
    old, old_recogniser = issue_service_credential()
    new, new_recogniser = issue_service_credential()
    assert Services([(BRIDGE, old_recogniser)]).identify(f"Bearer {old}") is not None
    restarted = Services([(BRIDGE, new_recogniser)])
    assert restarted.identify(f"Bearer {old}") is None
    assert restarted.identify(f"Bearer {new}") is not None


def test_service_credentials_are_compared_in_constant_time_against_every_recogniser() -> None:
    tree = ast.parse(textwrap.dedent(inspect.getsource(Services.identify)))
    loops = [node for node in ast.walk(tree) if isinstance(node, ast.For)]
    assert len(loops) == 1
    body = ast.unparse(loops[0])
    assert "hmac.compare_digest(" in body
    assert not any(isinstance(node, ast.Return | ast.Break) for node in ast.walk(loops[0]))
    compares = [node for node in ast.walk(tree) if isinstance(node, ast.Compare)]
    assert not any(isinstance(op, ast.Eq | ast.NotEq | ast.In) for node in compares
                   for op in node.ops)


@pytest.mark.parametrize(
    ("registered", "match"),
    [
        ([(BRIDGE, "")], "recogniser is missing"),
        ([(BRIDGE, "sha256:" + "A" * 64)], "64 lowercase hex"),
        ([(BRIDGE, "md5:" + "a" * 32)], "64 lowercase hex"),
        ([(BRIDGE, "sha256:" + "a" * 64), (BRIDGE, "sha256:" + "b" * 64)], "registered twice"),
        ([(BRIDGE, "sha256:" + "a" * 64), (COLLECTOR, "sha256:" + "a" * 64)],
         "share one credential"),
    ],
)
def test_a_missing_malformed_or_shared_recogniser_stops_the_start_without_naming_it(
    registered: list[tuple[ServiceRegistration, str]], match: str,
) -> None:
    with pytest.raises(ValueError, match=match) as refused:
        Services(registered)
    for _, recogniser in registered:
        if recogniser:
            assert recogniser.removeprefix("sha256:") not in str(refused.value)


def _with_services(path: Path, table: str) -> Path:
    path.write_text(path.read_text(encoding="utf-8") + "\n" + table, encoding="utf-8")
    return path


_TABLE = """
[api.services.example-bridge]
contracts = ["intake"]
sources = ["discord"]
platform_account = "discord:example-account"
recogniser_env = "NORA_SERVICE_EXAMPLE_BRIDGE"
"""


def test_the_shipped_settings_register_no_service(example_config_path: Path) -> None:
    cfg = load(example_config_path, require_secrets=False)
    assert cfg.api.registrations() == ()
    cfg._credentials = {}
    assert not service_directory(cfg)


def test_settings_register_a_service_whose_recogniser_secret_toml_holds(
    example_config_path: Path,
) -> None:
    _, recogniser = issue_service_credential()
    cfg = load(_with_services(example_config_path, _TABLE), require_secrets=False)
    cfg._credentials = {"NORA_SERVICE_EXAMPLE_BRIDGE": recogniser}
    assert repr(service_directory(cfg)) == "Services(example-bridge)"
    assert recogniser in cfg.redaction_values()
    cfg._credentials = {}
    with pytest.raises(ValueError, match="'example-bridge': its recogniser is missing"):
        service_directory(cfg)


@pytest.mark.parametrize(
    ("table", "match"),
    [
        (_TABLE.replace('["intake"]', '["ledger"]'), "contracts"),
        (_TABLE.replace('["intake"]', "[]"), "registered for no contract"),
        (_TABLE.replace('sources = ["discord"]', 'kinds = ["ledger.note"]'), "known contract"),
        (_TABLE.replace('recogniser_env = "NORA_SERVICE_EXAMPLE_BRIDGE"\n', ""),
         "recogniser_env"),
        (_TABLE + _TABLE, "invalid TOML"),
    ],
)
def test_settings_that_cannot_hold_stop_the_load_with_a_clear_message(
    example_config_path: Path, table: str, match: str,
) -> None:
    with pytest.raises(ConfigError, match=match):
        load(_with_services(example_config_path, table), require_secrets=False)


def _start_with(config: Path, monkeypatch: pytest.MonkeyPatch, table: str,
                **secrets: str) -> Path:
    for name in (OPERATOR_TOKEN_ENV, "NORA_SERVICE_EXAMPLE_BRIDGE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMNIROUTE_API_KEY", "test-key")
    (config.parent / "secret.toml").write_text(
        "[credentials]\n" + "".join(f'{k} = "{v}"\n' for k, v in secrets.items()),
        encoding="utf-8")
    return _with_services(config, table)


def _bad_secrets() -> list[tuple[str, dict[str, str], str]]:
    registered, recogniser = issue_service_credential()
    unregistered, _ = issue_service_credential()
    return [
        (_TABLE, {OPERATOR_TOKEN_ENV: registered, "NORA_SERVICE_EXAMPLE_BRIDGE": recogniser},
         f"{OPERATOR_TOKEN_ENV} has the form of a service credential"),
        ("", {OPERATOR_TOKEN_ENV: unregistered},
         f"{OPERATOR_TOKEN_ENV} has the form of a service credential"),
        (_TABLE, {"NORA_SERVICE_EXAMPLE_BRIDGE": "sha256:" + "A" * 64},
         "'example-bridge': its recogniser is missing or is not"),
    ]


@pytest.mark.parametrize("case", range(3))
def test_a_service_shaped_operator_token_or_a_bad_recogniser_stops_the_load(
    example_config_path: Path, monkeypatch: pytest.MonkeyPatch, case: int,
) -> None:
    table, secrets, message = _bad_secrets()[case]
    path = _start_with(example_config_path, monkeypatch, table, **secrets)
    with pytest.raises(ConfigError, match=re.escape(message)) as refused:
        load(path)
    assert not any(value in str(refused.value) for value in secrets.values())


def test_an_operator_token_of_its_own_beside_a_registered_service_loads(
    example_config_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, recogniser = issue_service_credential()
    path = _start_with(example_config_path, monkeypatch, _TABLE,
                       NORA_SERVICE_EXAMPLE_BRIDGE=recogniser,
                       **{OPERATOR_TOKEN_ENV: "synthetic-operator-token-own"})
    assert load(path).api.registrations()[0][0].name == "example-bridge"


@pytest.mark.parametrize("case", range(3))
def test_a_bad_service_secret_is_a_startup_error_before_anything_is_built(
    example_config_path: Path, monkeypatch: pytest.MonkeyPatch, case: int,
) -> None:
    table, secrets, message = _bad_secrets()[case]
    path = _start_with(example_config_path, monkeypatch, table, **secrets)

    async def _built(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("dependencies were built")  # a fault injector: nothing may open

    monkeypatch.setattr(main_module, "build_dependencies", _built)
    with pytest.raises(StartupError, match=re.escape(message)):
        asyncio.run(build_app(path))


def test_build_app_hands_the_app_the_services_it_read_once(
    example_config_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, recogniser = issue_service_credential()
    path = _start_with(example_config_path, monkeypatch, _TABLE,
                       NORA_SERVICE_EXAMPLE_BRIDGE=recogniser)

    async def _built(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace()

    for name, stub in (("build_dependencies", _built), ("setup_logging", lambda **_: None),
                       ("setup_errors", lambda **_: None)):
        monkeypatch.setattr(main_module, name, stub)
    app = asyncio.run(build_app(path))
    assert repr(app.services) == "Services(example-bridge)"


def test_nora_auth_service_prints_a_credential_once_and_logs_neither(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture,
) -> None:
    args = build_parser().parse_args(["auth", "service"])
    caplog.set_level(logging.DEBUG)
    assert asyncio.run(args.func(args)) == 0
    assert args.func is cmd_auth_service
    out = capsys.readouterr()
    credential = re.search(r"^credential (\S+)$", out.out, re.M)
    recogniser = re.search(r"^recogniser (\S+)$", out.out, re.M)
    assert credential is not None and recogniser is not None
    found = Services([(BRIDGE, recogniser[1])]).identify(f"Bearer {credential[1]}")
    assert found == Caller(CallerKind.SERVICE, service=BRIDGE)
    assert (out.out + out.err).count(credential[1]) == 1
    assert "<PLATFORM>_BRIDGE_RECOGNISER" in out.err, "where a bridge's own goes"
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert credential[1] not in logged and recogniser[1] not in logged


def test_bridged_platforms_auto_register_their_intake_service_and_refuse_missing_or_shared(
    example_config_path: Path,
) -> None:
    sig_cred, sig_rec = issue_service_credential()
    wa_cred, wa_rec = issue_service_credential()
    text = example_config_path.read_text(encoding="utf-8")
    text = text.replace('mode = "direct"', 'mode = "bridge"', 1)
    text = re.sub(
        r"(\[platforms\.whatsapp\]\n)(?:[^\[]*)",
        '\\1enabled = true\nmode = "bridge"\n'
        'base_url = "http://whatsapp-bridge:18092"\naccount_key = "wa-acct"\n\n',
        text,
        count=1,
    )
    example_config_path.write_text(text, encoding="utf-8")
    cfg = load(example_config_path, require_secrets=False)
    cfg._credentials = {
        "SIGNAL_BRIDGE_INTAKE_RECOGNISER": sig_rec,
        "WHATSAPP_BRIDGE_INTAKE_RECOGNISER": wa_rec,
    }
    directory = service_directory(cfg)
    sig_caller = directory.identify(f"Bearer {sig_cred}")
    wa_caller = directory.identify(f"Bearer {wa_cred}")
    assert sig_caller is not None and sig_caller.service is not None
    assert sig_caller.service.kinds == frozenset({"intake.event"})
    assert sig_caller.service.sources == frozenset({"signal"})
    assert wa_caller is not None and wa_caller.service is not None
    assert wa_caller.service.platform_account == "whatsapp:wa-acct"
    # Shared recogniser between two bridged platforms is refused.
    cfg._credentials = {
        "SIGNAL_BRIDGE_INTAKE_RECOGNISER": sig_rec,
        "WHATSAPP_BRIDGE_INTAKE_RECOGNISER": sig_rec,
    }
    with pytest.raises(ValueError, match="share one credential"):
        service_directory(cfg)
    # Malformed recogniser is refused.
    cfg._credentials = {
        "SIGNAL_BRIDGE_INTAKE_RECOGNISER": sig_rec,
        "WHATSAPP_BRIDGE_INTAKE_RECOGNISER": "not-a-recogniser",
    }
    with pytest.raises(ValueError, match="64 lowercase hex"):
        service_directory(cfg)
    # Missing recogniser is caught before startup by `unknown_intake_bridges`.
    from nora.app.bridge_endpoints import unknown_intake_bridges

    cfg._credentials = {"SIGNAL_BRIDGE_INTAKE_RECOGNISER": sig_rec}
    assert unknown_intake_bridges(cfg, ("signal", "whatsapp")) == [
        "WHATSAPP_BRIDGE_INTAKE_RECOGNISER",
    ]

"""`nora up`, `down`, `platform` and `upgrade`: each step in its order, nothing she knows is ever
deleted, and what fails leaves the files as they were or says what is changed."""

from __future__ import annotations

import json
import os
import signal
import stat
import sys
import threading
import tomllib
from argparse import Namespace
from pathlib import Path

import pytest

from nora.__main__ import build_parser
from nora.app import cli
from nora.host_cli import main
from nora.host_cli.files import compose_template
from nora.host_cli.main import run_beside_a_loop
from nora.platform.discord import directory as discord_directory
from nora.platform.signal import directory as signal_directory
from tests.builders import copy_example_config
from tests.unit.test_host_cli import FakeHost, edit, made


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    return tmp_path / "home"


@pytest.fixture
def host():
    return FakeHost()


def do(instance, host, *words: str) -> int:
    return main([*words, "--dir", str(instance.folder)], host)


def settings_of(instance) -> dict:
    return tomllib.loads(instance.config.read_text())


# ── up and down ─────────────────────────────────────────────────────────────────────────────────

def test_a_first_start_goes_from_the_database_to_the_link_for_the_first_person(
        tmp_path, host, capsys):
    instance = made(tmp_path / "nora", "--portal")
    capsys.readouterr()
    assert do(instance, host, "up") == 0
    run = "run --rm --no-deps -T nora "
    assert host.did == [
        "up -d --wait db", f"{run}migrate", f"{run}settings import",
        f"{run}auth master-key /app/state/master-key", "up -d",
        "exec -T nora /app/.venv/bin/python -m nora setup"]
    assert "http://localhost:3401/set-up#generated" in capsys.readouterr().out
    cfg = settings_of(instance)
    assert cfg["custody"]["public_key"] == "generated-half="
    assert "timezone" not in cfg["cognition"], "she does not start where file and database differ"

    host.did.clear()
    assert do(instance, host, "up", "--no-migrate", "--pull") == 0
    assert host.did == ["pull", "up -d --wait db", "up -d",
                        "exec -T nora /app/.venv/bin/python -m nora setup"]


def test_settings_that_were_changed_by_hand_reach_every_container_that_reads_them(tmp_path, host):
    instance = made(tmp_path / "nora", "--platforms", "discord")
    assert do(instance, host, "up") == 0
    edit(instance.config, r'^text = "nora"$', 'text = "nori"')
    host.did.clear()
    assert do(instance, host, "up") == 0
    [again] = [step for step in host.did if "--force-recreate" in step]
    assert set(again.split()[3:]) == {"nora", "bridge-projection", "discord-bridge"}
    assert host.did.index(again) < host.did.index("up -d")


def test_a_master_key_that_is_there_is_read_and_never_made_again(tmp_path):
    host = FakeHost(key=True)
    instance = made(tmp_path / "nora")
    assert do(instance, host, "up") == 0
    assert settings_of(instance)["custody"]["public_key"] == "generated-half="


def test_a_settings_import_that_fails_leaves_the_settings_in_the_file(tmp_path, capsys):
    instance = made(tmp_path / "nora")
    before = instance.config.read_bytes()
    host = FakeHost(fails=("run --rm --no-deps -T nora settings",))
    assert do(instance, host, "up") == 1
    assert instance.config.read_bytes() == before and "up -d" not in host.did


def test_a_nora_that_ends_at_her_start_is_told_at_once_with_her_last_words(tmp_path, capsys):
    host = FakeHost(health=None, restarting=True)
    assert do(made(tmp_path / "nora"), host, "up") == 1
    assert "startup failed: for a reason" in capsys.readouterr().err and host.waited == 0


def test_a_nora_that_stays_unwell_fails_the_start(tmp_path, capsys):
    host = FakeHost(health=503)
    assert do(made(tmp_path / "nora"), host, "up") == 1
    assert "the last answer was 503" in capsys.readouterr().err and host.waited == 300


@pytest.mark.parametrize(("link", "code"), [
    ((1, "", "error: no link was made: somebody looks after this Nora already, or did."), 0),
    ((1, "", "error: the database cannot be used"), 1)])
def test_no_link_is_a_fault_unless_somebody_is_in_already(tmp_path, link, code):
    assert do(made(tmp_path / "nora", "--portal"), FakeHost(link=link), "up") == code


def test_a_variable_of_the_shell_never_counts_before_the_instances_own(
        tmp_path, host, monkeypatch):
    for name in ("POSTGRES_PASSWORD", "COMPOSE_PROFILES", "COMPOSE_FILE", "TAVILY_API_KEY"):
        monkeypatch.setenv(name, "the shell's")
    monkeypatch.setenv("DOCKER_CONTEXT", "mine")
    assert do(made(tmp_path / "nora"), host, "up") == 0
    assert "the shell's" not in host.env.values() and host.env["DOCKER_CONTEXT"] == "mine"


def test_down_stops_every_profile_and_deletes_no_volume(tmp_path, host):
    instance = made(tmp_path / "nora", "--platforms", "discord")
    assert do(instance, host, "up") == 0
    host.did.clear()
    assert do(instance, host, "down") == 0
    assert host.did == ["--profile * down"]
    assert do(instance, host, "status") == 1


@pytest.mark.parametrize("words", [("up",), ("down",), ("status",), ("logs",), ("upgrade",),
                                   ("platform", "add", "discord")])
def test_without_an_instance_or_without_docker_a_command_says_what_to_do(tmp_path, words, capsys):
    assert main([*words, "--dir", str(tmp_path / "nobody")], FakeHost()) == 1
    assert "nora init --dir" in capsys.readouterr().err
    instance = made(tmp_path / "nora")
    assert do(instance, FakeHost(programs=()), *words) == 1
    assert "Docker does not answer" in capsys.readouterr().err


def test_logs_are_of_a_service_that_there_is(tmp_path, host, capsys):
    instance = made(tmp_path / "nora")
    assert do(instance, host, "logs", "nora", "--follow", "--tail", "5") == 0
    assert host.did == ["logs --follow --tail 5 nora"]
    assert do(instance, host, "logs", "nobody") == 1
    assert "no service nobody" in capsys.readouterr().err


# ── platform ────────────────────────────────────────────────────────────────────────────────────

def test_a_platform_is_added_beside_what_somebody_wrote_and_taken_up(tmp_path, host):
    instance = made(tmp_path / "nora", "--platforms", "discord")
    assert do(instance, host, "up") == 0
    edit(instance.config, r'^text = "nora"$', 'text = "nora"  # what we call her')
    edit(instance.env_file, r"^DISCORD_BOT_TOKEN=.*", "DISCORD_BOT_TOKEN=mine  # from the portal")
    before = instance.env().values
    host.did.clear()
    assert do(instance, host, "platform", "add", "whatsapp") == 0
    after = instance.env().values
    assert after["COMPOSE_PROFILES"] == "discord,whatsapp"
    assert {name: after[name] for name in before if name != "COMPOSE_PROFILES"} == {
        name: value for name, value in before.items() if name != "COMPOSE_PROFILES"}
    assert "# what we call her" in instance.config.read_text()
    assert "# from the portal" in instance.env_file.read_text()
    there = settings_of(instance)["platforms"]["whatsapp"]
    assert there == {"enabled": True, "mode": "bridge", "account_key": "whatsapp-acct-1"}
    assert "whatsapp-bridge" in host.running and host.did[-1] == "up -d"


def test_a_platform_keeps_the_account_key_that_the_file_gives_it(tmp_path, host):
    instance = made(tmp_path / "nora")
    instance.config.write_text(instance.config.read_text()
                               + '\n[platforms.signal]\naccount_key = "ours"\n')
    assert do(instance, host, "platform", "add", "signal") == 0
    assert instance.env().get("SIGNAL_BRIDGE_ACCOUNT_KEY") == "ours"
    assert settings_of(instance)["platforms"]["signal"]["account"] == ""
    assert host.did == [], "nothing runs, so nothing is started"


def test_a_platform_that_is_removed_can_come_back_as_it_was(tmp_path, host):
    instance = made(tmp_path / "nora", "--platforms", "discord,telegram")
    assert do(instance, host, "up") == 0
    before = instance.env().values
    host.did.clear()
    assert do(instance, host, "platform", "remove", "telegram") == 0
    assert host.did[0] == "--profile * rm --stop --force telegram-bridge"
    assert not any("-v" in step.split() for step in host.did)
    assert instance.env().values == {**before, "COMPOSE_PROFILES": "discord"}
    assert settings_of(instance)["api"]["private_host"] == "0.0.0.0"
    assert do(instance, host, "platform", "remove", "discord") == 0
    assert settings_of(instance)["api"]["private_host"] == "127.0.0.1"
    assert do(instance, host, "platform", "add", "telegram") == 0
    assert instance.env().values == {**before, "COMPOSE_PROFILES": "telegram"}


def test_discord_stays_while_voice_needs_it(tmp_path, host, capsys):
    instance = made(tmp_path / "nora", "--platforms", "discord", "--capabilities", "voice")
    before = instance.env_file.read_bytes()
    assert do(instance, host, "platform", "remove", "discord") == 1
    assert "voice" in capsys.readouterr().err and instance.env_file.read_bytes() == before


def test_what_is_dropped_by_init_is_stopped_by_the_next_start(tmp_path, host):
    instance = made(tmp_path / "nora", "--platforms", "discord", "--portal")
    assert do(instance, host, "up") == 0
    made(instance.folder, "--force", "--no-portal", "--platforms", "none")
    host.did.clear()
    assert do(instance, host, "up") == 0
    [gone] = [step for step in host.did if " rm " in step]
    assert {"portal", "public-door", "kratos", "discord-bridge", "bridge-projection"} <= set(
        gone.split())
    assert host.did.index(gone) < host.did.index("up -d") and host.running == {"db", "nora"}


def test_a_removed_platform_is_stopped_also_where_nora_does_not_run(tmp_path, host):
    instance = made(tmp_path / "nora", "--platforms", "discord,telegram")
    assert do(instance, host, "up") == 0
    host.running.remove("nora")
    host.did.clear()
    assert do(instance, host, "platform", "remove", "telegram") == 0
    assert host.did == ["--profile * rm --stop --force telegram-bridge"]
    assert "telegram-bridge" not in host.running


# ── an older Docker ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("words", [("up",), ("upgrade",)])
def test_strangers_pages_are_not_run_on_a_docker_that_cannot_keep_them_away(
        tmp_path, home, words, capsys):
    instance = made(tmp_path / "nora", "--capabilities", "firecrawl")
    old = FakeHost(engine="27.5.1")
    assert do(instance, old, *words) == 1
    assert "firecrawl" in capsys.readouterr().err and old.did == []


def test_an_older_docker_starts_the_rest_with_a_warning(tmp_path, capsys):
    instance = made(tmp_path / "nora")
    assert do(instance, FakeHost(engine="27.5.1"), "up") == 0
    assert "another machine on your network" in capsys.readouterr().err
    assert do(instance, FakeHost(), "up") == 0
    assert "another machine" not in capsys.readouterr().err


# ── upgrade ─────────────────────────────────────────────────────────────────────────────────────

def test_an_upgrade_saves_everything_before_it_changes_anything(tmp_path, home, host):
    instance = made(tmp_path / "nora")
    assert do(instance, host, "up") == 0
    instance.compose.write_text("# an older one\n" + compose_template())
    host.did.clear()
    assert do(instance, host, "upgrade", "--tag", "v9.1.0") == 0
    assert host.did == ["up -d --wait db", "exec -T db pg_dumpall -U nora", "pull",
                        "run --rm --no-deps -T nora migrate", "up -d"]
    assert instance.env().get("NORA_TAG") == "v9.1.0"
    assert instance.compose.read_text() == compose_template()
    [folder] = (home / ".nora/backups").glob("*/*")
    assert (folder / "nora.sql").read_text() == "-- everything she knows\n"
    assert (folder / "compose.yaml").read_text().startswith("# an older one")
    assert "NORA_TAG=latest" in (folder / ".env").read_text()
    assert json.loads((folder / "release.json").read_text()) == {"tag": "latest", "nora": {
        "image": "ghcr.io/mikeng-io/nora-core:latest", "image_id": "sha256:image",
        "digests": ["ghcr.io/mikeng-io/nora-core@sha256:published"]}}
    rights = {stat.S_IMODE(path.stat().st_mode) for path in folder.iterdir()}
    assert rights == {0o600} and stat.S_IMODE(folder.stat().st_mode) == 0o700


@pytest.mark.parametrize(("fails", "then"), [("exec -T db", "exec"), ("pull", "pull")])
def test_an_upgrade_that_cannot_be_saved_or_fetched_changes_nothing(
        tmp_path, home, host, fails, then, capsys):
    instance = made(tmp_path / "nora")
    assert do(instance, host, "up") == 0
    instance.compose.write_text("# an older one\n" + compose_template())
    before = {path: path.read_bytes() for path in instance.folder.iterdir()}
    host.fails = (fails,)
    assert do(instance, host, "upgrade", "--tag", "v9.1.0") == 1
    assert host.did[-1].startswith(then)
    assert {path: path.read_bytes() for path in instance.folder.iterdir()} == before


def test_an_upgrade_that_is_interrupted_while_it_fetches_changes_nothing(tmp_path, home, host):
    instance = made(tmp_path / "nora")
    assert do(instance, host, "up") == 0
    instance.compose.write_text("# an older one\n" + compose_template())
    before = {path: path.read_bytes() for path in instance.folder.iterdir()}
    host.interrupted = ("pull",)
    assert do(instance, host, "upgrade", "--tag", "v9.1.0") == 130
    assert {path: path.read_bytes() for path in instance.folder.iterdir()} == before


def test_an_upgrade_whose_migration_fails_says_where_the_saved_database_is(
        tmp_path, home, host, capsys):
    instance = made(tmp_path / "nora")
    assert do(instance, host, "up") == 0
    host.fails = ("run --rm --no-deps -T nora migrate",)
    host.did.clear()
    assert do(instance, host, "upgrade", "--tag", "v9.1.0") == 1
    [folder] = (home / ".nora/backups").glob("*/*")
    assert str(folder) in capsys.readouterr().err and "up -d" not in host.did


# ── beside the others of `nora` ─────────────────────────────────────────────────────────────────

def test_the_nora_command_has_them_too(tmp_path):
    folder = tmp_path / "nora"
    args = build_parser().parse_args(["init", "--non-interactive", "--dir", str(folder)])
    assert cli.run(args) == 0 and (folder / "compose.yaml").exists()


def test_ctrl_c_reaches_a_command_of_nora_so_that_it_can_put_things_back(capsys):
    put_back = []

    def command(_args, _host):
        try:
            os.kill(os.getpid(), signal.SIGINT)
            ends.wait(10)
        except BaseException:
            put_back.append(True)
            raise

    ends = threading.Event()
    before = signal.getsignal(signal.SIGINT)
    try:
        assert cli.run(Namespace(
            func=run_beside_a_loop, host_command=command, command="up")) == 130
    finally:
        signal.signal(signal.SIGINT, before)
    assert put_back == [True]


@pytest.mark.parametrize(("argv", "refused"), [
    (["--config", "other.toml", "down"], True), (["--config=config.toml", "down"], True),
    (["down"], False)])
def test_config_is_refused_where_it_would_be_ignored(tmp_path, monkeypatch, capsys, argv, refused):
    argv = [*argv, "--dir", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", ["nora", *argv])
    assert cli.run(build_parser().parse_args(argv)) == (2 if refused else 1)
    assert ("--config" in capsys.readouterr().err) is refused


@pytest.mark.parametrize("signal_on", [False, True])
async def test_groups_asks_signal_only_where_it_is_on(tmp_path, monkeypatch, capsys, signal_on):
    path = copy_example_config(tmp_path)
    for name in ("identity", "policy"):
        (path.parent / f"{name}.toml").write_text("")
    edit(path, r"^enabled = true +# without SIGNAL_ACCOUNT.*",
         f"enabled = {str(signal_on).lower()}")
    edit(path, r"^enabled = false +# off by default$", "enabled = true")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "generated")
    asked = []

    async def unreachable(**_):
        asked.append("signal")
        raise signal_directory.DirectoryError("could not reach the signal-cli daemon")

    async def guilds(**_):
        return [discord_directory.DiscordGuild(id="1", name="Ridgeline")]

    monkeypatch.setattr(signal_directory, "list_groups", unreachable)
    monkeypatch.setattr(discord_directory, "list_guilds", guilds)
    code = await cli.execute(build_parser().parse_args(["groups", "--config", str(path)]))
    said = capsys.readouterr()
    if signal_on:
        assert (code, asked) == (1, ["signal"]) and "Ridgeline" not in said.out
    else:
        assert (code, asked) == (0, []) and "Ridgeline" in said.out

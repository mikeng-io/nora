"""`nora public-door` refuses before it opens anything when the door is off or its settings are
incomplete, and says which setting."""

from __future__ import annotations

import logging
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from nora.__main__ import main
from nora.config_api import PublicDoorConfig

MANAGED = """
[identity]
backend = "managed"

[identity.managed]
kratos_admin_url = "http://127.0.0.1:9"
kratos_public_url = "http://127.0.0.1:9"
keto_read_url = "http://127.0.0.1:9"
keto_write_url = "http://127.0.0.1:9"
"""


def _held_port() -> socket.socket:
    """A port this test listens on, so a command that tried to listen there would fail."""
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen()
    return held


def _listening(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


@pytest.mark.parametrize(("added", "named"), [
    ("", "[api.public] enabled"),
    ("[api.public]\nenabled = false\nport = {port}\n", "[api.public] enabled"),
    ("[api.public]\nenabled = true\nport = {port}\nportal_origin = \"https://portal.example\"\n",
     "[identity] backend"),
    (MANAGED + "[api.public]\nenabled = true\nport = {port}\n", "[api.public] portal_origin"),
    (MANAGED + "[api.public]\nenabled = true\nport = {port}\n"
     "portal_origin = \"https://portal.example/\"\n", "[api.public] portal_origin: "),
    (MANAGED + "[api.public]\nenabled = true\nport = {port}\n"
     "portal_origin = \"https://portal.example\"\nurl = \"https://nora.example\"\n",
     "[identity.managed] hydra_admin_url"),
    (MANAGED + "hydra_admin_url = \"http://127.0.0.1:9\"\n[api.public]\nenabled = true\n"
     "port = {port}\nportal_origin = \"https://portal.example\"\n", "[api.public] url"),
], ids=["absent", "disabled", "file identity", "no portal origin", "no exact origin",
        "url without an issuer", "issuer without a url"])
def test_the_command_refuses_naming_the_setting_and_opens_no_port(
    example_config_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], added: str, named: str,
) -> None:
    held = _held_port()
    port = int(held.getsockname()[1])
    with example_config_path.open("a", encoding="utf-8") as config:
        config.write("\n" + added.format(port=port))
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://door:generated@127.0.0.1:9/none")
    monkeypatch.setattr(sys, "argv", ["nora", "public-door", "--config", str(example_config_path)])
    # The command sets this process's logging up; what it put there writes to a stream that is
    # closed when this test ends.
    root = logging.getLogger()
    level = root.level
    monkeypatch.setattr(root, "handlers", [])

    with held:
        try:
            code = main()
        finally:
            root.setLevel(level)
    said = capsys.readouterr().out

    # Had it tried to listen before refusing, the held port would have refused it instead.
    assert code == 1
    assert named in said and "cannot listen" not in said
    assert not _listening(port)


@pytest.mark.parametrize("settings", [
    {"url": "https://nora.example/"}, {"url": "https://nora.example/api"},
    {"url": "nora.example"}, {"url": "https://who:secret@nora.example"},
    {"issuer_url": "https://nora.example"},
    {"url": "https://nora.example", "issuer_url": "https://nora.example?x=1"},
    {"url": "https://nora.example", "issuer_url": "https://auth.example/issuer"},
    {"url": "https://nora.example", "issuer_url": "https://auth.example//"},
])
def test_a_url_no_token_could_name_is_refused(settings: dict[str, str]) -> None:
    with pytest.raises(ValidationError) as refused:
        PublicDoorConfig(**settings)
    assert "url" in str(refused.value)


def test_the_door_has_a_command_of_its_own_that_refuses_the_same_way(
    example_config_path: Path,
) -> None:
    ran = subprocess.run(  # noqa: S603 -- this Python, a fixed module
        [sys.executable, "-m", "nora.app.public_door_process",
         "--config", str(example_config_path)],
        capture_output=True, text=True, timeout=60)
    assert ran.returncode == 1
    assert "public door not started: [api.public] enabled" in ran.stdout


def test_in_a_container_it_listens_where_the_command_says_and_not_the_file(
    example_config_path: Path,
) -> None:
    held, folder = _held_port(), example_config_path.parent
    (folder / "identity.toml").write_text("")
    (folder / "policy.toml").write_text(
        'default = "deny"\n[dm]\npersons = []\n[admin]\npersons = []\n'
        '[units.family]\nworkspace = "default"\n'
        '[[conversations]]\nplatform = "signal"\nid = "generated"\nunit = "family"\n'
        'label = "Family"\npersons = []\n')
    with example_config_path.open("a", encoding="utf-8") as config:
        config.write(MANAGED + "[api.public]\nenabled = true\nport = 9111\n"
                     "portal_origin = \"https://portal.example\"\n")
    with held:
        ran = subprocess.run(  # noqa: S603 -- this Python, a fixed module
            [sys.executable, "-m", "nora.app.public_door_process", "--config",
             str(example_config_path), "--host", "127.0.0.1",
             "--port", str(held.getsockname()[1])],
            capture_output=True, text=True, timeout=60, env={
                "PATH": "/usr/bin:/bin",
                "DATABASE_URL": "postgresql+asyncpg://door:generated@127.0.0.1:9/none"})
    # The port the command names is taken; the file's own is free.
    assert ran.returncode == 1
    assert "[api.public] host and port: cannot listen" in ran.stdout

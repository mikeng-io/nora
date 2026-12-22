"""`nora public-door` refuses before it opens anything when the door is off or its settings are
incomplete, and says which setting."""

from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest

from nora.__main__ import main

MANAGED = """
[identity]
backend = "managed"

[identity.managed]
kratos_admin_url = "http://127.0.0.1:9"
kratos_public_url = "http://127.0.0.1:9"
keto_read_url = "http://127.0.0.1:9"
keto_write_url = "http://127.0.0.1:9"
"""


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _listening(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


@pytest.mark.parametrize(("added", "named"), [
    ("", "[api.public] enabled"),
    ("[api.public]\nenabled = false\nport = {port}\n", "[api.public] enabled"),
    ("[api.public]\nenabled = true\nport = {port}\nportal_origin = \"https://portal.example\"\n",
     "[identity] backend"),
    (MANAGED + "[api.public]\nenabled = true\nport = {port}\n", "[api.public] portal_origin"),
], ids=["absent", "disabled", "file identity", "no portal origin"])
def test_the_command_refuses_naming_the_setting_and_opens_no_port(
    example_config_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str], added: str, named: str,
) -> None:
    port = _free_port()
    with example_config_path.open("a", encoding="utf-8") as config:
        config.write("\n" + added.format(port=port))
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://door:generated@127.0.0.1:9/none")
    monkeypatch.setattr(sys, "argv", ["nora", "public-door", "--config", str(example_config_path)])

    code = main()

    assert code == 1
    assert named in capsys.readouterr().err
    assert not _listening(port)

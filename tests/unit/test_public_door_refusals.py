"""`nora public-door` refuses before it opens anything when it is not the one `served_by` names
or its settings are incomplete, and says which setting."""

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
    ("", '[api.public] served_by is "nobody"'),
    ('[api.public]\nserved_by = "nobody"\nport = {port}\n', '[api.public] served_by is "nobody"'),
    (MANAGED + '[api.public]\nserved_by = "nora"\nport = {port}\n'
     'portal_origin = "https://portal.example"\n', '[api.public] served_by is "nora"'),
    ('[api.public]\nserved_by = "public-door"\nport = {port}\n'
     'portal_origin = "https://portal.example"\n', "[identity] backend"),
    (MANAGED + '[api.public]\nserved_by = "public-door"\nport = {port}\n',
     "[api.public] portal_origin"),
], ids=["absent", "nobody", "the running nora", "file identity", "no portal origin"])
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

    with held:
        code = main()
    said = capsys.readouterr().err

    # Had it tried to listen before refusing, the held port would have refused it instead.
    assert code == 1
    assert named in said and "cannot listen" not in said
    assert not _listening(port)

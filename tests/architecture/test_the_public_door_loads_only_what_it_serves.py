"""What is loaded for each cold start is light. The public door's process, a function on AWS, loads
no model framework, chat client or track source, which made most of that time; and neither does
what every server of the API is built from, since a bridge may start for one message."""

import subprocess
import sys

UNUSED = {"openai", "strands", "mcp", "yt_dlp", "discord"}
# The process, then what it loads only when it starts.
STARTED = """
import importlib, sys
import nora.app.public_door_process
from nora.app.public_door import AREAS
import nora.app.file_store, nora.infra.blobs.rustfs
for area in AREAS:
    importlib.import_module(f"nora.{area}").wire
print(*sys.modules, sep="\\n")
"""
# What a server of one part of the API is built from.
BASE = """
import sys
import nora.domain.operation_records, nora.infra.operation_records
import nora.web.v1.health, nora.web.v1.part, nora.web.v1.services
print(*sys.modules, sep="\\n")
"""


def _loaded(started: str) -> set[str]:
    return set(subprocess.run(  # noqa: S603 -- this Python, a fixed text
        [sys.executable, "-c", started],
        capture_output=True, text=True, check=True, timeout=60,
    ).stdout.split())


def test_the_base_of_a_server_loads_no_agent_platform_or_model_library():
    loaded = _loaded(BASE)
    assert "nora.web.v1.part" in loaded
    assert not (UNUSED | {"boto3", "sqlalchemy", "nora.app"}) & loaded


def test_the_door_process_loads_nothing_it_never_uses():
    loaded = _loaded(STARTED)
    assert "nora.media.wire" in loaded
    assert not UNUSED & loaded
    # Her own command imports all of her, so the door has one of its own.
    assert "nora.__main__" not in loaded

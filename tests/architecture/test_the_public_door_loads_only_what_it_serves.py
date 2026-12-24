"""The public door's process loads no model framework, chat client or track source: as a function
on AWS it is loaded for each cold start, and these made most of that time."""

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


def test_the_door_process_loads_nothing_it_never_uses():
    loaded = subprocess.run(  # noqa: S603 -- this Python, a fixed text
        [sys.executable, "-c", STARTED],
        capture_output=True, text=True, check=True, timeout=60,
    ).stdout.split()
    assert "nora.media.wire" in loaded
    assert not UNUSED & set(loaded)
    # Her own command imports all of her, so the door has one of its own.
    assert "nora.__main__" not in loaded

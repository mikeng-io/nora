"""Serve the face recogniser: `python -m facerec`."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from aiohttp import web

from facerec.log_line import write_log_lines
from facerec.server import Recogniser, app


def main() -> None:
    write_log_lines("face-recogniser")
    recogniser = Recogniser(
        Path(os.environ.get("FACE_MODELS_DIR", "/app/models")),
        concurrency=int(os.environ.get("FACE_CONCURRENCY", "2")),
        threads=int(os.environ.get("FACE_THREADS", "1")),
        timeout_seconds=float(os.environ.get("FACE_TIMEOUT_SECONDS", "10")),
    )
    logging.getLogger("facerec").info("ready %s", recogniser.version["fingerprint"])
    # No access log: the caller's span has each request's time and end.
    web.run_app(app(recogniser), host=os.environ.get("FACE_LISTEN_HOST", "0.0.0.0"),  # noqa: S104
                port=int(os.environ.get("FACE_LISTEN_PORT", "8000")), access_log=None, print=None)


if __name__ == "__main__":
    main()

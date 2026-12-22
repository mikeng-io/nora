"""Serve the face recogniser: `python -m facerec`."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from aiohttp import web

from facerec.server import Recogniser, app


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    recogniser = Recogniser(
        Path(os.environ.get("FACE_MODELS_DIR", "/app/models")),
        concurrency=int(os.environ.get("FACE_CONCURRENCY", "2")),
        threads=int(os.environ.get("FACE_THREADS", "1")),
        timeout_seconds=float(os.environ.get("FACE_TIMEOUT_SECONDS", "10")),
    )
    logging.getLogger("facerec").info("ready %s", recogniser.version["fingerprint"])
    # No access log: a request line is harmless, but nothing per request is needed beyond
    # the one line the handler writes.
    web.run_app(app(recogniser), host=os.environ.get("FACE_LISTEN_HOST", "0.0.0.0"),  # noqa: S104
                port=int(os.environ.get("FACE_LISTEN_PORT", "8000")), access_log=None, print=None)


if __name__ == "__main__":
    main()

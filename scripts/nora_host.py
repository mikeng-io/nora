#!/usr/bin/env python3
"""`nora` at the host: `nora instance …`, and every other command in the container of its agent.
Link it as `nora` into a folder of your PATH (docs/operations/instances.md)."""

import sys

try:
    from instance.cli import main
except ModuleNotFoundError:
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.instance.cli import main

if __name__ == "__main__":
    raise SystemExit(main())

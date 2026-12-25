"""Hold a server that runs already, in any language, to the one suite every server is held to.

usage: python -m tests.web.examine_server     # its settings are in tests/README.md; 1 when broken
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiohttp

from nora.web.v1.services import issue_service_credential
from scripts.api_contract import read_part
from tests.web.api_conformance import File, Narrow, Sample, Server, examine, said


def _sample(told: Mapping[str, Any]) -> Sample:
    return Sample(lambda: {"id": str(uuid4()), **told["body"]},
                  lambda sent: {**sent, **told["change"]})


def samples_from(told: Mapping[str, Any]) -> dict[str, Any]:
    """The samples of a JSON file, as tests/README.md shows one."""
    return {
        "operations": {name: _sample(one) for name, one in told.get("operations", {}).items()},
        "queries": told.get("queries", {}),
        "files": {name: File(one["key"], one["text"].encode())
                  for name, one in told.get("files", {}).items()},
    }


def _controlled(control: str) -> dict[str, Any]:
    async def _ask(method: str, path: str) -> Any:
        async with aiohttp.ClientSession() as session, session.request(
                method, control.rstrip("/") + path) as answer:
            answer.raise_for_status()
            return await answer.json(content_type=None)

    async def _effects() -> int:
        return int((await _ask("GET", "/effects"))["effects"])

    async def _restart() -> str:
        return str((await _ask("POST", "/restart"))["address"])

    async def _lose() -> None:
        await _ask("POST", "/lose")

    async def _break() -> None:
        await _ask("POST", "/break")

    return {"effects": _effects, "restart": _restart, "lose_the_next_answer": _lose,
            "break_the_next_answer": _break}


async def run(env: Mapping[str, str]) -> int:
    """Examine the server `env` names and print what it found."""
    server, narrow = env["NORA_API_SERVER"], env.get("NORA_API_NARROW_CREDENTIAL")
    samples = env.get("NORA_API_SAMPLES")
    told = json.loads(Path(samples).read_text()) if samples else {}  # noqa: ASYNC240 — a test's
    control = env.get("NORA_API_CONTROL")
    credential = env["NORA_API_CREDENTIAL"]
    report = await examine(Server(
        address=env["NORA_API_ADDRESS"], document=read_part(server),
        credentials={"service": credential},
        other=env.get("NORA_API_OTHER_CREDENTIAL", credential),
        foreign=issue_service_credential()[0],
        narrow=None if narrow is None else Narrow(narrow, frozenset(
            filter(None, env.get("NORA_API_NARROW_READS", "").split(",")))),
        **samples_from(told),
        **({} if control is None else _controlled(control))))
    for line in report.unchecked:
        print(f"not checked: {line}")
    for line in said(report):
        print(f"broken: {line}")
    print(f"{server}: {len(report.faults)} broken, {len(report.unchecked)} not checked")
    return 1 if report.faults else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run(os.environ)))

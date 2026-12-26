"""The files a bridge holds, over HTTP by the client Nora uses."""

from __future__ import annotations

import contextlib
from uuid import uuid4

import pytest

from nora.platform.bridge.calls import BridgeCalls, BridgeEndpoint, BridgeUnavailableError
from nora.platform.bridge.custody import Custody
from nora.subject.platform_bridge import StandInBridge

pytestmark = pytest.mark.integration


async def test_a_file_may_be_larger_than_any_question_up_to_its_own_limit(
        aiohttp_server, tmp_path):
    limit = 2 * 1024 * 1024
    custody = Custody(tmp_path / "files", source="a-bridge", max_bytes=limit)
    server = await aiohttp_server(StandInBridge("signal", files=custody.files()).app())
    async with BridgeCalls(BridgeEndpoint(str(server.make_url("")), "made-up")) as calls:
        for size in (1300 * 1024, limit):
            key, payload = str(uuid4()), b"x" * size
            await calls.put_file(key, payload)
            assert await calls.get_file(key) == payload
        key = str(uuid4())
        with pytest.raises(BridgeUnavailableError) as refused:
            await calls.put_file(key, b"x" * (limit + 1))
        assert refused.value.status == 413
        assert await calls.get_file(key) is None


async def test_a_key_never_leads_out_of_the_files_it_holds(aiohttp_server, tmp_path):
    outside, key = tmp_path / "outside", str(uuid4())
    outside.write_bytes(b"outside custody")
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / key).symlink_to(outside)
    custody = Custody(tmp_path / "files", source="a-bridge")
    server = await aiohttp_server(StandInBridge("discord", files=custody.files()).app())
    async with BridgeCalls(BridgeEndpoint(str(server.make_url("")), "made-up")) as calls:
        with contextlib.suppress(BridgeUnavailableError):
            assert await calls.get_file(key) is None
        with pytest.raises(BridgeUnavailableError):
            await calls.put_file(key, b"outside custody")
    assert outside.read_bytes() == b"outside custody"

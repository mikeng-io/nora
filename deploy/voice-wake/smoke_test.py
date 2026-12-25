"""Smoke test: synthetic frames through the REAL TCP seam, end to end.

Boots WakeService on ephemeral ports with the baked-in model, connects as
the sidecar would, pumps 10 silence frames for one user, and asserts the
/metrics counters moved — the same reading the sidecar's own smoke_test.mjs
makes from the producer side. Run: `uv run python smoke_test.py`.
"""

import asyncio
import socket

import aiohttp
import numpy as np

from wakegate.codec import encode_frame, encode_hello
from wakegate.service import Config, WakeService

LISTEN_PORT = 45991
HEALTH_PORT = 46011
FRAMES = 10


async def _counted(session: aiohttp.ClientSession) -> dict[str, float]:
    async with session.get(f"http://127.0.0.1:{HEALTH_PORT}/metrics") as resp:
        lines = (await resp.text()).splitlines()
    return {name: float(value) for name, value in (
        line.rsplit(" ", 1) for line in lines if line and not line.startswith("#"))}


async def main() -> None:
    service = WakeService(
        Config(
            listen_host="127.0.0.1", listen_port=LISTEN_PORT,
            health_port=HEALTH_PORT, model_path="models/喂Nora.onnx",
            bridge_token="smoke", nora_credential="smoke",
        )
    )
    task = asyncio.create_task(service.run())
    await asyncio.sleep(1.5)  # listener + health app up

    frame_pcm = np.zeros(1920, dtype=np.int16).tobytes()  # 20 ms of silence
    async with aiohttp.ClientSession() as session:
        with socket.create_connection(("127.0.0.1", LISTEN_PORT), timeout=5) as sock:
            sock.sendall(encode_hello("111", "222", "smoke"))
            for _ in range(FRAMES):
                sock.sendall(encode_frame("smoke-user", frame_pcm))
            # Half a frame proves the parser holds partial data without
            # losing it.
            sock.sendall(encode_frame("smoke-user", frame_pcm)[:100])

            told: dict[str, float] = {}
            for _ in range(50):
                await asyncio.sleep(0.2)
                told = await _counted(session)
                if told["nora_wake_frames_total"] == FRAMES:
                    break
            else:
                raise SystemExit(f"FAIL: counters never reached {FRAMES}: {told}")

            assert (told["nora_wake_seam_connections"], told["nora_wake_gates"]) == (1, 1), told
            async with session.get(f"http://127.0.0.1:{HEALTH_PORT}/ready") as resp:
                assert resp.status == 200, await resp.text()
        # After the client leaves, the seam sees the disconnect.
        await asyncio.sleep(0.3)
        assert (await _counted(session))["nora_wake_seam_connections"] == 0
    print(f"OK: {FRAMES} frames")
    task.cancel()


if __name__ == "__main__":
    asyncio.run(main())

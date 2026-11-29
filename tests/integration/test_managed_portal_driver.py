"""Driver-level probes for the managed portal browser actuator."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from aiohttp import web

from tests.integration.browser_driver import _Browser


def _chrome_fallback() -> None:
    if os.environ.get("NORA_CHROMIUM_PATH"):
        return
    mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if Path(mac).is_file():
        os.environ["NORA_CHROMIUM_PATH"] = mac


async def test_a_response_is_available_while_its_body_is_held(aiohttp_server):
    """Headers race the later wait; the cached response still carries its body."""
    _chrome_fallback()
    release_body = asyncio.Event()
    body_sent = asyncio.Event()

    async def page(_request):
        return web.Response(text="""<html><body><script>
window.documentsHeaders = fetch('/api/v1/documents');
window.documentsHeaders.then((r) => r.json()).then((rows) => {
  document.body.innerHTML = rows.map((row) => `<h2>${row.title}</h2>`).join('');
});
</script>pending</body></html>""", content_type="text/html")

    async def documents(request):
        response = web.StreamResponse(
            status=200, headers={"Content-Type": "application/json"})
        await response.prepare(request)
        await release_body.wait()
        await response.write(b'[{"title":"B note"}]')
        await response.write_eof()
        body_sent.set()
        return response

    app = web.Application()
    app.router.add_get("/probe", page)
    app.router.add_get("/api/v1/documents", documents)
    server = await aiohttp_server(app)

    browser = _Browser()
    try:
        await browser.cmd(cmd="new", name="probe")
        await browser.cmd(cmd="goto", name="probe", url=str(server.make_url("/probe")))
        headers = await browser.cmd(cmd="eval", name="probe",
                                    expression="window.documentsHeaders.then((r) => r.status)")
        assert headers["value"] == 200
        assert not body_sent.is_set(), "documents body was sent before release"
        assert not (await browser.cmd(cmd="visible", name="probe", text="B note"))["visible"]
        release_body.set()
        response = await browser.cmd(
            cmd="wait_response", name="probe", path="/api/v1/documents",
            method="GET", timeout_ms=2_000)
        assert response["status"] == 200
        assert "B note" in response["body"]
        await browser.cmd(cmd="render_settled", name="probe")
        listed = await browser.cmd(cmd="wait_text", name="probe", text="B note", timeout_ms=2_000)
        assert listed["visible"]
    finally:
        release_body.set()
        browser.close()

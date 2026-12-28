"""What Kratos says when its own database fails: with the status of a refusal, and it is none."""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp import web

from nora.domain.managed import OutcomeStatus
from nora.infra.ory.kratos_proofs import KratosProofClient

#: As Kratos 26.2 sent it while another wrote.
LOCKED = {"error": {"code": 500, "status": "Internal Server Error",
                    "message": "sqlite update: database is locked"}}


@pytest.mark.parametrize(("body", "status"), [
    (LOCKED, OutcomeStatus.UNAVAILABLE),
    ({"error": {"code": 400, "reason": "no such flow"}}, OutcomeStatus.DENIED),
    ({"ui": {"messages": [{"id": 4000001}]}}, OutcomeStatus.DENIED),
])
async def test_a_fault_of_its_database_refuses_no_passkey(
    aiohttp_server: Any, aiohttp_client: Any, body: dict[str, Any], status: OutcomeStatus,
) -> None:
    async def _answers(_request: web.Request) -> web.Response:
        return web.json_response(body, status=400)

    app = web.Application()
    app.router.add_post("/self-service/{flow}", _answers)
    server = await aiohttp_server(app)
    client = await aiohttp_client(server)
    kratos = KratosProofClient(
        session=client.session, public_url=str(server.make_url("")), admin_url="")
    assert (await kratos.add_passkey("generated", "flow", "{}")).status is status
    assert (await kratos.sign_in("flow", "{}"))[0].status is status

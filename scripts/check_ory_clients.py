"""Exercise Nora's actual clients against the disposable loopback Ory stack."""

from __future__ import annotations

import argparse
import asyncio
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp

from nora.domain.managed import OutcomeStatus
from nora.infra.ory.http import HttpStatus, request
from nora.infra.ory.kratos import KratosClient


def require(condition: bool, detail: str) -> None:
    if not condition:
        raise AssertionError(detail)


async def check_clients(kratos_url: str) -> None:
    parsed = urlsplit(kratos_url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("client contracts require a disposable loopback Ory stack")
    external = "generated-contract-" + uuid4().hex
    async with aiohttp.ClientSession() as session:
        kratos = KratosClient(session, kratos_url)
        created, identity = await kratos.create_identity(
            external_id=external,
        )
        if created.status is not OutcomeStatus.COMPLETE or identity is None:
            raise AssertionError("create identity")
        try:
            by_id, found = await kratos.get_identity(identity.kratos_identity_id)
            require(
                by_id.status is OutcomeStatus.COMPLETE and found == identity,
                "read identity",
            )
            at = f"{kratos_url}/admin/identities/{identity.kratos_identity_id}"
            ended = await request(
                session, "PATCH", at, expected={200: HttpStatus.OK},
                json_body=[{"op": "replace", "path": "/state", "value": "inactive"}],
            )
            require(ended.status is HttpStatus.OK, "end sign-in as an earlier release did")
            require(
                (await kratos.activate(kratos_identity_id=identity.kratos_identity_id)).status
                is OutcomeStatus.COMPLETE,
                "let sign in again",
            )
            _, again = await kratos.get_identity(identity.kratos_identity_id)
            require(again is not None and again.state == "active", "read identity state")
            require(
                (await kratos.drop_sessions(kratos_identity_id=identity.kratos_identity_id)).status
                is OutcomeStatus.COMPLETE,
                "revoke sessions",
            )
        finally:
            deleted = await request(
                session,
                "DELETE",
                f"{kratos_url}/admin/identities/{identity.kratos_identity_id}",
                expected={204: HttpStatus.OK},
            )
            require(
                deleted.status is HttpStatus.OK,
                "identity cleanup",
            )
        absent, found = await kratos.get_by_external_id(external)
        require(
            absent.status is OutcomeStatus.DENIED and found is None,
            "read absence",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kratos-url", required=True)
    args = parser.parse_args()
    asyncio.run(check_clients(args.kratos_url))
    print("Ory client contracts passed: identity lifecycle and cleanup")

# Ory managed-mode contract artifacts (Task 1)

Declarative sources the service integration (Task 2) consumes, pinned at
self-hosted Ory **v26.2.0** (OSS):

- `kratos/identity.schema.json` — Nora's identity schema: descriptive traits
  only, no credentials and no account ownership in mutable traits.
- `kratos/kratos.dev.yaml` — development config: sqlite DSN, private
  listeners, `identity.schemas` entry for the identity schema.
- `sign-in-discord.compose.yaml` — what an installation that lets people sign in with
  Discord adds to its Compose files (`docs/operations/ory.md`); off until then.

## Disposable local/CI stack

`compose.yaml` runs the two services pinned by digest:

- `oryd/kratos:v26.2.0@sha256:2a13bb8d362c7a7ae33bd7c0f5168aee46921f15c916a06346db91c06dc76643`
- `oryd/hydra:v26.2.0@sha256:ff67c7fb5f95074fa53374d41151713554960504b340cd3f95b09e65deaea2a9`

Hydra is the issuer of client sign-ins (`docs/design/api/callers.md`).
`hydra/hydra.dev.yaml` enables dynamic client registration, publishes its
registration endpoint and points login, consent and the device code at the
portal's pages, which post each hand-off to Nora's public door. Its system
secret is a published development value. Hydra's image runs as `nonroot`
(65532), so its data service hands the volume to that user. The
[installed one](../../docs/operations/ory.md#the-issuer) takes registrations and device codes
too, and fetches nothing from a private network.

```bash
docker compose -f deploy/ory/compose.yaml up -d --wait   # migrate, then serve
docker compose -f deploy/ory/compose.yaml down -v        # wipe all state
```

Published ports are loopback-only:
Kratos public
`127.0.0.1:4433`, admin `127.0.0.1:4434`; Hydra public `127.0.0.1:4444`,
admin `127.0.0.1:4445`. Two container-side adjustments ride
on environment variables so the committed `*.dev.yaml` files stay correct for
a host-side process: `SERVE_*_HOST=0.0.0.0` (the configs' `127.0.0.1` bind is
the container's own loopback) and sqlite DSN overrides under `/home/ory/data`
(the images do not create the configs' `/var/lib` paths). One-shot data services
assign fresh volume ownership to each image's own `ory` user before migrations;
the migrations and servers retain their non-root image user. Migrations run once
per `up`; `serve` waits on their completion. This stack is development/CI
scaffolding — it carries no credentials and no production data.

CI selects the `ory` job for managed source, schema or dependency changes.
It starts this disposable stack, runs `scripts.check_ory_clients` against the real listeners, and removes the volumes.
The client check covers credentialless identity creation, exact correlation,
active/inactive read-back, session revocation and cleanup;
it does not claim provider login or a real holder session journey.

## Installed release

The release Compose extension carries the production config and schema.
The updated wrapper adds them when `[identity.managed] deploy_ory` is true.
The wrapper can start Ory in file mode, before rehearsal, handoff, first-admin
bootstrap and the managed backend switch. Kratos owns a dedicated
database with a scoped login on Nora's Postgres and publishes no host port.
The internal Ory network admits only the setup containers, Kratos,
`db`, `nora`, `presence`, `analytics` and the public API door while it runs. Its membership controls access to
Kratos admin.
[The issuer](../../docs/operations/ory.md#the-issuer), Hydra, is a second extension on a
network with `db`, `nora`, that door and the portal's relay to its public port, installed once
`[identity.managed] hydra_admin_url` names it. See the
[installed services procedure](../../docs/operations/ory.md#installed-release-services)
for credentials, backup of all the databases and globals, Postgres move-out
and the ordered teardown before rolling back to a release without the key.

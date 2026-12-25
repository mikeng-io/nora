---
class: operations
subject: how Nora is exposed, the entry points and who can reach each
owns:
  - entry points: "every way something outside Nora can reach her, and who can use it"
links:
  - {to: docs/design/security/README.md, rel: uses}
---

# Exposure

The ports, networks and entry points behind the trust boundaries in the
[threat model](../design/security/README.md).

## Entry points and who can reach them

- **Internet (anyone):** portal pages and `/api/auth/*`, `/api/v1/*` proxy routes in `app/src/app/api/` (session-gated by `app/src/server/session.ts` → `checkSession()`), login (Discord OAuth, Telegram OIDC, and OTP request/verify through the portal server actions; `app/src/auth.ts`). `trustHost: true` in `app/src/auth.ts`.
- **Chat platforms (any member of a room Nora is in, any DM sender):** message text, media, edits, reactions, voice utterances. Admission (`nora/engagement/stages/admission.py`) and `policy.toml` grants decide whether a turn runs; ingestion records more than it answers.
- **Web content Nora reads:** search results, fetched pages, browsed pages, Google Drive files, MCP server responses: indirect prompt-injection input into tool-using turns.
- **Private Docker network `nora` (co-networked containers):** `/app/v1/*` reads on `nora:9100` have **no caller authentication** (they trust the portal proxy); OTP routes and voice routes require bearer tokens; each bridge answers only Nora, by a credential of her own there, and the projection publisher, by one that opens her accounts and the rooms alone, but for `/live`, `/ready` and `/metrics`; its player and voice take `NORA_BRIDGE_TOKEN`; the Instagram bridge serves its write routes only to a bearer of their own, held by `social-write`, whose port 19827 takes Nora's bearer and a signed token for each act and runs only with `[social.actions]` enabled ([runbook](runbook.md#the-social-write-bridge)); signal-cli's JSON-RPC has no auth and listens only on `signal-bridge`'s own loopback. The telegram bridge publishes no port and accepts nothing from Telegram: it asks the Bot API for updates over outbound HTTPS, with the bot token in each request path. Where [Telegram calls Nora](work-door.md#let-telegram-call-her) there is no such bridge.
- **Host loopback (published by `docker-compose.yml`):** :9100 health/metrics/app API, :3400 the old portal, :5435 Postgres, :9101/:9103 presence/analytics, :8092 embedder. The observability backend's listeners are installation-specific and outside this repo ([observability](observability.md#accepted-direction-self-hosted-signoz)).
- **Container loopback (`nora` only, unpublished):** `127.0.0.1:9110` serves Nora's private API door (`/v1/*` and `/v1/contract`), opened when `NORA_OPERATOR_TOKEN` is set or a service is registered in `[api.services]`, and authenticated on every path: the operator by that bearer, each registered service by its own credential, which reaches only the contracts and kinds it is registered for; unreachable from the host and from other containers.
- **Public API door:** `nora public-door` listens on `127.0.0.1:9111` by default, and serves people's sessions only ([configuration](configuration.md#the-public-api-door)). An installed release runs it as `public-door` while `[api.public]` is enabled: on `0.0.0.0:9111` of its own container, published on no port of the host. It is on the `nora`, `ory`, `face-recogniser` and `portal` networks, and with an issuer on `ory-issuer`, so whoever is on one of them can reach it, and it reaches Kratos admin and Keto write.
- **Work door:** `nora work-door` listens on `127.0.0.1:9112` with no caller authentication, so whoever can reach that loopback can ask Nora to do work already recorded; it hands her no text and shows none. Started by no Compose service in this repo ([guide](work-door.md)).
- **Telegram's address:** with `[platforms.telegram] webhook`, `nora work-door` also listens on `127.0.0.1:9113` for `POST /telegram`. This one is meant to be reached from the internet, by whatever you put in front of it. A call without the secret Telegram was given is answered 401 before its body is read. The bridge's own part of the API is then on this process's loopback too, behind `TELEGRAM_BRIDGE_CREDENTIAL`. Only 9113 may be behind the public address, never 9110, 9112 or the port in `base_url`.
- **The portal's files:** `portal` sends the web app and passes `/v1/` and `/.well-known/` on to the public API door. Every release carries it, and it runs only with that door, on `127.0.0.1:3401` (`NORA_PORTAL_PORT`). This port is the one to put behind the public address, never the door's own. The file server is on an isolated network and reaches the door and, with an issuer, the relay to its public port (`portal-issuer`), but no other container, no port of the host and not the internet; the relay that publishes the port is on an ordinary one ([guide](../../deploy/portal/README.md#what-is-kept-apart)).
- **The issuer's public side:** where one is installed, the issuer's address passes `/oauth2/auth`, `/oauth2/token`, `/.well-known/openid-configuration` and `/.well-known/jwks.json` to Hydra's port 4444, without the portal's session cookie, and `/userinfo` with a bearer token and no cookie at all; every other `/oauth2/` address is a 404 there. That address is the portal's, unless `issuer_url` names another host: then that host alone passes them. Hydra's admin port 4445 has no caller authentication and is published nowhere: its network holds `nora`, `db`, the public API door and `portal-issuer`, which forwards port 4444 alone ([guide](ory.md#the-issuer)).
- **Operator:** the four settings files ([configuration](configuration.md)), `.env`, and the doctrine folder where a checkout mounts it; a release carries doctrine in its image.

Which process is which, and how they connect, is in the [system design](../design/system/README.md).

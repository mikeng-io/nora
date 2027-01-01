# The server of the portal's files

For whoever runs Nora with her [web app](../../portal/README.md). A stock
[Caddy](https://caddyserver.com) with one [config file](Caddyfile) and no code of ours:

- it sends the built portal, with the headers that keep other sites from showing or adding to its pages;
- it passes `/v1/` and `/.well-known/` on to Nora's
  [public door](../../docs/operations/configuration.md#the-public-api-door), so the browser has one origin.

Every release builds it as an image with the app and the [map](../../portal/README.md#the-map) inside
([recipe](Dockerfile)), so a host needs neither Node nor a checkout. [On AWS](../aws/README.md) a function
is made with the same image and runs the same file server in front of the door.

## Switch it on

**It is off until `config.toml` says `[api.public] enabled = true`.** The
[installed release](../komodo/README.md#the-web-app-and-its-door) then runs three services with every
version of Nora, and removes them when the setting is off again:

| service | is |
|---|---|
| `public-door` | Nora's own image, serving [her API to people](../../docs/operations/configuration.md#the-public-api-door) |
| `portal` | the file server |
| `portal-relay` | publishes the port on `127.0.0.1` and only forwards bytes ([socat](http://www.dest-unreach.org/socat/)) |

1. Install Ory and move identity to it ([how](../../docs/operations/ory.md#installed-release-services)).
   The door does not start on identity files.
2. In `config.toml`, set `[api.public] enabled = true` and `portal_origin`, the exact address people will
   open. Passkeys are bound to its host, so choose it for good.
3. For sign-in by code, `[otp]` is on with its secret; for files, `[media.rustfs]` is on with its keys.
4. Apply the release. Nora must load the same file, so ask for a
   [reload](../komodo/README.md#loaded-once-host-file-reload) of `config.toml`.
5. Send the address to `127.0.0.1:3401` with your tunnel. `NORA_PORTAL_PORT` in `.env` changes the port.
   Never let the tunnel join one of these three services' networks: removing them would then fail, and
   every later deployment with it.

**If the switch-on failed,** the attempt stays recorded, and switching off again is refused as well. Read why
it failed, then clear the record under the deploy lock ([how](../komodo/README.md#failure-and-recovery)) and deploy once more.

[Signing clients in](../../docs/design/api/callers.md#client-sign-in) needs more of Hydra's addresses than
[are passed on](#the-way-to-the-issuer).

To look at the pages alone on this machine, without the separation below:

```bash
docker build --network=host -f deploy/portal/Dockerfile -t nora-portal .
docker run --rm -p 127.0.0.1:3401:8080 -e NORA_PUBLIC_DOOR=host.docker.internal:9111 nora-portal
```

Without a door there, the pages open and `/v1/` answers 502.

## The way to the issuer

Where the [issuer](../../docs/operations/ory.md#the-issuer) is installed, the release adds a fourth service,
`portal-issuer`, and gives the file server [the way to it](issuer.caddy). Without it nothing here knows of
one. It passes on what the sign-in of an [app](../../docs/design/api/callers.md#apps), of the command line and of
an [MCP client](../../docs/design/api/callers.md#client-sign-in) uses, on the portal's own origin or on
[a host of the issuer's own](issuer-host.caddy):

| address | asked by | is |
|---|---|---|
| `/oauth2/auth` | a browser, `GET` or `POST` | where an app or an MCP client sends the person |
| `/oauth2/device/verify` | a browser, `GET` | the address `nora login` shows, which leads to the page that takes its code |
| `/.well-known/openid-configuration`, `/.well-known/oauth-authorization-server`, `/.well-known/jwks.json` | `GET` or `HEAD` | how it finds the others, and the issuer's keys |
| `/oauth2/register` | `POST` | where a client registers itself |
| `/oauth2/register/<id>` | `DELETE` with a bearer token | where a client ends its own registration, as `nora logout` and `nora mcp logout` do |
| `/oauth2/device/auth` | `POST` | where the command line gets the code it shows |
| `/oauth2/token` | `POST` | where a client exchanges its code, and renews its token |
| `/userinfo` | `GET` or `POST` with a bearer token | where an app's server asks whether somebody is still in |

- **Everything else under `/oauth2/` is a 404**, and so is one of these asked for in another way: revoking,
  logging out and the issuer's own fallback pages among them. `/.well-known/oauth-protected-resource` is the
  door's.
- **Anybody may register a client**, and it can do nothing until a person approves it in the browser. How often
  somebody registers is for what stands in front to limit.
- **Nobody may read or change a registration from outside.** The issuer would let a client that a person has
  approved give itself more, and tokens that live for years.
- **What is sent to `/oauth2/auth`, `/oauth2/token`, `/oauth2/device/auth`, `/oauth2/register` and below it is
  at most 64 KB**, and a 413 above that.
- **A registration takes its token in the `Authorization` header alone.** Without one, with anything behind a
  `?` or with more than one id behind it, the address is a 404.
- **`/userinfo` takes a token in the `Authorization` header alone,** by GET or POST. It is a 404 without
  one; cookies and what stands behind a `?` stay here. The issuer refuses everybody alike while it
  cannot read its database, so a refusal is passed on only when it says that it is ready, and is a
  503 otherwise.
- **With a host of its own,** that host gives these and a 404 for all else, `/v1/` and every page
  included. Every other host has the app, and a 404 for them. The file server goes by the `Host` it is
  asked with and by no forwarded one, so what stands in front must pass that on.
- **None of them may be written with a `%`, a double slash or dots as a folder.** Such an address is a 404:
  undone, it may name one of them, and as it was sent, another address of the issuer's.
- **The issuer never sees Nora's session.** It is taken out of the cookies where a browser comes, and
  everywhere else no cookie goes along.
- **The file server reaches no admin port.** Hydra has its public and its admin side in one container, so a
  relay stands between, on both networks, and forwards the public port alone. It holds at most 100
  connections.

## What is kept apart

The file server reads what strangers send, so it stands on `portal`, an isolated network with two others
on it: the door and the relay. An [issuer](#the-way-to-the-issuer) adds a second relay, `portal-issuer`.
That network needs Docker Engine 28 or later.

- **From `portal` it reaches the door and the relays.** It reaches no other container, no port of the host
  and not the internet, on Linux and in Docker Desktop alike.
- **An ordinary network would not do.** In Docker Desktop it leads to every port published on the host,
  those on `127.0.0.1` too, such as Nora's app API and database. On Linux it leads to what the host opens
  on all addresses. On both it leads to the internet.
- **The relay is on an ordinary network as well,** because nothing on `portal` can publish a port. So all
  of that is open to the relay.
- **The door is on Nora's own networks as well,** since it reads her database, her files and Kratos.
  It is given only the credentials it reads.
- **What joins `portal` is within the file server's reach.** Put nothing there but the door and, with an
  issuer, the relay to it.

## How many it lets in

The relay holds **at most 400 connections; further callers wait** until one is free. An open page keeps one
for live changes and takes a few more while it loads. Without that bound, or with the kernel's own
buffers, a few hundred callers use up a container's processes or memory, it restarts, and everybody is cut off.
The number, the buffers and both containers' limits belong together: raise one and measure all again, with
callers who start a large download and read nothing. Somebody who holds all 400 still keeps others
waiting; it is for the tunnel in front to stop one caller from taking so many.

## What to know before changing it

- **`/v1/` never answers with a page**, also when the door is away: that is a 502.
- **A missing file under `/assets/` or `/basemap/` is a 404.** Every other address without a file is a
  page of the app. A page sent under a script's name would be kept by the browser as that script.
- **Only files under `/assets/` and in the map's folder are kept for good**, since the file's name or the
  folder's changes with its content. The rest is asked for each time, `index.html` and `worker.js` above all.
- **A new kind of file needs an ending Cloudflare knows**, or a rule there: it goes by the ending alone. That
  is why the map's tiles and letters end in `.bin` and its worker in `.js`, not `.mjs`.
- **The policy names what the portal uses.** For pictures, `blob:` is the drawn maps and `data:` the
  small ones; for sound, `blob:` is the next song and `data:` the silence that lets a phone play music. A
  page that needs more changes the policy here; open it in the built app and read the browser's console.
- **The door's answers keep the door's own headers**, which are stricter for a person's files.
- **Requests are not logged**, and a fault is logged without the request, because addresses name people
  and rooms by their ids.
- **The door sees the relay's address, never the caller's.** Anyone can write `X-Forwarded-For`, `Forwarded`,
  `CF-Connecting-IP` and the like, so they are dropped, and Caddy names what it saw itself: the relay, and
  `http`. The door reads none of them today. If it ever must know the caller behind a tunnel, Caddy has
  to trust the relay (`trusted_proxies`) and keep the one header the tunnel sets, and nothing but the
  tunnel may reach the port.

`tests/infra/test_portal_files_server.py` starts the containers and holds all of this but the policy's
fit to the pages, with `tests/infra/test_portal_issuer_route.py` for the way to the issuer.
`tests/integration/test_sign_in_through_the_portal_ory.py` signs the command line and an MCP client in and out
through it at a real Hydra. `tests/unit/test_portal_in_release.py` holds what a release adds and removes.

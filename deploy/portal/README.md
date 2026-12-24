# The server of the portal's files

For whoever runs Nora and will one day open the [portal](../../portal/README.md). A stock
[Caddy](https://caddyserver.com) with one [config file](Caddyfile) and no code of ours:

- it sends the built portal, with the headers that keep other sites from showing or adding to its pages;
- it passes `/v1/` and `/.well-known/` on to Nora's
  [public door](../../docs/operations/configuration.md#the-public-api-door), so the browser has one origin.

**It is off, and running it is not yet enough to open the portal.** Only the
[Compose file](compose.yaml) here names the service, which no release carries. The public door has no
Compose service yet. Opening the portal to anybody is the operator's decision.

## Run it on this machine

It needs Docker Engine 28 or later, for the isolated network [below](#what-is-kept-apart).

Build the app against Nora. Without `VITE_NORA_DATA=api` the build shows invented people:

```bash
cd portal && npm ci && VITE_NORA_DATA=api npm run build && cd ..
NORA_PUBLIC_DOOR=<host:port> docker compose -f deploy/portal/compose.yaml up -d
```

It listens on `127.0.0.1:3401` and nowhere else. The door runs in a container that joins the network
`nora-portal_inside`: a door on the host itself is not reached. Without one the pages open and `/v1/`
answers 502. Fetch the
[map](../../portal/README.md#the-map) before building, or the pages say it could not be drawn.

| variable | default | is |
|---|---|---|
| `NORA_PUBLIC_DOOR` | none; the start is refused | the name and port of `nora public-door` on that network |
| `PORTAL_FILES` | `portal/dist` | the built app; the start is refused when the folder is missing |

## The way to the issuer

An installation that runs the [issuer](../../docs/operations/ory.md#the-issuer) adds
[`issuer.compose.yaml`](issuer.compose.yaml) as a second `-f`. Without it nothing here knows of one. It
passes on what an [app's](../../docs/design/api/callers.md#apps) sign-in uses, on the portal's own origin:

| address | is |
|---|---|
| `/oauth2/auth` | where an app sends the browser |
| `/oauth2/token` | where an app's server exchanges its code |
| `/.well-known/openid-configuration`, `/.well-known/jwks.json` | how an app finds both, and the issuer's keys |

- **Everything else under `/oauth2/` is a 404**: registering a client, device codes, revoking and logging
  out. `/userinfo` is closed too, though the issuer's metadata names it: an ID token already says it all.
- **None of the four may be written with a `%`.** Such an address is a 404: undone, it may name one of them,
  and as it was sent, another address of the issuer's.
- **The issuer never sees Nora's session.** It is taken out of the cookies on the way.
- **The file server reaches no admin port.** Hydra has its public and its admin side in one container, so a
  relay stands between, on both networks, and forwards the public port alone. It holds at most 100
  connections.

## What is kept apart

The file server reads what strangers send, so it stands on `inside`, an isolated network with two others
on it: the door, and a relay ([socat](http://www.dest-unreach.org/socat/)) that publishes the port and
only forwards bytes. An [issuer](#the-way-to-the-issuer) adds a second relay, `portal-issuer`.

- **From `inside` it reaches the door and the relays.** It reaches no other container, no port of the host
  and not the internet, on Linux and in Docker Desktop alike.
- **An ordinary network would not do.** In Docker Desktop it leads to every port published on the host,
  those on `127.0.0.1` too, such as Nora's app API and database. On Linux it leads to what the host opens
  on all addresses. On both it leads to the internet.
- **The relay is on an ordinary network as well,** because nothing on `inside` can publish a port. So all
  of that is open to the relay.
- **What joins `inside` is within the file server's reach.** Put nothing there but the door and, with an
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
- **Only files under `/assets/` are kept for good**, since their names change with their content. The map
  is kept for a day and the rest is asked for each time, `index.html` and `worker.js` above all.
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
fit to the pages.

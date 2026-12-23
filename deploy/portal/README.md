# The server of the portal's files

For whoever runs Nora and will one day open the [portal](../../portal/README.md). A stock
[Caddy](https://caddyserver.com) with one [config file](Caddyfile) and no code of ours:

- it sends the built portal, with the headers that keep other sites from showing or adding to its pages;
- it passes `/v1/` and `/.well-known/` on to Nora's
  [public door](../../docs/operations/configuration.md#the-public-api-door), so the browser has one origin.

**It is off, and running it is not yet enough to open the portal.** Only the
[Compose file](compose.yaml) here names the service, which no release carries. The public door has no
Compose service yet, and [signing clients in](../../docs/design/api/callers.md#client-sign-in) needs
Hydra's own addresses, which are not passed on. Opening the portal to anybody is the operator's decision.

## Run it on this machine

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

## What is kept apart

The file server reads what strangers send, so it stands on `inside`, an isolated network with two others
on it: the door, and a relay ([socat](http://www.dest-unreach.org/socat/)) that publishes the port and
only forwards bytes.

- **From `inside` it reaches the door and the relay.** It reaches no other container, no port of the host
  and not the internet, on Linux and in Docker Desktop alike.
- **An ordinary network would not do.** In Docker Desktop it leads to every port published on the host,
  those on `127.0.0.1` too, such as Nora's app API and database. On Linux it leads to what the host opens
  on all addresses. On both it leads to the internet.
- **The relay is on an ordinary network as well,** because nothing on `inside` can publish a port. So all
  of that is open to the relay.
- **What joins `inside` is within the file server's reach.** Put nothing there but the door.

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
- **The door is not told a caller's address.** Anyone can write `X-Forwarded-For`, `Forwarded`,
  `CF-Connecting-IP` and the like, so they are dropped, and Caddy names what it saw itself: the relay, and
  `http`. The door reads none of them today. A door that must know the caller behind a tunnel needs Caddy
  to trust the relay (`trusted_proxies`) and to keep the one header the tunnel sets, and then nothing but
  the tunnel may reach the port.

`tests/infra/test_portal_files_server.py` starts the containers and holds all of this but the policy's
fit to the pages.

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

It listens on `127.0.0.1:3401` and nowhere else. It is a project and a network of its own, so it
reaches none of Nora's other services: a door that runs in a container joins `nora-portal_portal`. Fetch the
[map](../../portal/README.md#the-map) before building, or the pages say it could not be drawn.

| variable | default | is |
|---|---|---|
| `NORA_PUBLIC_DOOR` | none; the start is refused | where the container reaches `nora public-door` |
| `PORTAL_FILES` | `portal/dist` | the built app; the start is refused when the folder is missing |

## What to know before changing it

- **`/v1/` never answers with a page**, also when the door is away: that is a 502.
- **A missing file under `/assets/` or `/basemap/` is a 404.** Every other address without a file is a
  page of the app. A page sent under a script's name would be kept by the browser as that script.
- **Only files under `/assets/` are kept for good**, since their names change with their content. The map
  is kept for a day and the rest is asked for each time, `index.html` and `worker.js` above all.
- **The policy names what the portal uses.** `blob:` is the map's workers and its drawn pictures, `data:`
  small pictures and the silence that lets a phone play music. A page that needs more changes the
  policy here; open it in the built app and read the browser's console.
- **The door's answers keep the door's own headers**, which are stricter for a person's files.
- **Requests are not logged**, and a fault is logged without the request, because addresses name people
  and rooms by their ids.
- **`X-Forwarded-For` is believed from private addresses**, where the tunnel is. Do not put this
  port on a network whose devices you do not trust with that.

`tests/infra/test_portal_files_server.py` starts the container and holds all of this but the policy's
fit to the pages.

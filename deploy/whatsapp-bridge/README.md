# deploy/whatsapp-bridge: Nora's account on WhatsApp

This Node process alone holds Nora's WhatsApp session, through Baileys. How WhatsApp behaves in
Nora is in [its design](../../docs/design/platform/whatsapp.md); pairing and failures are in the
[runbook](../../docs/operations/runbook.md#4b-whatsapp-whatsapp-bridge).

What people write is journaled, then posted to Nora's private door at `POST /v1/intake/operations`. What
Nora sends and reads goes through the bridge's own part of [her API](../../docs/design/api/README.md):

| address | is |
|---|---|
| `/live`, `/ready`, `/metrics` | for whoever runs it, without a caller. `/ready` is 503 while nobody could tell Nora from anybody else |
| `/v1/contract` | the document below, as it is served |
| `/v1/platform/…` | Nora's own account, rooms, members, operations and files |
| `/v1/system/health` | the parts `session`, `sign-in`, `capture` and `hand-over`, each with a word for what is wrong |

`contract.json` is that document. `make api-contract` writes it from `nora/web/contract/`; nobody
edits it here. The bridge holds what a caller sends to its shapes, so they stand nowhere else.

## Settings

`node bridge.js --port 18081 --session /app/session` runs it, and with `--pair` in place of the port
it pairs. In [the bridges' image](../bridge/Dockerfile) it is at `/opt/whatsapp-bridge`. Compose sets all of these. Without one that is required the bridge does not start.

| variable | is |
|---|---|
| `NORA_BRIDGE_JOURNAL` | required: the journal's file |
| `NORA_BRIDGE_INTAKE_URL` | required: Nora's private door base URL (`http://nora:9110`) |
| `NORA_BRIDGE_INTAKE_CREDENTIAL` | required: service credential Nora recognises for `intake.event` |
| `NORA_BRIDGE_CORRELATION_KEY`, `NORA_BRIDGE_CORRELATION_KEY_VERSION` | the first required: the hex key event ids are made with |
| `NORA_BRIDGE_ACCOUNT_KEY` | `account_key` of `[platforms.whatsapp]`. Required once a session is here: empty is then refused |
| `NORA_BRIDGE_RECOGNISER` | what recognises Nora's credential, as `nora auth service` prints it. Without it the bridge captures and is not ready; with one that is malformed it does not start |
| `NORA_BRIDGE_PROJECTION_RECOGNISER`, `NORA_BRIDGE_OPERATOR_RECOGNISER` | the same for the projection publisher, and for an operator who reads the health by hand |
| `DATABASE_URL` | the ledger of what was sent (`bridge_action`). Without it every operation is unavailable |
| `NORA_BRIDGE_PROJECTION_DIR` | the folder with the list of allowed rooms, `/bridge-projection` |
| `NORA_BRIDGE_ATTACH_DIR` | the files, `attachments` beside the journal |
| `NORA_BRIDGE_SESSION_DIR`, `NORA_BRIDGE_PORT` | the session's folder and the port, 18081 |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | where traces go; none are made without it |

## Tests

```
npm ci --prefix deploy/whatsapp-bridge
npm test --prefix deploy/whatsapp-bridge
uv run pytest -q tests/integration/test_whatsapp_bridge_conforms.py
```

The last one starts the bridge as it is and stands in for WhatsApp's socket alone.
`testing/control.mjs` is that stand-in: people write through it, and it ends the bridge, loses an
answer or breaks a connection ([a server in another
language](../../tests/README.md#a-server-in-another-language)). To examine an image, make a container
of it that is not started, with `testing/` mounted at `/app/testing`, `NODE_OPTIONS=--import
/app/testing/stand_in.mjs` and `STAND_IN_WHATSAPP` naming the stand-in's address, and give its name
to `testing/control.mjs` as `STAND_IN_CONTAINER`. Nothing of `testing/` is in the image.

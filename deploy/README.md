# Deployment

## Ownership and entry points

The root [`docker-compose.yml`](../docker-compose.yml) is the canonical source
model. [`release_bundle.py`](../scripts/release_bundle.py) reads it directly,
removes builds, selects immutable application images and rewrites host binds for
the runtime root. The generated `compose.json` still describes infrastructure;
the installed wrapper selects only its application cohort with `--no-deps`.
A service appearing in that manifest does not make Komodo its lifecycle owner.

| Scope | Source and owner | Entry point |
|---|---|---|
| Application | Generated `deployments` branch `compose.json` + `release.json`; installed Komodo Stack `nora-releases` | Ordinary release/image/poller flow; explicit maintenance uses the [Komodo procedure](komodo/README.md) |
| Infrastructure: `redis`, `db`, `rustfs`, `embedder`, `firecrawl-*` | Root Compose file in the persistent runtime checkout | Explicit service maintenance under the shared deploy lock; outside application reconciliation |
| Telemetry-backend wiring | `compose.d/*.yaml` under the runtime root, installed by the backend's own repo (`nora-observability`) | Layered on by `scripts/secret_delivery.py`; nothing here names the backend |
| Computer VM image and lifecycle | [`computer/`](computer/README.md), outside root Compose | `nora-computer` and its documented systemd lifecycle |
| The portal's files | [`portal/`](portal/README.md), a Compose project of its own that no release carries; off, and the public door it needs has no service yet | Its [guide](portal/README.md), on one's own machine |
| Nora's files, sign-in and web API on AWS | [`aws/`](aws/README.md), a CDK app the installer deploys to an account of their own | Its [guide](aws/README.md); nothing in this repository runs it |
| Memory graph experiment | [`memory-graph-spike/compose.yaml`](memory-graph-spike/compose.yaml), isolated experiment project | Its [experiment procedure](memory-graph-spike/README.md); never production memory storage |
| OTel queue fixture | [`otel-queue-fixture/docker-compose.yml`](otel-queue-fixture/docker-compose.yml) | Disposable test fixture; not a production deployment entry point |

The application cohort is `nora`, `presence`, `analytics`, `app`, `http-egress`,
`stt`, `voice-sidecar`, `voice-wake`, the Signal, Discord, WhatsApp and Instagram
bridges and `bridge-projection`. The Telegram bridge is a Compose overlay a release
does not carry yet ([runbook](../docs/operations/runbook.md)). `face-recogniser` is released with them but opt-in: its
Compose profile starts it, and the release deploy never does. The projection publisher is a running admission service,
not a bootstrap job: bridges use its shared projection volume while Nora is
restarting. Signal's `signal-cli` executable runs **inside `signal-bridge`**;
there is no current standalone `signal-cli` service.

Application and infrastructure deliberately share Compose project `nora` and
its existing network/volume identities. Do not rename the project, move the
runtime root or split the model as housekeeping: those changes need a migration
of the publisher, installed wrapper, binds and persistent resource identities.
Use explicit services for infrastructure work; project-wide `up`, `down`,
`stop`, `--remove-orphans` and volume pruning cross lifecycle boundaries.
The former `make up`, `make stop`, `make logs` and `make ps` shortcuts are removed.
For installed container reads, use `docker logs <container>` and `docker ps -a`
without resolving private Compose inputs. Host exec uses the
[credential helper](../docs/operations/configuration.md#host-migration-and-installed-files).

The operator/agent procedure is [nora-deploy](../.agents/skills/nora-deploy/SKILL.md);
recovery is in the [runbook](../docs/operations/runbook.md). Before a host change, confirm
Komodo owns the installation, preserve outstanding attempts and private state,
and use the shared lock. Unreadable deployment receipts are unavailable evidence,
not permission to deploy any other way.

## Retirement boundaries

An exited container is not proof that its data or role is obsolete. Inventory
its owner, replacement, mounts, volumes and remaining consumers before removal.
Retire selected containers separately from state deletion; never use a broad
project teardown or orphan cleanup to remove old services.

- A legacy standalone `signal-cli` must never run beside `signal-bridge` against
  the same registration store. Preserve `state/signal-cli/`, linked-device data
  and bridge journals even if the old container is removed.
- Legacy Prometheus, Alertmanager and alert-bridge are outside the current root
  model. Their replacement and retained telemetry follow the
  [SigNoz cutover](../docs/operations/observability.md), not application release cleanup.
- A separately installed OTel collector may still serve other producers. Trace
  its receivers, exporters and clients before stopping it; a `compose.d` overlay
  alone does not establish that it is unused.
- Graph-spike databases and volumes are experiment state. Confirm the experiment
  owner's remaining purpose and retention before stopping or deleting them.
- Completed SigNoz bootstrap/migration jobs and probes belong to that project's
  procedure; an exited job is not a failed permanent service.

These boundaries authorize no host stop, deletion, restart or deployment.

## Release deployment with Komodo

The installed [Komodo release deployment](komodo/README.md) is the normal path:
every releasable master push prepares patch metadata, auto-merges it after
required checks on its exact head and lets release-please publish. Minor and
major are owner dispatches; a breaking range ships with its host change in the
notes, and the deploy refuses a host missing a required setting (`nora-release`). The resulting Release triggers
`release-images.yml` to build or prove reuse of every artifact and commit
`compose.json` and `release.json` to `deployments`. The enabled
`nora-release-poll` Procedure checks every ten minutes and deploys `nora-releases`
through the installed wrapper, which writes `release-deploy.json`. The complete
bundle retains reused artifacts' original source/version provenance. Native Compose
preserves unchanged containers; loaded-once host edits require the explicit scoped
file reload request in the [Komodo procedure](komodo/README.md#loaded-once-host-file-reload).
Rollback selects a previous bundle by reverting the selecting commit on
`deployments`; it does not revert schema migrations or host config.

Doctrine and Dreamer are baked into these images; host pulls do not change them.
`~/workspace/nora` is still the live runtime root for private config, `.env`,
`data/`, `state/`, infrastructure Compose services and the computer unit's
`ExecStart`. **Do not delete or reset it,** and never rebuild or pull Nora from it:
the installed release path is the only deployment.

## Container runtime maintenance

Node build/runtime stages use `node:24-trixie-slim`; Python services use
`python:3.12-slim-trixie`. Instagram keeps `golang:1.27-bookworm` with a Debian
bookworm runtime. These bases are digest-pinned: update the digest to adopt a
patch; `--pull` alone does not advance it. uv is copied from the official 0.13.4
image with patched embedded roots, and Periphery explicitly upgrades system CAs
for its HTTPS Git fetches. Rebuild,
test and redeploy to apply updates; running containers do not update themselves.
The computer is managed separately via `nora-computer build` and the
[computer lifecycle](computer/README.md): its Ubuntu digest, distro Python and
Chrome pins stay independent, with official Node 24 copied from the Node stage.

Bare Compose commands require a runtime `.env` sufficient for interpolation;
they do not read `secret.toml`. Host exec uses the
[installed helper](../docs/operations/configuration.md#host-migration-and-installed-files).

## First installation and checkout use

A complete supported clean-host walkthrough remains tracked in
[issue #368](https://github.com/mikeng-io/nora/issues/368). The installed Komodo
procedure assumes an existing runtime; it is not a first-install recipe.
The old Signal-only bootstrap commands named the retired standalone service
and are removed rather than presented as a working installation path.

What each process is for is in the [system design](../docs/design/system/README.md).
Two things hold for every installation today: Nora refuses to start with Signal
disabled, whichever other platforms are on, and Compose resolves the variables of
every platform, so those you do not use still need a value. Docker Engine 28 or later
is needed even without Firecrawl, because `http-egress`, which the web app starts
after, joins the scraper's isolated network.

Prepare private `config.toml`, `identity.toml`, `policy.toml` and credential
sources from their examples. Provision an OpenAI-compatible model endpoint
and the selected platform accounts. Configure endpoints for bridge mode. Preserve platform session directories and
use generated credentials, never example identities or production data in Git.
Disabling an integration in config does not remove its Compose interpolation
requirements or dependencies. A selected-platform bootstrap must account for
those requirements before it can be called supported.

The root file remains available for deliberate local source builds. `make build`
builds the local Nora image; it does not publish or deploy a release. Bare Compose
requires an environment sufficient for interpolation and does not read
`secret.toml`. Name the services you start rather than running the root project whole.

## Upgrades, recovery and fetching

Back up configuration, PostgreSQL and persistent storage before an upgrade.
On a Komodo-managed host follow the [operator procedure](../.agents/skills/nora-deploy/SKILL.md);
everywhere, read the [runbook's rollback constraints](../docs/operations/runbook.md#3-rollback).
An older image must remain compatible with both schema and config; never clear
Alembic's version table to force a rollback.

`web_search` uses the configured Tavily or Exa provider. Enable `[search]` and
supply that provider's API key. `web_fetch` reads through Nora's own Firecrawl
first when `[search.firecrawl] url` is set, and that provider only when Firecrawl
itself cannot answer: an address the gateway refuses or cannot reach is never sent
on. `nora_web_fetch_fallback_total` counts those fallbacks. A model-selected URL is never requested from Nora's own network: the
`firecrawl-*` services sit on an internal network whose only way out is
`http-egress`, and Nora reaches them through `firecrawl-relay`.

To install them on a host:

1. Require Docker Engine 28 or later. The scraper network's
   `gateway_mode_ipv4: isolated` keeps its containers off the host's own ports.
2. Update the runtime root's Compose file, then, under the shared deploy lock:
   `docker compose --profile firecrawl up -d firecrawl-relay firecrawl-api firecrawl-playwright firecrawl-redis`.
3. `http-egress` and `nora` join new networks, so the release that ships this
   recreates both. Read back that each is on its networks.
4. Set `[search.firecrawl] url = "http://firecrawl-relay:3002"`.

The services keep no data between restarts and take no API key. They are in the
`firecrawl` Compose profile, so an install that does not name them starts none.

## Container-era sidecars in this tree

The repo-root `docker-compose.yml` defines Redis, PostgreSQL, RustFS and embedder
infrastructure maintained from the persistent runtime root. Komodo owns
application services through the generated `deployments` Compose manifest;
their release images are built from subtrees here (`stt/`, `voice-sidecar/`, …).
The newest:

* **`voice-sidecar/`** — the Node audio-controller (docs/design/voice/README.md):
  the SOLE holder of the Discord voice connection. Joins a channel,
  DAVE-decrypts per-user audio and forwards PCM over a local TCP seam
  toward the Python wake gate, AND drives outbound music/speech playback
  itself over an HTTP control plane (`nora/infra/voice/http_controller.py`)
  — no longer receive-only, the stage-2 name from before nora stopped
  holding its own voice connection. See
  `docs/design/voice/README.md` and
  `deploy/voice-sidecar/README.md`.
* **`voice-wake/`** — Python wake gate (stage 3), the seam's only consumer:
  openWakeWord 「喂 Nora」 detection per user, utterance collection,
  transcription via the local `stt` service, and the transcript POSTed to
  Nora's `/app/v1/voice/utterance` as text. Audio is transient end to end.
  See `deploy/voice-wake/README.md`.
* **`face-recogniser/`** — finds every face in one still image (YuNet) and
  measures each (SFace) on the CPU; stateless, on an internal network only
  Nora joins, behind the `face-recogniser` profile. See
  `deploy/face-recogniser/README.md`.

## Monitoring

See [observability](../docs/operations/observability.md) for SigNoz metrics, traces, logs
and delivery diagnostics. Health and dependency metrics answer different questions;
monitor both.
